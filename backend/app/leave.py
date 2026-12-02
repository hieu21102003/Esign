"""Miền nghiệp vụ Đơn xin nghỉ phép (LV1-LV4): loại nghỉ, ngày lễ, sinh mã đơn, nộp đơn, trả lại/từ chối/rút/nộp lại, đính kèm & phân quyền."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import math
import re
import threading
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Optional

from fastapi import HTTPException
from PIL import Image, ImageOps
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from .audit import audit, audit_event_out
from .deps import user_needs_onboarding
from .leave_pdf import render_leave_pdf
from .models import (
    AuditLog,
    Certificate,
    Document,
    DocumentVersion,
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
    UserCertificate,
    Workflow,
    WorkflowFailureReason,
    WorkflowRole,
    utcnow,
)
from .services import display_name, file_ext, inspect_pdf, normalize_pdf_if_hybrid
from .storage import remove_from_disk, store_bytes
from .wf_engine import cancel_task, create_task, ordered_stages, task_lock

MAX_LEAVE_SPAN_DAYS = 60
MAX_LEAVE_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_LEAVE_ATTACHMENTS_PER_REQUEST = 5
MAX_LEAVE_IMAGE_LONG_EDGE = 2000
ALLOWED_LEAVE_ATTACHMENT_EXTS = frozenset({".jpg", ".jpeg", ".png", ".pdf"})

LEAVE_WORKFLOW_SLUG = "leave_v1"
LEAVE_REASON_RETURN = "leave_return"
LEAVE_REASON_REJECT = "leave_reject"

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CODE_RE = re.compile(r"^LR-(\d{4})-(\d{4,})$")
_CTRL_SINGLE_RE = re.compile(r"[\x00-\x1f\x7f]")
_CTRL_MULTI_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Khóa tuần tự theo tiến trình cho sinh mã đơn LR-YYYY-NNNN và kiểm tra trùng ngày trên SQLite cục bộ.
# Trên PostgreSQL kết hợp thêm pg_advisory_xact_lock theo năm để an toàn đa worker.
LEAVE_WRITE_LOCK = threading.Lock()

# Mô tả tham khảo các trường chung (không lưu vào leave_types.field_schema).
COMMON_FIELDS_META: list[dict[str, Any]] = [
    {"key": "start_date", "type": "date", "required": True, "label_vi": "Ngày bắt đầu nghỉ", "label_en": "Start date"},
    {"key": "end_date", "type": "date", "required": True, "label_vi": "Ngày kết thúc nghỉ", "label_en": "End date"},
    {"key": "reason", "type": "textarea", "required": True, "label_vi": "Lý do xin nghỉ", "label_en": "Reason for leave", "max_len": 2000},
    {"key": "contact_info", "type": "text", "required": True, "label_vi": "Thông tin liên hệ khi nghỉ", "label_en": "Contact information during leave", "max_len": 250},
    {"key": "handover_user_id", "type": "user", "required": False, "label_vi": "Người nhận bàn giao (trong hệ thống)", "label_en": "Handover recipient (system user)"},
    {"key": "handover_name", "type": "text", "required": False, "label_vi": "Người nhận bàn giao (ghi tay nếu ngoài danh sách)", "label_en": "Handover recipient (free text)", "max_len": 120},
    {"key": "handover_notes", "type": "textarea", "required": False, "label_vi": "Nội dung công việc bàn giao", "label_en": "Handover notes", "max_len": 2000},
    {"key": "commitment_accepted", "type": "boolean", "required": True, "label_vi": "Tôi cam kết thông tin khai báo là đúng sự thật và đã sắp xếp bàn giao công việc", "label_en": "I confirm the above information is accurate and work handover has been arranged"},
]

BUILTIN_LEAVE_TYPES: tuple[dict[str, Any], ...] = (
    {
        "code": "annual",
        "name_vi": "Nghỉ phép năm",
        "name_en": "Annual Leave",
        "paid": True,
        "requires_attachment": False,
        "order": 1,
        "field_schema": [
            {
                "key": "remaining_annual_days",
                "type": "number",
                "required": True,
                "label_vi": "Số ngày phép năm còn lại",
                "label_en": "Remaining annual leave days",
                "min": 0,
                "max": 365,
            },
        ],
    },
    {
        "code": "sick",
        "name_vi": "Nghỉ ốm / Bệnh tật",
        "name_en": "Sick Leave",
        "paid": True,
        "requires_attachment": True,
        "order": 2,
        "field_schema": [
            {
                "key": "medical_certificate_file_id",
                "type": "file",
                "required": True,
                "label_vi": "Giấy chứng nhận y tế / Giấy khám bệnh",
                "label_en": "Medical certificate / Doctor's note",
            },
            {
                "key": "medical_facility",
                "type": "text",
                "required": False,
                "label_vi": "Cơ sở y tế khám chữa",
                "label_en": "Medical facility",
                "max_len": 200,
            },
        ],
    },
    {
        "code": "unpaid",
        "name_vi": "Nghỉ không lương",
        "name_en": "Unpaid Leave",
        "paid": False,
        "requires_attachment": False,
        "order": 3,
        "field_schema": [],
    },
    {
        "code": "personal",
        "name_vi": "Nghỉ việc riêng (hiếu, hỉ)",
        "name_en": "Personal Leave",
        "paid": True,
        "requires_attachment": False,
        "order": 4,
        "field_schema": [
            {
                "key": "personal_reason_type",
                "type": "select",
                "required": True,
                "label_vi": "Phân loại việc riêng",
                "label_en": "Personal leave category",
                "options": [
                    {"value": "marriage_self", "label_vi": "Kết hôn (bản thân)", "label_en": "Own marriage"},
                    {"value": "marriage_child", "label_vi": "Con kết hôn", "label_en": "Child's marriage"},
                    {"value": "bereavement", "label_vi": "Tang chế", "label_en": "Bereavement"},
                    {"value": "other_personal", "label_vi": "Việc riêng khác", "label_en": "Other personal matter"},
                ],
            },
        ],
    },
    {
        "code": "compensatory",
        "name_vi": "Nghỉ bù",
        "name_en": "Compensatory Leave",
        "paid": True,
        "requires_attachment": False,
        "order": 5,
        "field_schema": [
            {
                "key": "overtime_reference",
                "type": "text",
                "required": True,
                "label_vi": "Ngày / Đợt làm thêm giờ để nghỉ bù",
                "label_en": "Overtime date / reference",
                "max_len": 200,
            },
            {
                "key": "remaining_comp_days",
                "type": "number",
                "required": False,
                "label_vi": "Số ngày nghỉ bù hiện có",
                "label_en": "Remaining compensatory days",
                "min": 0,
                "max": 365,
            },
        ],
    },
    {
        "code": "maternity",
        "name_vi": "Nghỉ thai sản / Chế độ",
        "name_en": "Maternity / Paternity Leave",
        "paid": True,
        "requires_attachment": True,
        "order": 6,
        "field_schema": [
            {
                "key": "supporting_document_file_id",
                "type": "file",
                "required": True,
                "label_vi": "Hồ sơ liên quan (giấy khám thai / khai sinh)",
                "label_en": "Supporting document (medical / birth certificate)",
            },
            {
                "key": "due_or_birth_date",
                "type": "date",
                "required": False,
                "label_vi": "Ngày dự sinh / Ngày sinh",
                "label_en": "Expected due date / Birth date",
            },
        ],
    },
    {
        "code": "other",
        "name_vi": "Nghỉ khác",
        "name_en": "Other Leave",
        "paid": False,
        "requires_attachment": False,
        "order": 7,
        "field_schema": [
            {
                "key": "other_type_description",
                "type": "text",
                "required": True,
                "label_vi": "Mô tả loại nghỉ",
                "label_en": "Leave type description",
                "max_len": 200,
            },
            {
                "key": "supporting_file_id",
                "type": "file",
                "required": False,
                "label_vi": "Tài liệu đính kèm (nếu có)",
                "label_en": "Supporting attachment (optional)",
            },
        ],
    },
)


def seed_leave_types(db: Session, *, commit: bool = True) -> dict[str, list[str]]:
    """Nạp 7 loại nghỉ phép mặc định một cách idempotent khi khởi động ứng dụng."""
    existing = {lt.code for lt in db.scalars(select(LeaveType))}
    created: list[str] = []
    skipped: list[str] = []
    for item in BUILTIN_LEAVE_TYPES:
        code = item["code"]
        if code in existing:
            skipped.append(code)
            continue
        db.add(
            LeaveType(
                code=code,
                name_vi=item["name_vi"],
                name_en=item["name_en"],
                paid=bool(item["paid"]),
                requires_attachment=bool(item["requires_attachment"]),
                field_schema=list(item["field_schema"]),
                is_active=True,
                order=int(item["order"]),
            )
        )
        created.append(code)
    if commit:
        db.commit()
    else:
        db.flush()
    return {"created": created, "skipped": skipped}


def clean_text_value(raw: Any, *, multiline: bool = False) -> Optional[str]:
    """Chuẩn hóa chuỗi đầu vào; trả None nếu không phải str."""
    if not isinstance(raw, str):
        return None
    pat = _CTRL_MULTI_RE if multiline else _CTRL_SINGLE_RE
    return pat.sub(" ", raw).strip()


def parse_iso_date(raw: Any) -> Optional[date]:
    """Parse chuỗi ngày YYYY-MM-DD; trả None nếu sai định dạng hoặc không hợp lệ."""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not _ISO_DATE_RE.match(s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def calculate_working_days(start: date, end: date, holidays: Optional[set[date]] = None) -> int:
    """Đếm số ngày làm việc từ start đến end (bao gồm cả hai đầu), trừ T7/CN và ngày lễ."""
    if not isinstance(start, date) or not isinstance(end, date):
        raise ValueError("Ngày bắt đầu và ngày kết thúc phải hợp lệ")
    if start > end:
        raise ValueError("Ngày bắt đầu không được sau ngày kết thúc")
    span = (end - start).days + 1
    if span > MAX_LEAVE_SPAN_DAYS:
        raise ValueError(f"Khoảng thời gian nghỉ không được vượt quá {MAX_LEAVE_SPAN_DAYS} ngày")
    hol = holidays or set()
    days = 0
    cur = start
    step = timedelta(days=1)
    while cur <= end:
        if cur.weekday() < 5 and cur not in hol:
            days += 1
        cur += step
    return days


def load_holidays_in_range(db: Session, start: date, end: date) -> set[date]:
    """Lấy tập ngày lễ trong khoảng [start, end] từ bảng leave_holidays."""
    rows = db.scalars(
        select(LeaveHoliday.date).where(LeaveHoliday.date >= start, LeaveHoliday.date <= end)
    ).all()
    return set(rows)


def find_overlapping_leave_version(
    db: Session,
    *,
    employee_id: int,
    start: date,
    end: date,
    exclude_request_id: Optional[int] = None,
) -> Optional[tuple[LeaveRequest, LeaveRequestVersion]]:
    """Tìm đơn nghỉ phép active khác của cùng nhân viên bị trùng khoảng ngày [start, end].
    Bỏ qua version superseded/withdrawn/returned và đơn có task thất bại (rejected/failed).
    """
    q = (
        select(LeaveRequest, LeaveRequestVersion, Task.status)
        .join(LeaveRequestVersion, LeaveRequestVersion.request_id == LeaveRequest.id)
        .outerjoin(Task, Task.id == LeaveRequestVersion.task_id)
        .where(
            LeaveRequest.employee_id == employee_id,
            LeaveRequestVersion.state == "active",
            LeaveRequestVersion.start_date <= end,
            LeaveRequestVersion.end_date >= start,
        )
    )
    if exclude_request_id is not None:
        q = q.where(LeaveRequest.id != exclude_request_id)
    for req, ver, task_status in db.execute(q).all():
        if task_status == "failed":
            continue
        return req, ver
    return None


def _validate_owned_file(db: Session, *, employee_id: int, file_id: str, now: datetime) -> Optional[StoredFile]:
    try:
        uuid.UUID(file_id)
    except ValueError:
        return None
    f = db.get(StoredFile, file_id)
    if f is None or f.deleted_at is not None or f.owner_id != employee_id:
        return None
    if not f.is_workflow and f.expires_at <= now:
        return None
    return f


def _validate_schema_field(
    db: Session,
    *,
    spec: dict[str, Any],
    raw_val: Any,
    employee_id: int,
    now: datetime,
    errors: list[dict[str, str]],
) -> tuple[bool, Any]:
    """Validate một trường mở rộng theo schema; trả (ok_to_store, giá trị chuẩn hóa)."""
    key = spec["key"]
    ftype = spec.get("type", "text")
    required = bool(spec.get("required", False))
    label = spec.get("label_vi") or key
    field_name = f"extra_fields.{key}"

    if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
        if required:
            errors.append({"field": field_name, "code": "required", "message": f"Thiếu trường bắt buộc: {label}"})
        return False, None

    if ftype in ("text", "textarea"):
        cleaned = clean_text_value(raw_val, multiline=(ftype == "textarea"))
        if cleaned is None:
            errors.append({"field": field_name, "code": "invalid_type", "message": f"{label} phải là chuỗi ký tự"})
            return False, None
        max_len = int(spec.get("max_len") or (2000 if ftype == "textarea" else 200))
        if len(cleaned) > max_len:
            errors.append({"field": field_name, "code": "too_long", "message": f"{label} tối đa {max_len} ký tự"})
            return False, None
        return True, cleaned

    if ftype == "number":
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            errors.append({"field": field_name, "code": "invalid_type", "message": f"{label} phải là số"})
            return False, None
        num = float(raw_val)
        if not math.isfinite(num):
            errors.append({"field": field_name, "code": "invalid_value", "message": f"{label} không hợp lệ"})
            return False, None
        if "min" in spec and num < float(spec["min"]):
            errors.append({"field": field_name, "code": "out_of_range", "message": f"{label} phải >= {spec['min']}"})
            return False, None
        if "max" in spec and num > float(spec["max"]):
            errors.append({"field": field_name, "code": "out_of_range", "message": f"{label} phải <= {spec['max']}"})
            return False, None
        norm = int(raw_val) if isinstance(raw_val, int) else round(num, 4)
        return True, norm

    if ftype == "boolean":
        if not isinstance(raw_val, bool):
            errors.append({"field": field_name, "code": "invalid_type", "message": f"{label} phải là giá trị đúng/sai"})
            return False, None
        return True, raw_val

    if ftype == "select":
        if not isinstance(raw_val, str):
            errors.append({"field": field_name, "code": "invalid_type", "message": f"{label} phải là chuỗi lựa chọn"})
            return False, None
        val = raw_val.strip()
        allowed = {opt["value"] for opt in (spec.get("options") or [])}
        if val not in allowed:
            errors.append({"field": field_name, "code": "invalid_choice", "message": f"Giá trị không hợp lệ cho {label}"})
            return False, None
        return True, val

    if ftype == "date":
        parsed = parse_iso_date(raw_val)
        if parsed is None:
            errors.append({"field": field_name, "code": "invalid_date", "message": f"{label} phải đúng định dạng YYYY-MM-DD"})
            return False, None
        return True, parsed.isoformat()

    if ftype == "file":
        if not isinstance(raw_val, str):
            errors.append({"field": field_name, "code": "invalid_type", "message": f"{label} phải là mã file hợp lệ"})
            return False, None
        fid = raw_val.strip()
        f = _validate_owned_file(db, employee_id=employee_id, file_id=fid, now=now)
        if f is None:
            errors.append({"field": field_name, "code": "invalid_file", "message": f"{label}: không tìm thấy file đính kèm hợp lệ"})
            return False, None
        return True, f.id

    errors.append({"field": field_name, "code": "unsupported_type", "message": f"Kiểu trường không được hỗ trợ: {ftype}"})
    return False, None


def validate_leave_payload(
    db: Session,
    *,
    employee: User,
    payload: dict[str, Any],
    now: Optional[datetime] = None,
    exclude_request_id: Optional[int] = None,
    existing_attachments: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Kiểm tra toàn diện dữ liệu đơn nghỉ phép, tính working_days và chuẩn hóa form_data. Không ghi DB."""
    now_dt = now or utcnow()
    errors: list[dict[str, str]] = []

    raw_code = payload.get("leave_type_code")
    leave_type: Optional[LeaveType] = None
    if not isinstance(raw_code, str) or not raw_code.strip():
        errors.append({"field": "leave_type_code", "code": "required", "message": "Vui lòng chọn loại nghỉ phép"})
    else:
        code = raw_code.strip().lower()
        leave_type = db.scalar(select(LeaveType).where(LeaveType.code == code))
        if leave_type is None:
            errors.append({"field": "leave_type_code", "code": "not_found", "message": "Loại nghỉ phép không tồn tại"})
        elif not leave_type.is_active:
            errors.append({"field": "leave_type_code", "code": "inactive", "message": "Loại nghỉ phép hiện đang tạm ngưng sử dụng"})

    start_d = parse_iso_date(payload.get("start_date"))
    end_d = parse_iso_date(payload.get("end_date"))
    if start_d is None:
        errors.append({"field": "start_date", "code": "invalid_date", "message": "Ngày bắt đầu không hợp lệ (YYYY-MM-DD)"})
    if end_d is None:
        errors.append({"field": "end_date", "code": "invalid_date", "message": "Ngày kết thúc không hợp lệ (YYYY-MM-DD)"})

    working_days: Optional[int] = None
    if start_d is not None and end_d is not None:
        try:
            holidays = load_holidays_in_range(db, start_d, end_d)
            working_days = calculate_working_days(start_d, end_d, holidays)
        except ValueError as exc:
            errors.append({"field": "end_date", "code": "invalid_date_range", "message": str(exc)})
        else:
            conflict = find_overlapping_leave_version(
                db,
                employee_id=employee.id,
                start=start_d,
                end=end_d,
                exclude_request_id=exclude_request_id,
            )
            if conflict is not None:
                c_req, c_ver = conflict
                errors.append({
                    "field": "start_date",
                    "code": "date_overlap",
                    "message": (
                        f"Khoảng ngày bị trùng với đơn đang hoạt động {c_req.request_code} "
                        f"({c_ver.start_date.isoformat()} đến {c_ver.end_date.isoformat()})"
                    ),
                })

    reason = clean_text_value(payload.get("reason"), multiline=True)
    if reason is None:
        errors.append({"field": "reason", "code": "invalid_type", "message": "Lý do nghỉ phải là chuỗi ký tự"})
        reason = ""
    elif not reason:
        errors.append({"field": "reason", "code": "required", "message": "Vui lòng nhập lý do xin nghỉ"})
    elif len(reason) > 2000:
        errors.append({"field": "reason", "code": "too_long", "message": "Lý do xin nghỉ tối đa 2000 ký tự"})

    contact_info = clean_text_value(payload.get("contact_info"), multiline=False)
    if contact_info is None:
        errors.append({"field": "contact_info", "code": "invalid_type", "message": "Thông tin liên hệ phải là chuỗi ký tự"})
        contact_info = ""
    elif not contact_info:
        errors.append({"field": "contact_info", "code": "required", "message": "Vui lòng nhập thông tin liên hệ khi nghỉ"})
    elif len(contact_info) > 250:
        errors.append({"field": "contact_info", "code": "too_long", "message": "Thông tin liên hệ tối đa 250 ký tự"})

    raw_handover_uid = payload.get("handover_user_id")
    handover_uid: Optional[int] = None
    handover_user_display: Optional[str] = None
    if raw_handover_uid is not None:
        if isinstance(raw_handover_uid, bool) or not isinstance(raw_handover_uid, int) or raw_handover_uid <= 0:
            errors.append({"field": "handover_user_id", "code": "invalid_type", "message": "Người nhận bàn giao không hợp lệ"})
        elif raw_handover_uid == employee.id:
            errors.append({"field": "handover_user_id", "code": "self_handover", "message": "Người nhận bàn giao phải là người dùng khác"})
        else:
            hu = db.get(User, raw_handover_uid)
            if hu is None or not hu.is_active:
                errors.append({"field": "handover_user_id", "code": "inactive_or_missing", "message": "Người nhận bàn giao không tồn tại hoặc đã bị vô hiệu hóa"})
            else:
                handover_uid = hu.id
                handover_user_display = hu.display_name or hu.username

    raw_handover_name = payload.get("handover_name")
    handover_name = ""
    if raw_handover_name is not None:
        cleaned_hname = clean_text_value(raw_handover_name, multiline=False)
        if cleaned_hname is None:
            errors.append({"field": "handover_name", "code": "invalid_type", "message": "Tên người nhận bàn giao phải là chuỗi ký tự"})
        elif len(cleaned_hname) > 120:
            errors.append({"field": "handover_name", "code": "too_long", "message": "Tên người nhận bàn giao tối đa 120 ký tự"})
        else:
            handover_name = cleaned_hname

    raw_handover_notes = payload.get("handover_notes")
    handover_notes = ""
    if raw_handover_notes is not None:
        cleaned_hnotes = clean_text_value(raw_handover_notes, multiline=True)
        if cleaned_hnotes is None:
            errors.append({"field": "handover_notes", "code": "invalid_type", "message": "Nội dung bàn giao phải là chuỗi ký tự"})
        elif len(cleaned_hnotes) > 2000:
            errors.append({"field": "handover_notes", "code": "too_long", "message": "Nội dung bàn giao tối đa 2000 ký tự"})
        else:
            handover_notes = cleaned_hnotes

    commitment = payload.get("commitment_accepted")
    if commitment is not True:
        errors.append({"field": "commitment_accepted", "code": "required", "message": "Bạn cần tích chọn cam kết trước khi gửi đơn"})

    raw_extra = payload.get("extra_fields")
    if raw_extra is None:
        raw_extra = {}
    if not isinstance(raw_extra, dict):
        errors.append({"field": "extra_fields", "code": "invalid_type", "message": "extra_fields phải là đối tượng JSON"})
        raw_extra = {}

    normalized_extra: dict[str, Any] = {}
    attachments: list[dict[str, str]] = []
    seen_att_ids: set[str] = set()
    has_file_attachment = False
    if leave_type is not None:
        for spec in leave_type.field_schema or []:
            key = spec["key"]
            ok, norm_val = _validate_schema_field(
                db,
                spec=spec,
                raw_val=raw_extra.get(key),
                employee_id=employee.id,
                now=now_dt,
                errors=errors,
            )
            if ok:
                normalized_extra[key] = norm_val
                if spec.get("type") == "file":
                    has_file_attachment = True
                    f_row = db.get(StoredFile, norm_val)
                    if f_row is not None and f_row.id not in seen_att_ids:
                        seen_att_ids.add(f_row.id)
                        attachments.append({"key": key, "file_id": f_row.id, "file_name": f_row.original_name})

        if leave_type.requires_attachment and not has_file_attachment:
            has_file_err = any(e.get("code") in ("required", "invalid_file") for e in errors)
            if not has_file_err:
                errors.append({"field": "extra_fields", "code": "attachment_required", "message": "Loại nghỉ phép này bắt buộc phải có tài liệu đính kèm"})

    raw_att_ids = payload.get("attachment_file_ids")
    if "attachment_file_ids" in payload and raw_att_ids is not None:
        if not isinstance(raw_att_ids, list):
            errors.append({"field": "attachment_file_ids", "code": "invalid_type", "message": "attachment_file_ids phải là danh sách mã file"})
        else:
            for item_fid in raw_att_ids:
                if not isinstance(item_fid, str) or not item_fid.strip():
                    errors.append({"field": "attachment_file_ids", "code": "invalid_file", "message": "Mã file đính kèm không hợp lệ"})
                    continue
                fid = item_fid.strip()
                f_row = _validate_owned_file(db, employee_id=employee.id, file_id=fid, now=now_dt)
                if f_row is None:
                    errors.append({"field": "attachment_file_ids", "code": "invalid_file", "message": f"Không tìm thấy tệp đính kèm hợp lệ ({fid})"})
                    continue
                if f_row.id not in seen_att_ids:
                    seen_att_ids.add(f_row.id)
                    attachments.append({"key": "attachment", "file_id": f_row.id, "file_name": f_row.original_name})
    elif existing_attachments:
        for item in existing_attachments:
            if not isinstance(item, dict):
                continue
            if item.get("key") != "attachment":
                continue
            fid = str(item.get("file_id") or "").strip()
            if not fid or fid in seen_att_ids:
                continue
            f_row = _validate_owned_file(db, employee_id=employee.id, file_id=fid, now=now_dt)
            if f_row is not None:
                seen_att_ids.add(f_row.id)
                attachments.append({"key": "attachment", "file_id": f_row.id, "file_name": f_row.original_name})

    if len(attachments) > MAX_LEAVE_ATTACHMENTS_PER_REQUEST:
        errors.append({
            "field": "attachment_file_ids",
            "code": "max_attachments_exceeded",
            "message": f"Mỗi đơn nghỉ phép tối đa {MAX_LEAVE_ATTACHMENTS_PER_REQUEST} tài liệu đính kèm",
        })

    warnings: list[dict[str, str]] = []
    if start_d is not None and end_d is not None and working_days is not None:
        has_holidays = (
            db.scalar(
                select(LeaveHoliday.id)
                .where(
                    LeaveHoliday.date >= date(start_d.year, 1, 1),
                    LeaveHoliday.date <= date(end_d.year, 12, 31),
                )
                .limit(1)
            )
            is not None
        )
        if not has_holidays:
            warnings.append({
                "field": "start_date",
                "code": "holidays_not_configured",
                "message": "Chưa cấu hình ngày lễ cho năm đã chọn; số ngày làm việc chỉ trừ Thứ 7 và Chủ nhật",
            })
        if working_days == 0:
            warnings.append({
                "field": "end_date",
                "code": "zero_working_days",
                "message": "Khoảng thời gian đã chọn không có ngày làm việc nào (0 ngày công)",
            })
    if leave_type is not None and working_days is not None:
        if leave_type.code == "annual":
            rem_annual = normalized_extra.get("remaining_annual_days")
            if isinstance(rem_annual, (int, float)) and not isinstance(rem_annual, bool) and working_days > rem_annual:
                warnings.append({
                    "field": "remaining_annual_days",
                    "code": "exceeds_remaining_annual_days",
                    "message": (
                        f"Số ngày nghỉ làm việc ({working_days} ngày) vượt quá số phép năm còn lại "
                        f"({rem_annual} ngày). Đơn vẫn có thể gửi để xét duyệt."
                    ),
                })
        elif leave_type.code == "compensatory":
            rem_comp = normalized_extra.get("remaining_comp_days")
            if isinstance(rem_comp, (int, float)) and not isinstance(rem_comp, bool) and working_days > rem_comp:
                warnings.append({
                    "field": "remaining_comp_days",
                    "code": "exceeds_remaining_comp_days",
                    "message": (
                        f"Số ngày nghỉ làm việc ({working_days} ngày) vượt quá số ngày nghỉ bù hiện có "
                        f"({rem_comp} ngày). Đơn vẫn có thể gửi để xét duyệt."
                    ),
                })

    normalized_form = {
        "leave_type_code": leave_type.code if leave_type is not None else (raw_code if isinstance(raw_code, str) else ""),
        "start_date": start_d.isoformat() if start_d else None,
        "end_date": end_d.isoformat() if end_d else None,
        "working_days": working_days,
        "reason": reason,
        "contact_info": contact_info,
        "handover_user_id": handover_uid,
        "handover_name": handover_user_display or handover_name,
        "handover_notes": handover_notes,
        "commitment_accepted": commitment is True,
        "extra_fields": normalized_extra,
        "attachments": attachments,
    }

    return {
        "valid": len(errors) == 0,
        "leave_type": leave_type,
        "start_date": start_d,
        "end_date": end_d,
        "working_days": working_days,
        "form_data": normalized_form,
        "errors": errors,
        "warnings": warnings,
    }


def _year_advisory_lock_key(year: int) -> int:
    digest = hashlib.sha256(f"leave_request_code:{year}".encode("utf-8")).digest()
    val = int.from_bytes(digest[:8], "big", signed=False)
    return val & ((1 << 63) - 1)


def generate_request_code(db: Session, year: int) -> str:
    """Sinh mã đơn kế tiếp dạng LR-YYYY-NNNN tăng dần theo năm. Gọi bên trong transaction đã khóa."""
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _year_advisory_lock_key(year)})
    prefix = f"LR-{year}-"
    existing_codes = db.scalars(
        select(LeaveRequest.request_code).where(LeaveRequest.request_code.like(f"{prefix}%"))
    ).all()
    max_seq = 0
    for code in existing_codes:
        m = _CODE_RE.match(code or "")
        if m and int(m.group(1)) == year:
            seq = int(m.group(2))
            if seq > max_seq:
                max_seq = seq
    return f"LR-{year}-{max_seq + 1:04d}"


def create_leave_request_draft(
    db: Session,
    *,
    employee_id: int,
    payload: dict[str, Any],
    now: datetime,
    audit_ip: Optional[str] = None,
) -> tuple[LeaveRequest, LeaveRequestVersion]:
    """Tạo mới LeaveRequest + LeaveRequestVersion v1 ở trạng thái nháp (an toàn đồng thời)."""
    last_err: Optional[Exception] = None
    for _ in range(5):
        with LEAVE_WRITE_LOCK:
            db.commit()  # đóng snapshot đọc cũ (nếu có từ require_mfa) trước khi kiểm tra & ghi
            emp = db.get(User, employee_id)
            if emp is None or not emp.is_active:
                raise ValueError("Tài khoản không hoạt động")
            res = validate_leave_payload(db, employee=emp, payload=payload, now=now)
            if not res["valid"]:
                raise LeaveValidationError(res["errors"])
            leave_type: LeaveType = res["leave_type"]
            code = generate_request_code(db, now.year)
            req = LeaveRequest(
                request_code=code,
                employee_id=emp.id,
                leave_type_id=leave_type.id,
                current_version=1,
                status_cache=None,
                created_at=now,
            )
            db.add(req)
            db.flush()
            ver = LeaveRequestVersion(
                request_id=req.id,
                version_no=1,
                form_data=res["form_data"],
                start_date=res["start_date"],
                end_date=res["end_date"],
                working_days=int(res["working_days"]),
                task_id=None,
                document_id=None,
                state="active",
                supersedes_version=None,
                created_at=now,
            )
            db.add(ver)
            if audit_ip is not None:
                audit(
                    db,
                    audit_ip,
                    "leave_request_created",
                    user=emp,
                    detail=req.request_code,
                    commit=False,
                    metadata={
                        "request_id": req.id,
                        "request_code": req.request_code,
                        "version_no": ver.version_no,
                        "working_days": ver.working_days,
                    },
                )
            try:
                db.commit()
                db.refresh(req)
                db.refresh(ver)
                return req, ver
            except IntegrityError as exc:
                db.rollback()
                last_err = exc
    raise RuntimeError(f"Không thể sinh mã đơn nghỉ phép duy nhất sau nhiều lần thử: {last_err}")


class LeaveValidationError(Exception):
    """Lỗi kiểm tra nghiệp vụ khi tạo/cập nhật đơn nghỉ phép."""

    def __init__(self, errors: list[dict[str, str]]):
        self.errors = errors
        msg = errors[0]["message"] if errors else "Dữ liệu đơn nghỉ phép không hợp lệ"
        super().__init__(msg)


def leave_type_out(lt: LeaveType) -> dict[str, Any]:
    return {
        "id": lt.id,
        "code": lt.code,
        "name_vi": lt.name_vi,
        "name_en": lt.name_en,
        "paid": bool(lt.paid),
        "requires_attachment": bool(lt.requires_attachment),
        "field_schema": list(lt.field_schema or []),
        "is_active": bool(lt.is_active),
        "order": lt.order,
    }


def leave_version_out(v: LeaveRequestVersion) -> dict[str, Any]:
    return {
        "id": v.id,
        "version_no": v.version_no,
        "form_data": dict(v.form_data or {}),
        "start_date": v.start_date.isoformat(),
        "end_date": v.end_date.isoformat(),
        "working_days": v.working_days,
        "task_id": v.task_id,
        "document_id": v.document_id,
        "sign_slots": list(v.sign_slots) if v.sign_slots is not None else None,
        "state": v.state,
        "supersedes_version": v.supersedes_version,
        "created_at": v.created_at.isoformat(),
    }


def seed_leave_workflow(db: Session, *, commit: bool = True) -> dict[str, Any]:
    """Khởi tạo quy trình leave_v1 (3 bước sign, assign_mode=any) idempotent khi boot."""
    admin_u = db.scalar(
        select(User)
        .where(User.role == "admin", User.is_active.is_(True))
        .order_by(User.id.asc())
        .limit(1)
    )
    if admin_u is None:
        return {"created": False, "skipped": True, "workflow_id": None}

    existing = db.scalar(select(Workflow).where(Workflow.slug == LEAVE_WORKFLOW_SLUG))
    reason_specs = (
        (LEAVE_REASON_RETURN, "Trả lại để chỉnh sửa", 1),
        (LEAVE_REASON_REJECT, "Từ chối phê duyệt", 2),
    )

    if existing is not None:
        reasons = list(
            db.scalars(
                select(WorkflowFailureReason).where(WorkflowFailureReason.workflow_id == existing.id)
            ).all()
        )
        by_code = {r.code: r for r in reasons if r.code}
        changed = False
        for rcode, rlabel, rorder in reason_specs:
            if rcode in by_code:
                continue
            by_lbl = next((r for r in reasons if r.label == rlabel and not r.code), None)
            if by_lbl is not None:
                by_lbl.code = rcode
                changed = True
            else:
                db.add(WorkflowFailureReason(workflow_id=existing.id, code=rcode, label=rlabel, order=rorder))
                changed = True
        if changed:
            if commit:
                db.commit()
            else:
                db.flush()
        return {"created": False, "skipped": True, "workflow_id": existing.id}

    now = utcnow()
    wf = Workflow(
        name="Đơn xin nghỉ phép (v1)",
        slug=LEAVE_WORKFLOW_SLUG,
        category="Nhân sự",
        description="Quy trình chuẩn 3 bước ký nối tiếp cho Đơn xin nghỉ phép: Nhân viên ký xác nhận -> Văn phòng kiểm tra -> Lãnh đạo phê duyệt.",
        guide_html="<p>Quy trình chuẩn 3 bước ký nối tiếp cho Đơn xin nghỉ phép.</p>",
        visibility="followers_only",
        status="active",
        creator_id=admin_u.id,
        created_at=now,
    )
    db.add(wf)
    db.flush()

    db.add(WorkflowRole(workflow_id=wf.id, user_id=admin_u.id, role="admin"))

    stage_specs = (
        (1, "Nhân viên ký xác nhận", "<p>Người đề nghị ký xác nhận nội dung đơn xin nghỉ phép.</p>"),
        (2, "Văn phòng kiểm tra", "<p>Văn phòng kiểm tra thông tin ngày nghỉ và ký nháy xác nhận.</p>"),
        (3, "Lãnh đạo phê duyệt", "<p>Người có thẩm quyền ký phê duyệt hoặc từ chối đơn.</p>"),
    )
    for order_no, st_name, guide in stage_specs:
        db.add(
            Stage(
                workflow_id=wf.id,
                order=order_no,
                name=st_name,
                type="sign",
                sla_hours=None,
                guide_html=guide,
                assign_mode="any",
                is_active=True,
            )
        )

    for rcode, rlabel, rorder in reason_specs:
        db.add(WorkflowFailureReason(workflow_id=wf.id, code=rcode, label=rlabel, order=rorder))

    if commit:
        db.commit()
    else:
        db.flush()
    return {"created": True, "skipped": False, "workflow_id": wf.id}


def _derive_version_status(sess: Session, ver: Optional[LeaveRequestVersion]) -> str:
    """Suy ra trạng thái thực tế của một phiên bản đơn nghỉ phép từ state/task/stage/todo."""
    if ver is None:
        return "draft"
    if ver.state == "superseded":
        return "superseded"
    if ver.state == "withdrawn":
        return "withdrawn"
    if ver.state == "returned":
        return "returned"
    if ver.task_id is None:
        return "draft"
    task = sess.get(Task, ver.task_id)
    if task is None:
        return "draft"
    if task.status == "completed":
        return "approved"
    if task.status == "failed":
        if task.failure_reason_id is not None:
            fr = sess.get(WorkflowFailureReason, task.failure_reason_id)
            if fr is not None and fr.code == LEAVE_REASON_RETURN:
                return "returned"
            return "rejected"
        has_failed_todo = sess.scalar(
            select(Todo.id).where(Todo.task_id == task.id, Todo.status == "failed").limit(1)
        )
        return "rejected" if has_failed_todo is not None else "withdrawn"

    if task.current_stage_id is not None:
        stage = sess.get(Stage, task.current_stage_id)
        if stage is not None:
            if stage.order == 1:
                return "pending_employee_sign"
            if stage.order == 2:
                return "pending_office"
            if stage.order == 3:
                return "pending_approval"
    return "pending_employee_sign"


def derive_leave_status(request: LeaveRequest, db: Optional[Session] = None) -> str:
    """Suy ra trạng thái thực tế của đơn nghỉ phép từ version hiện tại (không dùng status_cache)."""
    sess = db or object_session(request)
    if sess is None:
        return "draft"
    ver = sess.scalar(
        select(LeaveRequestVersion).where(
            LeaveRequestVersion.request_id == request.id,
            LeaveRequestVersion.version_no == request.current_version,
        )
    )
    return _derive_version_status(sess, ver)


def current_leave_sign_slot(db: Session, request: LeaveRequest) -> Optional[dict[str, Any]]:
    """Trả về khung chữ ký cố định ứng với stage đang xử lý của đơn (hoặc None)."""
    ver = db.scalar(
        select(LeaveRequestVersion).where(
            LeaveRequestVersion.request_id == request.id,
            LeaveRequestVersion.version_no == request.current_version,
        )
    )
    if ver is None or ver.state != "active" or ver.task_id is None or not ver.sign_slots:
        return None
    task = db.get(Task, ver.task_id)
    if task is None or task.status != "processing" or task.current_stage_id is None:
        return None
    stage = db.get(Stage, task.current_stage_id)
    if stage is None:
        return None
    for slot in ver.sign_slots:
        if isinstance(slot, dict) and int(slot.get("stage_order") or 0) == int(stage.order):
            return dict(slot)
    return None


def get_leave_version_for_task(db: Session, task_id: Optional[int]) -> Optional[LeaveRequestVersion]:
    """Trả về LeaveRequestVersion gắn với task_id (hoặc None nếu task thuộc workflow thường)."""
    if task_id is None:
        return None
    return db.scalar(
        select(LeaveRequestVersion)
        .where(LeaveRequestVersion.task_id == task_id)
        .order_by(LeaveRequestVersion.id.desc())
        .limit(1)
    )


def enforce_leave_fail_rules(
    db: Session,
    task: Optional[Task],
    failure_reason_id: Optional[int],
) -> Optional[tuple[LeaveRequestVersion, str]]:
    """Ép quy tắc trả lại/từ chối cho task thuộc đơn nghỉ phép trên cả API riêng lẫn API chung (W6/W8)."""
    if task is None:
        return None
    ver = get_leave_version_for_task(db, task.id)
    if ver is None:
        return None
    if ver.state != "active" or task.status != "processing" or task.current_stage_id is None:
        raise HTTPException(409, "Phiên bản đơn nghỉ phép không còn ở trạng thái đang xử lý")
    stage = db.get(Stage, task.current_stage_id)
    if stage is None:
        raise HTTPException(409, "Không tìm thấy thông tin bước hiện tại của đơn nghỉ phép")

    if stage.order == 1:
        raise HTTPException(
            409,
            f"Bước 1 không cho phép từ chối/trả lại; nhân viên hãy dùng POST /api/leave/requests/{ver.request_id}/withdraw",
        )

    reason = (
        db.get(WorkflowFailureReason, failure_reason_id)
        if isinstance(failure_reason_id, int) and not isinstance(failure_reason_id, bool)
        else None
    )
    if reason is None or reason.workflow_id != task.workflow_id:
        if stage.order == 2:
            raise HTTPException(409, f"Bước 2 chỉ chấp nhận lý do trả lại ({LEAVE_REASON_RETURN})")
        if stage.order == 3:
            raise HTTPException(409, f"Bước 3 chỉ chấp nhận lý do từ chối ({LEAVE_REASON_REJECT})")
        raise HTTPException(409, "Lý do thất bại không hợp lệ cho đơn nghỉ phép")

    if stage.order == 2:
        if reason.code != LEAVE_REASON_RETURN:
            raise HTTPException(409, f"Bước 2 (Văn phòng kiểm tra) chỉ chấp nhận mã lý do '{LEAVE_REASON_RETURN}'")
        return ver, LEAVE_REASON_RETURN

    if stage.order == 3:
        if reason.code != LEAVE_REASON_REJECT:
            raise HTTPException(409, f"Bước 3 (Lãnh đạo phê duyệt) chỉ chấp nhận mã lý do '{LEAVE_REASON_REJECT}'")
        return ver, LEAVE_REASON_REJECT

    raise HTTPException(409, "Bước hiện tại của đơn nghỉ phép không hợp lệ")


def sync_leave_version_after_fail(
    db: Session,
    task: Optional[Task],
    failure_reason_id: Optional[int],
    *,
    actor: Optional[User] = None,
    ip: str = "",
    note: str = "",
) -> Optional[LeaveRequestVersion]:
    """Đồng bộ state của LeaveRequestVersion và ghi audit Leave sau khi fail_todo/reject_document thành công."""
    if task is None:
        return None
    ver = get_leave_version_for_task(db, task.id)
    if ver is None:
        return None
    req = db.get(LeaveRequest, ver.request_id)
    req_code = req.request_code if req is not None else ""
    reason = (
        db.get(WorkflowFailureReason, failure_reason_id)
        if isinstance(failure_reason_id, int) and not isinstance(failure_reason_id, bool)
        else None
    )
    if reason is not None and reason.code == LEAVE_REASON_RETURN:
        ver.state = "returned"
        audit(
            db,
            ip,
            "leave_request_returned",
            user=actor,
            task_id=task.id,
            document_id=task.document_id,
            workflow_id=task.workflow_id,
            detail=(note or req_code)[:500],
            metadata={
                "request_id": ver.request_id,
                "request_code": req_code,
                "version_no": ver.version_no,
                "reason": note,
                "failure_reason_id": reason.id,
                "failure_reason_code": reason.code,
            },
            commit=False,
        )
    elif reason is not None and reason.code == LEAVE_REASON_REJECT:
        audit(
            db,
            ip,
            "leave_request_rejected",
            user=actor,
            task_id=task.id,
            document_id=task.document_id,
            workflow_id=task.workflow_id,
            detail=(note or req_code)[:500],
            metadata={
                "request_id": ver.request_id,
                "request_code": req_code,
                "version_no": ver.version_no,
                "reason": note,
                "failure_reason_id": reason.id,
                "failure_reason_code": reason.code,
            },
            commit=False,
        )
    return ver


def enforce_leave_cancel_blocked(db: Session, task: Optional[Task]) -> None:
    """Chặn /api/tasks/{id}/cancel và /api/documents/{id}/cancel đối với task thuộc đơn nghỉ phép."""
    if task is None:
        return
    ver = get_leave_version_for_task(db, task.id)
    if ver is None:
        return
    raise HTTPException(
        409,
        f"Đơn xin nghỉ phép không hỗ trợ hủy trực tiếp qua API này; "
        f"vui lòng dùng POST /api/leave/requests/{ver.request_id}/withdraw",
    )


def apply_leave_sign_slot_override(db: Session, task: Optional[Task], body):
    """Nếu task thuộc một LeaveRequestVersion, ép page/box/reason theo sign_slots của stage hiện tại."""
    if task is None:
        return body
    ver = db.scalar(
        select(LeaveRequestVersion)
        .where(LeaveRequestVersion.task_id == task.id)
        .order_by(LeaveRequestVersion.id.desc())
        .limit(1)
    )
    if ver is None or task.status != "processing" or task.current_stage_id is None:
        return body
    if ver.state != "active":
        raise HTTPException(409, "Phiên bản đơn nghỉ phép không còn hiệu lực để ký")
    stage = db.get(Stage, task.current_stage_id)
    if stage is None:
        raise HTTPException(409, "Không tìm thấy thông tin bước ký hiện tại")
    slot = next(
        (
            s
            for s in (ver.sign_slots or [])
            if isinstance(s, dict) and int(s.get("stage_order") or 0) == int(stage.order)
        ),
        None,
    )
    if slot is None or not isinstance(slot.get("box"), list) or len(slot["box"]) != 4:
        raise HTTPException(409, "Thiếu tọa độ khung ký cố định cho bước hiện tại của đơn nghỉ phép")
    reason_vi = str(slot.get("reason_vi") or "").strip()
    reason_en = str(slot.get("reason_en") or "").strip()
    enforced_reason = f"{reason_vi} / {reason_en}".strip(" /")
    return body.model_copy(
        update={
            "page": int(slot["page"]),
            "box": [float(x) for x in slot["box"]],
            "reason": enforced_reason,
        }
    )


def can_view_leave_request(db: Session, req: LeaveRequest, user_id: int) -> bool:
    """Nhân viên xem đơn của mình; thành viên Node 02/03 chỉ thấy khi đơn đang hoặc đã đến lượt (có Todo)."""
    if req.employee_id == user_id:
        return True
    assigned = db.scalar(
        select(Todo.id)
        .join(LeaveRequestVersion, LeaveRequestVersion.task_id == Todo.task_id)
        .where(LeaveRequestVersion.request_id == req.id, Todo.assignee_id == user_id)
        .limit(1)
    )
    return assigned is not None


def visible_leave_requests_clause(user_id: int):
    """Mệnh đề lọc các LeaveRequest mà user_id được phép nhìn thấy (admin hệ thống cũng bị lọc)."""
    has_todo = (
        select(LeaveRequestVersion.id)
        .join(Todo, Todo.task_id == LeaveRequestVersion.task_id)
        .where(LeaveRequestVersion.request_id == LeaveRequest.id, Todo.assignee_id == user_id)
        .exists()
    )
    return (LeaveRequest.employee_id == user_id) | has_todo


def leave_requests_scope_clause(user_id: int, scope: Optional[str]):
    """Mệnh đề lọc theo scope: None (mặc định cũ), 'mine', 'inbox', 'history'."""
    if scope is None:
        return visible_leave_requests_clause(user_id)
    if scope == "mine":
        return LeaveRequest.employee_id == user_id
    if scope == "inbox":
        inbox_exists = (
            select(Todo.id)
            .join(LeaveRequestVersion, LeaveRequestVersion.task_id == Todo.task_id)
            .join(Task, Task.id == LeaveRequestVersion.task_id)
            .where(
                LeaveRequestVersion.request_id == LeaveRequest.id,
                LeaveRequestVersion.version_no == LeaveRequest.current_version,
                LeaveRequestVersion.state == "active",
                Task.status == "processing",
                Task.current_stage_id == Todo.stage_id,
                Todo.assignee_id == user_id,
                Todo.status == "doing",
            )
            .exists()
        )
        return inbox_exists
    if scope == "history":
        hist_exists = (
            select(Todo.id)
            .join(LeaveRequestVersion, LeaveRequestVersion.task_id == Todo.task_id)
            .where(
                LeaveRequestVersion.request_id == LeaveRequest.id,
                Todo.assignee_id == user_id,
                Todo.status.in_(("done", "failed")),
            )
            .exists()
        )
        return hist_exists
    raise HTTPException(400, "Tham số scope không hợp lệ (mine | inbox | history)")


def _check_user_signing_readiness(db: Session, st, user: Optional[User]) -> list[str]:
    """Trả danh sách thiếu sót khiến user chưa ký được (chưa onboarding, thiếu PIN, thiếu chứng thư)."""
    if user is None or not user.is_active:
        return ["tài khoản không hoạt động"]
    missing: list[str] = []
    needs_onb, _ = user_needs_onboarding(user, st)
    if needs_onb:
        missing.append("chưa hoàn tất kích hoạt/onboarding")
    if not user.signing_pin_hash:
        missing.append("chưa thiết lập mã PIN ký")
    has_cert = db.scalar(
        select(Certificate.id)
        .join(UserCertificate, UserCertificate.cert_id == Certificate.id)
        .where(UserCertificate.user_id == user.id, Certificate.active.is_(True))
        .limit(1)
    )
    if has_cert is None:
        missing.append("chưa có chứng thư ký hoạt động")
    return missing


def inspect_leave_workflow_readiness(db: Session, st) -> dict[str, Any]:
    """Kiểm tra trạng thái sẵn sàng của quy trình leave_v1 (3 bước sign + thành viên Node 02/03)."""
    wf = db.scalar(select(Workflow).where(Workflow.slug == LEAVE_WORKFLOW_SLUG))
    issues: list[str] = []
    if wf is None or wf.status != "active":
        issues.append("Quy trình nghỉ phép leave_v1 chưa sẵn sàng hoặc đang đóng")

    by_order: dict[int, Stage] = {}
    stage_details: list[dict[str, Any]] = []
    if wf is not None:
        stages = ordered_stages(db, wf.id)
        by_order = {int(s.order): s for s in stages}
        if not ({1, 2, 3} <= set(by_order.keys())) or any(by_order[o].type != "sign" for o in (1, 2, 3)):
            issues.append("Cấu hình quy trình leave_v1 không hợp lệ (phải có đủ 3 bước sign)")

        for stg in stages:
            members = list(
                db.scalars(
                    select(User)
                    .join(StageMember, StageMember.user_id == User.id)
                    .where(StageMember.stage_id == stg.id, User.is_active.is_(True))
                    .order_by(User.id.asc())
                ).all()
            )
            member_rows: list[dict[str, Any]] = []
            require_members = int(stg.order) in (2, 3)
            if require_members and not members:
                issues.append(
                    f"Bước '{stg.name}' chưa được gán thành viên xử lý. Vui lòng liên hệ quản trị viên."
                )
            for m in members:
                m_issues = _check_user_signing_readiness(db, st, m)
                if require_members and m_issues:
                    label = m.display_name or m.username
                    issues.append(
                        f"Bước '{stg.name}': thành viên {label} (@{m.username}) {', '.join(m_issues)}"
                    )
                member_rows.append(
                    {
                        "id": m.id,
                        "username": m.username,
                        "display_name": m.display_name,
                        "ready": len(m_issues) == 0,
                        "issues": m_issues,
                    }
                )
            stage_details.append(
                {
                    "id": stg.id,
                    "order": int(stg.order),
                    "name": stg.name,
                    "type": stg.type,
                    "assign_mode": stg.assign_mode,
                    "members_count": len(member_rows),
                    "members": member_rows,
                }
            )

    ready = len(issues) == 0
    return {
        "workflow": wf,
        "workflow_id": wf.id if wf is not None else None,
        "stages_by_order": by_order,
        "ready": ready,
        "issues": issues,
        "admin_status": {
            "workflow_id": wf.id if wf is not None else None,
            "slug": LEAVE_WORKFLOW_SLUG,
            "name": wf.name if wf is not None else "Đơn xin nghỉ phép (v1)",
            "exists": wf is not None,
            "status": wf.status if wf is not None else None,
            "ready": ready,
            "issues": list(issues),
            "stages": stage_details,
        },
    }


def get_leave_config(db: Session, st, user: User) -> dict[str, Any]:
    """Trả cấu hình phục vụ màn hình Đơn nghỉ phép: loại nghỉ, giới hạn tệp, ngày lễ, điều kiện nộp & quyền xử lý."""
    user_missing = _check_user_signing_readiness(db, st, user)
    user_ready = len(user_missing) == 0
    user_issues = [f"Tài khoản của bạn: {', '.join(user_missing)}"] if user_missing else []

    wf_info = inspect_leave_workflow_readiness(db, st)
    submit_blockers = user_issues + list(wf_info["issues"])
    can_submit = user_ready and wf_info["ready"]

    holidays_count = int(db.scalar(select(func.count()).select_from(LeaveHoliday)) or 0)
    holidays_configured = holidays_count > 0
    holidays_warning = (
        None
        if holidays_configured
        else "Chưa cấu hình ngày lễ; hệ thống chỉ trừ Thứ 7 và Chủ nhật khi tính ngày nghỉ."
    )

    leave_types = [
        leave_type_out(lt)
        for lt in db.scalars(
            select(LeaveType)
            .where(LeaveType.is_active == True)  # noqa: E712
            .order_by(LeaveType.order.asc(), LeaveType.id.asc())
        ).all()
    ]

    wf_id = wf_info["workflow_id"]
    is_current_handler = False
    if wf_id is not None:
        is_current_handler = (
            db.scalar(
                select(StageMember.stage_id)
                .join(Stage, Stage.id == StageMember.stage_id)
                .where(
                    Stage.workflow_id == wf_id,
                    Stage.order.in_((2, 3)),
                    Stage.is_active == True,  # noqa: E712
                    StageMember.user_id == user.id,
                )
                .limit(1)
            )
            is not None
        )
    has_handler_history = (
        db.scalar(
            select(Todo.id)
            .join(LeaveRequestVersion, LeaveRequestVersion.task_id == Todo.task_id)
            .join(Stage, Stage.id == Todo.stage_id)
            .where(
                Todo.assignee_id == user.id,
                Stage.order.in_((2, 3)),
            )
            .limit(1)
        )
        is not None
    )
    inbox_count = int(
        db.scalar(
            select(func.count())
            .select_from(LeaveRequest)
            .where(leave_requests_scope_clause(user.id, "inbox"))
        )
        or 0
    )
    is_handler = bool(is_current_handler or has_handler_history or inbox_count > 0)

    return {
        "leave_types": leave_types,
        "common_fields": COMMON_FIELDS_META,
        "attachment_limits": {
            "max_files": MAX_LEAVE_ATTACHMENTS_PER_REQUEST,
            "max_bytes": MAX_LEAVE_ATTACHMENT_BYTES,
            "allowed_extensions": sorted(ALLOWED_LEAVE_ATTACHMENT_EXTS),
        },
        "max_span_days": MAX_LEAVE_SPAN_DAYS,
        "holidays_configured": holidays_configured,
        "holidays_count": holidays_count,
        "holidays_warning": holidays_warning,
        "can_submit": can_submit,
        "user_ready": user_ready,
        "user_issues": user_issues,
        "workflow_ready": wf_info["ready"],
        "workflow_issues": list(wf_info["issues"]),
        "submit_blockers": submit_blockers,
        "is_handler": is_handler,
        "is_current_handler": is_current_handler,
        "inbox_count": inbox_count,
        "workflow_status": wf_info["admin_status"] if user.role == "admin" else None,
    }


def submit_leave_request(
    db: Session,
    st,
    *,
    request_id: int,
    employee_id: int,
    now: datetime,
    ip: str,
) -> tuple[LeaveRequest, list]:
    """Nộp đơn nghỉ phép từ trạng thái nháp vào quy trình leave_v1 trong một transaction nguyên tử."""
    with LEAVE_WRITE_LOCK:
        db.commit()  # đóng snapshot đọc trước khi kiểm tra trạng thái & nộp đơn
        req = db.get(LeaveRequest, request_id)
        if req is None or req.employee_id != employee_id:
            raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")

        ver = db.scalar(
            select(LeaveRequestVersion).where(
                LeaveRequestVersion.request_id == req.id,
                LeaveRequestVersion.version_no == req.current_version,
            )
        )
        if ver is None or ver.state != "active" or ver.task_id is not None or ver.document_id is not None:
            raise HTTPException(409, "Đơn không ở trạng thái nháp để nộp")

        prev_ver: Optional[LeaveRequestVersion] = None
        if ver.supersedes_version is not None:
            prev_ver = db.scalar(
                select(LeaveRequestVersion)
                .where(
                    LeaveRequestVersion.request_id == req.id,
                    LeaveRequestVersion.version_no == ver.supersedes_version,
                )
                .with_for_update()
            )
            if prev_ver is None or prev_ver.state != "returned":
                raise HTTPException(409, "Phiên bản trước đó không ở trạng thái 'trả lại' để nộp thay thế")

        emp = db.get(User, employee_id)
        if emp is None or not emp.is_active:
            raise HTTPException(401, "Tài khoản không hợp lệ")

        existing_att = list((ver.form_data or {}).get("attachments") or [])
        res = validate_leave_payload(
            db,
            employee=emp,
            payload=dict(ver.form_data or {}),
            now=now,
            exclude_request_id=req.id,
            existing_attachments=existing_att,
        )
        if not res["valid"]:
            raise LeaveValidationError(res["errors"])

        emp_issues = _check_user_signing_readiness(db, st, emp)
        if emp_issues:
            raise HTTPException(
                409,
                f"Bạn chưa thể nộp/ký đơn vì: {', '.join(emp_issues)}",
            )

        wf_info = inspect_leave_workflow_readiness(db, st)
        if not wf_info["ready"]:
            raise HTTPException(409, wf_info["issues"][0])
        wf = wf_info["workflow"]
        by_order = wf_info["stages_by_order"]

        lt: LeaveType = res["leave_type"]
        created_file_id: Optional[str] = None
        try:
            ver.form_data = res["form_data"]
            ver.start_date = res["start_date"]
            ver.end_date = res["end_date"]
            ver.working_days = int(res["working_days"])

            att_names: dict[str, str] = {}
            for att in res["form_data"].get("attachments") or []:
                if isinstance(att, dict) and att.get("file_id") and att.get("file_name"):
                    att_names[str(att["file_id"])] = str(att["file_name"])

            pdf_bytes, sign_slots = render_leave_pdf(
                req, ver, emp, lt, attachment_names=att_names
            )
            pdf_info = inspect_pdf(pdf_bytes, st.max_pages)

            st1 = by_order[1]
            if db.get(StageMember, (st1.id, emp.id)) is None:
                db.add(StageMember(stage_id=st1.id, user_id=emp.id))
            if db.get(WorkflowRole, (wf.id, emp.id, "creator")) is None:
                db.add(WorkflowRole(workflow_id=wf.id, user_id=emp.id, role="creator"))
            db.flush()

            stored = store_bytes(
                db,
                st,
                emp,
                pdf_bytes,
                kind="upload",
                name=f"{req.request_code}-v{ver.version_no}.pdf",
                pages=pdf_info["pages"],
                is_workflow=True,
                commit=False,
            )
            created_file_id = stored.id

            doc_title = f"{req.request_code} - {lt.name_vi} ({emp.display_name or emp.username})"[:255]
            doc = Document(
                id=str(uuid.uuid4()),
                title=doc_title,
                description="",
                status="in_progress",
                creator_id=emp.id,
                original_file_id=stored.id,
                current_file_id=stored.id,
                current_step_order=0,
                created_at=now,
                updated_at=now,
            )
            db.add(doc)
            db.flush()
            db.add(
                DocumentVersion(
                    document_id=doc.id,
                    version_no=0,
                    file_id=stored.id,
                    step_id=None,
                    created_by_id=emp.id,
                    note="Tài liệu gốc",
                    created_at=now,
                )
            )
            db.flush()

            task, email_jobs = create_task(
                db,
                st,
                wf,
                emp,
                title=doc_title,
                labels=["leave", lt.code, req.request_code],
                description_html="",
                custom_values={},
                follower_ids=[],
                now=now,
                ip=ip,
                assignee_ids=[emp.id],
                document_id=doc.id,
            )

            audit(
                db,
                ip,
                "doc_create",
                user=emp,
                document_id=doc.id,
                task_id=task.id,
                workflow_id=wf.id,
                file_id=stored.id,
                file_sha256=stored.sha256,
                detail=f"title={doc.title}",
                metadata={"source": "leave_submit", "request_code": req.request_code},
                commit=False,
            )
            audit(
                db,
                ip,
                "leave_request_submitted",
                user=emp,
                document_id=doc.id,
                task_id=task.id,
                workflow_id=wf.id,
                file_id=stored.id,
                file_sha256=stored.sha256,
                detail=req.request_code,
                metadata={
                    "request_id": req.id,
                    "request_code": req.request_code,
                    "version_no": ver.version_no,
                    "working_days": ver.working_days,
                    **({"supersedes_version": ver.supersedes_version} if ver.supersedes_version is not None else {}),
                },
                commit=False,
            )

            if prev_ver is not None:
                prev_ver.state = "superseded"
            ver.task_id = task.id
            ver.document_id = doc.id
            ver.sign_slots = sign_slots
            ver.state = "active"
            db.commit()
            db.refresh(req)
            return req, email_jobs
        except Exception:
            db.rollback()
            if created_file_id:
                remove_from_disk(st, created_file_id)
            raise


def withdraw_leave_request(
    db: Session,
    st,
    *,
    request_id: int,
    actor: User,
    reason: str,
    now: datetime,
    ip: str,
) -> tuple[LeaveRequest, list]:
    """Chủ đơn rút đơn khi đang ở Node 01 (chưa ký) hoặc Node 02 (Văn phòng chưa xử lý)."""
    req = db.get(LeaveRequest, request_id)
    if req is None or not can_view_leave_request(db, req, actor.id):
        raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")
    if req.employee_id != actor.id:
        raise HTTPException(403, "Chỉ chủ đơn mới được rút đơn xin nghỉ phép")

    pre_ver = db.scalar(
        select(LeaveRequestVersion).where(
            LeaveRequestVersion.request_id == req.id,
            LeaveRequestVersion.version_no == req.current_version,
        )
    )
    if pre_ver is None or pre_ver.task_id is None:
        raise HTTPException(409, "Đơn chưa được nộp vào quy trình; hãy hủy bản nháp nếu không sử dụng")

    cleaned_reason = clean_text_value(reason or "", multiline=False) or ""
    if len(cleaned_reason) > 500:
        raise HTTPException(400, "Lý do rút đơn tối đa 500 ký tự")

    with task_lock(pre_ver.task_id):
        db.commit()
        req_l = db.get(LeaveRequest, request_id)
        if req_l is None:
            raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")
        ver = db.scalar(
            select(LeaveRequestVersion)
            .where(
                LeaveRequestVersion.request_id == req_l.id,
                LeaveRequestVersion.version_no == req_l.current_version,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if ver is None or ver.state != "active" or ver.task_id is None:
            raise HTTPException(409, "Đơn không còn ở trạng thái đang xử lý để rút")
        task = db.scalar(
            select(Task).where(Task.id == ver.task_id).with_for_update().execution_options(populate_existing=True)
        )
        if task is None or task.archived_at is not None or task.status != "processing":
            raise HTTPException(409, "Đơn đã kết thúc, không thể rút")
        stage = db.get(Stage, task.current_stage_id) if task.current_stage_id else None
        if stage is None or stage.order not in (1, 2):
            raise HTTPException(
                409,
                "Không thể rút đơn khi đã chuyển sang bước phê duyệt (Node 03) hoặc đã kết thúc",
            )

        email_jobs = cancel_task(db, st, task, actor, cleaned_reason, now, ip)
        ver.state = "withdrawn"
        audit(
            db,
            ip,
            "leave_request_withdrawn",
            user=actor,
            task_id=task.id,
            document_id=ver.document_id,
            workflow_id=task.workflow_id,
            detail=(cleaned_reason or req_l.request_code)[:500],
            metadata={
                "request_id": req_l.id,
                "request_code": req_l.request_code,
                "version_no": ver.version_no,
                "stage_order": stage.order,
                "reason": cleaned_reason or None,
            },
            commit=False,
        )
        db.commit()
        db.refresh(req_l)
        return req_l, email_jobs


def resubmit_leave_request(
    db: Session,
    *,
    request_id: int,
    actor: User,
    now: datetime,
    ip: str,
) -> LeaveRequest:
    """Chủ đơn tạo phiên bản nháp mới (vN+1) từ phiên bản vừa bị trả lại ('returned')."""
    with LEAVE_WRITE_LOCK:
        db.commit()
        req = db.get(LeaveRequest, request_id)
        if req is None or not can_view_leave_request(db, req, actor.id):
            raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")
        if req.employee_id != actor.id:
            raise HTTPException(403, "Chỉ chủ đơn mới được tạo bản chỉnh sửa để nộp lại")

        cur_ver = db.scalar(
            select(LeaveRequestVersion)
            .where(
                LeaveRequestVersion.request_id == req.id,
                LeaveRequestVersion.version_no == req.current_version,
            )
            .with_for_update()
        )
        if cur_ver is None or cur_ver.state != "returned":
            raise HTTPException(409, "Chỉ tạo được bản nộp lại khi phiên bản hiện tại đang ở trạng thái 'returned'")

        new_ver_no = int(cur_ver.version_no) + 1
        dup = db.scalar(
            select(LeaveRequestVersion.id).where(
                LeaveRequestVersion.request_id == req.id,
                LeaveRequestVersion.version_no == new_ver_no,
            )
        )
        if dup is not None:
            raise HTTPException(409, "Đã tồn tại phiên bản mới cho đơn này")

        copied_form = copy.deepcopy(dict(cur_ver.form_data or {}))
        new_ver = LeaveRequestVersion(
            request_id=req.id,
            version_no=new_ver_no,
            form_data=copied_form,
            start_date=cur_ver.start_date,
            end_date=cur_ver.end_date,
            working_days=cur_ver.working_days,
            task_id=None,
            document_id=None,
            sign_slots=None,
            state="active",
            supersedes_version=cur_ver.version_no,
            created_at=now,
        )
        db.add(new_ver)
        req.current_version = new_ver_no
        audit(
            db,
            ip,
            "leave_request_resubmit_draft_created",
            user=actor,
            detail=req.request_code,
            commit=False,
            metadata={
                "request_id": req.id,
                "request_code": req.request_code,
                "version_no": new_ver_no,
                "supersedes_version": cur_ver.version_no,
            },
        )
        db.commit()
        db.refresh(req)
        return req


def cancel_leave_draft(
    db: Session,
    *,
    request_id: int,
    actor: User,
    ip: str,
) -> LeaveRequest:
    """Hủy bản nháp chưa nộp. Nếu là nháp v2+, khôi phục phiên bản trước đó (vẫn 'returned')."""
    with LEAVE_WRITE_LOCK:
        db.commit()
        req = db.get(LeaveRequest, request_id)
        if req is None or not can_view_leave_request(db, req, actor.id):
            raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")
        if req.employee_id != actor.id:
            raise HTTPException(403, "Chỉ chủ đơn mới được hủy bản nháp")

        cur_ver = db.scalar(
            select(LeaveRequestVersion)
            .where(
                LeaveRequestVersion.request_id == req.id,
                LeaveRequestVersion.version_no == req.current_version,
            )
            .with_for_update()
        )
        if (
            cur_ver is None
            or cur_ver.state != "active"
            or cur_ver.task_id is not None
            or cur_ver.document_id is not None
        ):
            raise HTTPException(409, "Phiên bản hiện tại không phải bản nháp chưa nộp")

        dropped_ver_no = cur_ver.version_no
        prev_no = cur_ver.supersedes_version
        if prev_no is not None:
            prev_ver = db.scalar(
                select(LeaveRequestVersion).where(
                    LeaveRequestVersion.request_id == req.id,
                    LeaveRequestVersion.version_no == prev_no,
                )
            )
            if prev_ver is None:
                raise HTTPException(409, "Không tìm thấy phiên bản gốc trước đó")
            prev_code = str((prev_ver.form_data or {}).get("leave_type_code") or "").strip().lower()
            if prev_code:
                prev_lt = db.scalar(select(LeaveType).where(LeaveType.code == prev_code))
                if prev_lt is not None:
                    req.leave_type_id = prev_lt.id
            db.delete(cur_ver)
            req.current_version = prev_ver.version_no
        else:
            cur_ver.state = "withdrawn"

        audit(
            db,
            ip,
            "leave_draft_cancelled",
            user=actor,
            detail=req.request_code,
            commit=False,
            metadata={
                "request_id": req.id,
                "request_code": req.request_code,
                "cancelled_version_no": dropped_ver_no,
                "reverted_to_version": prev_no,
            },
        )
        db.commit()
        db.refresh(req)
        return req


def remove_leave_draft_attachment(
    db: Session,
    *,
    request_id: int,
    file_id: str,
    actor: User,
    ip: str,
) -> LeaveRequest:
    """Gỡ một tệp đính kèm khỏi bản nháp hiện tại của đơn (trước khi nộp vào quy trình)."""
    with LEAVE_WRITE_LOCK:
        db.commit()
        req = db.get(LeaveRequest, request_id)
        if req is None or req.employee_id != actor.id:
            raise HTTPException(404, "Không tìm thấy đơn xin nghỉ phép")

        cur_ver = db.scalar(
            select(LeaveRequestVersion)
            .where(
                LeaveRequestVersion.request_id == req.id,
                LeaveRequestVersion.version_no == req.current_version,
            )
            .with_for_update()
        )
        if (
            cur_ver is None
            or cur_ver.state != "active"
            or cur_ver.task_id is not None
            or cur_ver.document_id is not None
        ):
            raise HTTPException(409, "Chỉ được gỡ tệp đính kèm khi đơn đang ở trạng thái nháp")

        form = copy.deepcopy(dict(cur_ver.form_data or {}))
        atts = [a for a in (form.get("attachments") or []) if isinstance(a, dict)]
        extra = dict(form.get("extra_fields") or {})

        new_atts = [a for a in atts if str(a.get("file_id") or "").strip() != file_id]
        cleared_keys: list[str] = []
        for k, v in list(extra.items()):
            if isinstance(v, str) and v.strip() == file_id:
                extra.pop(k, None)
                cleared_keys.append(k)

        if len(new_atts) == len(atts) and not cleared_keys:
            raise HTTPException(404, "Không tìm thấy tệp đính kèm trong bản nháp")

        form["attachments"] = new_atts
        form["extra_fields"] = extra
        cur_ver.form_data = form
        audit(
            db,
            ip,
            "leave_attachment_removed",
            user=actor,
            file_id=file_id,
            detail=req.request_code,
            metadata={
                "request_id": req.id,
                "request_code": req.request_code,
                "version_no": cur_ver.version_no,
                "cleared_fields": cleared_keys,
            },
            commit=False,
        )
        db.commit()
        db.refresh(req)
        return req


def prepare_leave_attachment_pdf(st, filename: str, raw_data: bytes) -> tuple[bytes, dict[str, Any], str]:
    """Kiểm tra tệp đính kèm (.jpg/.jpeg/.png/.pdf, <=10MB), xoay EXIF + gỡ EXIF + thu nhỏ <=2000px thành PDF 1 trang."""
    name = display_name(filename or "")
    ext = file_ext(name)
    if ext not in ALLOWED_LEAVE_ATTACHMENT_EXTS:
        raise HTTPException(415, "Tệp đính kèm chỉ hỗ trợ .jpg, .jpeg, .png, .pdf")
    if not raw_data:
        raise HTTPException(400, "Tệp đính kèm rỗng")
    if len(raw_data) > MAX_LEAVE_ATTACHMENT_BYTES:
        raise HTTPException(413, "Tệp đính kèm vượt quá giới hạn 10MB")

    stem = name.rsplit(".", 1)[0] or "attachment"
    if ext == ".pdf":
        inspect_pdf(raw_data, st.max_pages)
        pdf_bytes = normalize_pdf_if_hybrid(raw_data)
        info = inspect_pdf(pdf_bytes, st.max_pages)
        return pdf_bytes, info, f"{stem}.pdf"

    if ext in (".jpg", ".jpeg"):
        if not raw_data.startswith(b"\xff\xd8\xff"):
            raise HTTPException(400, "Nội dung tệp không phải ảnh JPEG hợp lệ (sai magic bytes)")
        expected_fmt = "JPEG"
    else:
        if not raw_data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise HTTPException(400, "Nội dung tệp không phải ảnh PNG hợp lệ (sai magic bytes)")
        expected_fmt = "PNG"

    try:
        im = Image.open(io.BytesIO(raw_data))
        if (im.format or "").upper() != expected_fmt:
            raise HTTPException(400, f"Định dạng ảnh thực tế không khớp phần mở rộng {ext}")
        im.load()
        w0, h0 = im.size
        if w0 < 1 or h0 < 1 or w0 * h0 > 60_000_000:
            raise HTTPException(400, "Kích thước ảnh không hợp lệ")
        transposed = ImageOps.exif_transpose(im)
        if transposed.mode in ("RGBA", "LA") or (
            transposed.mode == "P" and "transparency" in transposed.info
        ):
            rgba = transposed.convert("RGBA")
            clean_im = Image.new("RGB", rgba.size, (255, 255, 255))
            clean_im.paste(rgba, mask=rgba.split()[3])
        elif transposed.mode != "RGB":
            converted = transposed.convert("RGB")
            clean_im = Image.new("RGB", converted.size)
            clean_im.paste(converted)
        else:
            # Dựng ảnh mới hoàn toàn từ pixel để loại bỏ 100% metadata/EXIF/XMP/Comment
            clean_im = Image.new("RGB", transposed.size)
            clean_im.paste(transposed)

        if max(clean_im.size) > MAX_LEAVE_IMAGE_LONG_EDGE:
            clean_im.thumbnail(
                (MAX_LEAVE_IMAGE_LONG_EDGE, MAX_LEAVE_IMAGE_LONG_EDGE),
                Image.Resampling.LANCZOS,
            )
        pdf_buf = io.BytesIO()
        clean_im.save(pdf_buf, format="PDF", resolution=72.0)
        pdf_bytes = pdf_buf.getvalue()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, "Ảnh đính kèm bị hỏng hoặc không đọc được")

    info = inspect_pdf(pdf_bytes, st.max_pages)
    return pdf_bytes, info, f"{stem}.pdf"


def compute_leave_permissions(
    db: Session,
    req: LeaveRequest,
    viewer_id: Optional[int],
    *,
    cur_ver: Optional[LeaveRequestVersion] = None,
) -> dict[str, bool]:
    """Tính chính xác phía server các hành động được phép cho viewer trên đơn nghỉ phép."""
    perms = {
        "can_sign": False,
        "can_return": False,
        "can_reject": False,
        "can_withdraw": False,
        "can_resubmit": False,
        "can_edit_draft": False,
    }
    if viewer_id is None:
        return perms
    ver = cur_ver
    if ver is None:
        ver = db.scalar(
            select(LeaveRequestVersion).where(
                LeaveRequestVersion.request_id == req.id,
                LeaveRequestVersion.version_no == req.current_version,
            )
        )
    if ver is None:
        return perms

    is_owner = req.employee_id == viewer_id
    if is_owner and ver.state == "returned":
        perms["can_resubmit"] = True
        return perms

    if ver.state != "active":
        return perms

    if ver.task_id is None:
        if is_owner:
            perms["can_edit_draft"] = True
        return perms

    task = db.get(Task, ver.task_id)
    if task is None or task.archived_at is not None or task.status != "processing" or task.current_stage_id is None:
        return perms

    stage = db.get(Stage, task.current_stage_id)
    if stage is None:
        return perms

    if is_owner and stage.order in (1, 2):
        perms["can_withdraw"] = True

    my_doing = db.scalar(
        select(Todo.id)
        .join(StageMember, (StageMember.stage_id == Todo.stage_id) & (StageMember.user_id == Todo.assignee_id))
        .where(
            Todo.task_id == task.id,
            Todo.stage_id == stage.id,
            Todo.assignee_id == viewer_id,
            Todo.status == "doing",
        )
        .limit(1)
    )
    if my_doing is not None and stage.type == "sign":
        perms["can_sign"] = True
        if stage.order == 2:
            perms["can_return"] = True
        elif stage.order == 3:
            perms["can_reject"] = True

    return perms


def _version_actor_brief(u: Optional[User], fallback_id: Optional[int]) -> Optional[dict[str, Any]]:
    if u is None:
        return {"id": fallback_id, "username": "", "display_name": ""} if fallback_id is not None else None
    return {
        "id": u.id,
        "username": u.username,
        "display_name": u.display_name,
        "job_title": getattr(u, "job_title", "") or "",
        "department": getattr(u, "department", "") or "",
    }


def _enrich_versions_list(db: Session, versions: list[LeaveRequestVersion]) -> list[dict[str, Any]]:
    task_ids = [v.task_id for v in versions if v.task_id is not None]
    tasks = {t.id: t for t in db.scalars(select(Task).where(Task.id.in_(task_ids))).all()} if task_ids else {}

    reason_ids = {t.failure_reason_id for t in tasks.values() if t.failure_reason_id is not None}
    reasons = (
        {r.id: r for r in db.scalars(select(WorkflowFailureReason).where(WorkflowFailureReason.id.in_(reason_ids))).all()}
        if reason_ids
        else {}
    )

    failed_todos_by_task: dict[int, Todo] = {}
    if task_ids:
        for td in db.scalars(
            select(Todo).where(Todo.task_id.in_(task_ids), Todo.status == "failed").order_by(Todo.id.desc())
        ).all():
            failed_todos_by_task.setdefault(td.task_id, td)

    cancel_audits_by_task: dict[int, AuditLog] = {}
    if task_ids:
        for a in db.scalars(
            select(AuditLog)
            .where(AuditLog.task_id.in_(task_ids), AuditLog.action.in_(("task_cancelled", "leave_request_withdrawn")))
            .order_by(AuditLog.id.desc())
        ).all():
            if a.task_id is not None:
                cancel_audits_by_task.setdefault(a.task_id, a)

    uids: set[int] = set()
    for td in failed_todos_by_task.values():
        uids.add(td.assignee_id)
    for a in cancel_audits_by_task.values():
        if a.user_id is not None:
            uids.add(a.user_id)
    users = {u.id: u for u in db.scalars(select(User).where(User.id.in_(uids))).all()} if uids else {}

    out: list[dict[str, Any]] = []
    for v in versions:
        d = leave_version_out(v)
        d["status"] = _derive_version_status(db, v)
        d["has_pdf"] = v.document_id is not None
        d["attachments"] = list((v.form_data or {}).get("attachments") or [])
        d["failure_reason_code"] = None
        d["failure_reason_label"] = None
        d["return_reason"] = None
        d["returned_by"] = None
        d["returned_at"] = None
        d["reject_reason"] = None
        d["rejected_by"] = None
        d["rejected_at"] = None
        d["withdraw_reason"] = None
        d["withdrawn_at"] = None

        t = tasks.get(v.task_id) if v.task_id is not None else None
        if t is not None and t.status == "failed":
            fr = reasons.get(t.failure_reason_id) if t.failure_reason_id is not None else None
            ftd = failed_todos_by_task.get(t.id)
            if fr is not None:
                d["failure_reason_code"] = fr.code
                d["failure_reason_label"] = fr.label
                actor_brief = (
                    _version_actor_brief(users.get(ftd.assignee_id), ftd.assignee_id) if ftd is not None else None
                )
                ts_iso = (
                    ftd.completed_at.isoformat()
                    if ftd is not None and ftd.completed_at is not None
                    else t.updated_at.isoformat()
                )
                reason_txt = (ftd.result if ftd is not None and ftd.result else None) or fr.label
                if fr.code == LEAVE_REASON_RETURN:
                    d["return_reason"] = reason_txt
                    d["returned_by"] = actor_brief
                    d["returned_at"] = ts_iso
                elif fr.code == LEAVE_REASON_REJECT:
                    d["reject_reason"] = reason_txt
                    d["rejected_by"] = actor_brief
                    d["rejected_at"] = ts_iso
            elif v.state == "withdrawn":
                ca = cancel_audits_by_task.get(t.id)
                wd_reason = None
                if ca is not None and ca.metadata_json:
                    try:
                        wd_reason = json.loads(ca.metadata_json).get("reason")
                    except ValueError:
                        wd_reason = ca.detail
                d["withdraw_reason"] = wd_reason
                d["withdrawn_at"] = (ca.ts.isoformat() if ca is not None else t.updated_at.isoformat())
        out.append(d)
    return out


def leave_request_summary(
    req: LeaveRequest,
    lt: Optional[LeaveType],
    ver: Optional[LeaveRequestVersion],
    *,
    db: Optional[Session] = None,
    derived_status: Optional[str] = None,
    sign_slot: Optional[dict[str, Any]] = None,
    viewer_id: Optional[int] = None,
    employee: Optional[User] = None,
    updated_at: Optional[datetime] = None,
) -> dict[str, Any]:
    status_val = derived_status if derived_status is not None else derive_leave_status(req, db)
    updated_dt = updated_at or (ver.created_at if ver is not None else req.created_at)
    out = {
        "id": req.id,
        "request_code": req.request_code,
        "employee_id": req.employee_id,
        "leave_type_id": req.leave_type_id,
        "leave_type": leave_type_out(lt) if lt else None,
        "current_version": req.current_version,
        "status": status_val,
        "status_cache": req.status_cache,
        "created_at": req.created_at.isoformat(),
        "updated_at": updated_dt.isoformat(),
        "active_version": leave_version_out(ver) if ver else None,
        "current_sign_slot": sign_slot,
    }
    if employee is not None:
        out["employee"] = _version_actor_brief(employee, req.employee_id)
    if db is not None and viewer_id is not None:
        perms = compute_leave_permissions(db, req, viewer_id, cur_ver=ver)
        out["permissions"] = perms
        out.update(
            {
                "can_sign": perms["can_sign"],
                "can_return": perms["can_return"],
                "can_reject": perms["can_reject"],
                "can_withdraw": perms["can_withdraw"],
                "can_resubmit": perms["can_resubmit"],
            }
        )
    return out


def leave_request_detail(
    db: Session,
    req: LeaveRequest,
    *,
    viewer_id: Optional[int] = None,
) -> dict[str, Any]:
    lt = db.get(LeaveType, req.leave_type_id)
    emp = db.get(User, req.employee_id)
    versions = list(
        db.scalars(
            select(LeaveRequestVersion)
            .where(LeaveRequestVersion.request_id == req.id)
            .order_by(LeaveRequestVersion.version_no.asc())
        ).all()
    )
    cur_ver = next((v for v in versions if v.version_no == req.current_version), None)
    cur_task = db.get(Task, cur_ver.task_id) if cur_ver is not None and cur_ver.task_id is not None else None
    status_val = derive_leave_status(req, db)
    slot = current_leave_sign_slot(db, req)
    out = leave_request_summary(
        req,
        lt,
        cur_ver,
        db=db,
        derived_status=status_val,
        sign_slot=slot,
        viewer_id=viewer_id,
        employee=emp,
        updated_at=cur_task.updated_at if cur_task is not None else None,
    )
    if "employee" not in out:
        out["employee"] = _version_actor_brief(emp, req.employee_id)
    out["versions"] = _enrich_versions_list(db, versions)
    return out


def leave_request_timeline(db: Session, req: LeaveRequest) -> dict[str, Any]:
    """Gộp toàn bộ các phiên bản và sự kiện audit của đơn nghỉ phép theo thứ tự thời gian."""
    versions = list(
        db.scalars(
            select(LeaveRequestVersion)
            .where(LeaveRequestVersion.request_id == req.id)
            .order_by(LeaveRequestVersion.version_no.asc())
        ).all()
    )
    enriched_versions = _enrich_versions_list(db, versions)
    task_to_ver = {v.task_id: v.version_no for v in versions if v.task_id is not None}
    doc_to_ver = {v.document_id: v.version_no for v in versions if v.document_id is not None}

    leave_actions = (
        "leave_request_created",
        "leave_request_updated",
        "leave_request_submitted",
        "leave_request_returned",
        "leave_request_rejected",
        "leave_request_withdrawn",
        "leave_request_resubmit_draft_created",
        "leave_draft_cancelled",
        "leave_attachment_uploaded",
        "leave_attachment_removed",
    )
    cond = AuditLog.action.in_(leave_actions)
    if task_to_ver:
        cond = cond | AuditLog.task_id.in_(list(task_to_ver.keys()))
    if doc_to_ver:
        cond = cond | AuditLog.document_id.in_(list(doc_to_ver.keys()))

    candidates = list(db.scalars(select(AuditLog).where(cond).order_by(AuditLog.ts.asc(), AuditLog.id.asc())).all())
    events: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    for a in candidates:
        if a.id in seen_ids:
            continue
        ev = audit_event_out(a)
        meta = ev.get("metadata") or {}
        in_task = a.task_id is not None and a.task_id in task_to_ver
        in_doc = a.document_id is not None and a.document_id in doc_to_ver
        in_req_meta = isinstance(meta, dict) and meta.get("request_id") == req.id
        in_req_code = a.action in leave_actions and a.detail == req.request_code
        if not (in_task or in_doc or in_req_meta or in_req_code):
            continue
        seen_ids.add(a.id)
        ver_no = (
            task_to_ver.get(a.task_id)
            or doc_to_ver.get(a.document_id)
            or (meta.get("version_no") if isinstance(meta, dict) else None)
            or (meta.get("cancelled_version_no") if isinstance(meta, dict) else None)
        )
        ev["version_no"] = ver_no
        ev["task_id"] = a.task_id
        ev["document_id"] = a.document_id
        events.append(ev)

    return {
        "request_id": req.id,
        "request_code": req.request_code,
        "status": derive_leave_status(req, db),
        "current_version": req.current_version,
        "versions": enriched_versions,
        "events": events,
    }
