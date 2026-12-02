"""Kiểm thử LV1 — Domain Đơn xin nghỉ phép (SQLite cục bộ, không phụ thuộc worker/LibreOffice/pyHanko)."""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, inspect, select

from conftest import build_env


def _make_stored_file(db, owner_id: int, now: datetime) -> str:
    from app.models import StoredFile

    fid = str(uuid.uuid4())
    db.add(
        StoredFile(
            id=fid,
            owner_id=owner_id,
            original_name="chung_tu.pdf",
            kind="upload",
            sha256="a" * 64,
            size=1024,
            pages=1,
            parent_id=None,
            is_workflow=False,
            created_at=now,
            expires_at=now + timedelta(days=30),
        )
    )
    db.flush()
    return fid


def _base_payload(handover_uid: int | None = None, **overrides) -> dict:
    data = {
        "leave_type_code": "unpaid",
        "start_date": "2026-12-07",
        "end_date": "2026-12-08",
        "reason": "Giải quyết việc cá nhân theo kế hoạch",
        "contact_info": "0909000111",
        "handover_user_id": handover_uid,
        "handover_name": "" if handover_uid else "Bộ phận trực ca",
        "handover_notes": "Đã bàn giao đầu việc đang theo dõi",
        "commitment_accepted": True,
        "extra_fields": {},
    }
    data.update(overrides)
    return data


def test_working_days_calculation():
    from app.leave import calculate_working_days

    # Một ngày đơn lẻ trong tuần (Thứ 2) và cuối tuần (Thứ 7)
    assert calculate_working_days(date(2026, 12, 7), date(2026, 12, 7)) == 1
    assert calculate_working_days(date(2026, 12, 5), date(2026, 12, 5)) == 0
    assert calculate_working_days(date(2026, 12, 6), date(2026, 12, 6)) == 0

    # Qua cuối tuần: T5 03/12 .. T3 08/12 -> trừ T7 05/12 & CN 06/12 -> 4 ngày
    assert calculate_working_days(date(2026, 12, 3), date(2026, 12, 8)) == 4

    # Qua ngày lễ giả lập (T6 04/12 là ngày lễ, CN 06/12 trùng cuối tuần không bị trừ hai lần)
    holidays = {date(2026, 12, 4), date(2026, 12, 6)}
    assert calculate_working_days(date(2026, 12, 3), date(2026, 12, 8), holidays) == 3

    # start > end bị từ chối
    with pytest.raises(ValueError):
        calculate_working_days(date(2026, 12, 8), date(2026, 12, 7))

    # Đúng 60 ngày dương lịch được phép, > 60 ngày (61 ngày) bị từ chối
    start_60 = date(2026, 1, 1)
    assert calculate_working_days(start_60, start_60 + timedelta(days=59)) > 0
    with pytest.raises(ValueError):
        calculate_working_days(start_60, start_60 + timedelta(days=60))


def test_leave_seed_and_migrate_db_idempotent(tmp_path):
    from app.leave import seed_leave_types
    from app.models import LeaveType, init_db, make_engine, make_session_factory, migrate_db

    db_path = tmp_path / "leave_mig.db"
    eng = make_engine("sqlite:///" + str(db_path).replace("\\", "/"))
    init_db(eng)
    migrate_db(eng)  # gọi lần 2 phải hoàn toàn idempotent

    tables = set(inspect(eng).get_table_names())
    assert {"leave_types", "leave_requests", "leave_request_versions", "leave_holidays"} <= tables

    sf = make_session_factory(eng)
    db = sf()
    try:
        r1 = seed_leave_types(db, commit=True)
        assert set(r1["created"]) == {"annual", "sick", "unpaid", "personal", "compensatory", "maternity", "other"}
        assert r1["skipped"] == []

        r2 = seed_leave_types(db, commit=True)
        assert r2["created"] == []
        assert len(r2["skipped"]) == 7
        assert len(db.scalars(select(LeaveType)).all()) == 7
    finally:
        db.close()
    eng.dispose()


def test_leave_validate_all_7_types_and_common_fields(tmp_path):
    from app.models import LeaveRequest, LeaveRequestVersion, LeaveType, Task, User, Workflow

    env = build_env(tmp_path, with_services=False, leave_rate=(1000, 60))
    u1 = env.make_user("lv_emp1")
    u2 = env.make_user("lv_handover")
    u_off = env.make_user("lv_inactive")

    # GET /api/leave/types trả 7 loại + common_fields song ngữ
    r_types = u1.get("/api/leave/types")
    assert r_types.status_code == 200, r_types.text
    body_types = r_types.json()
    codes = [it["code"] for it in body_types["items"]]
    assert codes == ["annual", "sick", "unpaid", "personal", "compensatory", "maternity", "other"]
    for it in body_types["items"]:
        assert it["name_vi"] and it["name_en"]
        for fs in it["field_schema"]:
            assert fs["label_vi"] and fs["label_en"]
            assert fs["key"] not in {"start_date", "end_date", "reason", "contact_info", "commitment_accepted"}

    now = datetime.fromtimestamp(env.clock.t, tz=timezone.utc).replace(tzinfo=None)
    db = env.app.state.session_factory()
    try:
        f_u1 = _make_stored_file(db, u1.uid, now)
        f_u2 = _make_stored_file(db, u2.uid, now)
        row_off = db.get(User, u_off.uid)
        row_off.is_active = False
        db.commit()
    finally:
        db.close()

    # Hợp lệ cho cả 7 loại
    valid_cases = [
        ("annual", {"remaining_annual_days": 8}),
        ("sick", {"medical_certificate_file_id": f_u1, "medical_facility": "BV Đại học Y Dược"}),
        ("unpaid", {}),
        ("personal", {"personal_reason_type": "marriage_self"}),
        ("compensatory", {"overtime_reference": "OT T7 ngày 2026-11-28", "remaining_comp_days": 2}),
        ("maternity", {"supporting_document_file_id": f_u1, "due_or_birth_date": "2027-02-15"}),
        ("other", {"other_type_description": "Tham gia hội thao công ty"}),
    ]
    for code, extra in valid_cases:
        rp = u1.post("/api/leave/requests/preview", json=_base_payload(u2.uid, leave_type_code=code, extra_fields=extra))
        assert rp.status_code == 200, f"{code}: {rp.text}"
        assert rp.json()["valid"] is True, f"{code}: {rp.json()}"

    # Kiểm tra các lỗi validation theo loại và trường chung
    invalid_cases = [
        # Loại nghỉ không tồn tại
        (_base_payload(u2.uid, leave_type_code="nonexistent"), "not_found"),
        # annual sai kiểu (string hoặc bool) / thiếu trường bắt buộc
        (_base_payload(u2.uid, leave_type_code="annual", extra_fields={"remaining_annual_days": "8"}), "invalid_type"),
        (_base_payload(u2.uid, leave_type_code="annual", extra_fields={"remaining_annual_days": True}), "invalid_type"),
        (_base_payload(u2.uid, leave_type_code="annual", extra_fields={}), "required"),
        # sick thiếu giấy y tế hoặc dùng file của người khác
        (_base_payload(u2.uid, leave_type_code="sick", extra_fields={}), "required"),
        (_base_payload(u2.uid, leave_type_code="sick", extra_fields={"medical_certificate_file_id": f_u2}), "invalid_file"),
        # personal chọn giá trị ngoài options
        (_base_payload(u2.uid, leave_type_code="personal", extra_fields={"personal_reason_type": "invalid_opt"}), "invalid_choice"),
        # compensatory thiếu overtime_reference
        (_base_payload(u2.uid, leave_type_code="compensatory", extra_fields={}), "required"),
        # maternity thiếu file hoặc sai ngày dự sinh
        (_base_payload(u2.uid, leave_type_code="maternity", extra_fields={"supporting_document_file_id": f_u1, "due_or_birth_date": "20-12-2026"}), "invalid_date"),
        # other thiếu mô tả
        (_base_payload(u2.uid, leave_type_code="other", extra_fields={}), "required"),
        # Cam kết chưa tích hoặc lý do quá dài
        (_base_payload(u2.uid, commitment_accepted=False), "required"),
        (_base_payload(u2.uid, reason="x" * 2001), "too_long"),
        # Bàn giao cho chính mình hoặc user inactive
        (_base_payload(u1.uid), "self_handover"),
        (_base_payload(u_off.uid), "inactive_or_missing"),
    ]
    for bad_payload, expected_code in invalid_cases:
        r_bad = u1.post("/api/leave/requests/preview", json=bad_payload)
        assert r_bad.status_code == 200, r_bad.text
        data_bad = r_bad.json()
        assert data_bad["valid"] is False
        assert any(e["code"] == expected_code for e in data_bad["errors"]), f"Expected {expected_code}, got {data_bad['errors']}"

    # Loại nghỉ inactive phải bị từ chối
    db = env.app.state.session_factory()
    try:
        lt_other = db.scalar(select(LeaveType).where(LeaveType.code == "other"))
        lt_other.is_active = False
        db.commit()
    finally:
        db.close()
    r_inact = u1.post("/api/leave/requests/preview", json=_base_payload(u2.uid, leave_type_code="other", extra_fields={"other_type_description": "Test"}))
    assert r_inact.json()["valid"] is False
    assert any(e["code"] == "inactive" for e in r_inact.json()["errors"])
    assert len(u1.get("/api/leave/types?include_inactive=true").json()["items"]) == 6
    assert len(env.admin.get("/api/leave/types?include_inactive=true").json()["items"]) == 7

    # Chặn trùng ngày với đơn active khác; không chặn đơn đã withdrawn / superseded / failed task
    r_ok = u1.post("/api/leave/requests", json=_base_payload(u2.uid, start_date="2026-12-10", end_date="2026-12-12"))
    assert r_ok.status_code == 201, r_ok.text
    req_id = r_ok.json()["id"]

    r_dup = u1.post("/api/leave/requests", json=_base_payload(u2.uid, start_date="2026-12-11", end_date="2026-12-13"))
    assert r_dup.status_code == 400
    assert any(e["code"] == "date_overlap" for e in r_dup.json()["detail"]["errors"])

    # Khi đơn chuyển sang task thất bại -> cho phép nộp lại ngày đó
    db = env.app.state.session_factory()
    try:
        wf = Workflow(name="QT test", slug="qt-lv-overlap-test", creator_id=u1.uid, created_at=now)
        db.add(wf)
        db.flush()
        t_failed = Task(workflow_id=wf.id, title="T fail", creator_id=u1.uid, status="failed", created_at=now, updated_at=now)
        db.add(t_failed)
        db.flush()
        ver = db.scalar(select(LeaveRequestVersion).where(LeaveRequestVersion.request_id == req_id))
        ver.task_id = t_failed.id
        db.commit()
    finally:
        db.close()

    r_after_fail = u1.post("/api/leave/requests", json=_base_payload(u2.uid, start_date="2026-12-11", end_date="2026-12-13"))
    assert r_after_fail.status_code == 201, r_after_fail.text

    # Đánh dấu withdrawn trên bản active thứ 2 -> nộp lại cùng ngày vẫn được
    req2_id = r_after_fail.json()["id"]
    db = env.app.state.session_factory()
    try:
        ver2 = db.scalar(select(LeaveRequestVersion).where(LeaveRequestVersion.request_id == req2_id))
        ver2.state = "withdrawn"
        db.get(LeaveRequest, req2_id).status_cache = "withdrawn"
        db.commit()
    finally:
        db.close()

    r_after_wd = u1.post("/api/leave/requests", json=_base_payload(u2.uid, start_date="2026-12-11", end_date="2026-12-13"))
    assert r_after_wd.status_code == 201, r_after_wd.text


def test_leave_preview_does_not_write_db(tmp_path):
    from app.models import AuditLog, LeaveHoliday, LeaveRequest, LeaveRequestVersion

    env = build_env(tmp_path, with_services=False)
    u1 = env.make_user("lv_prev1")

    db = env.app.state.session_factory()
    try:
        db.add(LeaveHoliday(date=date(2026, 12, 4), name="Ngày lễ test"))
        db.commit()
        audit_before = int(db.scalar(select(func.count()).select_from(AuditLog)) or 0)
    finally:
        db.close()

    # Thứ 5 03/12 .. Thứ 3 08/12: trừ T6 04/12 (lễ), T7 05/12, CN 06/12 => 3 ngày làm việc
    r_ok = u1.post("/api/leave/requests/preview", json=_base_payload(start_date="2026-12-03", end_date="2026-12-08"))
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["valid"] is True
    assert r_ok.json()["working_days"] == 3
    assert r_ok.json()["errors"] == []

    r_bad = u1.post("/api/leave/requests/preview", json=_base_payload(start_date="2026-12-08", end_date="2026-12-03", commitment_accepted=False))
    assert r_bad.status_code == 200
    assert r_bad.json()["valid"] is False
    assert r_bad.json()["working_days"] is None
    assert len(r_bad.json()["errors"]) >= 2

    db = env.app.state.session_factory()
    try:
        assert int(db.scalar(select(func.count()).select_from(LeaveRequest)) or 0) == 0
        assert int(db.scalar(select(func.count()).select_from(LeaveRequestVersion)) or 0) == 0
        assert int(db.scalar(select(func.count()).select_from(AuditLog)) or 0) == audit_before
    finally:
        db.close()


def test_leave_concurrent_request_code_generation(tmp_path):
    env = build_env(tmp_path, with_services=False)
    u1 = env.make_user("lv_conc1")
    u2 = env.make_user("lv_conc2")

    year = datetime.fromtimestamp(env.clock.t, tz=timezone.utc).year
    barrier = threading.Barrier(2)

    def _worker(worker_idx: int) -> list[tuple[int, str]]:
        api = u1 if worker_idx == 0 else u2
        out: list[tuple[int, str]] = []
        for step in range(3):
            if step == 0:
                barrier.wait(timeout=10)
            d = date(year, 1, 5) + timedelta(days=(worker_idx * 10) + (step * 2))
            payload = _base_payload(start_date=d.isoformat(), end_date=d.isoformat())
            resp = api.post("/api/leave/requests", json=payload)
            out.append((resp.status_code, resp.json()["request_code"] if resp.status_code == 201 else resp.text))
        return out

    with ThreadPoolExecutor(max_workers=2) as pool:
        nested = list(pool.map(_worker, [0, 1]))
    results = [item for sub in nested for item in sub]

    for status, detail in results:
        assert status == 201, detail
    codes = sorted(detail for _, detail in results)
    assert len(set(codes)) == 6
    assert codes == [f"LR-{year}-{i:04d}" for i in range(1, 7)]


def test_leave_draft_edit_guard_and_visibility_404(tmp_path):
    from app.models import AuditLog, LeaveRequestVersion, Workflow, Task

    env = build_env(tmp_path, with_services=False)
    u1 = env.make_user("lv_own1")
    u2 = env.make_user("lv_other")

    # Yêu cầu không có CSRF token phải bị chặn
    r_nocsrf = u1.c.post("/api/leave/requests", json=_base_payload())
    assert r_nocsrf.status_code == 403

    r_create = u1.post("/api/leave/requests", json=_base_payload(u2.uid, start_date="2026-11-02", end_date="2026-11-03"))
    assert r_create.status_code == 201, r_create.text
    created = r_create.json()
    req_id = created["id"]
    assert created["status_cache"] is None
    assert created["active_version"]["task_id"] is None
    assert created["active_version"]["document_id"] is None
    assert created["active_version"]["working_days"] == 2
    assert created["active_version"]["form_data"]["handover_user_id"] == u2.uid

    # Người khác VÀ admin hệ thống KHÔNG thấy đơn -> list rỗng và GET/PUT {id} trả 404
    assert u2.get("/api/leave/requests").json()["items"] == []
    assert env.admin.get("/api/leave/requests").json()["items"] == []
    assert u2.get(f"/api/leave/requests/{req_id}").status_code == 404
    assert env.admin.get(f"/api/leave/requests/{req_id}").status_code == 404
    assert u2.put(f"/api/leave/requests/{req_id}/draft", json=_base_payload()).status_code == 404
    assert env.admin.put(f"/api/leave/requests/{req_id}/draft", json=_base_payload()).status_code == 404

    # Chính chủ sửa nháp khi chưa có task_id/document_id -> 200 & tính lại working_days
    r_upd = u1.put(
        f"/api/leave/requests/{req_id}/draft",
        json=_base_payload(
            u2.uid,
            leave_type_code="annual",
            start_date="2026-11-02",
            end_date="2026-11-05",
            extra_fields={"remaining_annual_days": 10},
        ),
    )
    assert r_upd.status_code == 200, r_upd.text
    assert r_upd.json()["active_version"]["working_days"] == 4
    assert r_upd.json()["leave_type"]["code"] == "annual"

    # Admin không được xóa user đã có lịch sử LeaveRequest
    r_del_u = env.admin.delete(f"/api/admin/users/{u1.uid}")
    assert r_del_u.status_code in (400, 409), r_del_u.text

    # Gắn task_id giả lập đã nộp -> sửa nháp phải trả 409
    now = datetime.fromtimestamp(env.clock.t, tz=timezone.utc).replace(tzinfo=None)
    db = env.app.state.session_factory()
    try:
        wf = Workflow(name="QT leave lock", slug="qt-lv-lock", creator_id=u1.uid, created_at=now)
        db.add(wf)
        db.flush()
        t = Task(workflow_id=wf.id, title="T leave", creator_id=u1.uid, status="processing", created_at=now, updated_at=now)
        db.add(t)
        db.flush()
        ver = db.scalar(select(LeaveRequestVersion).where(LeaveRequestVersion.request_id == req_id))
        ver.task_id = t.id
        db.commit()

        actions = {a.action for a in db.scalars(select(AuditLog).where(AuditLog.user_id == u1.uid)).all()}
        assert {"leave_request_created", "leave_request_updated"} <= actions
    finally:
        db.close()

    r_locked = u1.put(f"/api/leave/requests/{req_id}/draft", json=_base_payload(u2.uid))
    assert r_locked.status_code == 409, r_locked.text


def test_admin_leave_holidays_crud_and_audit(tmp_path):
    from app.models import AuditLog

    env = build_env(tmp_path, with_services=False)
    u1 = env.make_user("lv_nonadmin")

    # User thường bị 403 trên mọi API ngày lễ
    assert u1.get("/api/admin/leave-holidays").status_code == 403
    assert u1.post("/api/admin/leave-holidays", json={"date": "2026-04-30", "name": "30/4"}).status_code == 403
    assert u1.delete("/api/admin/leave-holidays/1").status_code == 403

    # Admin tạo / đọc / chống trùng / xóa
    r_bad = env.admin.post("/api/admin/leave-holidays", json={"date": "30-04-2026", "name": "Sai"})
    assert r_bad.status_code == 400

    r_add = env.admin.post("/api/admin/leave-holidays", json={"date": "2026-04-30", "name": "Ngày Giải phóng miền Nam"})
    assert r_add.status_code == 201, r_add.text
    hid = r_add.json()["id"]

    r_dup = env.admin.post("/api/admin/leave-holidays", json={"date": "2026-04-30", "name": "Trùng ngày"})
    assert r_dup.status_code == 409

    r_list = env.admin.get("/api/admin/leave-holidays?year=2026")
    assert r_list.status_code == 200
    assert len(r_list.json()["items"]) == 1
    assert r_list.json()["items"][0]["date"] == "2026-04-30"

    # Preview tự động trừ ngày lễ mới thêm (T5 30/04 .. T6 01/05 -> chỉ còn 1 ngày làm việc)
    r_prev = u1.post("/api/leave/requests/preview", json=_base_payload(start_date="2026-04-30", end_date="2026-05-01"))
    assert r_prev.status_code == 200
    assert r_prev.json()["working_days"] == 1

    r_del = env.admin.delete(f"/api/admin/leave-holidays/{hid}")
    assert r_del.status_code == 200
    assert env.admin.delete(f"/api/admin/leave-holidays/{hid}").status_code == 404

    db = env.app.state.session_factory()
    try:
        actions = [a.action for a in db.scalars(select(AuditLog).order_by(AuditLog.id.asc())).all()]
        assert "leave_holiday_created" in actions
        assert "leave_holiday_deleted" in actions
    finally:
        db.close()


def test_leave_rate_limit(tmp_path):
    env = build_env(tmp_path, with_services=False, leave_rate=(3, 60))
    u1 = env.make_user("lv_rl1")
    for _ in range(3):
        assert u1.get("/api/leave/types").status_code == 200
    assert u1.get("/api/leave/types").status_code == 429

