"""API Đơn xin nghỉ phép (LV1-LV4): loại nghỉ, nháp/nộp/duyệt, trả lại/từ chối/rút/nộp lại, tải PDF, xác minh & đính kèm."""
from __future__ import annotations

import copy
import uuid
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from . import routes_workflow
from .audit import audit
from .deps import Ctx, get_db, rate_limit, require_admin, require_mfa
from .leave import (
    LEAVE_REASON_REJECT,
    LEAVE_REASON_RETURN,
    LEAVE_WRITE_LOCK,
    MAX_LEAVE_ATTACHMENTS_PER_REQUEST,
    MAX_LEAVE_ATTACHMENT_BYTES,
    COMMON_FIELDS_META,
    LeaveValidationError,
    cancel_leave_draft,
    can_view_leave_request,
    clean_text_value,
    create_leave_request_draft,
    current_leave_sign_slot,
    get_leave_config,
    get_leave_version_for_task,
    leave_request_detail,
    leave_request_summary,
    leave_request_timeline,
    leave_requests_scope_clause,
    leave_type_out,
    parse_iso_date,
    prepare_leave_attachment_pdf,
    remove_leave_draft_attachment,
    resubmit_leave_request,
    submit_leave_request,
    validate_leave_payload,
    withdraw_leave_request,
)
from .models import (
    LeaveHoliday,
    LeaveRequest,
    LeaveRequestVersion,
    LeaveType,
    Stage,
    StageMember,
    StoredFile,
    Task,
    Todo,
    User,
    WorkflowFailureReason,
)
from .notifications import dispatch_emails
from .pin import now_from_request
from .routes_workflow import RejectIn, _pdf_response, _resolve_doc_file
from .storage import read_bytes, store_bytes

router = APIRouter(prefix="/api", tags=["leave"])


class LeavePayloadIn(BaseModel):
    leave_type_code: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    reason: Optional[str] = None
    contact_info: Optional[str] = None
    handover_user_id: Optional[Any] = None
    handover_name: Optional[str] = None
    handover_notes: Optional[str] = None
    commitment_accepted: Optional[Any] = None
    extra_fields: dict[str, Any] = Field(default_factory=dict)
    attachment_file_ids: Optional[list[str]] = None


class LeaveReasonPinIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
    pin: str = Field(min_length=1, max_length=32)


class LeaveWithdrawIn(BaseModel):
    reason: Optional[str] = Field(default="", max_length=500)


class HolidayCreateIn(BaseModel):
    date: str
    name: str = Field(min_length=1, max_length=200)


def _page_params(page: int, page_size: int) -> tuple[int, int]:
    return max(1, page), max(1, min(page_size, 100))


def _own_request_or_404(db, request_id: int, user_id: int) -> LeaveRequest:
    req = db.get(LeaveRequest, request_id)
    if req is None or req.employee_id != user_id:
        raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")
    return req


@router.get("/leave/types")
def list_leave_types(
    request: Request,
    include_inactive: bool = False,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    q = select(LeaveType).order_by(LeaveType.order.asc(), LeaveType.id.asc())
    if not (include_inactive and ctx.user.role == "admin"):
        q = q.where(LeaveType.is_active == True)  # noqa: E712
    items = [leave_type_out(lt) for lt in db.scalars(q).all()]
    return {"items": items, "common_fields": COMMON_FIELDS_META}


@router.get("/leave/config")
def get_leave_config_route(
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    st = request.app.state.settings
    rate_limit(request, "leave", str(ctx.user.id), st.leave_rate)
    return get_leave_config(db, st, ctx.user)


@router.post("/leave/requests/preview")
def preview_leave_request(
    body: LeavePayloadIn,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    _, now = now_from_request(request)
    res = validate_leave_payload(db, employee=ctx.user, payload=body.model_dump(), now=now)
    lt = res["leave_type"]
    return {
        "valid": res["valid"],
        "working_days": res["working_days"],
        "errors": res["errors"],
        "warnings": res["warnings"],
        "normalized_form_data": res["form_data"],
        "leave_type": leave_type_out(lt) if lt else None,
    }


@router.post("/leave/requests", status_code=201)
def create_leave_request(
    body: LeavePayloadIn,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    _, now = now_from_request(request)
    uid = ctx.user.id
    try:
        req, _ver = create_leave_request_draft(
            db, employee_id=uid, payload=body.model_dump(), now=now, audit_ip=ctx.ip
        )
    except LeaveValidationError as exc:
        raise HTTPException(400, detail={"message": str(exc), "errors": exc.errors})
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    return leave_request_detail(db, req, viewer_id=ctx.user.id)


@router.get("/leave/requests")
def list_my_leave_requests(
    request: Request,
    scope: Optional[Literal["mine", "inbox", "history"]] = None,
    page: int = 1,
    page_size: int = 20,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    page, page_size = _page_params(page, page_size)
    # Chỉ trả về đơn theo scope người dùng được phép xem; admin hệ thống KHÔNG tự thấy.
    vis = leave_requests_scope_clause(ctx.user.id, scope)
    total = int(
        db.scalar(select(func.count()).select_from(LeaveRequest).where(vis)) or 0
    )
    reqs = db.scalars(
        select(LeaveRequest)
        .where(vis)
        .order_by(LeaveRequest.created_at.desc(), LeaveRequest.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    lt_ids = {r.leave_type_id for r in reqs}
    lts = {lt.id: lt for lt in db.scalars(select(LeaveType).where(LeaveType.id.in_(lt_ids))).all()} if lt_ids else {}
    emp_ids = {r.employee_id for r in reqs}
    emps = {u.id: u for u in db.scalars(select(User).where(User.id.in_(emp_ids))).all()} if emp_ids else {}
    req_ids = [r.id for r in reqs]
    vers_by_key: dict[tuple[int, int], LeaveRequestVersion] = {}
    if req_ids:
        for v in db.scalars(select(LeaveRequestVersion).where(LeaveRequestVersion.request_id.in_(req_ids))).all():
            vers_by_key[(v.request_id, v.version_no)] = v
    task_ids = {
        vers_by_key[(r.id, r.current_version)].task_id
        for r in reqs
        if (r.id, r.current_version) in vers_by_key and vers_by_key[(r.id, r.current_version)].task_id is not None
    }
    tasks = {t.id: t for t in db.scalars(select(Task).where(Task.id.in_(task_ids))).all()} if task_ids else {}
    items = []
    for r in reqs:
        ver = vers_by_key.get((r.id, r.current_version))
        task = tasks.get(ver.task_id) if ver is not None and ver.task_id is not None else None
        items.append(
            leave_request_summary(
                r,
                lts.get(r.leave_type_id),
                ver,
                db=db,
                sign_slot=current_leave_sign_slot(db, r),
                viewer_id=ctx.user.id,
                employee=emps.get(r.employee_id),
                updated_at=task.updated_at if task is not None else (ver.created_at if ver is not None else r.created_at),
            )
        )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/leave/requests/by-task/{task_id}")
def get_leave_request_by_task(
    task_id: int,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    ver = get_leave_version_for_task(db, task_id)
    req = db.get(LeaveRequest, ver.request_id) if ver is not None else None
    if req is None or not can_view_leave_request(db, req, ctx.user.id):
        raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")
    return {"request_id": req.id}


@router.get("/leave/requests/{request_id}")
def get_leave_request(
    request_id: int,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    req = db.get(LeaveRequest, request_id)
    if req is None or not can_view_leave_request(db, req, ctx.user.id):
        raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")
    return leave_request_detail(db, req, viewer_id=ctx.user.id)


@router.put("/leave/requests/{request_id}/draft")
def update_leave_draft(
    request_id: int,
    body: LeavePayloadIn,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    _, now = now_from_request(request)
    uid = ctx.user.id
    with LEAVE_WRITE_LOCK:
        db.commit()
        req = _own_request_or_404(db, request_id, uid)
        ver = db.scalar(
            select(LeaveRequestVersion).where(
                LeaveRequestVersion.request_id == req.id,
                LeaveRequestVersion.version_no == req.current_version,
            )
        )
        if ver is None or ver.state != "active":
            raise HTTPException(409, "Phiên bản đơn không còn ở trạng thái nháp để chỉnh sửa")
        if ver.task_id is not None or ver.document_id is not None:
            raise HTTPException(409, "Đơn đã được nộp vào quy trình, không thể chỉnh sửa bản nháp")

        emp = db.get(User, uid)
        existing_att = list((ver.form_data or {}).get("attachments") or [])
        res = validate_leave_payload(
            db,
            employee=emp,
            payload=body.model_dump(),
            now=now,
            exclude_request_id=req.id,
            existing_attachments=existing_att,
        )
        if not res["valid"]:
            raise HTTPException(400, detail={"message": res["errors"][0]["message"], "errors": res["errors"]})

        req.leave_type_id = res["leave_type"].id
        ver.form_data = res["form_data"]
        ver.start_date = res["start_date"]
        ver.end_date = res["end_date"]
        ver.working_days = int(res["working_days"])
        audit(
            db,
            ctx.ip,
            "leave_request_updated",
            user=emp,
            detail=req.request_code,
            commit=False,
            metadata={"request_id": req.id, "version_no": ver.version_no, "working_days": ver.working_days},
        )
        db.commit()
        return leave_request_detail(db, req, viewer_id=uid)


@router.post("/leave/requests/{request_id}/submit")
def submit_leave_request_route(
    request_id: int,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    st = request.app.state.settings
    rate_limit(request, "leave", str(ctx.user.id), st.leave_rate)
    _, now = now_from_request(request)
    try:
        req, email_jobs = submit_leave_request(
            db, st, request_id=request_id, employee_id=ctx.user.id, now=now, ip=ctx.ip
        )
    except LeaveValidationError as exc:
        raise HTTPException(400, detail={"message": str(exc), "errors": exc.errors})
    dispatch_emails(st, email_jobs)
    return leave_request_detail(db, req, viewer_id=ctx.user.id)


def _execute_leave_stage_fail(
    request_id: int,
    body: LeaveReasonPinIn,
    request: Request,
    ctx: Ctx,
    db,
    *,
    expected_stage_order: int,
    expected_reason_code: str,
) -> dict[str, Any]:
    st = request.app.state.settings
    rate_limit(request, "leave", str(ctx.user.id), st.leave_rate)
    cleaned_reason = clean_text_value(body.reason, multiline=False) or ""
    if not cleaned_reason or len(cleaned_reason) > 500:
        raise HTTPException(400, "Lý do bắt buộc (tối đa 500 ký tự)")

    req = db.get(LeaveRequest, request_id)
    if req is None or not can_view_leave_request(db, req, ctx.user.id):
        raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")

    ver = db.scalar(
        select(LeaveRequestVersion).where(
            LeaveRequestVersion.request_id == req.id,
            LeaveRequestVersion.version_no == req.current_version,
        )
    )
    if ver is None or ver.state != "active" or ver.task_id is None or not ver.document_id:
        raise HTTPException(409, "Đơn không ở trạng thái đang xử lý")

    task = db.get(Task, ver.task_id)
    if task is None or task.archived_at is not None or task.status != "processing" or task.current_stage_id is None:
        raise HTTPException(409, "Công việc gắn với đơn không còn ở trạng thái đang xử lý")

    stage = db.get(Stage, task.current_stage_id)
    if stage is None:
        raise HTTPException(409, "Không tìm thấy thông tin bước xử lý hiện tại")

    doing_here = db.scalar(
        select(Todo.id)
        .join(StageMember, (StageMember.stage_id == Todo.stage_id) & (StageMember.user_id == Todo.assignee_id))
        .where(
            Todo.task_id == task.id,
            Todo.stage_id == stage.id,
            Todo.assignee_id == ctx.user.id,
            Todo.status == "doing",
        )
        .limit(1)
    )
    target_stage = db.scalar(
        select(Stage).where(Stage.workflow_id == task.workflow_id, Stage.order == expected_stage_order).limit(1)
    )
    in_target_stage = (
        db.scalar(
            select(StageMember.user_id).where(
                StageMember.stage_id == target_stage.id, StageMember.user_id == ctx.user.id
            )
        )
        is not None
        if target_stage is not None
        else False
    )

    if stage.order != expected_stage_order:
        if doing_here is not None or in_target_stage:
            raise HTTPException(409, f"Thao tác này chỉ được thực hiện ở bước {expected_stage_order}")
        raise HTTPException(403, "Bạn không có quyền thực hiện thao tác này trên bước hiện tại")

    if doing_here is None:
        raise HTTPException(403, "Chỉ người đang có việc cần làm (doing) ở bước hiện tại mới được thực hiện")

    fr = db.scalar(
        select(WorkflowFailureReason).where(
            WorkflowFailureReason.workflow_id == task.workflow_id,
            WorkflowFailureReason.code == expected_reason_code,
        )
    )
    if fr is None:
        raise HTTPException(409, f"Thiếu cấu hình lý do '{expected_reason_code}' trên quy trình")

    routes_workflow.reject_document(
        ver.document_id,
        RejectIn(reason=cleaned_reason, pin=body.pin, failure_reason_id=fr.id),
        request,
        ctx,
        db,
    )
    db.expire_all()
    fresh_req = db.get(LeaveRequest, request_id)
    return leave_request_detail(db, fresh_req, viewer_id=ctx.user.id)


@router.post("/leave/requests/{request_id}/return")
def return_leave_request_route(
    request_id: int,
    body: LeaveReasonPinIn,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    return _execute_leave_stage_fail(
        request_id,
        body,
        request,
        ctx,
        db,
        expected_stage_order=2,
        expected_reason_code=LEAVE_REASON_RETURN,
    )


@router.post("/leave/requests/{request_id}/reject")
def reject_leave_request_route(
    request_id: int,
    body: LeaveReasonPinIn,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    return _execute_leave_stage_fail(
        request_id,
        body,
        request,
        ctx,
        db,
        expected_stage_order=3,
        expected_reason_code=LEAVE_REASON_REJECT,
    )


@router.post("/leave/requests/{request_id}/withdraw")
def withdraw_leave_request_route(
    request_id: int,
    request: Request,
    body: Optional[LeaveWithdrawIn] = None,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    st = request.app.state.settings
    rate_limit(request, "leave", str(ctx.user.id), st.leave_rate)
    _, now = now_from_request(request)
    reason = body.reason if (body is not None and body.reason is not None) else ""
    req, email_jobs = withdraw_leave_request(
        db, st, request_id=request_id, actor=ctx.user, reason=reason, now=now, ip=ctx.ip
    )
    dispatch_emails(st, email_jobs)
    return leave_request_detail(db, req, viewer_id=ctx.user.id)


@router.post("/leave/requests/{request_id}/resubmit")
def resubmit_leave_request_route(
    request_id: int,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    st = request.app.state.settings
    rate_limit(request, "leave", str(ctx.user.id), st.leave_rate)
    _, now = now_from_request(request)
    req = resubmit_leave_request(db, request_id=request_id, actor=ctx.user, now=now, ip=ctx.ip)
    return leave_request_detail(db, req, viewer_id=ctx.user.id)


@router.delete("/leave/requests/{request_id}/draft")
def delete_leave_draft_route(
    request_id: int,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    st = request.app.state.settings
    rate_limit(request, "leave", str(ctx.user.id), st.leave_rate)
    req = cancel_leave_draft(db, request_id=request_id, actor=ctx.user, ip=ctx.ip)
    return leave_request_detail(db, req, viewer_id=ctx.user.id)


def _load_leave_version_pdf(db, request_id: int, viewer_id: int, version: Optional[int]):
    req = db.get(LeaveRequest, request_id)
    if req is None or not can_view_leave_request(db, req, viewer_id):
        raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")
    target_ver_no = version if version is not None else req.current_version
    ver = db.scalar(
        select(LeaveRequestVersion).where(
            LeaveRequestVersion.request_id == req.id,
            LeaveRequestVersion.version_no == target_ver_no,
        )
    )
    if ver is None or not ver.document_id:
        raise HTTPException(404, "Phiên bản này chưa có tài liệu PDF")
    doc = db.get(routes_workflow.Document, ver.document_id)
    if doc is None:
        raise HTTPException(404, "Không tìm thấy tài liệu PDF của đơn")
    f = _resolve_doc_file(db, doc)
    task = db.get(Task, ver.task_id) if ver.task_id is not None else None
    return req, ver, doc, f, task


@router.get("/leave/requests/{request_id}/file")
def download_leave_request_pdf(
    request_id: int,
    request: Request,
    version: Optional[int] = None,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    st = request.app.state.settings
    rate_limit(request, "leave", str(ctx.user.id), st.leave_rate)
    req, ver, doc, f, task = _load_leave_version_pdf(db, request_id, ctx.user.id, version)
    data = read_bytes(st, f)
    audit(
        db,
        ctx.ip,
        "download",
        user=ctx.user,
        document_id=doc.id,
        task_id=ver.task_id,
        workflow_id=task.workflow_id if task else None,
        file_id=f.id,
        file_sha256=f.sha256,
        detail=req.request_code,
        metadata={"request_id": req.id, "request_code": req.request_code, "version_no": ver.version_no},
    )
    return _pdf_response(f, data)


@router.post("/leave/requests/{request_id}/verify")
def verify_leave_request_pdf(
    request_id: int,
    request: Request,
    version: Optional[int] = None,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    st = request.app.state.settings
    rate_limit(request, "verify", str(ctx.user.id), st.verify_rate)
    req, ver, doc, f, task = _load_leave_version_pdf(db, request_id, ctx.user.id, version)
    pdf_bytes = read_bytes(st, f)
    sigs = routes_workflow.signer_verify(st, pdf_bytes)
    all_ok = bool(sigs) and all(s.get("ok") for s in sigs)
    audit(
        db,
        ctx.ip,
        "verify",
        user=ctx.user,
        document_id=doc.id,
        task_id=ver.task_id,
        workflow_id=task.workflow_id if task else None,
        file_id=f.id,
        file_sha256=f.sha256,
        detail=f"signatures={len(sigs)} all_ok={all_ok}",
        metadata={"request_id": req.id, "request_code": req.request_code, "version_no": ver.version_no},
    )
    return {
        "request_id": req.id,
        "request_code": req.request_code,
        "version_no": ver.version_no,
        "document_id": doc.id,
        "file_id": f.id,
        "sha256": f.sha256,
        "signatures": sigs,
        "all_ok": all_ok,
    }


@router.get("/leave/requests/{request_id}/timeline")
def get_leave_request_timeline(
    request_id: int,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    req = db.get(LeaveRequest, request_id)
    if req is None or not can_view_leave_request(db, req, ctx.user.id):
        raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")
    return leave_request_timeline(db, req)


@router.post("/leave/attachments", status_code=201)
def upload_leave_attachment(
    request: Request,
    file: UploadFile = File(...),
    request_id: Optional[int] = Form(None),
    field_key: Optional[str] = Form(None),
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    st = request.app.state.settings
    rate_limit(request, "upload", str(ctx.user.id), st.upload_rate)

    if request_id is None and request.query_params.get("request_id"):
        try:
            request_id = int(request.query_params["request_id"])
        except ValueError:
            raise HTTPException(400, "request_id không hợp lệ")
    if field_key is None and request.query_params.get("field_key"):
        field_key = request.query_params["field_key"]

    if request_id is not None:
        pre_req = _own_request_or_404(db, request_id, ctx.user.id)
        pre_ver = db.scalar(
            select(LeaveRequestVersion).where(
                LeaveRequestVersion.request_id == pre_req.id,
                LeaveRequestVersion.version_no == pre_req.current_version,
            )
        )
        if (
            pre_ver is None
            or pre_ver.state != "active"
            or pre_ver.task_id is not None
            or pre_ver.document_id is not None
        ):
            raise HTTPException(409, "Chỉ được đính kèm tệp khi đơn đang ở trạng thái nháp")

    raw_data = file.file.read(MAX_LEAVE_ATTACHMENT_BYTES + 1)
    try:
        pdf_bytes, info, pdf_name = prepare_leave_attachment_pdf(st, file.filename or "", raw_data)
    except HTTPException as exc:
        audit(
            db,
            ctx.ip,
            "leave_attachment_rejected",
            user=ctx.user,
            status="denied",
            detail=str(exc.detail)[:300],
        )
        raise

    if request_id is None:
        stored = store_bytes(
            db,
            st,
            ctx.user,
            pdf_bytes,
            kind="upload",
            name=pdf_name,
            pages=info["pages"],
            is_workflow=True,
            commit=False,
        )
        audit(
            db,
            ctx.ip,
            "leave_attachment_uploaded",
            user=ctx.user,
            file_id=stored.id,
            file_sha256=stored.sha256,
            detail=pdf_name,
            metadata={"pages": info["pages"], "size": stored.size},
            commit=False,
        )
        db.commit()
        return {
            "id": stored.id,
            "file_id": stored.id,
            "request_id": None,
            "version_no": None,
            "name": stored.original_name,
            "size": stored.size,
            "sha256": stored.sha256,
            "pages": stored.pages,
        }

    with LEAVE_WRITE_LOCK:
        db.commit()
        req = _own_request_or_404(db, request_id, ctx.user.id)
        ver = db.scalar(
            select(LeaveRequestVersion).where(
                LeaveRequestVersion.request_id == req.id,
                LeaveRequestVersion.version_no == req.current_version,
            )
        )
        if (
            ver is None
            or ver.state != "active"
            or ver.task_id is not None
            or ver.document_id is not None
        ):
            raise HTTPException(409, "Chỉ được đính kèm tệp khi đơn đang ở trạng thái nháp")

        lt = db.get(LeaveType, req.leave_type_id)
        form = copy.deepcopy(dict(ver.form_data or {}))
        atts = [a for a in (form.get("attachments") or []) if isinstance(a, dict)]
        extra = dict(form.get("extra_fields") or {})

        clean_fkey = (field_key or "").strip() or None
        schema_file_keys = {
            s["key"] for s in (lt.field_schema if lt else []) if s.get("type") == "file"
        }
        if clean_fkey is not None and clean_fkey not in schema_file_keys:
            raise HTTPException(400, f"Trường '{clean_fkey}' không phải trường tệp của loại nghỉ phép này")

        replaced_id = str(extra.get(clean_fkey) or "").strip() if clean_fkey else ""
        if clean_fkey and replaced_id:
            atts = [a for a in atts if not (a.get("key") == clean_fkey and a.get("file_id") == replaced_id)]
        elif len(atts) >= MAX_LEAVE_ATTACHMENTS_PER_REQUEST:
            raise HTTPException(
                400,
                f"Mỗi đơn nghỉ phép tối đa {MAX_LEAVE_ATTACHMENTS_PER_REQUEST} tệp đính kèm",
            )

        stored = store_bytes(
            db,
            st,
            ctx.user,
            pdf_bytes,
            kind="upload",
            name=pdf_name,
            pages=info["pages"],
            is_workflow=True,
            commit=False,
        )
        att_entry = {
            "key": clean_fkey or "attachment",
            "file_id": stored.id,
            "file_name": stored.original_name,
        }
        atts.append(att_entry)
        if clean_fkey:
            extra[clean_fkey] = stored.id
        form["extra_fields"] = extra
        form["attachments"] = atts
        ver.form_data = form

        audit(
            db,
            ctx.ip,
            "leave_attachment_uploaded",
            user=ctx.user,
            file_id=stored.id,
            file_sha256=stored.sha256,
            detail=req.request_code,
            metadata={
                "request_id": req.id,
                "request_code": req.request_code,
                "version_no": ver.version_no,
                "pages": info["pages"],
                "size": stored.size,
                "field_key": clean_fkey,
            },
            commit=False,
        )
        db.commit()
        return {
            "id": stored.id,
            "file_id": stored.id,
            "request_id": req.id,
            "version_no": ver.version_no,
            "name": stored.original_name,
            "size": stored.size,
            "sha256": stored.sha256,
            "pages": stored.pages,
            "attachments_count": len(atts),
        }


@router.get("/leave/requests/{request_id}/attachments/{file_id}")
def download_leave_attachment(
    request_id: int,
    file_id: str,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    st = request.app.state.settings
    rate_limit(request, "leave", str(ctx.user.id), st.leave_rate)
    req = db.get(LeaveRequest, request_id)
    if req is None or not can_view_leave_request(db, req, ctx.user.id):
        raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")
    try:
        uuid.UUID(file_id)
    except ValueError:
        raise HTTPException(404, "Không tìm thấy tệp đính kèm")

    versions = list(
        db.scalars(select(LeaveRequestVersion).where(LeaveRequestVersion.request_id == req.id)).all()
    )
    attached = False
    for v in versions:
        fd = v.form_data or {}
        if any(isinstance(a, dict) and a.get("file_id") == file_id for a in (fd.get("attachments") or [])):
            attached = True
            break
        if file_id in (fd.get("extra_fields") or {}).values():
            attached = True
            break
    if not attached:
        raise HTTPException(404, "Không tìm thấy tệp đính kèm")

    f = db.get(StoredFile, file_id)
    if f is None or f.deleted_at is not None:
        raise HTTPException(404, "Không tìm thấy tệp đính kèm")

    cur_ver = next((v for v in versions if v.version_no == req.current_version), None)
    data = read_bytes(st, f)
    audit(
        db,
        ctx.ip,
        "download",
        user=ctx.user,
        document_id=cur_ver.document_id if cur_ver else None,
        task_id=cur_ver.task_id if cur_ver else None,
        file_id=f.id,
        file_sha256=f.sha256,
        detail=req.request_code,
        metadata={"request_id": req.id, "request_code": req.request_code, "attachment": True},
    )
    return _pdf_response(f, data)


@router.delete("/leave/requests/{request_id}/attachments/{file_id}")
def delete_leave_draft_attachment_route(
    request_id: int,
    file_id: str,
    request: Request,
    ctx: Ctx = Depends(require_mfa),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    try:
        uuid.UUID(file_id)
    except ValueError:
        raise HTTPException(404, "Không tìm thấy tệp đính kèm")
    req = remove_leave_draft_attachment(
        db,
        request_id=request_id,
        file_id=file_id,
        actor=ctx.user,
        ip=ctx.ip,
    )
    return leave_request_detail(db, req, viewer_id=ctx.user.id)


@router.get("/admin/leave-holidays")
def list_leave_holidays(
    request: Request,
    year: Optional[int] = None,
    ctx: Ctx = Depends(require_admin),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    q = select(LeaveHoliday).order_by(LeaveHoliday.date.asc(), LeaveHoliday.id.asc())
    if year is not None:
        if year < 1970 or year > 2100:
            raise HTTPException(400, "Năm không hợp lệ")
        from datetime import date as _date
        q = q.where(LeaveHoliday.date >= _date(year, 1, 1), LeaveHoliday.date <= _date(year, 12, 31))
    items = [{"id": h.id, "date": h.date.isoformat(), "name": h.name} for h in db.scalars(q).all()]
    return {"items": items}


@router.post("/admin/leave-holidays", status_code=201)
def create_leave_holiday(
    body: HolidayCreateIn,
    request: Request,
    ctx: Ctx = Depends(require_admin),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    hdate = parse_iso_date(body.date)
    if hdate is None:
        raise HTTPException(400, "Ngày lễ phải đúng định dạng YYYY-MM-DD")
    hname = clean_text_value(body.name, multiline=False) or ""
    if not hname or len(hname) > 200:
        raise HTTPException(400, "Tên ngày lễ phải từ 1 đến 200 ký tự")
    if db.scalar(select(LeaveHoliday).where(LeaveHoliday.date == hdate)) is not None:
        raise HTTPException(409, "Ngày lễ này đã tồn tại")
    row = LeaveHoliday(date=hdate, name=hname)
    db.add(row)
    db.flush()
    audit(
        db,
        ctx.ip,
        "leave_holiday_created",
        user=ctx.user,
        detail=f"{row.date.isoformat()} - {row.name}",
        commit=False,
        metadata={"holiday_id": row.id, "date": row.date.isoformat(), "name": row.name},
    )
    db.commit()
    return {"id": row.id, "date": row.date.isoformat(), "name": row.name}


@router.delete("/admin/leave-holidays/{holiday_id}")
def delete_leave_holiday(
    holiday_id: int,
    request: Request,
    ctx: Ctx = Depends(require_admin),
    db=Depends(get_db),
):
    rate_limit(request, "leave", str(ctx.user.id), request.app.state.settings.leave_rate)
    row = db.get(LeaveHoliday, holiday_id)
    if row is None:
        raise HTTPException(404, "Không tìm thấy ngày lễ")
    snap = {"holiday_id": row.id, "date": row.date.isoformat(), "name": row.name}
    db.delete(row)
    audit(
        db,
        ctx.ip,
        "leave_holiday_deleted",
        user=ctx.user,
        detail=f"{snap['date']} - {snap['name']}",
        commit=False,
        metadata=snap,
    )
    db.commit()
    return {"deleted": holiday_id}
