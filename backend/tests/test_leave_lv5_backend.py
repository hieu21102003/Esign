"""Kiểm thử backend bổ sung LV5: leave_request_id trên task, by-task, /leave/config, warnings mềm, summary fields và gỡ tệp nháp."""
from __future__ import annotations

from conftest import TEST_SIGN_PIN, build_env
from test_leave_submit_sign import _leave_payload, _setup_leave_v1_signers
from test_workflow_signing import _assign_cert_db, _make_pdf, _patch_fake_signer, _sign_body


def test_lv5_task_detail_leave_request_id_and_by_task_endpoint(tmp_path):
    env = build_env(tmp_path, with_services=False)
    emp = env.make_user("lv5_emp", pin=TEST_SIGN_PIN)
    office = env.make_user("lv5_off", pin=TEST_SIGN_PIN)
    boss = env.make_user("lv5_boss", pin=TEST_SIGN_PIN)
    outsider = env.make_user("lv5_other", pin=TEST_SIGN_PIN)
    _assign_cert_db(env, emp.uid, "carol")
    _assign_cert_db(env, office.uid, "bob")
    _assign_cert_db(env, boss.uid, "dave")
    _assign_cert_db(env, outsider.uid, "frank")
    _setup_leave_v1_signers(env, office.uid, boss.uid)

    # 1. Tạo và nộp đơn nghỉ phép -> task có leave_request_id
    r_draft = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-08-03", end_date="2026-08-04"))
    assert r_draft.status_code == 201, r_draft.text
    req_id = r_draft.json()["id"]
    r_sub = emp.post(f"/api/leave/requests/{req_id}/submit")
    assert r_sub.status_code == 200, r_sub.text
    task_id = r_sub.json()["active_version"]["task_id"]

    r_task = emp.get(f"/api/tasks/{task_id}")
    assert r_task.status_code == 200, r_task.text
    td = r_task.json()
    assert td["leave_request_id"] == req_id
    assert "workflow" in td and "todos" in td and "permissions" in td

    # Chủ đơn xem by-task -> 200; office trước khi đến lượt (và outsider, admin không liên quan) -> 404
    assert emp.get(f"/api/leave/requests/by-task/{task_id}").json() == {"request_id": req_id}
    assert office.get(f"/api/leave/requests/by-task/{task_id}").status_code == 404
    assert outsider.get(f"/api/leave/requests/by-task/{task_id}").status_code == 404
    assert env.admin.get(f"/api/leave/requests/by-task/{task_id}").status_code == 404

    # 2. Task W5 thông thường (không thuộc leave) có leave_request_id = None và by-task trả 404
    rwf = env.admin.post(
        "/api/workflows",
        json={
            "name": "Regular WF",
            "visibility": "all_visible",
            "stages": [{"name": "S1", "type": "normal", "assign_mode": "any", "member_ids": [emp.uid]}],
        },
    )
    assert rwf.status_code == 201, rwf.text
    rtask = env.admin.post(f"/api/workflows/{rwf.json()['id']}/tasks", json={"title": "Non-leave task"})
    assert rtask.status_code == 201, rtask.text
    reg_tid = rtask.json()["id"]

    r_reg = emp.get(f"/api/tasks/{reg_tid}")
    assert r_reg.status_code == 200
    assert r_reg.json()["leave_request_id"] is None
    assert emp.get(f"/api/leave/requests/by-task/{reg_tid}").status_code == 404
    assert emp.get("/api/leave/requests/by-task/999999").status_code == 404


def test_lv5_leave_config_readiness_holidays_handlers_and_admin(tmp_path):
    env = build_env(tmp_path, with_services=False)
    emp_ok = env.make_user("cfg_emp_ok", pin=TEST_SIGN_PIN)
    emp_nopin = env.make_user("cfg_emp_nopin", pin=None)
    emp_nocert = env.make_user("cfg_emp_nocert", pin=TEST_SIGN_PIN)
    office = env.make_user("cfg_off", pin=TEST_SIGN_PIN)
    boss = env.make_user("cfg_boss", pin=TEST_SIGN_PIN)
    _assign_cert_db(env, emp_ok.uid, "carol")
    _assign_cert_db(env, emp_nopin.uid, "frank")
    _assign_cert_db(env, office.uid, "bob")
    _assign_cert_db(env, boss.uid, "dave")

    # Trước khi gán Node 02/03 & ngày lễ
    r_cfg_emp0 = emp_ok.get("/api/leave/config")
    assert r_cfg_emp0.status_code == 200, r_cfg_emp0.text
    c0 = r_cfg_emp0.json()
    assert len(c0["leave_types"]) == 7
    assert c0["attachment_limits"]["max_files"] == 5
    assert c0["holidays_configured"] is False
    assert c0["holidays_warning"]
    assert c0["user_ready"] is True
    assert c0["workflow_ready"] is False
    assert c0["can_submit"] is False
    assert any("Văn phòng kiểm tra" in msg for msg in c0["submit_blockers"])
    assert c0["is_handler"] is False
    assert c0["inbox_count"] == 0
    assert c0["workflow_status"] is None  # nhân viên thường không thấy chi tiết admin workflow_status

    r_cfg_adm0 = env.admin.get("/api/leave/config")
    assert r_cfg_adm0.status_code == 200
    adm0 = r_cfg_adm0.json()
    assert adm0["workflow_status"] is not None
    assert adm0["workflow_status"]["slug"] == "leave_v1"
    assert adm0["workflow_status"]["workflow_id"] > 0
    assert adm0["workflow_status"]["ready"] is False
    assert len(adm0["workflow_status"]["stages"]) == 3

    # Gán Node 02/03 và cấu hình 1 ngày lễ
    _setup_leave_v1_signers(env, office.uid, boss.uid)
    r_h = env.admin.post("/api/admin/leave-holidays", json={"date": "2026-09-02", "name": "Quốc khánh"})
    assert r_h.status_code == 201, r_h.text

    c_ok = emp_ok.get("/api/leave/config").json()
    assert c_ok["holidays_configured"] is True
    assert c_ok["holidays_count"] == 1
    assert c_ok["holidays_warning"] is None
    assert c_ok["can_submit"] is True
    assert c_ok["submit_blockers"] == []

    c_nopin = emp_nopin.get("/api/leave/config").json()
    assert c_nopin["can_submit"] is False
    assert c_nopin["user_ready"] is False
    assert any("PIN" in msg for msg in c_nopin["user_issues"])

    c_nocert = emp_nocert.get("/api/leave/config").json()
    assert c_nocert["can_submit"] is False
    assert c_nocert["user_ready"] is False
    assert any("chứng thư" in msg.lower() for msg in c_nocert["user_issues"])

    c_off = office.get("/api/leave/config").json()
    assert c_off["is_handler"] is True
    assert c_off["is_current_handler"] is True
    assert c_off["inbox_count"] == 0

    c_adm = env.admin.get("/api/leave/config").json()
    assert c_adm["workflow_status"]["ready"] is True
    assert c_adm["workflow_status"]["issues"] == []


def test_lv5_preview_soft_warnings_list_summary_and_inbox_badge(tmp_path, monkeypatch):
    env = build_env(tmp_path, with_services=False)
    _patch_fake_signer(monkeypatch)
    emp = env.make_user("prev_emp", pin=TEST_SIGN_PIN)
    office = env.make_user("prev_off", pin=TEST_SIGN_PIN)
    boss = env.make_user("prev_boss", pin=TEST_SIGN_PIN)
    c_emp = _assign_cert_db(env, emp.uid, "carol")
    _assign_cert_db(env, office.uid, "bob")
    _assign_cert_db(env, boss.uid, "dave")
    _setup_leave_v1_signers(env, office.uid, boss.uid)

    # 1. Năm chưa cấu hình ngày lễ -> warning holidays_not_configured + vượt phép năm -> exceeds_remaining_annual_days
    r_p1 = emp.post(
        "/api/leave/requests/preview",
        json=_leave_payload(
            leave_type_code="annual",
            start_date="2026-08-03",
            end_date="2026-08-05",
            extra_fields={"remaining_annual_days": 1},
        ),
    )
    assert r_p1.status_code == 200, r_p1.text
    p1 = r_p1.json()
    assert p1["valid"] is True
    assert p1["working_days"] == 3
    codes1 = {w["code"] for w in p1["warnings"]}
    assert "holidays_not_configured" in codes1
    assert "exceeds_remaining_annual_days" in codes1

    # 2. Nghỉ bù vượt ngày hiện có -> exceeds_remaining_comp_days
    r_p2 = emp.post(
        "/api/leave/requests/preview",
        json=_leave_payload(
            leave_type_code="compensatory",
            start_date="2026-08-03",
            end_date="2026-08-04",
            extra_fields={"overtime_reference": "OT T7", "remaining_comp_days": 1},
        ),
    )
    assert r_p2.status_code == 200
    assert "exceeds_remaining_comp_days" in {w["code"] for w in r_p2.json()["warnings"]}

    # Sau khi admin thêm 1 ngày lễ trong năm 2026 và còn đủ phép năm -> không còn 2 warning đó
    assert env.admin.post("/api/admin/leave-holidays", json={"date": "2026-04-30", "name": "30/4"}).status_code == 201
    r_p3 = emp.post(
        "/api/leave/requests/preview",
        json=_leave_payload(
            leave_type_code="annual",
            start_date="2026-08-03",
            end_date="2026-08-04",
            extra_fields={"remaining_annual_days": 5},
        ),
    )
    assert r_p3.status_code == 200
    assert r_p3.json()["warnings"] == []

    # 3. Tạo -> nộp -> employee ký Bước 1 -> kiểm tra inbox_count & summary employee/updated_at cho office
    r_cr = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-08-10", end_date="2026-08-11"))
    assert r_cr.status_code == 201
    req_id = r_cr.json()["id"]
    r_sub = emp.post(f"/api/leave/requests/{req_id}/submit")
    assert r_sub.status_code == 200
    sub_d = r_sub.json()
    task_id = sub_d["active_version"]["task_id"]
    slot1 = sub_d["current_sign_slot"]
    r_s1 = emp.post(
        f"/api/tasks/{task_id}/sign",
        json=_sign_body(c_emp, page=slot1["page"], box=slot1["box"]),
    )
    assert r_s1.status_code == 200, r_s1.text

    assert office.get("/api/leave/config").json()["inbox_count"] == 1
    r_inbox = office.get("/api/leave/requests?scope=inbox")
    assert r_inbox.status_code == 200
    items = r_inbox.json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == req_id
    assert items[0]["employee"]["id"] == emp.uid
    assert items[0]["employee"]["username"] == "prev_emp"
    assert items[0]["updated_at"]


def test_lv5_delete_draft_attachment(tmp_path):
    env = build_env(tmp_path, with_services=False)
    emp = env.make_user("att_emp", pin=TEST_SIGN_PIN)
    office = env.make_user("att_off", pin=TEST_SIGN_PIN)
    boss = env.make_user("att_boss", pin=TEST_SIGN_PIN)
    outsider = env.make_user("att_other")
    _assign_cert_db(env, emp.uid, "carol")
    _assign_cert_db(env, office.uid, "bob")
    _assign_cert_db(env, boss.uid, "dave")
    _setup_leave_v1_signers(env, office.uid, boss.uid)

    f1 = emp.post("/api/leave/attachments", files={"file": ("med1.pdf", _make_pdf(1), "application/pdf")})
    assert f1.status_code == 201, f1.text
    f1_id = f1.json()["file_id"]

    f2 = emp.post("/api/leave/attachments", files={"file": ("extra1.pdf", _make_pdf(1), "application/pdf")})
    assert f2.status_code == 201, f2.text
    f2_id = f2.json()["file_id"]

    r_cr = emp.post(
        "/api/leave/requests",
        json=_leave_payload(
            leave_type_code="sick",
            start_date="2026-08-17",
            end_date="2026-08-17",
            handover_user_id=None,
            extra_fields={"medical_certificate_file_id": f1_id},
            attachment_file_ids=[f2_id],
        ),
    )
    assert r_cr.status_code == 201, r_cr.text
    req_id = r_cr.json()["id"]
    assert len(r_cr.json()["active_version"]["form_data"]["attachments"]) == 2
    assert len(r_cr.json()["versions"][0]["attachments"]) == 2

    # Outsider xóa -> 404
    assert outsider.delete(f"/api/leave/requests/{req_id}/attachments/{f2_id}").status_code == 404
    assert emp.delete(f"/api/leave/requests/{req_id}/attachments/not-a-uuid").status_code == 404

    # Chủ đơn xóa tệp đính kèm phụ f2 -> còn lại 1 tệp f1
    r_del = emp.delete(f"/api/leave/requests/{req_id}/attachments/{f2_id}")
    assert r_del.status_code == 200, r_del.text
    atts_after = r_del.json()["active_version"]["form_data"]["attachments"]
    assert [a["file_id"] for a in atts_after] == [f1_id]

    # Nộp đơn rồi xóa tệp -> 409
    assert emp.post(f"/api/leave/requests/{req_id}/submit").status_code == 200
    assert emp.delete(f"/api/leave/requests/{req_id}/attachments/{f1_id}").status_code == 409
