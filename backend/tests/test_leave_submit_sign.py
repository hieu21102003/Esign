"""Kiểm thử LV3 — Quy trình leave_v1, nộp đơn nguyên tử, ép ô ký 3 bước pyHanko thật, trạng thái & link email."""
from __future__ import annotations

import io
import os
import tempfile
from datetime import datetime, timezone

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader
from sqlalchemy import func, select

from conftest import TEST_SIGN_PIN, build_env
from test_workflow_signing import _assign_cert_db, _local_real_signer, _make_pdf, _patch_fake_signer, _sign_body


def _make_sig_png(label_color: tuple[int, int, int] = (15, 65, 165)) -> bytes:
    img = Image.new("RGBA", (220, 90), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    r, g, b = label_color
    draw.line([(18, 62), (55, 22), (82, 58), (118, 25), (155, 52), (198, 30)], fill=(r, g, b, 255), width=4)
    draw.line([(24, 72), (190, 68)], fill=(r, g, b, 190), width=2)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _leave_payload(leave_type_code: str = "unpaid", start_date: str = "2026-12-14", end_date: str = "2026-12-15", **kw) -> dict:
    data = {
        "leave_type_code": leave_type_code,
        "start_date": start_date,
        "end_date": end_date,
        "reason": "Nghỉ phép có kế hoạch bàn giao đầy đủ.",
        "contact_info": "0909888777",
        "handover_name": "Nguyễn Thị Bàn Giao",
        "handover_notes": "Đã bàn giao tài liệu và công việc tồn đọng.",
        "commitment_accepted": True,
        "extra_fields": {},
    }
    data.update(kw)
    return data


def _setup_leave_v1_signers(env, office_uid: int | None, boss_uid: int | None) -> tuple[int, dict[int, int]]:
    wfs = env.admin.get("/api/workflows").json()["items"]
    leave_wf = next(w for w in wfs if w["slug"] == "leave_v1")
    wf_id = leave_wf["id"]
    detail = env.admin.get(f"/api/workflows/{wf_id}").json()
    stages_by_order = {s["order"]: s["id"] for s in detail["stages"]}
    if office_uid is not None:
        r2 = env.admin.post(f"/api/workflows/{wf_id}/stages/{stages_by_order[2]}/members", json={"user_ids": [office_uid]})
        assert r2.status_code == 200, r2.text
    if boss_uid is not None:
        r3 = env.admin.post(f"/api/workflows/{wf_id}/stages/{stages_by_order[3]}/members", json={"user_ids": [boss_uid]})
        assert r3.status_code == 200, r3.text
    return wf_id, stages_by_order


def _current_task_todo(api, task_id: int) -> dict:
    td = api.get(f"/api/tasks/{task_id}").json()
    mine = [x for x in td["todos"] if x["id"] in td["permissions"]["my_todo_ids"]]
    assert mine, f"Không thấy todo doing cho user hiện tại trên task {task_id}"
    return mine[0]


def test_create_task_with_optional_document_id(tmp_path):
    from fastapi import HTTPException
    from app.models import Document, DocumentVersion, StoredFile, User, Workflow
    from app.wf_engine import create_task

    env = build_env(tmp_path, with_services=False)
    u1 = env.make_user("lv3_ct1")
    wf_r = env.admin.post(
        "/api/workflows",
        json={
            "name": "QT test Stage 1 sign",
            "slug": "qt-stage1-sign",
            "stages": [{"name": "Ký ngay", "type": "sign", "assign_mode": "any", "member_ids": [u1.uid]}],
            "roles": [{"user_id": u1.uid, "role": "creator"}],
        },
    )
    assert wf_r.status_code == 201, wf_r.text
    wf_id = wf_r.json()["id"]

    up = u1.post("/api/files", files={"file": ("doc.pdf", _make_pdf(1), "application/pdf")})
    assert up.status_code == 201
    fid = up.json()["id"]

    sf = env.app.state.session_factory
    db = sf()
    try:
        wf = db.get(Workflow, wf_id)
        actor = db.get(User, u1.uid)
        now = datetime.fromtimestamp(env.clock.t, tz=timezone.utc).replace(tzinfo=None)

        # Hành vi mặc định document_id=None vẫn giữ nguyên (409 khi stage 1 là sign)
        with pytest.raises(HTTPException) as ei:
            create_task(
                db, env.app.state.settings, wf, actor,
                title="Thiếu doc", labels=[], description_html="", custom_values={},
                follower_ids=[], now=now, ip="127.0.0.1",
            )
        assert ei.value.status_code == 409
        db.rollback()

        # Truyền document_id trước khi enter_stage(stage 1) -> tạo đủ WorkflowStep/StepAssignee/Todo
        f_row = db.get(StoredFile, fid)
        doc = Document(
            id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", title="Doc S1", description="",
            status="in_progress", creator_id=actor.id, original_file_id=f_row.id,
            current_file_id=f_row.id, current_step_order=0, created_at=now, updated_at=now,
        )
        db.add(doc)
        db.flush()
        db.add(DocumentVersion(document_id=doc.id, version_no=0, file_id=f_row.id, step_id=None, created_by_id=actor.id, note="v0", created_at=now))
        db.flush()

        task, _jobs = create_task(
            db, env.app.state.settings, wf, actor,
            title="Có doc sẵn", labels=[], description_html="", custom_values={},
            follower_ids=[], now=now, ip="127.0.0.1",
            assignee_ids=[actor.id], document_id=doc.id,
        )
        db.commit()
        assert task.document_id == doc.id
        det = u1.get(f"/api/tasks/{task.id}").json()
        assert det["document"]["id"] == doc.id
        assert len(det["todos"]) == 1
        assert det["todos"][0]["workflow_step_id"] is not None
        assert det["todos"][0]["step_assignee_id"] is not None
    finally:
        db.close()


def test_leave_v1_boot_seed_and_migration_idempotent(tmp_path):
    from sqlalchemy import inspect
    from app.leave import LEAVE_REASON_REJECT, LEAVE_REASON_RETURN, seed_leave_workflow
    from app.models import WorkflowFailureReason, init_db, make_engine, migrate_db

    # 1. Boot seed trên app thật -> có quy trình leave_v1 đúng cấu hình
    env = build_env(tmp_path / "boot", with_services=False)
    wfs = env.admin.get("/api/workflows").json()["items"]
    leave_wf = next(w for w in wfs if w["slug"] == "leave_v1")
    det = env.admin.get(f"/api/workflows/{leave_wf['id']}").json()
    assert det["visibility"] == "followers_only"
    assert det["status"] == "active"
    assert [(s["order"], s["type"], s["assign_mode"], s["members"]) for s in det["stages"]] == [
        (1, "sign", "any", []),
        (2, "sign", "any", []),
        (3, "sign", "any", []),
    ]
    assert [r["label"] for r in det["failure_reasons"]] == ["Trả lại để chỉnh sửa", "Từ chối phê duyệt"]

    # Gọi seed_leave_workflow lặp lại vẫn idempotent và giữ nguyên mã lý do
    sf = env.app.state.session_factory
    db = sf()
    try:
        again = seed_leave_workflow(db, commit=True)
        assert again["skipped"] is True and again["created"] is False
        reasons = db.scalars(
            select(WorkflowFailureReason).where(WorkflowFailureReason.workflow_id == leave_wf["id"])
        ).all()
        assert {r.code for r in reasons} == {LEAVE_REASON_RETURN, LEAVE_REASON_REJECT}
    finally:
        db.close()

    # 2. DB cũ chưa có cột code & sign_slots -> migrate_db x2 nâng cấp idempotent
    db_path = tmp_path / "pre_lv3.db"
    eng = make_engine("sqlite:///" + str(db_path).replace("\\", "/"))
    with eng.begin() as con:
        con.exec_driver_sql("CREATE TABLE workflows (id INTEGER PRIMARY KEY, name VARCHAR(200), slug VARCHAR(100) UNIQUE)")
        con.exec_driver_sql("CREATE TABLE workflow_failure_reasons (id INTEGER PRIMARY KEY, workflow_id INTEGER, label VARCHAR(200), \"order\" INTEGER DEFAULT 0)")
        con.exec_driver_sql("CREATE TABLE leave_requests (id INTEGER PRIMARY KEY, request_code VARCHAR(24) UNIQUE, employee_id INTEGER, leave_type_id INTEGER, current_version INTEGER, status_cache VARCHAR(32), created_at DATETIME)")
        con.exec_driver_sql("CREATE TABLE leave_request_versions (id INTEGER PRIMARY KEY, request_id INTEGER, version_no INTEGER, form_data JSON, start_date DATE, end_date DATE, working_days INTEGER, task_id INTEGER, document_id VARCHAR(36), state VARCHAR(16), supersedes_version INTEGER, created_at DATETIME)")
    init_db(eng)
    migrate_db(eng)
    insp = inspect(eng)
    assert "code" in {c["name"] for c in insp.get_columns("workflow_failure_reasons")}
    assert "sign_slots" in {c["name"] for c in insp.get_columns("leave_request_versions")}
    eng.dispose()


def test_leave_submit_guards_and_atomic_rollback(tmp_path, monkeypatch):
    from app.models import Document, DocumentVersion, LeaveRequestVersion, StoredFile, Task

    env = build_env(tmp_path, with_services=False)
    emp = env.make_user("lv_emp_g")
    emp_nocert = env.make_user("lv_emp_nc")
    office_nc = env.make_user("lv_off_nc")
    office_ok = env.make_user("lv_off_ok")
    boss_nopin = env.make_user("lv_boss_np", pin=None)
    boss_notonb = env.make_user("lv_boss_no", onboarded=False)
    boss_ok = env.make_user("lv_boss_ok")

    _assign_cert_db(env, emp.uid, "carol")
    _assign_cert_db(env, office_ok.uid, "bob")
    _assign_cert_db(env, boss_nopin.uid, "dave_np")
    _assign_cert_db(env, boss_notonb.uid, "dave_no")
    _assign_cert_db(env, boss_ok.uid, "dave")

    # Tạo nháp
    req_ok = emp.post("/api/leave/requests", json=_leave_payload()).json()
    req_nc = emp_nocert.post("/api/leave/requests", json=_leave_payload(start_date="2026-12-21", end_date="2026-12-22")).json()

    # 1. Stage 2 & 3 chưa có thành viên -> 409
    r_empty = emp.post(f"/api/leave/requests/{req_ok['id']}/submit")
    assert r_empty.status_code == 409, r_empty.text

    # 2. Stage 2 có thành viên chưa có chứng thư -> 409
    wf_id, stages = _setup_leave_v1_signers(env, office_nc.uid, boss_ok.uid)
    r_off_nc = emp.post(f"/api/leave/requests/{req_ok['id']}/submit")
    assert r_off_nc.status_code == 409 and "chứng thư" in r_off_nc.json()["detail"].lower()

    # Đổi Stage 2 sang office_ok (thêm trước rồi xóa sau do W8 chặn bước sign có 0 người); Stage 3 chưa có PIN -> 409
    assert env.admin.post(f"/api/workflows/{wf_id}/stages/{stages[2]}/members", json={"user_ids": [office_ok.uid]}).status_code == 200
    assert env.admin.delete(f"/api/workflows/{wf_id}/stages/{stages[2]}/members/{office_nc.uid}").status_code == 200
    assert env.admin.post(f"/api/workflows/{wf_id}/stages/{stages[3]}/members", json={"user_ids": [boss_nopin.uid]}).status_code == 200
    assert env.admin.delete(f"/api/workflows/{wf_id}/stages/{stages[3]}/members/{boss_ok.uid}").status_code == 200
    r_b_nopin = emp.post(f"/api/leave/requests/{req_ok['id']}/submit")
    assert r_b_nopin.status_code == 409 and "pin" in r_b_nopin.json()["detail"].lower()

    # Stage 3 chưa hoàn tất onboarding -> 409
    assert env.admin.post(f"/api/workflows/{wf_id}/stages/{stages[3]}/members", json={"user_ids": [boss_notonb.uid]}).status_code == 200
    assert env.admin.delete(f"/api/workflows/{wf_id}/stages/{stages[3]}/members/{boss_nopin.uid}").status_code == 200
    r_b_no = emp.post(f"/api/leave/requests/{req_ok['id']}/submit")
    assert r_b_no.status_code == 409 and "onboarding" in r_b_no.json()["detail"].lower()

    # Gán đủ Stage 2 & Stage 3 hợp lệ -> nhân viên không có chứng thư vẫn bị 409
    assert env.admin.post(f"/api/workflows/{wf_id}/stages/{stages[3]}/members", json={"user_ids": [boss_ok.uid]}).status_code == 200
    assert env.admin.delete(f"/api/workflows/{wf_id}/stages/{stages[3]}/members/{boss_notonb.uid}").status_code == 200
    r_emp_nc = emp_nocert.post(f"/api/leave/requests/{req_nc['id']}/submit")
    assert r_emp_nc.status_code == 409 and "chứng thư" in r_emp_nc.json()["detail"].lower()

    # Người khác nộp thay đơn của emp -> 404
    assert office_ok.post(f"/api/leave/requests/{req_ok['id']}/submit").status_code == 404
    assert env.admin.post(f"/api/leave/requests/{req_ok['id']}/submit").status_code == 404

    # 3. Giả lập lỗi giữa chừng sau store_bytes -> rollback toàn bộ, không để lại file/Document/Task mồ côi
    sf = env.app.state.session_factory
    db = sf()
    try:
        files_before = int(db.scalar(select(func.count()).select_from(StoredFile)) or 0)
        docs_before = int(db.scalar(select(func.count()).select_from(Document)) or 0)
        tasks_before = int(db.scalar(select(func.count()).select_from(Task)) or 0)
    finally:
        db.close()
    upload_dir = env.app.state.settings.upload_dir
    disk_before = set(os.listdir(upload_dir)) if os.path.isdir(upload_dir) else set()

    import app.leave as leave_mod
    monkeypatch.setattr(leave_mod, "create_task", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("simulated crash")))
    with pytest.raises(RuntimeError, match="simulated crash"):
        emp.post(f"/api/leave/requests/{req_ok['id']}/submit")

    db = sf()
    try:
        assert int(db.scalar(select(func.count()).select_from(StoredFile)) or 0) == files_before
        assert int(db.scalar(select(func.count()).select_from(Document)) or 0) == docs_before
        assert int(db.scalar(select(func.count()).select_from(DocumentVersion)) or 0) == 0
        assert int(db.scalar(select(func.count()).select_from(Task)) or 0) == tasks_before
        ver = db.scalar(select(LeaveRequestVersion).where(LeaveRequestVersion.request_id == req_ok["id"]))
        assert ver.task_id is None and ver.document_id is None and ver.sign_slots is None
    finally:
        db.close()
    disk_after = set(os.listdir(upload_dir)) if os.path.isdir(upload_dir) else set()
    assert disk_after == disk_before


def test_leave_full_3_signer_real_pyhanko_slot_override_and_visibility(tmp_path):
    from esign_core import make_vc, verify_pdf

    with _local_real_signer(tmp_path) as (signer_url, tok, pub_dir):
        env = build_env(tmp_path / "app", with_services=False, signer_url=signer_url, signer_token=tok)
        env.register_certs("carol", "bob", "dave", "frank")

        emp = env.make_user("lv_e2e_emp", cert_keys=["carol"], pin="258419")
        office = env.make_user("lv_e2e_off", cert_keys=["bob"], pin="371946")
        boss = env.make_user("lv_e2e_boss", cert_keys=["dave"], pin="482615")
        outsider = env.make_user("lv_e2e_out", cert_keys=["frank"], pin="593728")

        _setup_leave_v1_signers(env, office.uid, boss.uid)

        # Tải file giấy y tế + ảnh chữ ký PNG cho cả 3 người (chế độ both thật)
        med_up = emp.post("/api/files", files={"file": ("giay_kham_benh.pdf", _make_pdf(1), "application/pdf")})
        assert med_up.status_code == 201, med_up.text
        med_fid = med_up.json()["id"]

        img_emp = emp.post("/api/signature-images", files={"file": ("sig_emp.png", _make_sig_png((20, 60, 170)), "image/png")}).json()["id"]
        img_off = office.post("/api/signature-images", files={"file": ("sig_off.png", _make_sig_png((20, 120, 80)), "image/png")}).json()["id"]
        img_boss = boss.post("/api/signature-images", files={"file": ("sig_boss.png", _make_sig_png((150, 30, 30)), "image/png")}).json()["id"]

        r_create = emp.post(
            "/api/leave/requests",
            json=_leave_payload(
                "sick",
                start_date="2026-12-14",
                end_date="2026-12-16",
                reason="Điều trị ngoại trú theo chỉ định bác sĩ.\nĐã bàn giao toàn bộ hồ sơ.",
                extra_fields={"medical_certificate_file_id": med_fid, "medical_facility": "Bệnh viện Bạch Mai"},
            ),
        )
        assert r_create.status_code == 201, r_create.text
        req_id = r_create.json()["id"]
        assert r_create.json()["status"] == "draft"

        # Nộp đơn
        r_sub = emp.post(f"/api/leave/requests/{req_id}/submit")
        assert r_sub.status_code == 200, r_sub.text
        sub = r_sub.json()
        assert sub["status"] == "pending_employee_sign"
        task_id = sub["active_version"]["task_id"]
        doc_id = sub["active_version"]["document_id"]
        slots = sub["active_version"]["sign_slots"]
        assert task_id is not None and doc_id is not None and len(slots) == 3
        assert sub["current_sign_slot"]["stage_order"] == 1

        # Nộp lại hoặc sửa nháp lần nữa -> 409 (PDF đã đóng băng bất biến)
        assert emp.post(f"/api/leave/requests/{req_id}/submit").status_code == 409
        assert emp.put(f"/api/leave/requests/{req_id}/draft", json=_leave_payload()).status_code == 409

        # Khi đang ở Node 01: chỉ emp thấy đơn; office/boss/outsider/admin đều nhận 404
        assert office.get(f"/api/leave/requests/{req_id}").status_code == 404
        assert boss.get(f"/api/leave/requests/{req_id}").status_code == 404
        assert outsider.get(f"/api/leave/requests/{req_id}").status_code == 404
        assert env.admin.get(f"/api/leave/requests/{req_id}").status_code == 404
        assert env.admin.get("/api/leave/requests").json()["items"] == []

        # 1. Nhân viên ký: cố tình gửi page=1, box lệch [15,15,95,65], reason giả -> phải bị ép về slot 1!
        r_s1 = emp.post(
            f"/api/tasks/{task_id}/sign",
            json=_sign_body(
                env.certs["carol"], pin="258419", mode="both", image_id=img_emp,
                page=1, box=[15, 15, 95, 65], reason="hacked-reason-1", level="B-B",
            ),
        )
        assert r_s1.status_code == 200, r_s1.text
        d1 = emp.get(f"/api/leave/requests/{req_id}").json()
        assert d1["status"] == "pending_office"
        assert d1["current_sign_slot"]["stage_order"] == 2

        # Lúc này Văn phòng thấy đơn, Sếp & admin vẫn 404
        assert office.get(f"/api/leave/requests/{req_id}").status_code == 200
        assert any(it["id"] == req_id for it in office.get("/api/leave/requests").json()["items"])
        assert boss.get(f"/api/leave/requests/{req_id}").status_code == 404
        assert env.admin.get(f"/api/leave/requests/{req_id}").status_code == 404

        # 2. Văn phòng ký: gửi box lệch [20, 200, 120, 260], reason giả -> bị ép về slot 2
        r_s2 = office.post(
            f"/api/tasks/{task_id}/sign",
            json=_sign_body(
                env.certs["bob"], pin="371946", mode="both", image_id=img_off,
                page=1, box=[20, 200, 120, 260], reason="hacked-reason-2", level="B-B",
            ),
        )
        assert r_s2.status_code == 200, r_s2.text
        d2 = boss.get(f"/api/leave/requests/{req_id}").json()
        assert d2["status"] == "pending_approval"
        assert d2["current_sign_slot"]["stage_order"] == 3
        # Văn phòng vẫn thấy (đã đến lượt), Sếp thấy (đang đến lượt), admin vẫn 404
        assert office.get(f"/api/leave/requests/{req_id}").status_code == 200
        assert env.admin.get(f"/api/leave/requests/{req_id}").status_code == 404

        # 3. Sếp ký: gửi box lệch qua đường dẫn /api/documents/{doc_id}/sign -> vẫn bị ép về slot 3
        r_s3 = boss.post(
            f"/api/documents/{doc_id}/sign",
            json=_sign_body(
                env.certs["dave"], pin="482615", mode="both", image_id=img_boss,
                page=1, box=[50, 400, 150, 460], reason="hacked-reason-3", level="B-B",
            ),
        )
        assert r_s3.status_code == 200, r_s3.text

        final_req = emp.get(f"/api/leave/requests/{req_id}").json()
        assert final_req["status"] == "approved"
        assert final_req["current_sign_slot"] is None
        assert emp.get(f"/api/tasks/{task_id}").json()["status"] == "completed"

        # Kiểm tra 3 chữ ký thật bằng pyHanko & tọa độ widget /Rect, /Reason bằng pypdf
        pdf_bytes = emp.get(f"/api/tasks/{task_id}/document/file").content
        vc = make_vc(
            os.path.join(pub_dir, "root.crt"),
            os.path.join(pub_dir, "chain.pem"),
            [os.path.join(pub_dir, "int.crl"), os.path.join(pub_dir, "root.crl")],
            revocation="require",
        )
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "leave_signed_3.pdf")
            with open(p, "wb") as fh:
                fh.write(pdf_bytes)
            sigs = verify_pdf(p, vc)
        assert len(sigs) == 3
        assert all(s["ok"] and s["intact"] and s["valid"] and s["trusted"] and not s["revoked"] for s in sigs)
        expected_reasons = [f"{s['reason_vi']} / {s['reason_en']}" for s in slots]
        assert [s["reason"] for s in sigs] == expected_reasons

        reader = PdfReader(io.BytesIO(pdf_bytes))
        target_page = reader.pages[slots[0]["page"] - 1]
        widgets = []
        for aref in target_page.get("/Annots") or []:
            aobj = aref.get_object()
            if str(aobj.get("/Subtype")) == "/Widget" and str(aobj.get("/FT")) == "/Sig":
                rect = [float(v) for v in aobj.get("/Rect")]
                sig_dict = aobj.get("/V").get_object()
                widgets.append((rect, str(sig_dict.get("/Reason") or "")))
        assert len(widgets) == 3
        for idx, (slot, (rect, reason)) in enumerate(zip(slots, widgets)):
            for c_idx in range(4):
                assert abs(rect[c_idx] - slot["box"][c_idx]) < 0.5, f"Slot {idx + 1} sai tọa độ: {rect} vs {slot['box']}"
            assert reason == expected_reasons[idx]

        # Task không thuộc đơn nghỉ phép vẫn giữ nguyên box/reason từ client
        wf_norm2 = env.admin.post(
            "/api/workflows",
            json={
                "name": "QT thường B1-B2",
                "slug": "qt-normal-free-box-2",
                "stages": [
                    {"name": "Chuẩn bị", "type": "normal", "assign_mode": "any", "member_ids": [emp.uid]},
                    {"name": "Ký tự do", "type": "sign", "assign_mode": "any", "member_ids": [emp.uid]},
                ],
                "roles": [{"user_id": emp.uid, "role": "creator"}],
            },
        ).json()
        t2 = emp.post(f"/api/workflows/{wf_norm2['id']}/tasks", json={"title": "T free box"}).json()
        assert emp.post(
            f"/api/tasks/{t2['id']}/document",
            files={"file": ("free.pdf", _make_pdf(1), "application/pdf")},
        ).status_code == 200
        td1 = _current_task_todo(emp, t2["id"])
        assert emp.post(f"/api/todos/{td1['id']}/complete", json={"result": "ok"}).status_code == 200
        custom_box = [70.0, 120.0, 250.0, 190.0]
        r_free_sign = emp.post(
            f"/api/tasks/{t2['id']}/sign",
            json=_sign_body(env.certs["carol"], pin="258419", mode="text", page=1, box=custom_box, reason="Lý do tự do", level="B-B"),
        )
        assert r_free_sign.status_code == 200, r_free_sign.text
        free_pdf = emp.get(f"/api/tasks/{t2['id']}/document/file").content
        free_reader = PdfReader(io.BytesIO(free_pdf))
        free_annot = free_reader.pages[0].get("/Annots")[0].get_object()
        free_rect = [float(v) for v in free_annot.get("/Rect")]
        assert all(abs(free_rect[i] - custom_box[i]) < 0.5 for i in range(4))
        assert str(free_annot.get("/V").get_object().get("/Reason")) == "Lý do tự do"


def test_leave_derived_statuses_all_8_states(tmp_path, monkeypatch):
    from app.models import LeaveRequest, LeaveRequestVersion

    env = build_env(tmp_path, with_services=False, leave_rate=(1000, 60))
    _patch_fake_signer(monkeypatch)
    emp = env.make_user("lv_st_emp")
    office = env.make_user("lv_st_off")
    boss = env.make_user("lv_st_boss")
    c_emp = _assign_cert_db(env, emp.uid, "carol")
    c_off = _assign_cert_db(env, office.uid, "bob")
    c_boss = _assign_cert_db(env, boss.uid, "dave")

    wf_id, _ = _setup_leave_v1_signers(env, office.uid, boss.uid)
    wf_det = env.admin.get(f"/api/workflows/{wf_id}").json()
    reason_return_id = next(r["id"] for r in wf_det["failure_reasons"] if r["label"] == "Trả lại để chỉnh sửa")
    reason_reject_id = next(r["id"] for r in wf_det["failure_reasons"] if r["label"] == "Từ chối phê duyệt")

    # Đổi tên hiển thị của lý do "Trả lại để chỉnh sửa" -> status vẫn phải nhận ra nhờ cột code ổn định!
    assert env.admin.request(
        "PATCH",
        f"/api/workflows/{wf_id}/failure-reasons/{reason_return_id}",
        json={"label": "Yêu cầu bổ sung chứng từ"},
    ).status_code == 200

    # Đơn 1: draft -> pending_employee_sign -> returned
    r1 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-07-06", end_date="2026-07-06")).json()
    assert r1["status"] == "draft"
    s1 = emp.post(f"/api/leave/requests/{r1['id']}/submit").json()
    assert s1["status"] == "pending_employee_sign"
    t1_id = s1["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t1_id}/sign", json=_sign_body(c_emp)).status_code == 200
    assert emp.get(f"/api/leave/requests/{r1['id']}").json()["status"] == "pending_office"
    todo_off = _current_task_todo(office, t1_id)
    assert office.post(
        f"/api/todos/{todo_off['id']}/fail",
        json={"failure_reason_id": reason_return_id, "note": "Cần chỉnh sửa lại ngày", "pin": TEST_SIGN_PIN},
    ).status_code == 200
    assert emp.get(f"/api/leave/requests/{r1['id']}").json()["status"] == "returned"

    # Ghi status_cache sai vào DB để chứng minh derive_leave_status không lấy từ status_cache
    sf = env.app.state.session_factory
    db = sf()
    try:
        db.get(LeaveRequest, r1["id"]).status_cache = "approved"
        db.commit()
    finally:
        db.close()
    assert emp.get(f"/api/leave/requests/{r1['id']}").json()["status"] == "returned"

    # Đơn 2: rejected ở Stage 3 (Sếp)
    r2 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-07-08", end_date="2026-07-08")).json()
    t2_id = emp.post(f"/api/leave/requests/{r2['id']}/submit").json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t2_id}/sign", json=_sign_body(c_emp)).status_code == 200
    assert office.post(f"/api/tasks/{t2_id}/sign", json=_sign_body(c_off)).status_code == 200
    assert emp.get(f"/api/leave/requests/{r2['id']}").json()["status"] == "pending_approval"
    todo_boss = _current_task_todo(boss, t2_id)
    assert boss.post(
        f"/api/todos/{todo_boss['id']}/fail",
        json={"failure_reason_id": reason_reject_id, "note": "Không duyệt giai đoạn cao điểm", "pin": TEST_SIGN_PIN},
    ).status_code == 200
    assert emp.get(f"/api/leave/requests/{r2['id']}").json()["status"] == "rejected"

    # Đơn 3: approved
    r3 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-07-10", end_date="2026-07-10")).json()
    t3_id = emp.post(f"/api/leave/requests/{r3['id']}/submit").json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t3_id}/sign", json=_sign_body(c_emp)).status_code == 200
    assert office.post(f"/api/tasks/{t3_id}/sign", json=_sign_body(c_off)).status_code == 200
    assert boss.post(f"/api/tasks/{t3_id}/sign", json=_sign_body(c_boss)).status_code == 200
    assert emp.get(f"/api/leave/requests/{r3['id']}").json()["status"] == "approved"

    # Đơn 4: withdrawn (chặn /api/tasks/{id}/cancel bằng 409, rút hợp lệ qua /api/leave/requests/{id}/withdraw)
    r4 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-07-13", end_date="2026-07-13")).json()
    t4_id = emp.post(f"/api/leave/requests/{r4['id']}/submit").json()["active_version"]["task_id"]
    r_cancel_blocked = emp.post(f"/api/tasks/{t4_id}/cancel", json={"reason": "Rút đơn"})
    assert r_cancel_blocked.status_code == 409
    assert "withdraw" in r_cancel_blocked.json()["detail"].lower()
    r_wd = emp.post(f"/api/leave/requests/{r4['id']}/withdraw", json={"reason": "Rút đơn"})
    assert r_wd.status_code == 200, r_wd.text
    assert r_wd.json()["status"] == "withdrawn"
    assert emp.get(f"/api/leave/requests/{r4['id']}").json()["status"] == "withdrawn"

    r5 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-07-15", end_date="2026-07-15")).json()
    db = sf()
    try:
        db.scalar(select(LeaveRequestVersion).where(LeaveRequestVersion.request_id == r5["id"])).state = "withdrawn"
        db.commit()
    finally:
        db.close()
    assert emp.get(f"/api/leave/requests/{r5['id']}").json()["status"] == "withdrawn"


def test_leave_email_task_link_vs_w1_w4_document_link(tmp_path, monkeypatch):
    import app.routes_leave as rl
    import app.routes_workflow as rw
    from app.notifications import task_link

    env = build_env(tmp_path, with_services=False)
    _patch_fake_signer(monkeypatch)
    emp = env.make_user("lv_mail_emp")
    office = env.make_user("lv_mail_off")
    boss = env.make_user("lv_mail_boss")
    c_emp = _assign_cert_db(env, emp.uid, "carol")
    _assign_cert_db(env, office.uid, "bob")
    _assign_cert_db(env, boss.uid, "dave")

    assert env.admin.put(f"/api/admin/users/{emp.uid}/email", json={"email": "emp@smart-rail.vn"}).status_code == 200
    assert env.admin.put(f"/api/admin/users/{office.uid}/email", json={"email": "off@smart-rail.vn"}).status_code == 200
    assert env.admin.put(f"/api/admin/users/{boss.uid}/email", json={"email": "boss@smart-rail.vn"}).status_code == 200

    st = env.app.state.settings
    st.smtp_host = "mail.internal.local"
    st.app_base_url = "https://esign.smart-rail.vn/"
    assert task_link(st, 42) == "https://esign.smart-rail.vn/tasks/42"
    assert task_link(st, None) == ""
    assert task_link(st, True) == ""

    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(rl, "dispatch_emails", lambda _st, items: sent.extend(items))
    monkeypatch.setattr(rw, "dispatch_emails", lambda _st, items: sent.extend(items))

    _setup_leave_v1_signers(env, office.uid, boss.uid)
    r_req = emp.post("/api/leave/requests", json=_leave_payload()).json()
    r_sub = emp.post(f"/api/leave/requests/{r_req['id']}/submit").json()
    task_id = r_sub["active_version"]["task_id"]

    # Thông báo giao việc task phải chứa "Mở công việc: .../tasks/{task_id}", KHÔNG dùng /documents/
    assert sent
    assert any(f"Mở công việc: https://esign.smart-rail.vn/tasks/{task_id}" in body for _, _, body in sent)
    assert all("/documents/" not in body for _, _, body in sent)

    sent.clear()
    assert emp.post(f"/api/tasks/{task_id}/sign", json=_sign_body(c_emp)).status_code == 200
    assert any(to == "off@smart-rail.vn" and f"Mở công việc: https://esign.smart-rail.vn/tasks/{task_id}" in body for to, _, body in sent)

    # Luồng W1-W4 thuần (không gắn task) vẫn giữ nguyên "Mở tài liệu: .../documents/{doc_id}"
    sent.clear()
    fid = emp.post("/api/files", files={"file": ("w1.pdf", _make_pdf(1), "application/pdf")}).json()["id"]
    r_doc = emp.post("/api/documents", json={"file_id": fid, "title": "Luồng W1 giữ nguyên", "assignee_ids": [office.uid]})
    assert r_doc.status_code == 201
    doc_id = r_doc.json()["id"]
    assert any(to == "off@smart-rail.vn" and f"Mở tài liệu: https://esign.smart-rail.vn/documents/{doc_id}" in body for to, _, body in sent)
