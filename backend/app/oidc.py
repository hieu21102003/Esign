"""Lõi OIDC (Authorization Code + PKCE S256), AES-256-GCM, JWKS verify, Backchannel Logout & Step-up LoA2."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional
from urllib.parse import urlparse, urlunparse

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from sqlalchemy import select

from .models import OidcStepUp, SessionRow, User

OIDC_TX_COOKIE = "esign_oidc_tx"
BACKCHANNEL_LOGOUT_EVENT = "http://schemas.openid.net/event/backchannel-logout"
_ALLOWED_ALGS = frozenset({"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"})
_TX_AAD = b"esign-oidc-tx"
_TOKEN_AAD = b"esign-oidc-token"
_GROUP_PRIORITY = (("esign-admin", "admin"), ("esign-user", "user"))

_STEP_UP_ACTION_ALIASES = {
    "sign": "sign",
    "doc_sign": "sign",
    "reject": "reject",
    "doc_reject": "reject",
    "cancel": "cancel",
    "doc_cancel": "cancel",
    "pin_set": "pin_set",
    "pin_change": "pin_set",
    "onboarding_terms": "onboarding_terms",
    "onboarding_pin": "onboarding_pin",
}

_REFRESH_LOCKS_GUARD = threading.Lock()
_REFRESH_LOCKS: dict[str, threading.Lock] = {}


def _refresh_lock(session_id: str) -> threading.Lock:
    with _REFRESH_LOCKS_GUARD:
        lk = _REFRESH_LOCKS.get(session_id)
        if lk is None:
            if len(_REFRESH_LOCKS) > 10000:
                _REFRESH_LOCKS.clear()
            lk = threading.Lock()
            _REFRESH_LOCKS[session_id] = lk
        return lk


class OidcError(Exception):
    """Lỗi gốc cho tầng OIDC."""


class OidcUnreachableError(OidcError):
    """Không gọi được Keycloak / timeout / lỗi mạng / 5xx."""


class OidcTokenRejectedError(OidcError):
    """Keycloak từ chối mã authorization hoặc refresh_token (400/401 invalid_grant...)."""


class OidcJwtError(OidcError):
    """JWT không hợp lệ (chữ ký sai, iss/aud/exp/nbf/nonce/events sai)."""


class OidcSessionRevokedError(OidcError):
    """Phiên OIDC đã bị thu hồi từ IAM hoặc user không còn quyền esign-*."""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode(data + pad)


def _int_from_b64url(data: str) -> int:
    return int.from_bytes(_b64url_decode(data), "big")


def derive_aes_key(raw_secret: str) -> bytes:
    """Suy ra khóa AES-256 (32 byte) từ hex 64 ký tự, base64url 32 byte hoặc chuỗi tùy ý."""
    s = (raw_secret or "").strip()
    if not s:
        raise RuntimeError("Thiếu SESSION_TOKEN_ENC_KEY (hoặc TOTP_ENC_KEY fallback)")
    if len(s) == 64:
        try:
            return bytes.fromhex(s)
        except ValueError:
            pass
    try:
        decoded = _b64url_decode(s)
        if len(decoded) == 32:
            return decoded
    except Exception:
        pass
    return hashlib.sha256(b"esign-oidc-aes|" + s.encode("utf-8")).digest()


class OidcTokenCipher:
    """Mã hóa AES-256-GCM cho token OIDC lưu DB và cookie transaction `esign_oidc_tx`."""

    def __init__(self, raw_secret: str):
        self._key = derive_aes_key(raw_secret)
        self._aes = AESGCM(self._key)

    def encrypt(self, plaintext: str, *, aad: bytes = _TOKEN_AAD) -> str:
        nonce = os.urandom(12)
        ct = self._aes.encrypt(nonce, plaintext.encode("utf-8"), aad)
        return f"v1.{_b64url_encode(nonce)}.{_b64url_encode(ct)}"

    def decrypt(self, token: str, *, aad: bytes = _TOKEN_AAD) -> str:
        parts = (token or "").split(".")
        if len(parts) != 3 or parts[0] != "v1":
            raise ValueError("Định dạng token mã hóa không hợp lệ")
        nonce = _b64url_decode(parts[1])
        ct = _b64url_decode(parts[2])
        if len(nonce) != 12:
            raise ValueError("Nonce AES-GCM không hợp lệ")
        return self._aes.decrypt(nonce, ct, aad).decode("utf-8")

    def seal_tx(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        return self.encrypt(raw, aad=_TX_AAD)

    def unseal_tx(self, sealed: Optional[str], *, now_ts: float, max_age_seconds: int = 600) -> Optional[dict[str, Any]]:
        if not sealed:
            return None
        try:
            data = json.loads(self.decrypt(sealed, aad=_TX_AAD))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        created = data.get("created_at")
        if not isinstance(created, (int, float)):
            return None
        if created > now_ts + 30 or now_ts - created > max_age_seconds:
            return None
        return data


def create_pkce_pair() -> tuple[str, str]:
    verifier = _b64url_encode(os.urandom(32))
    challenge = _b64url_encode(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def normalize_issuer(url: str) -> str:
    return (url or "").strip().rstrip("/")


def sanitize_return_to(raw: Optional[str]) -> str:
    if not raw or not isinstance(raw, str):
        return "/"
    s = raw.strip()
    if not s.startswith("/") or s.startswith("//") or "\\" in s:
        return "/"
    if any(ord(c) < 32 for c in s):
        return "/"
    return s[:500]


def extract_groups(claims: dict[str, Any]) -> list[str]:
    raw = claims.get("groups")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            norm = item.strip().lstrip("/")
            if norm:
                out.append(norm)
    return out


def resolve_esign_role(groups: list[str]) -> Optional[str]:
    gset = set(groups)
    for group_name, role in _GROUP_PRIORITY:
        if group_name in gset:
            return role
    return None


def is_loa2_acr(acr: Optional[str], allowed_values: tuple[str, ...] = ("2", "loa2")) -> bool:
    if not isinstance(acr, str):
        return False
    val = acr.strip()
    if not val:
        return False
    allowed = {a.strip() for a in allowed_values if a.strip()}
    return val in allowed


def is_oidc_configured(settings) -> bool:
    return bool(
        settings.oidc_enabled
        and settings.oidc_issuer
        and settings.oidc_client_id
        and settings.oidc_client_secret
        and settings.oidc_redirect_uri
    )


def _rewrite_base_url(url: str, internal_base: str) -> str:
    """Chuyển scheme/host/port sang URL nội bộ (split-horizon), giữ nguyên path/query."""
    if not internal_base:
        return url
    target = urlparse(url)
    base = urlparse(internal_base)
    if not base.scheme or not base.netloc:
        return url
    return urlunparse((base.scheme, base.netloc, target.path, target.params, target.query, target.fragment))


def _jwk_to_public_key(jwk: dict[str, Any]):
    kty = jwk.get("kty")
    if kty == "RSA":
        n = _int_from_b64url(jwk["n"])
        e = _int_from_b64url(jwk["e"])
        return rsa.RSAPublicNumbers(e, n).public_key()
    if kty == "EC":
        crv_map = {
            "P-256": ec.SECP256R1(),
            "P-384": ec.SECP384R1(),
            "P-521": ec.SECP521R1(),
        }
        curve = crv_map.get(jwk.get("crv", ""))
        if curve is None:
            raise OidcJwtError("Đường cong EC không được hỗ trợ")
        x = _int_from_b64url(jwk["x"])
        y = _int_from_b64url(jwk["y"])
        return ec.EllipticCurvePublicNumbers(x, y, curve).public_key()
    raise OidcJwtError(f"Loại khóa JWK không được hỗ trợ: {kty}")


def _verify_jws_signature(signing_input: bytes, signature: bytes, alg: str, pubkey) -> None:
    hash_map = {
        "256": hashes.SHA256(),
        "384": hashes.SHA384(),
        "512": hashes.SHA512(),
    }
    h = hash_map[alg[-3:]]
    try:
        if alg.startswith("RS"):
            pubkey.verify(signature, signing_input, padding.PKCS1v15(), h)
        elif alg.startswith("PS"):
            pubkey.verify(
                signature,
                signing_input,
                padding.PSS(mgf=padding.MGF1(h), salt_length=h.digest_size),
                h,
            )
        elif alg.startswith("ES"):
            half = len(signature) // 2
            if half * 2 != len(signature) or half == 0:
                raise OidcJwtError("Chữ ký ES không đúng độ dài")
            r = int.from_bytes(signature[:half], "big")
            s = int.from_bytes(signature[half:], "big")
            pubkey.verify(encode_dss_signature(r, s), signing_input, ec.ECDSA(h))
        else:
            raise OidcJwtError(f"Thuật toán JWT không được hỗ trợ: {alg}")
    except InvalidSignature as exc:
        raise OidcJwtError("Chữ ký JWT không hợp lệ") from exc
    except TypeError as exc:
        raise OidcJwtError("Khóa công khai không khớp thuật toán JWT") from exc


def _aud_matches(aud: Any, expected: str) -> bool:
    if isinstance(aud, str):
        return aud == expected
    if isinstance(aud, list):
        return expected in aud
    return False


class OidcClient:
    """Client OIDC phía server (split-horizon discovery/JWKS/token, cache 5 phút, kiểm replay jti)."""

    def __init__(
        self,
        settings,
        *,
        clock: Callable[[], float] | None = None,
        transport: httpx.BaseTransport | None = None,
        cache_ttl_seconds: int = 300,
    ):
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(timezone.utc).timestamp())
        self._transport = transport
        self._cache_ttl = cache_ttl_seconds
        self._lock = threading.Lock()
        self._disc_cache: tuple[float, dict[str, Any]] | None = None
        self._jwks_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._seen_jtis: OrderedDict[str, float] = OrderedDict()

    def now_ts(self) -> float:
        return float(self._clock())

    def now_dt(self) -> datetime:
        return datetime.fromtimestamp(self.now_ts(), tz=timezone.utc).replace(tzinfo=None)

    def _http(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.settings.oidc_http_timeout_seconds,
            transport=self._transport,
            follow_redirects=False,
        )

    def _internal_base(self) -> str:
        return normalize_issuer(self.settings.oidc_internal_url) or normalize_issuer(self.settings.oidc_issuer)

    def get_discovery(self, *, force_refresh: bool = False) -> dict[str, Any]:
        now = self.now_ts()
        with self._lock:
            if not force_refresh and self._disc_cache and now - self._disc_cache[0] < self._cache_ttl:
                return dict(self._disc_cache[1])
        base = self._internal_base()
        if not base:
            raise OidcUnreachableError("Chưa cấu hình OIDC_ISSUER")
        url = f"{base}/.well-known/openid-configuration"
        try:
            with self._http() as c:
                r = c.get(url)
        except httpx.HTTPError as exc:
            raise OidcUnreachableError(f"Không kết nối được discovery OIDC: {exc}") from exc
        if r.status_code >= 500 or r.status_code == 429:
            raise OidcUnreachableError(f"OIDC discovery trả HTTP {r.status_code}")
        if r.status_code != 200:
            raise OidcUnreachableError(f"OIDC discovery thất bại HTTP {r.status_code}")
        try:
            doc = r.json()
        except ValueError as exc:
            raise OidcUnreachableError("OIDC discovery trả JSON không hợp lệ") from exc
        if not isinstance(doc, dict) or not doc.get("authorization_endpoint") or not doc.get("token_endpoint"):
            raise OidcUnreachableError("OIDC discovery thiếu endpoint bắt buộc")
        with self._lock:
            self._disc_cache = (now, doc)
        return dict(doc)

    def _get_jwks(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        now = self.now_ts()
        with self._lock:
            if not force_refresh and self._jwks_cache and now - self._jwks_cache[0] < self._cache_ttl:
                return list(self._jwks_cache[1])
        disc = self.get_discovery(force_refresh=force_refresh)
        jwks_uri = disc.get("jwks_uri")
        if not isinstance(jwks_uri, str) or not jwks_uri:
            raise OidcUnreachableError("OIDC discovery thiếu jwks_uri")
        jwks_uri = _rewrite_base_url(jwks_uri, normalize_issuer(self.settings.oidc_internal_url))
        try:
            with self._http() as c:
                r = c.get(jwks_uri)
        except httpx.HTTPError as exc:
            raise OidcUnreachableError(f"Không tải được JWKS: {exc}") from exc
        if r.status_code != 200:
            raise OidcUnreachableError(f"JWKS trả HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError as exc:
            raise OidcUnreachableError("JWKS trả JSON không hợp lệ") from exc
        keys = data.get("keys")
        if not isinstance(keys, list):
            raise OidcUnreachableError("JWKS thiếu trường keys")
        with self._lock:
            self._jwks_cache = (now, keys)
        return list(keys)

    def _select_jwk(self, kid: Optional[str], alg: str) -> dict[str, Any]:
        for attempt in (0, 1):
            keys = self._get_jwks(force_refresh=(attempt == 1))
            candidates = [k for k in keys if isinstance(k, dict) and k.get("use", "sig") == "sig"]
            if kid:
                for k in candidates:
                    if k.get("kid") == kid:
                        return k
            else:
                for k in candidates:
                    if k.get("alg") in (None, alg):
                        return k
        raise OidcJwtError("Không tìm thấy khóa JWKS phù hợp với token")

    def verify_jwt(
        self,
        token: str,
        *,
        expected_audience: Optional[str] = None,
        verify_audience: bool = True,
        expected_nonce: Optional[str] = None,
        clock_skew_seconds: int = 10,
    ) -> dict[str, Any]:
        parts = (token or "").split(".")
        if len(parts) != 3:
            raise OidcJwtError("JWT không đúng cấu trúc 3 phần")
        try:
            header = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
            claims = json.loads(_b64url_decode(parts[1]).decode("utf-8"))
            signature = _b64url_decode(parts[2])
        except Exception as exc:
            raise OidcJwtError("Không giải mã được JWT") from exc
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise OidcJwtError("Header/claims JWT không hợp lệ")
        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in _ALLOWED_ALGS:
            raise OidcJwtError(f"Thuật toán JWT không được phép: {alg}")

        jwk = self._select_jwk(header.get("kid"), alg)
        pubkey = _jwk_to_public_key(jwk)
        signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
        _verify_jws_signature(signing_input, signature, alg, pubkey)

        now = self.now_ts()
        expected_iss = normalize_issuer(self.settings.oidc_issuer)
        if normalize_issuer(str(claims.get("iss", ""))) != expected_iss:
            raise OidcJwtError("Claim iss không khớp OIDC_ISSUER")

        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or exp + clock_skew_seconds <= now:
            raise OidcJwtError("JWT đã hết hạn")

        nbf = claims.get("nbf")
        if nbf is not None and (not isinstance(nbf, (int, float)) or nbf - clock_skew_seconds > now):
            raise OidcJwtError("JWT chưa tới thời điểm hiệu lực")

        if verify_audience:
            aud_target = expected_audience or self.settings.oidc_client_id
            if not _aud_matches(claims.get("aud"), aud_target):
                raise OidcJwtError("Claim aud không khớp client_id")
            azp = claims.get("azp")
            if isinstance(claims.get("aud"), list) and len(claims["aud"]) > 1 and azp is not None and azp != aud_target:
                raise OidcJwtError("Claim azp không khớp client_id")

        if expected_nonce is not None and claims.get("nonce") != expected_nonce:
            raise OidcJwtError("Claim nonce không khớp")

        return claims

    def verify_logout_token(self, logout_token: str) -> dict[str, Any]:
        claims = self.verify_jwt(
            logout_token,
            expected_audience=self.settings.oidc_client_id,
            verify_audience=True,
        )
        if "nonce" in claims:
            raise OidcJwtError("logout_token không được chứa claim nonce")
        events = claims.get("events")
        if not isinstance(events, dict) or not isinstance(events.get(BACKCHANNEL_LOGOUT_EVENT), dict):
            raise OidcJwtError("logout_token thiếu event backchannel-logout chuẩn OIDC")
        sid = claims.get("sid")
        sub = claims.get("sub")
        if not (isinstance(sid, str) and sid) and not (isinstance(sub, str) and sub):
            raise OidcJwtError("logout_token phải có ít nhất sid hoặc sub")
        jti = claims.get("jti")
        if isinstance(jti, str) and jti:
            now = self.now_ts()
            with self._lock:
                while self._seen_jtis and len(self._seen_jtis) > 5000:
                    self._seen_jtis.popitem(last=False)
                for k in [k for k, exp_ts in self._seen_jtis.items() if exp_ts <= now]:
                    del self._seen_jtis[k]
                if jti in self._seen_jtis:
                    raise OidcJwtError("logout_token bị replay (jti đã sử dụng)")
                exp_ts = float(claims.get("exp") or now + 300)
                self._seen_jtis[jti] = exp_ts
        return claims

    def _token_endpoint(self) -> str:
        disc = self.get_discovery()
        return _rewrite_base_url(disc["token_endpoint"], normalize_issuer(self.settings.oidc_internal_url))

    def exchange_code(self, code: str, code_verifier: str) -> dict[str, Any]:
        url = self._token_endpoint()
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.settings.oidc_redirect_uri,
            "client_id": self.settings.oidc_client_id,
            "client_secret": self.settings.oidc_client_secret,
            "code_verifier": code_verifier,
        }
        try:
            with self._http() as c:
                r = c.post(url, data=form)
        except httpx.HTTPError as exc:
            raise OidcUnreachableError(f"Không gọi được token endpoint: {exc}") from exc
        if r.status_code >= 500 or r.status_code == 429:
            raise OidcUnreachableError(f"Token endpoint trả HTTP {r.status_code}")
        if r.status_code != 200:
            raise OidcTokenRejectedError(f"Token endpoint từ chối code (HTTP {r.status_code})")
        try:
            data = r.json()
        except ValueError as exc:
            raise OidcUnreachableError("Token endpoint trả JSON không hợp lệ") from exc
        if not isinstance(data, dict) or not data.get("access_token"):
            raise OidcTokenRejectedError("Phản hồi token thiếu access_token")
        return data

    def refresh_tokens(self, refresh_token: str) -> dict[str, Any]:
        url = self._token_endpoint()
        form = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": self.settings.oidc_client_id,
            "client_secret": self.settings.oidc_client_secret,
        }
        try:
            with self._http() as c:
                r = c.post(url, data=form)
        except httpx.HTTPError as exc:
            raise OidcUnreachableError(f"Không gọi được token endpoint (refresh): {exc}") from exc
        if r.status_code >= 500 or r.status_code == 429:
            raise OidcUnreachableError(f"Token endpoint (refresh) trả HTTP {r.status_code}")
        if r.status_code in (400, 401, 403):
            raise OidcTokenRejectedError(f"Refresh token bị từ chối (HTTP {r.status_code})")
        if r.status_code != 200:
            raise OidcUnreachableError(f"Token endpoint (refresh) lỗi HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError as exc:
            raise OidcUnreachableError("Token endpoint trả JSON không hợp lệ") from exc
        if not isinstance(data, dict) or not data.get("access_token"):
            raise OidcTokenRejectedError("Phản hồi refresh thiếu access_token")
        return data


def apply_tokens_to_session(
    sess: SessionRow,
    user: User,
    tokens: dict[str, Any],
    *,
    cipher: OidcTokenCipher,
    oidc_client: OidcClient,
    now_dt: datetime,
    expected_nonce: Optional[str] = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify token, kiểm tra group `esign-*`, đồng bộ role và lưu token mã hóa AES-256-GCM."""
    access_claims = oidc_client.verify_jwt(tokens["access_token"], verify_audience=False)
    id_claims: dict[str, Any] = {}
    if tokens.get("id_token"):
        id_claims = oidc_client.verify_jwt(
            tokens["id_token"],
            expected_audience=oidc_client.settings.oidc_client_id,
            verify_audience=True,
            expected_nonce=expected_nonce,
        )
    groups = extract_groups(access_claims) or extract_groups(id_claims)
    role = resolve_esign_role(groups)
    if role is None:
        raise OidcSessionRevokedError("Tài khoản IAM thiếu group esign-user / esign-admin")

    user.role = role
    sess.access_token_enc = cipher.encrypt(tokens["access_token"])
    if tokens.get("refresh_token"):
        sess.refresh_token_enc = cipher.encrypt(tokens["refresh_token"])
    if tokens.get("id_token"):
        sess.id_token_enc = cipher.encrypt(tokens["id_token"])
    sess.last_iam_verified_at = now_dt
    sess.iam_status = "ok"
    auth_time = id_claims.get("auth_time", access_claims.get("auth_time"))
    if isinstance(auth_time, (int, float)):
        sess.auth_time = int(auth_time)
    acr = id_claims.get("acr", access_claims.get("acr"))
    if isinstance(acr, str) and acr:
        sess.acr = acr[:64]
    sid = id_claims.get("sid", access_claims.get("sid"))
    if isinstance(sid, str) and sid:
        sess.oidc_sid = sid[:255]
    return access_claims, id_claims


def refresh_oidc_session(
    db,
    sess: SessionRow,
    user: User,
    *,
    settings,
    oidc_client: OidcClient,
    cipher: OidcTokenCipher,
    now_dt: datetime,
    force: bool = False,
    require_live: bool = False,
) -> bool:
    """Làm mới token OIDC có khóa per-session chống race condition. Trả True nếu IAM reachable."""
    refresh_interval = timedelta(seconds=settings.oidc_refresh_check_seconds)
    last_verified = sess.last_iam_verified_at
    if not force and last_verified is not None and (now_dt - last_verified) < refresh_interval:
        return sess.iam_status != "unreachable"

    with _refresh_lock(sess.id):
        db.refresh(sess)
        db.refresh(user)
        if not user.is_active:
            raise OidcSessionRevokedError("Tài khoản đã bị vô hiệu hóa")
        if not force and sess.last_iam_verified_at is not None and (now_dt - sess.last_iam_verified_at) < refresh_interval:
            return sess.iam_status != "unreachable"
        if not sess.refresh_token_enc:
            raise OidcSessionRevokedError("Phiên OIDC thiếu refresh_token")
        try:
            plain_rt = cipher.decrypt(sess.refresh_token_enc)
        except Exception as exc:
            raise OidcSessionRevokedError("Không giải mã được refresh_token") from exc

        try:
            tokens = oidc_client.refresh_tokens(plain_rt)
        except OidcTokenRejectedError as exc:
            raise OidcSessionRevokedError(str(exc)) from exc
        except OidcUnreachableError:
            sess.iam_status = "unreachable"
            db.commit()
            if require_live:
                raise HTTPException(
                    503,
                    "Hệ thống xác thực tập trung (IAM) tạm thời không khả dụng. Thao tác bị chặn (fail-closed).",
                )
            return False

        try:
            apply_tokens_to_session(sess, user, tokens, cipher=cipher, oidc_client=oidc_client, now_dt=now_dt)
        except OidcJwtError as exc:
            raise OidcSessionRevokedError(str(exc)) from exc
        db.commit()
        return True


def normalize_step_up_action(action: str) -> str:
    norm = _STEP_UP_ACTION_ALIASES.get((action or "").strip().lower())
    if not norm:
        raise ValueError(f"Hành động step-up không hợp lệ: {action}")
    return norm


def assert_step_up_valid(
    db,
    request,
    ctx,
    *,
    action: str,
    allowed_actions: tuple[str, ...] | None = None,
    step_up_id: Optional[str] = None,
) -> OidcStepUp:
    """Xác minh bằng chứng Step-up LoA2 gắn với session hiện tại (chưa tiêu thụ)."""
    from .audit import audit
    from .pin import now_from_request

    canonical = normalize_step_up_action(action)
    accepted = set(allowed_actions or (canonical,))
    st = request.app.state.settings
    _, now_dt = now_from_request(request)
    token_id = (step_up_id or request.headers.get("x-step-up-token") or "").strip()

    if not st.oidc_enabled:
        raise HTTPException(503, "OIDC đang tắt, không thể xác minh step-up IAM")
    if ctx.sess.iam_status == "unreachable":
        audit(
            db, ctx.ip, "step_up_denied", user=ctx.user, status="denied",
            detail=f"action={canonical} reason=iam_unreachable",
            metadata={"action": canonical, "reason": "iam_unreachable", "iss": ctx.sess.oidc_issuer, "sub": ctx.sess.oidc_sub},
            commit=True,
        )
        raise HTTPException(
            503,
            "Hệ thống xác thực tập trung (IAM) tạm thời không khả dụng. Thao tác bị chặn (fail-closed).",
        )

    hdrs = {"X-Step-Up-Required": "1", "X-Step-Up-Action": canonical}
    if not token_id:
        audit(
            db, ctx.ip, "step_up_denied", user=ctx.user, status="denied",
            detail=f"action={canonical} reason=missing_token",
            metadata={"action": canonical, "reason": "missing_token", "iss": ctx.sess.oidc_issuer, "sub": ctx.sess.oidc_sub},
            commit=True,
        )
        raise HTTPException(
            403,
            "Yêu cầu xác thực lại MFA mức 2 (step-up) trên IAM trước khi thực hiện thao tác này.",
            headers=hdrs,
        )

    row = db.scalar(
        select(OidcStepUp).where(
            OidcStepUp.id == token_id,
            OidcStepUp.session_id == ctx.sess.id,
            OidcStepUp.user_id == ctx.user.id,
        )
    )
    reason = None
    if row is None:
        reason = "not_found"
    elif row.used_at is not None:
        reason = "already_used"
    elif row.verified_at is None:
        reason = "not_verified"
    elif row.expires_at <= now_dt:
        reason = "expired"
    elif row.action not in accepted:
        reason = "action_mismatch"
    elif not is_loa2_acr(row.verified_acr, st.oidc_loa2_acr_values):
        reason = "acr_too_low"
    elif row.verified_auth_time is None or row.verified_auth_time < (row.requested_at - st.oidc_step_up_clock_skew_seconds):
        reason = "auth_time_stale"

    if reason is not None:
        audit(
            db, ctx.ip, "step_up_denied", user=ctx.user, status="denied",
            detail=f"action={canonical} reason={reason}",
            metadata={
                "action": canonical,
                "reason": reason,
                "step_up_id": token_id[:64],
                "iss": ctx.sess.oidc_issuer,
                "sub": ctx.sess.oidc_sub,
            },
            commit=True,
        )
        raise HTTPException(
            403,
            "Xác thực step-up LoA2 không hợp lệ hoặc đã hết hạn. Vui lòng xác thực lại trên IAM.",
            headers=hdrs,
        )

    # Bảo đảm IAM vẫn còn sống (fail-closed nếu IAM sập giữa chừng)
    refresh_oidc_session(
        db,
        ctx.sess,
        ctx.user,
        settings=st,
        oidc_client=request.app.state.oidc_client,
        cipher=request.app.state.oidc_cipher,
        now_dt=now_dt,
        force=False,
        require_live=True,
    )
    return row


def consume_step_up(db, step_up: OidcStepUp, now_dt: datetime) -> None:
    step_up.used_at = now_dt
