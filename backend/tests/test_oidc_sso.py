"""Kiểm thử Phase 5 Chặng 5A: OIDC SSO, AES-256-GCM, Step-up LoA2, Backchannel Logout & Onboarding SSO."""
from __future__ import annotations

import base64
import io
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from pypdf import PdfWriter
from sqlalchemy import select, text

from app.config import Settings
from app.main import create_app
from app.models import AuditLog, Certificate, OidcStepUp, SessionRow, User, UserCertificate, UserIdentity
from app.oidc import BACKCHANNEL_LOGOUT_EVENT, OidcClient, OidcTokenCipher
from conftest import ADMIN_PASS, ADMIN_USER, Clock, USER_PASS

ISSUER = "https://auth.smart-rail.vn/realms/smartrail"
INTERNAL_URL = "http://iam-internal:8080/realms/smartrail"
CLIENT_ID = "esign"
CLIENT_SECRET = "test-esign-oidc-secret"
REDIRECT_URI = "https://esign.smart-rail.vn/auth/callback"
ENC_KEY_HEX = "0123456789abcdef" * 4  # 32 bytes hex


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _make_pdf() -> bytes:
    w = PdfWriter()
    w.add_blank_page(width=595, height=842)
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def _make_sig_png() -> bytes:
    im = Image.new("RGB", (220, 100), (245, 245, 245))
    dr = ImageDraw.Draw(im)
    dr.line([(20, 70), (80, 30), (140, 75), (195, 35)], fill=(15, 35, 130), width=5)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


class MockKeycloak:
    """Giả lập Keycloak 26.8 với cặp khóa RSA-2048 thật, split-horizon JWKS/token và toggle outage."""

    def __init__(self, clock: Clock, issuer: str = ISSUER, internal_url: str = INTERNAL_URL):
        self.clock = clock
        self.issuer = issuer
        self.internal_url = internal_url
        self._priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._pub = self._priv.public_key()
        self.kid = "kc-test-key-1"
        self.down = False
        self.codes: dict[str, dict] = {}
        self.refresh_store: dict[str, dict] = {}
        self.refresh_calls = 0
        self.discovery_urls_seen: list[str] = []
        self.token_urls_seen: list[str] = []
        self.jwks_urls_seen: list[str] = []
        self._lock = threading.Lock()

    def jwks(self) -> dict:
        nums = self._pub.public_numbers()
        n_b = nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")
        e_b = nums.e.to_bytes((nums.e.bit_length() + 7) // 8, "big")
        return {"keys": [{"kty": "RSA", "use": "sig", "alg": "RS256", "kid": self.kid, "n": _b64u(n_b), "e": _b64u(e_b)}]}

    def sign_jwt(self, claims: dict, *, kid: str | None = None) -> str:
        hdr = {"alg": "RS256", "typ": "JWT", "kid": kid or self.kid}
        h_b = _b64u(json.dumps(hdr, separators=(",", ":")).encode())
        p_b = _b64u(json.dumps(claims, separators=(",", ":")).encode())
        signing_input = f"{h_b}.{p_b}".encode("ascii")
        sig = self._priv.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        return f"{h_b}.{p_b}.{_b64u(sig)}"

    def issue_code(
        self,
        *,
        sub: str,
        email: str,
        groups: list[str],
        nonce: str,
        sid: str = "kc-sid-1",
        acr: str = "1",
        auth_time: int | None = None,
        iss: str | None = None,
    ) -> str:
        code = f"code-{len(self.codes) + 1}-{int(self.clock.t)}"
        self.codes[code] = {
            "sub": sub,
            "email": email,
            "groups": list(groups),
            "nonce": nonce,
            "sid": sid,
            "acr": acr,
            "auth_time": int(self.clock.t) if auth_time is None else auth_time,
            "iss": iss or self.issuer,
        }
        return code

    def make_logout_token(
        self,
        *,
        sid: str | None = None,
        sub: str | None = None,
        jti: str = "logout-jti-1",
        include_events: bool = True,
        include_nonce: bool = False,
        aud: str = CLIENT_ID,
    ) -> str:
        now = int(self.clock.t)
        claims: dict = {"iss": self.issuer, "aud": aud, "iat": now, "exp": now + 120, "jti": jti}
        if sid is not None:
            claims["sid"] = sid
        if sub is not None:
            claims["sub"] = sub
        if include_events:
            claims["events"] = {BACKCHANNEL_LOGOUT_EVENT: {}}
        if include_nonce:
            claims["nonce"] = "forbidden-nonce"
        return self.sign_jwt(claims)

    def _build_token_pair(self, info: dict) -> dict:
        now = int(self.clock.t)
        rt = f"rt-{info['sub']}-{self.refresh_calls}-{len(self.refresh_store) + 1}"
        self.refresh_store[rt] = dict(info)
        id_claims = {
            "iss": info["iss"],
            "sub": info["sub"],
            "aud": CLIENT_ID,
            "azp": CLIENT_ID,
            "exp": now + 300,
            "iat": now,
            "auth_time": info["auth_time"],
            "nonce": info["nonce"],
            "sid": info["sid"],
            "acr": info["acr"],
            "email": info["email"],
            "groups": info["groups"],
        }
        access_claims = {
            "iss": info["iss"],
            "sub": info["sub"],
            "exp": now + 300,
            "iat": now,
            "sid": info["sid"],
            "acr": info["acr"],
            "auth_time": info["auth_time"],
            "groups": info["groups"],
        }
        return {
            "token_type": "Bearer",
            "expires_in": 300,
            "id_token": self.sign_jwt(id_claims),
            "access_token": self.sign_jwt(access_claims),
            "refresh_token": rt,
        }

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            if self.down:
                return httpx.Response(503, json={"error": "service_unavailable"})
            url_str = str(request.url)
            if url_str.endswith("/.well-known/openid-configuration"):
                self.discovery_urls_seen.append(url_str)
                return httpx.Response(200, json={
                    "issuer": self.issuer,
                    "authorization_endpoint": f"{self.issuer}/protocol/openid-connect/auth",
                    "token_endpoint": f"{self.issuer}/protocol/openid-connect/token",
                    "jwks_uri": f"{self.issuer}/protocol/openid-connect/certs",
                    "end_session_endpoint": f"{self.issuer}/protocol/openid-connect/logout",
                })
            if url_str.endswith("/protocol/openid-connect/certs"):
                self.jwks_urls_seen.append(url_str)
                return httpx.Response(200, json=self.jwks())
            if url_str.endswith("/protocol/openid-connect/token"):
                self.token_urls_seen.append(url_str)
                form = parse_qs(request.content.decode("utf-8"))
                gt = (form.get("grant_type") or [""])[0]
                if gt == "authorization_code":
                    code = (form.get("code") or [""])[0]
                    info = self.codes.pop(code, None)
                    if not info:
                        return httpx.Response(400, json={"error": "invalid_grant"})
                    return httpx.Response(200, json=self._build_token_pair(info))
                if gt == "refresh_token":
                    rt = (form.get("refresh_token") or [""])[0]
                    with self._lock:
                        self.refresh_calls += 1
                        info = self.refresh_store.pop(rt, None)
                    if not info:
                        return httpx.Response(400, json={"error": "invalid_grant"})
                    # Tiny sleep to make concurrent rotation race meaningful in test
                    time.sleep(0.02)
                    return httpx.Response(200, json=self._build_token_pair(info))
                return httpx.Response(400, json={"error": "unsupported_grant_type"})
            return httpx.Response(404)

        return httpx.MockTransport(handler)


def _build_oidc_env(tmp_path, *, oidc_enabled: bool = True, internal_url: str = INTERNAL_URL):
    from cryptography.fernet import Fernet

    clock = Clock()
    kc = MockKeycloak(clock)
    st = Settings(
        data_dir=str(tmp_path),
        totp_enc_key=Fernet.generate_key().decode(),
        cookie_secure=True,
        cleanup_interval_seconds=0,
        admin_username=ADMIN_USER,
        admin_password=ADMIN_PASS,
        login_rate=(1000, 60),
        sign_rate=(1000, 60),
        upload_rate=(1000, 60),
        verify_rate=(1000, 60),
        oidc_enabled=oidc_enabled,
        oidc_issuer=ISSUER,
        oidc_internal_url=internal_url,
        oidc_client_id=CLIENT_ID,
        oidc_client_secret=CLIENT_SECRET,
        oidc_redirect_uri=REDIRECT_URI,
        oidc_post_logout_redirect_uri="https://esign.smart-rail.vn/",
        session_token_enc_key=ENC_KEY_HEX,
        oidc_idle_timeout_seconds=1800,
        oidc_login_max_age_seconds=1800,
        oidc_refresh_check_seconds=300,
        oidc_step_up_clock_skew_seconds=10,
        oidc_step_up_proof_ttl_seconds=300,
    )
    app = create_app(st)
    app.state.clock = clock
    app.state.oidc_client = OidcClient(st, clock=clock, transport=kc.transport())
    app.state.oidc_cipher = OidcTokenCipher(ENC_KEY_HEX)
    return app, clock, kc


def _seed_user(app, username: str, *, email: str, password: str | None = USER_PASS, role: str = "user",
               totp_enabled: bool = False, onboarded: bool = True, pin: str | None = "258419",
               link_sub: str | None = None, cert_key: str | None = None) -> tuple[int, int | None]:
    from app.models import utcnow
    from app.security import hash_password
    from app.terms import load_terms

    db = app.state.session_factory()
    try:
        u = User(
            username=username,
            display_name=username.title(),
            email=email,
            password_hash=(hash_password(password) if password else None),
            role=role,
            is_active=True,
            totp_enabled=totp_enabled,
            job_title=("Chuyên viên" if onboarded else ""),
            department=("Kỹ thuật" if onboarded else ""),
            manager_name=("Sếp" if onboarded else ""),
            accepted_terms_version=(load_terms(app.state.settings)["version"] if onboarded else None),
            onboarding_step=(4 if onboarded else 1),
            onboarding_completed_at=(utcnow() if onboarded else None),
            signing_pin_hash=(hash_password(pin) if pin else None),
            pin_set_at=(utcnow() if pin else None),
        )
        db.add(u)
        db.flush()
        if link_sub is not None:
            db.add(UserIdentity(user_id=u.id, issuer=ISSUER, subject=link_sub, linked_by="test-admin"))
        cid = None
        if cert_key is not None:
            c = Certificate(key_ref=cert_key, subject=f"CN={username}", serial=f"99{u.id}",
                            not_after="2030-01-01T00:00:00+00:00", active=True)
            db.add(c)
            db.flush()
            db.add(UserCertificate(user_id=u.id, cert_id=c.id))
            cid = c.id
        db.commit()
        return u.id, cid
    finally:
        db.close()


def _sso_login(app, kc: MockKeycloak, *, sub: str, email: str, groups: list[str],
               sid: str = "kc-sid-1", acr: str = "1", auth_time: int | None = None):
    c = TestClient(app, base_url="https://esign.smart-rail.vn")
    r_login = c.get("/auth/login?return_to=/", follow_redirects=False)
    assert r_login.status_code == 302, r_login.text
    loc = urlparse(r_login.headers["location"])
    qs = parse_qs(loc.query)
    code = kc.issue_code(sub=sub, email=email, groups=groups, nonce=qs["nonce"][0],
                         sid=sid, acr=acr, auth_time=auth_time)
    r_cb = c.get(f"/auth/callback?code={code}&state={qs['state'][0]}", follow_redirects=False)
    return c, r_login, qs, r_cb


def _do_step_up(c: TestClient, csrf: str, kc: MockKeycloak, *, action: str, sub: str, email: str,
                groups: list[str], sid: str = "kc-sid-1", acr: str = "2", auth_time: int | None = None):
    r_start = c.post(
        "/api/auth/step-up/start",
        json={"action": action, "return_to": "/"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_start.status_code == 200, r_start.text
    start_url = r_start.json()["start_url"]
    requested_at = r_start.json()["requested_at"]
    r_go = c.get(start_url, follow_redirects=False)
    assert r_go.status_code == 302, r_go.text
    loc = urlparse(r_go.headers["location"])
    qs = parse_qs(loc.query)
    assert qs["max_age"] == ["0"]
    assert qs["acr_values"] == ["2"]
    assert qs["prompt"] == ["login"]
    code = kc.issue_code(
        sub=sub, email=email, groups=groups, nonce=qs["nonce"][0], sid=sid,
        acr=acr, auth_time=(requested_at + 1 if auth_time is None else auth_time),
    )
    r_cb = c.get(f"/auth/callback?code={code}&state={qs['state'][0]}", follow_redirects=False)
    return r_start.json()["step_up_id"], r_cb


def test_oidc_login_cookies_aes_encryption_split_horizon_and_role_sync(tmp_path):
    app, clock, kc = _build_oidc_env(tmp_path)
    uid, _ = _seed_user(app, "lampt", email="lampt@tecco1.vn", role="user", link_sub="sub-lampt")

    c, r_login, qs, r_cb = _sso_login(
        app, kc, sub="sub-lampt", email="lampt@tecco1.vn", groups=["esign-admin"], sid="sid-lampt"
    )
    # Cookies: transaction cookie SameSite=Lax, app session cookie SameSite=Strict
    tx_sc = r_login.headers["set-cookie"].lower()
    assert "esign_oidc_tx=" in tx_sc and "httponly" in tx_sc and "samesite=lax" in tx_sc and "secure" in tx_sc
    assert qs["max_age"] == ["1800"]
    assert qs["code_challenge_method"] == ["S256"]

    assert r_cb.status_code == 302 and r_cb.headers["location"] == "/"
    sid_sc = ", ".join(r_cb.headers.get_list("set-cookie")).lower()
    assert "esign_sid=" in sid_sc and "httponly" in sid_sc and "samesite=strict" in sid_sc and "secure" in sid_sc

    # Split-horizon: discovery/token/JWKS went to INTERNAL_URL, redirect stayed public ISSUER
    assert r_login.headers["location"].startswith(ISSUER)
    assert all(u.startswith(INTERNAL_URL) for u in kc.discovery_urls_seen)
    assert all(u.startswith(INTERNAL_URL) for u in kc.token_urls_seen)
    assert all(u.startswith(INTERNAL_URL) for u in kc.jwks_urls_seen)

    # Role synced from esign-admin and tokens encrypted AES-256-GCM in DB
    me = c.get("/api/auth/me").json()
    assert me["role"] == "admin" and me["auth_method"] == "oidc"
    assert "access_token" not in json.dumps(me) and "refresh_token" not in json.dumps(me)

    db = app.state.session_factory()
    try:
        sess = db.scalar(select(SessionRow).where(SessionRow.user_id == uid))
        assert sess.access_token_enc.startswith("v1.")
        assert sess.refresh_token_enc.startswith("v1.")
        assert sess.id_token_enc.startswith("v1.")
        assert "eyJ" not in sess.access_token_enc
        assert app.state.oidc_cipher.decrypt(sess.access_token_enc).startswith("eyJ")
    finally:
        db.close()

    # Stale auth_time (> max_age 1800s) rejected at normal login
    _, _, _, r_stale = _sso_login(
        app, kc, sub="sub-lampt", email="lampt@tecco1.vn", groups=["esign-admin"],
        sid="sid-stale", auth_time=int(clock.t) - 2000,
    )
    assert r_stale.status_code == 401


def test_oidc_unlinked_identity_rejected_403_even_matching_email(tmp_path):
    app, _clock, kc = _build_oidc_env(tmp_path)
    _seed_user(app, "lampt", email="lampt@tecco1.vn", link_sub=None)  # NOT linked!

    c, _, _, r_cb = _sso_login(
        app, kc, sub="sub-unlinked", email="lampt@tecco1.vn", groups=["esign-user"], sid="sid-u1"
    )
    assert r_cb.status_code == 403
    assert c.get("/api/auth/me").status_code == 401

    db = app.state.session_factory()
    try:
        assert db.scalars(select(UserIdentity)).all() == []
        assert db.scalars(select(SessionRow)).all() == []
        acts = [a.action for a in db.scalars(select(AuditLog))]
        assert "oidc_login_failed" in acts
    finally:
        db.close()


def test_oidc_missing_esign_group_rejected_403(tmp_path):
    app, _clock, kc = _build_oidc_env(tmp_path)
    _seed_user(app, "viewer_only", email="v@tecco1.vn", link_sub="sub-nogroup")

    c, _, _, r_cb = _sso_login(
        app, kc, sub="sub-nogroup", email="v@tecco1.vn", groups=["elib-admin"], sid="sid-ng"
    )
    assert r_cb.status_code == 403
    assert c.get("/api/auth/me").status_code == 401


def test_local_password_blocked_403_for_iam_linked_and_feature_flag_rollback(tmp_path):
    app, _clock, _kc = _build_oidc_env(tmp_path, oidc_enabled=True)
    _seed_user(app, "linked_u", email="linked@tecco1.vn", password=USER_PASS, link_sub="sub-linked")
    _seed_user(app, "local_u", email="local@tecco1.vn", password=USER_PASS, link_sub=None)

    c = TestClient(app, base_url="https://esign.smart-rail.vn")
    assert c.get("/api/auth/config").json() == {"oidc_enabled": True}

    r_blocked = c.post("/api/auth/login", json={"username": "linked_u", "password": USER_PASS})
    assert r_blocked.status_code == 403

    r_local = c.post("/api/auth/login", json={"username": "local_u", "password": USER_PASS})
    assert r_local.status_code == 200

    # Rollback feature flag OIDC_ENABLED=false
    app.state.settings.oidc_enabled = False
    assert c.get("/api/auth/config").json() == {"oidc_enabled": False}
    assert c.get("/auth/login").status_code == 503
    assert c.post("/api/auth/login", json={"username": "linked_u", "password": USER_PASS}).status_code == 200


def test_oidc_idle_timeout_refresh_lock_revocation_and_fail_closed_admin(tmp_path):
    app, clock, kc = _build_oidc_env(tmp_path)
    _seed_user(app, "adm_sso", email="adm@tecco1.vn", role="admin", link_sub="sub-adm")
    c, _, _, r_cb = _sso_login(
        app, kc, sub="sub-adm", email="adm@tecco1.vn", groups=["esign-admin"], sid="sid-adm"
    )
    assert r_cb.status_code == 302
    assert c.get("/api/auth/me").status_code == 200

    # Concurrent multi-tab refresh-check after 301s -> per-session lock serializes rotation to 1 upstream call
    clock.advance(301)
    kc.refresh_calls = 0

    def _hit(_i):
        return c.get("/api/auth/me").status_code

    with ThreadPoolExecutor(max_workers=4) as ex:
        statuses = list(ex.map(_hit, range(4)))
    assert statuses == [200, 200, 200, 200]
    assert kc.refresh_calls == 1

    # IAM outage -> admin endpoint fails closed with 503
    kc.down = True
    assert c.get("/api/admin/users").status_code == 503
    kc.down = False

    # Idle timeout (> 30 min = 1800s) -> session revoked 401
    clock.advance(1801)
    assert c.get("/api/auth/me").status_code == 401

    # Revoked refresh_token (invalid_grant) -> session revoked 401
    c2, _, _, r_cb2 = _sso_login(
        app, kc, sub="sub-adm", email="adm@tecco1.vn", groups=["esign-admin"], sid="sid-adm2"
    )
    assert r_cb2.status_code == 302
    kc.refresh_store.clear()  # simulate Disable / Sign out all sessions at Keycloak
    clock.advance(301)
    assert c2.get("/api/auth/me").status_code == 401


def test_step_up_loa2_enforced_for_sign_reject_cancel_and_pin(tmp_path, monkeypatch):
    import base64 as _b64
    import app.routes_files as rf
    import app.routes_workflow as rw

    def _fake_sign(st, payload):  # noqa: ARG001
        return _b64.b64decode(payload["pdf_b64"]) + b"\n%SIGNED\n"

    monkeypatch.setattr(rf, "signer_sign", _fake_sign)
    monkeypatch.setattr(rw, "signer_sign", _fake_sign)
    monkeypatch.setattr(rw, "signer_verify", lambda st, pdf: [])

    app, clock, kc = _build_oidc_env(tmp_path)
    uid1, cid1 = _seed_user(app, "signer1", email="s1@tecco1.vn", password=None, link_sub="sub-s1", cert_key="cert_s1")
    uid2, _ = _seed_user(app, "rejecter2", email="r2@tecco1.vn", password=None, link_sub="sub-r2", cert_key="cert_r2")

    c1, _, _, r1 = _sso_login(app, kc, sub="sub-s1", email="s1@tecco1.vn", groups=["esign-user"], sid="sid-s1")
    assert r1.status_code == 302
    csrf1 = c1.get("/api/auth/me").json()["csrf_token"]

    c2, _, _, r2 = _sso_login(app, kc, sub="sub-r2", email="r2@tecco1.vn", groups=["esign-user"], sid="sid-r2")
    assert r2.status_code == 302
    csrf2 = c2.get("/api/auth/me").json()["csrf_token"]

    # 1. Step-up rejected if acr < 2 or auth_time older than requested_at
    _, bad_acr = _do_step_up(c1, csrf1, kc, action="pin_set", sub="sub-s1", email="s1@tecco1.vn",
                             groups=["esign-user"], sid="sid-s1", acr="1")
    assert bad_acr.status_code == 403

    _, bad_time = _do_step_up(c1, csrf1, kc, action="pin_set", sub="sub-s1", email="s1@tecco1.vn",
                              groups=["esign-user"], sid="sid-s1", acr="2", auth_time=int(clock.t) - 60)
    assert bad_time.status_code == 403

    # 2. Change PIN requires step-up (no TOTP needed) and step-up token is single-use
    assert c1.post("/api/auth/signing-pin", json={"new_pin": "371946"}, headers={"X-CSRF-Token": csrf1}).status_code == 403
    su_pin, r_pin_cb = _do_step_up(c1, csrf1, kc, action="pin_set", sub="sub-s1", email="s1@tecco1.vn",
                                   groups=["esign-user"], sid="sid-s1", acr="2")
    assert r_pin_cb.status_code == 302
    assert c1.post("/api/auth/signing-pin", json={"new_pin": "371946"},
                   headers={"X-CSRF-Token": csrf1, "X-Step-Up-Token": su_pin}).status_code == 200
    # Replay same step-up token -> 403
    assert c1.post("/api/auth/signing-pin", json={"new_pin": "482615"},
                   headers={"X-CSRF-Token": csrf1, "X-Step-Up-Token": su_pin}).status_code == 403

    # Upload PDF and test sign (standalone), reject, and cancel
    up = c1.post("/api/files", files={"file": ("doc.pdf", _make_pdf(), "application/pdf")},
                 headers={"X-CSRF-Token": csrf1})
    assert up.status_code == 201, up.text
    fid = up.json()["id"]

    sign_body = {"file_id": fid, "cert_id": cid1, "mode": "text", "page": 1, "box": [40, 40, 220, 100], "pin": "371946"}
    r_no_su = c1.post("/api/sign", json=sign_body, headers={"X-CSRF-Token": csrf1})
    assert r_no_su.status_code == 403 and r_no_su.headers.get("X-Step-Up-Required") == "1"

    su_sign, r_sign_cb = _do_step_up(c1, csrf1, kc, action="sign", sub="sub-s1", email="s1@tecco1.vn",
                                     groups=["esign-user"], sid="sid-s1", acr="2")
    assert r_sign_cb.status_code == 302
    assert c1.post("/api/sign", json=sign_body,
                   headers={"X-CSRF-Token": csrf1, "X-Step-Up-Token": su_sign}).status_code == 200

    # Workflow reject & cancel
    wf1 = c1.post("/api/documents", json={"file_id": fid, "title": "WF Reject", "assignee_ids": [uid2]},
                  headers={"X-CSRF-Token": csrf1}).json()["id"]
    assert c2.post(f"/api/documents/{wf1}/reject", json={"reason": "No", "pin": "258419"},
                   headers={"X-CSRF-Token": csrf2}).status_code == 403
    su_rej, _ = _do_step_up(c2, csrf2, kc, action="reject", sub="sub-r2", email="r2@tecco1.vn",
                            groups=["esign-user"], sid="sid-r2", acr="2")
    assert c2.post(f"/api/documents/{wf1}/reject", json={"reason": "No", "pin": "258419"},
                   headers={"X-CSRF-Token": csrf2, "X-Step-Up-Token": su_rej}).status_code == 200

    up2 = c1.post("/api/files", files={"file": ("doc2.pdf", _make_pdf(), "application/pdf")},
                  headers={"X-CSRF-Token": csrf1})
    assert up2.status_code == 201, up2.text
    fid2 = up2.json()["id"]
    wf2_res = c1.post("/api/documents", json={"file_id": fid2, "title": "WF Cancel", "assignee_ids": [uid2]},
                      headers={"X-CSRF-Token": csrf1})
    assert wf2_res.status_code == 201, wf2_res.text
    wf2 = wf2_res.json()["id"]
    assert c1.post(f"/api/documents/{wf2}/cancel", json={"reason": "Stop", "pin": "371946"},
                   headers={"X-CSRF-Token": csrf1}).status_code == 403
    su_can, _ = _do_step_up(c1, csrf1, kc, action="cancel", sub="sub-s1", email="s1@tecco1.vn",
                            groups=["esign-user"], sid="sid-s1", acr="2")
    assert c1.post(f"/api/documents/{wf2}/cancel", json={"reason": "Stop", "pin": "371946"},
                   headers={"X-CSRF-Token": csrf1, "X-Step-Up-Token": su_can}).status_code == 200

    # Workflow sign step-up check
    up3 = c1.post("/api/files", files={"file": ("doc3.pdf", _make_pdf(), "application/pdf")},
                  headers={"X-CSRF-Token": csrf1})
    assert up3.status_code == 201, up3.text
    wf3 = c1.post("/api/documents", json={"file_id": up3.json()["id"], "title": "WF Sign", "assignee_ids": [uid1]},
                  headers={"X-CSRF-Token": csrf1}).json()["id"]
    wf_sign_body = {"cert_id": cid1, "mode": "text", "page": 1, "box": [40, 40, 220, 100], "pin": "371946"}
    assert c1.post(f"/api/documents/{wf3}/sign", json=wf_sign_body,
                   headers={"X-CSRF-Token": csrf1}).status_code == 403
    su_wfs, _ = _do_step_up(c1, csrf1, kc, action="sign", sub="sub-s1", email="s1@tecco1.vn",
                            groups=["esign-user"], sid="sid-s1", acr="2")
    assert c1.post(f"/api/documents/{wf3}/sign", json=wf_sign_body,
                   headers={"X-CSRF-Token": csrf1, "X-Step-Up-Token": su_wfs}).status_code == 200

    # Fail-closed when IAM is down
    kc.down = True
    assert c1.post("/api/auth/step-up/start", json={"action": "sign"},
                   headers={"X-CSRF-Token": csrf1}).status_code == 503
    assert c1.post("/api/sign", json=sign_body,
                   headers={"X-CSRF-Token": csrf1, "X-Step-Up-Token": "any"}).status_code == 503

    db = app.state.session_factory()
    try:
        acts = {a.action for a in db.scalars(select(AuditLog))}
        assert {"step_up_verified", "step_up_failed", "step_up_denied", "step_up_consumed"} <= acts
    finally:
        db.close()


def test_backchannel_logout_revokes_session_and_rejects_bad_tokens(tmp_path):
    app, _clock, kc = _build_oidc_env(tmp_path)
    _seed_user(app, "bc_u", email="bc@tecco1.vn", link_sub="sub-bc")
    c, _, _, r_cb = _sso_login(app, kc, sub="sub-bc", email="bc@tecco1.vn", groups=["esign-user"], sid="sid-bc")
    assert r_cb.status_code == 302
    assert c.get("/api/auth/me").status_code == 200

    anon = TestClient(app, base_url="https://esign.smart-rail.vn")
    # Missing events / contains nonce -> 400
    bad1 = kc.make_logout_token(sid="sid-bc", jti="j-bad1", include_events=False)
    assert anon.post("/auth/backchannel-logout", data={"logout_token": bad1}).status_code == 400
    bad2 = kc.make_logout_token(sid="sid-bc", jti="j-bad2", include_nonce=True)
    assert anon.post("/auth/backchannel-logout", data={"logout_token": bad2}).status_code == 400

    # Valid logout_token -> 200, revokes session immediately
    good = kc.make_logout_token(sid="sid-bc", jti="j-good-1")
    r_bc = anon.post("/auth/backchannel-logout", data={"logout_token": good})
    assert r_bc.status_code == 200 and r_bc.json()["revoked"] == 1
    assert c.get("/api/auth/me").status_code == 401

    # Replay same jti -> 400
    assert anon.post("/auth/backchannel-logout", data={"logout_token": good}).status_code == 400


def test_sso_onboarding_4_steps_without_local_totp_or_password(tmp_path, monkeypatch):
    import app.routes_onboarding as ro

    monkeypatch.setattr(
        ro, "ca_issue",
        lambda st, key_ref, cn, days: {"subject": f"CN={cn}", "serial": "778899", "not_after": "2030-01-01T00:00:00+00:00"},
    )
    app, _clock, kc = _build_oidc_env(tmp_path)
    _seed_user(app, "sso_new", email="new@tecco1.vn", password=None, totp_enabled=False,
               onboarded=False, pin=None, link_sub="sub-new")

    c, _, _, r_cb = _sso_login(app, kc, sub="sub-new", email="new@tecco1.vn", groups=["esign-user"], sid="sid-new")
    assert r_cb.status_code == 302
    csrf = c.get("/api/auth/me").json()["csrf_token"]
    st0 = c.get("/api/onboarding/status").json()
    assert st0["onboarding_required"] is True and st0["otp_method"] == "oidc_step_up"

    # Step 1: profile
    assert c.post("/api/onboarding/profile", json={
        "display_name": "Phạm Thanh Lâm",
        "job_title": "Kỹ sư",
        "department": "Phòng Kỹ thuật",
        "manager_name": "Giám đốc",
        "email": "new@tecco1.vn",
    }, headers={"X-CSRF-Token": csrf}).status_code == 200

    # Step 2: terms accepted via IAM Step-up LoA2 (no local TOTP or SMTP!)
    terms = c.get("/api/onboarding/terms").json()
    su_terms, r_su = _do_step_up(c, csrf, kc, action="onboarding_terms", sub="sub-new",
                                 email="new@tecco1.vn", groups=["esign-user"], sid="sid-new", acr="2")
    assert r_su.status_code == 302
    r_t = c.post("/api/onboarding/terms/accept", json={
        "terms_version": terms["version"], "scrolled_to_bottom": True, "agreed": True,
    }, headers={"X-CSRF-Token": csrf, "X-Step-Up-Token": su_terms})
    assert r_t.status_code == 200, r_t.text

    # Step 3: signature image
    r_sig = c.post("/api/onboarding/signature-image/save",
                   files={"file": ("sig.png", _make_sig_png(), "image/png")},
                   data={"remove_bg": "true", "sensitivity": "55", "rotate": "0"},
                   headers={"X-CSRF-Token": csrf})
    assert r_sig.status_code == 200, r_sig.text

    # Step 4: set signing PIN reusing Step 2 step-up + issue cert (password_hash=None works cleanly!)
    r_done = c.post("/api/onboarding/complete", json={"new_pin": "371946"}, headers={"X-CSRF-Token": csrf})
    assert r_done.status_code == 200, r_done.text
    data = r_done.json()
    assert data["ok"] is True and data["pin_created"] is True and data["cert_issued"] is True
    assert c.get("/api/auth/me").json()["onboarding_required"] is False
