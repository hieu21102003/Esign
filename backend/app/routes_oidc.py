"""Endpoints OIDC: /auth/login, /auth/callback, /auth/logout, /auth/backchannel-logout & Step-up LoA2."""
from __future__ import annotations

import hmac
from datetime import timedelta
from typing import Optional
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from .audit import audit
from .deps import COOKIE, Ctx, client_ip, get_db, require_mfa_only
from .models import OidcStepUp, SessionRow, User, UserIdentity, utcnow
from .oidc import (
    OIDC_TX_COOKIE,
    OidcJwtError,
    OidcSessionRevokedError,
    OidcTokenRejectedError,
    OidcUnreachableError,
    apply_tokens_to_session,
    create_pkce_pair,
    extract_groups,
    is_loa2_acr,
    is_oidc_configured,
    normalize_issuer,
    normalize_step_up_action,
    resolve_esign_role,
    sanitize_return_to,
)
from .pin import now_from_request
from .security import new_token, token_id

router = APIRouter(tags=["oidc"])


class StepUpStartIn(BaseModel):
    action: str = Field(min_length=1, max_length=32)
    return_to: str = Field("/", max_length=500)
    target_ref: Optional[str] = Field(None, max_length=128)


def _assert_oidc_ready(settings) -> None:
    if not is_oidc_configured(settings):
        raise HTTPException(503, "Đăng nhập SSO (OIDC) chưa được bật hoặc thiếu cấu hình")


def _append_query_params(path: str, params: dict[str, str]) -> str:
    sep = "&" if "?" in path else "?"
    return f"{path}{sep}{urlencode(params)}"


def _set_tx_cookie(resp: Response, settings, value: str) -> None:
    resp.set_cookie(
        OIDC_TX_COOKIE,
        value,
        max_age=600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/auth",
    )


def _clear_tx_cookie(resp: Response) -> None:
    resp.delete_cookie(OIDC_TX_COOKIE, path="/auth")


def _set_session_cookie(resp: Response, settings, raw_token: str) -> None:
    resp.set_cookie(
        COOKIE,
        raw_token,
        max_age=settings.session_ttl_minutes * 60,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )


def build_logout_url(request: Request, sess: SessionRow) -> Optional[str]:
    st = request.app.state.settings
    if not is_oidc_configured(st):
        return None
    oidc = request.app.state.oidc_client
    cipher = request.app.state.oidc_cipher
    try:
        disc = oidc.get_discovery()
    except OidcUnreachableError:
        return None
    end_session = disc.get("end_session_endpoint")
    if not isinstance(end_session, str) or not end_session:
        return None
    params = {
        "client_id": st.oidc_client_id,
        "post_logout_redirect_uri": st.oidc_post_logout_redirect_uri,
    }
    if sess.id_token_enc:
        try:
            params["id_token_hint"] = cipher.decrypt(sess.id_token_enc)
        except Exception:
            pass
    return f"{end_session}?{urlencode(params)}"


@router.get("/auth/login")
def oidc_login(request: Request, return_to: str = Query("/", max_length=500), db=Depends(get_db)):
    st = request.app.state.settings
    _assert_oidc_ready(st)
    ip = client_ip(request)
    oidc = request.app.state.oidc_client
    cipher = request.app.state.oidc_cipher
    now_ts, _ = now_from_request(request)

    try:
        disc = oidc.get_discovery()
    except OidcUnreachableError:
        audit(
            db, ip, "oidc_login_failed", status="error", detail="iam_unreachable_discovery",
            metadata={"stage": "discovery"},
        )
        raise HTTPException(503, "Hệ thống xác thực tập trung (IAM) tạm thời không khả dụng")

    verifier, challenge = create_pkce_pair()
    state = new_token()[:32]
    nonce = new_token()[:32]
    safe_return = sanitize_return_to(return_to)

    sealed = cipher.seal_tx({
        "purpose": "login",
        "state": state,
        "nonce": nonce,
        "code_verifier": verifier,
        "return_to": safe_return,
        "created_at": now_ts,
    })

    params = {
        "client_id": st.oidc_client_id,
        "redirect_uri": st.oidc_redirect_uri,
        "response_type": "code",
        "scope": "openid profile email",
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "max_age": str(st.oidc_login_max_age_seconds),
    }
    resp = RedirectResponse(f"{disc['authorization_endpoint']}?{urlencode(params)}", status_code=302)
    _set_tx_cookie(resp, st, sealed)
    return resp


@router.post("/api/auth/step-up/start")
def oidc_step_up_start(
    body: StepUpStartIn,
    request: Request,
    ctx: Ctx = Depends(require_mfa_only),
    db=Depends(get_db),
):
    st = request.app.state.settings
    _assert_oidc_ready(st)
    if ctx.sess.auth_method != "oidc":
        raise HTTPException(400, "Phiên hiện tại không sử dụng SSO OIDC")
    try:
        action = normalize_step_up_action(body.action)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    oidc = request.app.state.oidc_client
    cipher = request.app.state.oidc_cipher
    try:
        oidc.get_discovery(force_refresh=True)
    except OidcUnreachableError:
        ctx.sess.iam_status = "unreachable"
        audit(
            db, ctx.ip, "step_up_failed", user=ctx.user, status="error",
            detail=f"action={action} reason=iam_unreachable",
            metadata={"action": action, "reason": "iam_unreachable", "iss": ctx.sess.oidc_issuer, "sub": ctx.sess.oidc_sub},
            commit=True,
        )
        raise HTTPException(503, "Hệ thống xác thực tập trung (IAM) tạm thời không khả dụng (fail-closed)")

    now_ts, now_dt = now_from_request(request)
    verifier, _ = create_pkce_pair()
    state = new_token()[:32]
    nonce = new_token()[:32]
    step_up_id = new_token()[:40]
    row = OidcStepUp(
        id=step_up_id,
        session_id=ctx.sess.id,
        user_id=ctx.user.id,
        action=action,
        target_ref=(body.target_ref[:128] if body.target_ref else None),
        state_hash=token_id(state),
        nonce=nonce,
        code_verifier_enc=cipher.encrypt(verifier),
        return_to=sanitize_return_to(body.return_to),
        requested_at=int(now_ts),
        expires_at=now_dt + timedelta(seconds=max(60, st.oidc_step_up_proof_ttl_seconds)),
    )
    # Lưu tạm state trong tx riêng khi redirect tại /auth/step-up/go (đảm bảo SameSite=Strict session cookie có mặt)
    row.code_verifier_enc = cipher.encrypt(f"{verifier}:{state}")
    db.add(row)
    audit(
        db, ctx.ip, "step_up_started", user=ctx.user,
        detail=f"action={action}",
        metadata={
            "action": action,
            "step_up_id": step_up_id,
            "requested_at": int(now_ts),
            "iss": ctx.sess.oidc_issuer,
            "sub": ctx.sess.oidc_sub,
        },
        commit=False,
    )
    db.commit()
    return {
        "step_up_id": step_up_id,
        "action": action,
        "requested_at": int(now_ts),
        "start_url": f"/auth/step-up/go?id={step_up_id}",
    }


@router.get("/auth/step-up/go")
def oidc_step_up_go(
    request: Request,
    id: str = Query(..., min_length=8, max_length=64),  # noqa: A002
    db=Depends(get_db),
):
    st = request.app.state.settings
    _assert_oidc_ready(st)
    ip = client_ip(request)
    raw_sid = request.cookies.get(COOKIE)
    if not raw_sid:
        raise HTTPException(401, "Chưa đăng nhập")
    sess = db.get(SessionRow, token_id(raw_sid))
    now_ts, now_dt = now_from_request(request)
    if sess is None or sess.expires_at <= now_dt or sess.auth_method != "oidc":
        raise HTTPException(401, "Phiên không hợp lệ hoặc đã hết hạn")

    row = db.scalar(
        select(OidcStepUp).where(
            OidcStepUp.id == id,
            OidcStepUp.session_id == sess.id,
            OidcStepUp.user_id == sess.user_id,
        )
    )
    if row is None or row.used_at is not None or row.verified_at is not None or row.expires_at <= now_dt:
        raise HTTPException(400, "Yêu cầu step-up không hợp lệ hoặc đã hết hạn")

    oidc = request.app.state.oidc_client
    cipher = request.app.state.oidc_cipher
    try:
        disc = oidc.get_discovery(force_refresh=True)
    except OidcUnreachableError:
        sess.iam_status = "unreachable"
        db.commit()
        raise HTTPException(503, "Hệ thống xác thực tập trung (IAM) tạm thời không khả dụng (fail-closed)")

    packed = cipher.decrypt(row.code_verifier_enc)
    if ":" not in packed:
        raise HTTPException(400, "Dữ liệu step-up không hợp lệ")
    verifier, state = packed.split(":", 1)
    row.code_verifier_enc = cipher.encrypt(verifier)
    db.commit()

    import hashlib
    import base64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")

    sealed = cipher.seal_tx({
        "purpose": "step_up",
        "step_up_id": row.id,
        "state": state,
        "nonce": row.nonce,
        "code_verifier": verifier,
        "return_to": row.return_to,
        "created_at": now_ts,
    })
    params = {
        "client_id": st.oidc_client_id,
        "redirect_uri": st.oidc_redirect_uri,
        "response_type": "code",
        "scope": "openid profile email",
        "state": state,
        "nonce": row.nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "max_age": "0",
        "prompt": "login",
        "acr_values": "2",
    }
    resp = RedirectResponse(f"{disc['authorization_endpoint']}?{urlencode(params)}", status_code=302)
    _set_tx_cookie(resp, st, sealed)
    return resp


@router.get("/api/auth/step-up/status")
def oidc_step_up_status(
    request: Request,
    step_up_id: str = Query(..., min_length=8, max_length=64),
    ctx: Ctx = Depends(require_mfa_only),
    db=Depends(get_db),
):
    _, now_dt = now_from_request(request)
    row = db.scalar(
        select(OidcStepUp).where(
            OidcStepUp.id == step_up_id,
            OidcStepUp.session_id == ctx.sess.id,
            OidcStepUp.user_id == ctx.user.id,
        )
    )
    if row is None:
        raise HTTPException(404, "Không tìm thấy yêu cầu step-up")
    return {
        "step_up_id": row.id,
        "action": row.action,
        "verified": row.verified_at is not None and row.used_at is None and row.expires_at > now_dt,
        "used": row.used_at is not None,
        "expired": row.expires_at <= now_dt,
        "acr": row.verified_acr,
        "auth_time": row.verified_auth_time,
    }


@router.get("/auth/callback")
def oidc_callback(
    request: Request,
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
    db=Depends(get_db),
):
    st = request.app.state.settings
    _assert_oidc_ready(st)
    ip = client_ip(request)
    oidc = request.app.state.oidc_client
    cipher = request.app.state.oidc_cipher
    now_ts, now_dt = now_from_request(request)

    def _err_resp(status_code: int, detail: str) -> JSONResponse:
        r = JSONResponse({"detail": detail}, status_code=status_code)
        _clear_tx_cookie(r)
        return r

    tx = cipher.unseal_tx(request.cookies.get(OIDC_TX_COOKIE), now_ts=now_ts, max_age_seconds=600)
    if error:
        action = "step_up_failed" if (tx and tx.get("purpose") == "step_up") else "oidc_login_failed"
        audit(
            db, ip, action, status="denied", detail=f"idp_error={error[:120]}",
            metadata={"idp_error": error[:120]},
        )
        return _err_resp(401, "Đăng nhập SSO bị từ chối hoặc đã bị hủy")

    if not tx or not state or not code or not hmac.compare_digest(state.encode(), str(tx.get("state", "")).encode()):
        audit(db, ip, "oidc_login_failed", status="denied", detail="invalid_state_or_code")
        return _err_resp(400, "Phiên đăng nhập SSO không hợp lệ hoặc đã hết hạn")

    purpose = tx.get("purpose", "login")
    if purpose == "step_up":
        return _handle_step_up_callback(db, st, oidc, cipher, tx, code=code, state=state, ip=ip, now_ts=now_ts, now_dt=now_dt)

    # --- Normal login callback ---
    try:
        tokens = oidc.exchange_code(code, str(tx["code_verifier"]))
    except OidcUnreachableError:
        audit(db, ip, "oidc_login_failed", status="error", detail="iam_unreachable_token")
        return _err_resp(503, "Hệ thống xác thực tập trung (IAM) tạm thời không khả dụng")
    except OidcTokenRejectedError:
        audit(db, ip, "oidc_login_failed", status="denied", detail="token_exchange_rejected")
        return _err_resp(401, "Không đổi được mã xác thực SSO")

    if not tokens.get("id_token"):
        audit(db, ip, "oidc_login_failed", status="denied", detail="missing_id_token")
        return _err_resp(401, "Phản hồi SSO thiếu id_token")

    try:
        id_claims = oidc.verify_jwt(
            tokens["id_token"],
            expected_audience=st.oidc_client_id,
            verify_audience=True,
            expected_nonce=str(tx["nonce"]),
        )
        access_claims = oidc.verify_jwt(tokens["access_token"], verify_audience=False)
    except OidcUnreachableError:
        audit(db, ip, "oidc_login_failed", status="error", detail="iam_unreachable_jwks")
        return _err_resp(503, "Không tải được khóa xác minh JWKS từ IAM")
    except OidcJwtError as exc:
        audit(db, ip, "oidc_login_failed", status="denied", detail=f"invalid_jwt:{str(exc)[:120]}")
        return _err_resp(401, "Token SSO không hợp lệ")

    iss = normalize_issuer(str(id_claims.get("iss", "")))
    sub = str(id_claims.get("sub", "")).strip()
    if not iss or not sub:
        audit(db, ip, "oidc_login_failed", status="denied", detail="missing_iss_sub")
        return _err_resp(401, "Token SSO thiếu định danh iss/sub")

    # Kiểm tra max_age=1800 tại login thông thường
    auth_time = id_claims.get("auth_time", access_claims.get("auth_time"))
    if not isinstance(auth_time, (int, float)) or (now_ts - float(auth_time)) > (
        st.oidc_login_max_age_seconds + st.oidc_step_up_clock_skew_seconds
    ):
        audit(
            db, ip, "oidc_login_failed", status="denied", detail="auth_time_exceeded_max_age",
            metadata={"iss": iss, "sub": sub, "auth_time": auth_time},
        )
        return _err_resp(401, "Phiên xác thực tại IAM đã quá hạn (max_age=1800), vui lòng đăng nhập lại")

    # CHỈ liên kết thủ công theo (issuer, subject) — TUYỆT ĐỐI không ghép/fallback theo email
    ident = db.scalar(select(UserIdentity).where(UserIdentity.issuer == iss, UserIdentity.subject == sub))
    if ident is None:
        audit(
            db, ip, "oidc_login_failed", status="denied", detail="identity_not_linked",
            metadata={"iss": iss, "sub": sub, "reason": "identity_not_linked"},
        )
        return _err_resp(
            403,
            "Tài khoản IAM chưa được liên kết thủ công với người dùng esign. Vui lòng liên hệ quản trị viên.",
        )

    user = db.get(User, ident.user_id)
    if user is None or not user.is_active:
        audit(
            db, ip, "oidc_login_failed", user=user, status="denied", detail="account_not_active",
            metadata={"iss": iss, "sub": sub},
        )
        return _err_resp(403, "Tài khoản esign đang bị vô hiệu hóa")

    groups = extract_groups(access_claims) or extract_groups(id_claims)
    mapped_role = resolve_esign_role(groups)
    if mapped_role is None:
        audit(
            db, ip, "oidc_login_failed", user=user, status="denied", detail="missing_esign_group",
            metadata={"iss": iss, "sub": sub, "reason": "missing_esign_group"},
        )
        return _err_resp(403, "Tài khoản IAM chưa được cấp group esign-user hoặc esign-admin")

    user.role = mapped_role
    raw_sid = new_token()
    sid_claim = id_claims.get("sid", access_claims.get("sid"))
    acr_claim = id_claims.get("acr", access_claims.get("acr"))
    sess = SessionRow(
        id=token_id(raw_sid),
        user_id=user.id,
        csrf_token=new_token()[:40],
        mfa_verified=True,
        created_at=now_dt,
        expires_at=now_dt + timedelta(minutes=st.session_ttl_minutes),
        ip=ip,
        auth_method="oidc",
        oidc_issuer=iss,
        oidc_sub=sub,
        oidc_sid=(str(sid_claim)[:255] if isinstance(sid_claim, str) and sid_claim else None),
        access_token_enc=cipher.encrypt(tokens["access_token"]),
        refresh_token_enc=(cipher.encrypt(tokens["refresh_token"]) if tokens.get("refresh_token") else None),
        id_token_enc=cipher.encrypt(tokens["id_token"]),
        last_activity_at=now_dt,
        last_iam_verified_at=now_dt,
        iam_status="ok",
        auth_time=int(auth_time),
        acr=(str(acr_claim)[:64] if isinstance(acr_claim, str) and acr_claim else None),
    )
    db.add(sess)
    audit(
        db, ip, "oidc_login", user=user,
        detail=f"role={mapped_role}",
        metadata={
            "iss": iss,
            "sub": sub,
            "sid": sess.oidc_sid,
            "role": mapped_role,
            "acr": sess.acr,
            "auth_time": sess.auth_time,
        },
        commit=False,
    )
    db.commit()

    resp = RedirectResponse(sanitize_return_to(tx.get("return_to")), status_code=302)
    _clear_tx_cookie(resp)
    _set_session_cookie(resp, st, raw_sid)
    return resp


def _handle_step_up_callback(db, st, oidc, cipher, tx, *, code: str, state: str, ip: str, now_ts: float, now_dt):
    def _err(status_code: int, detail: str) -> JSONResponse:
        r = JSONResponse({"detail": detail}, status_code=status_code)
        _clear_tx_cookie(r)
        return r

    step_up_id = str(tx.get("step_up_id", ""))
    row = db.get(OidcStepUp, step_up_id)
    if row is None or row.used_at is not None or row.verified_at is not None or row.expires_at <= now_dt:
        audit(db, ip, "step_up_failed", status="denied", detail="step_up_invalid_or_expired", metadata={"step_up_id": step_up_id})
        return _err(400, "Phiên step-up không hợp lệ hoặc đã hết hạn")

    if not hmac.compare_digest(token_id(state).encode(), row.state_hash.encode()):
        audit(db, ip, "step_up_failed", status="denied", detail="state_mismatch", metadata={"step_up_id": step_up_id})
        return _err(400, "State step-up không khớp")

    sess = db.get(SessionRow, row.session_id)
    user = db.get(User, row.user_id)
    if sess is None or sess.expires_at <= now_dt or user is None or not user.is_active:
        audit(db, ip, "step_up_failed", user=user, status="denied", detail="session_invalid", metadata={"action": row.action})
        return _err(401, "Phiên làm việc đã hết hạn")

    try:
        tokens = oidc.exchange_code(code, str(tx["code_verifier"]))
    except OidcUnreachableError:
        sess.iam_status = "unreachable"
        audit(
            db, ip, "step_up_failed", user=user, status="error",
            detail=f"action={row.action} reason=iam_unreachable",
            metadata={"action": row.action, "reason": "iam_unreachable", "iss": sess.oidc_issuer, "sub": sess.oidc_sub},
            commit=True,
        )
        return _err(503, "Hệ thống xác thực tập trung (IAM) tạm thời không khả dụng")
    except OidcTokenRejectedError:
        audit(
            db, ip, "step_up_failed", user=user, status="denied",
            detail=f"action={row.action} reason=token_exchange_rejected",
            metadata={"action": row.action, "reason": "token_exchange_rejected", "iss": sess.oidc_issuer, "sub": sess.oidc_sub},
        )
        return _err(401, "Không đổi được mã step-up từ IAM")

    if not tokens.get("id_token"):
        audit(
            db, ip, "step_up_failed", user=user, status="denied",
            detail=f"action={row.action} reason=missing_id_token",
            metadata={"action": row.action, "iss": sess.oidc_issuer, "sub": sess.oidc_sub},
        )
        return _err(401, "Phản hồi step-up thiếu id_token")

    try:
        id_claims = oidc.verify_jwt(
            tokens["id_token"],
            expected_audience=st.oidc_client_id,
            verify_audience=True,
            expected_nonce=row.nonce,
        )
        access_claims = oidc.verify_jwt(tokens["access_token"], verify_audience=False)
    except OidcUnreachableError:
        sess.iam_status = "unreachable"
        db.commit()
        return _err(503, "Không tải được JWKS từ IAM")
    except OidcJwtError as exc:
        audit(
            db, ip, "step_up_failed", user=user, status="denied",
            detail=f"action={row.action} reason=invalid_jwt",
            metadata={"action": row.action, "error": str(exc)[:120], "iss": sess.oidc_issuer, "sub": sess.oidc_sub},
        )
        return _err(401, "Token step-up không hợp lệ")

    iss = normalize_issuer(str(id_claims.get("iss", "")))
    sub = str(id_claims.get("sub", "")).strip()
    if iss != normalize_issuer(sess.oidc_issuer or "") or sub != (sess.oidc_sub or ""):
        audit(
            db, ip, "step_up_failed", user=user, status="denied",
            detail=f"action={row.action} reason=identity_mismatch",
            metadata={"action": row.action, "iss": iss, "sub": sub, "expected_sub": sess.oidc_sub},
        )
        return _err(403, "Danh tính step-up không khớp phiên đăng nhập hiện tại")

    acr_claim = id_claims.get("acr", access_claims.get("acr"))
    if not is_loa2_acr(acr_claim, st.oidc_loa2_acr_values):
        audit(
            db, ip, "step_up_failed", user=user, status="denied",
            detail=f"action={row.action} reason=acr_too_low acr={acr_claim}",
            metadata={"action": row.action, "reason": "acr_too_low", "acr": acr_claim, "iss": iss, "sub": sub},
        )
        return _err(403, "Xác thực step-up chưa đạt mức MFA LoA2 (acr=2)")

    auth_time = id_claims.get("auth_time", access_claims.get("auth_time"))
    min_auth_time = row.requested_at - st.oidc_step_up_clock_skew_seconds
    if not isinstance(auth_time, (int, float)) or int(auth_time) < min_auth_time:
        audit(
            db, ip, "step_up_failed", user=user, status="denied",
            detail=f"action={row.action} reason=auth_time_stale",
            metadata={
                "action": row.action,
                "reason": "auth_time_stale",
                "auth_time": auth_time,
                "requested_at": row.requested_at,
                "iss": iss,
                "sub": sub,
            },
        )
        return _err(403, "Thời điểm xác thực MFA (auth_time) cũ hơn yêu cầu step-up, vui lòng xác thực lại")

    try:
        apply_tokens_to_session(sess, user, tokens, cipher=cipher, oidc_client=oidc, now_dt=now_dt, expected_nonce=row.nonce)
    except OidcSessionRevokedError:
        db.delete(sess)
        audit(
            db, ip, "step_up_failed", user=user, status="denied",
            detail=f"action={row.action} reason=missing_esign_group",
            metadata={"action": row.action, "reason": "missing_esign_group", "iss": iss, "sub": sub},
            commit=True,
        )
        return _err(403, "Tài khoản IAM không còn quyền esign-*")

    row.verified_at = now_dt
    row.verified_auth_time = int(auth_time)
    row.verified_acr = str(acr_claim)[:64]
    row.expires_at = now_dt + timedelta(seconds=st.oidc_step_up_proof_ttl_seconds)
    sess.last_activity_at = now_dt
    audit(
        db, ip, "step_up_verified", user=user,
        detail=f"action={row.action} acr={row.verified_acr}",
        metadata={
            "action": row.action,
            "step_up_id": row.id,
            "acr": row.verified_acr,
            "auth_time": row.verified_auth_time,
            "requested_at": row.requested_at,
            "iss": iss,
            "sub": sub,
        },
        commit=False,
    )
    db.commit()

    target = _append_query_params(
        sanitize_return_to(row.return_to),
        {"step_up_id": row.id, "step_up_action": row.action},
    )
    resp = RedirectResponse(target, status_code=302)
    _clear_tx_cookie(resp)
    return resp


def _do_oidc_logout(request: Request, db, as_redirect: bool) -> Response:
    st = request.app.state.settings
    ip = client_ip(request)
    raw = request.cookies.get(COOKIE)
    logout_url: Optional[str] = None
    user = None
    meta: dict[str, Optional[str]] = {}
    action = "logout"
    if raw:
        sess = db.get(SessionRow, token_id(raw))
        if sess is not None:
            user = db.get(User, sess.user_id)
            if sess.auth_method == "oidc":
                action = "oidc_logout"
                meta = {"iss": sess.oidc_issuer, "sub": sess.oidc_sub, "sid": sess.oidc_sid}
                logout_url = build_logout_url(request, sess)
            db.delete(sess)
            db.commit()
    audit(db, ip, action, user=user, metadata=meta or None)

    if as_redirect:
        dest = logout_url or st.oidc_post_logout_redirect_uri or "/"
        resp: Response = RedirectResponse(dest, status_code=302)
    else:
        resp = JSONResponse({"ok": True, "logout_url": logout_url})
    resp.delete_cookie(COOKIE, path="/")
    _clear_tx_cookie(resp)
    return resp


@router.get("/auth/logout")
def oidc_logout_get(request: Request, db=Depends(get_db)):
    return _do_oidc_logout(request, db, as_redirect=True)


@router.post("/auth/logout")
def oidc_logout_post(request: Request, db=Depends(get_db)):
    return _do_oidc_logout(request, db, as_redirect=False)


@router.post("/auth/backchannel-logout")
async def oidc_backchannel_logout(request: Request, db=Depends(get_db)):
    st = request.app.state.settings
    _assert_oidc_ready(st)
    ip = client_ip(request)
    raw_body = (await request.body()).decode("utf-8", errors="ignore")
    parsed = parse_qs(raw_body, keep_blank_values=False)
    logout_token = (parsed.get("logout_token") or [""])[0].strip()
    if not logout_token:
        audit(db, ip, "oidc_backchannel_logout", status="denied", detail="missing_logout_token")
        raise HTTPException(400, "Thiếu logout_token")

    oidc = request.app.state.oidc_client
    try:
        claims = oidc.verify_logout_token(logout_token)
    except OidcUnreachableError:
        audit(db, ip, "oidc_backchannel_logout", status="error", detail="iam_unreachable_jwks")
        raise HTTPException(503, "Không tải được JWKS từ IAM")
    except OidcJwtError as exc:
        audit(
            db, ip, "oidc_backchannel_logout", status="denied",
            detail=f"invalid_logout_token:{str(exc)[:120]}",
        )
        raise HTTPException(400, "logout_token không hợp lệ")

    iss = normalize_issuer(str(claims.get("iss", "")))
    sid = claims.get("sid") if isinstance(claims.get("sid"), str) and claims.get("sid") else None
    sub = claims.get("sub") if isinstance(claims.get("sub"), str) and claims.get("sub") else None

    if sid:
        res = db.execute(delete(SessionRow).where(SessionRow.oidc_issuer == iss, SessionRow.oidc_sid == sid))
    else:
        res = db.execute(delete(SessionRow).where(SessionRow.oidc_issuer == iss, SessionRow.oidc_sub == sub))
    revoked = int(res.rowcount or 0)
    audit(
        db, ip, "oidc_backchannel_logout", status="ok",
        detail=f"revoked={revoked}",
        metadata={"iss": iss, "sub": sub, "sid": sid, "revoked": revoked},
        commit=False,
    )
    db.commit()
    return {"ok": True, "revoked": revoked}
