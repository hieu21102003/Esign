"""Kiểm thử LV4 — Return / Reject / Withdraw / Resubmit v2 / File & Verify / Attachments / Khóa leave_v1 (SQLite + pyHanko thật)."""
from __future__ import annotations

import hashlib
import io
import os
from datetime import datetime, timezone

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader
from sqlalchemy import select

from conftest import TEST_SIGN_PIN, build_env
from test_leave_submit_sign import _current_task_todo, _leave_payload, _make_sig_png, _setup_leave_v1_signers
from test_workflow_signing import _assign_cert_db, _local_real_signer, _make_pdf, _patch_fake_signer, _sign_body


def _make_jpeg_bytes(width: int, height: int, *, orientation: int | None = None, comment: bytes = b"") -> bytes:
    img = Image.new("RGB", (width, height), (240, 245, 250))
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, max(20, width - 10), max(20, height - 10)], outline=(30, 80, 160), width=4)
    buf = io.BytesIO()
    exif_bytes = b""
    if orientation is not None or comment:
        exif = img.getexif()
        if orientation is not None:
            exif[274] = orientation  # 0x0112 Orientation
        if comment:
            exif[271] = comment.decode("ascii", "ignore")  # 0x010F Make
        exif_bytes = exif.tobytes()
    save_kw = {"format": "JPEG", "quality": 85}
    if exif_bytes:
        save_kw["exif"] = exif_bytes
    img.save(buf, **save_kw)
    return buf.getvalue()


def _setup_real_leave_actors(tmp_path):
    """Dựng app kết nối local pyHanko signer thật với 3 người ký: nhân viên (carol), văn phòng (bob), sếp (dave)."""
    cm = _local_real_signer(tmp_path)
    signer_url, tok, _pub = cm.__enter__()
    env = build_env(tmp_path / "app", with_services=False, signer_url=signer_url, signer_token=tok)
    env.register_certs("carol", "bob", "dave", "frank")

    emp = env.make_user("lv4_emp", cert_keys=["carol"], pin=TEST_SIGN_PIN)
    office = env.make_user("lv4_office", cert_keys=["bob"], pin=TEST_SIGN_PIN)
    boss = env.make_user("lv4_boss", cert_keys=["dave"], pin=TEST_SIGN_PIN)
    outsider = env.make_user("lv4_other", cert_keys=["frank"], pin=TEST_SIGN_PIN)

    assert env.admin.put(f"/api/admin/users/{emp.uid}/email", json={"email": "emp@smart-rail.vn"}).status_code == 200
    assert env.admin.put(f"/api/admin/users/{office.uid}/email", json={"email": "office@smart-rail.vn"}).status_code == 200
    assert env.admin.put(f"/api/admin/users/{boss.uid}/email", json={"email": "boss@smart-rail.vn"}).status_code == 200

    # Gán sẵn ảnh chữ ký cho chế độ both khi cần và kiểm tra
    for api, clr in ((emp, (20, 70, 160)), (office, (15, 118, 110)), (boss, (140, 30, 30))):
        r_img = api.post("/api/signature-images", files={"file": ("sig.png", _make_sig_png(clr), "image/png")})
        assert r_img.status_code == 201, r_img.text
        api.sig_img_id = r_img.json()["id"]

    wf_id, stages = _setup_leave_v1_signers(env, office.uid, boss.uid)
    env.certs_by_api = {emp.uid: env.certs["carol"], office.uid: env.certs["bob"], boss.uid: env.certs["dave"]}
    return cm, env, emp, office, boss, outsider, wf_id, stages


def test_a2_submit_requires_submitter_cert_pin_and_onboarding(tmp_path):
    from fastapi import HTTPException
    from app.leave import submit_leave_request
    from app.models import Certificate, UserCertificate

    env = build_env(tmp_path, with_services=False)
    office = env.make_user("a2_off")
    boss = env.make_user("a2_boss")
    _assign_cert_db(env, office.uid, "bob")
    _assign_cert_db(env, boss.uid, "dave")
    _setup_leave_v1_signers(env, office.uid, boss.uid)

    # 1. Người nộp thiếu chứng thư active -> 409 rõ ràng
    u_nocert = env.make_user("a2_nocert")
    r_draft1 = u_nocert.post("/api/leave/requests", json=_leave_payload(start_date="2026-08-03", end_date="2026-08-03"))
    assert r_draft1.status_code == 201
    r_sub1 = u_nocert.post(f"/api/leave/requests/{r_draft1.json()['id']}/submit")
    assert r_sub1.status_code == 409
    assert "chứng thư" in r_sub1.json()["detail"].lower()

    # Chứng thư từng có nhưng đã bị vô hiệu hóa (active=False) -> vẫn phải 409
    cert_inactive_id = _assign_cert_db(env, u_nocert.uid, "carol_inactive")
    sf = env.app.state.session_factory
    db = sf()
    try:
        db.get(Certificate, cert_inactive_id).active = False
        db.commit()
    finally:
        db.close()
    r_sub1b = u_nocert.post(f"/api/leave/requests/{r_draft1.json()['id']}/submit")
    assert r_sub1b.status_code == 409
    assert "chứng thư" in r_sub1b.json()["detail"].lower()

    # 2. Người nộp chưa đặt mã PIN ký -> 409 rõ ràng
    u_nopin = env.make_user("a2_nopin", pin=None)
    _assign_cert_db(env, u_nopin.uid, "carol")
    r_draft2 = u_nopin.post("/api/leave/requests", json=_leave_payload(start_date="2026-08-05", end_date="2026-08-05"))
    assert r_draft2.status_code == 201
    r_sub2 = u_nopin.post(f"/api/leave/requests/{r_draft2.json()['id']}/submit")
    assert r_sub2.status_code == 409
    assert "pin" in r_sub2.json()["detail"].lower()

    # 3. Người nộp chưa xong onboarding -> HTTP bị require_mfa chặn 403, service submit_leave_request chặn 409 rõ ràng
    u_noonb = env.make_user("a2_noonb", pin=None, onboarded=False)
    _assign_cert_db(env, u_noonb.uid, "dave")
    assert u_noonb.post(f"/api/leave/requests/{r_draft2.json()['id']}/submit").status_code == 403

    env.mark_onboarded(u_noonb, pin=TEST_SIGN_PIN)
    r_draft3 = u_noonb.post("/api/leave/requests", json=_leave_payload(start_date="2026-08-07", end_date="2026-08-07"))
    assert r_draft3.status_code == 201
    req3_id = r_draft3.json()["id"]

    db = sf()
    try:
        from app.models import User

        db_u = db.get(User, u_noonb.uid)
        db_u.onboarding_completed_at = None
        db.commit()
        now = datetime.fromtimestamp(env.clock.t, tz=timezone.utc).replace(tzinfo=None)
        with pytest.raises(HTTPException) as ei:
            submit_leave_request(db, env.app.state.settings, request_id=req3_id, employee_id=u_noonb.uid, now=now, ip="127.0.0.1")
        assert ei.value.status_code == 409
        assert "onboarding" in str(ei.value.detail).lower()
    finally:
        db.close()


def test_a3_leave_v1_structure_locked_but_members_and_other_workflows_mutable(tmp_path):
    env = build_env(tmp_path, with_services=False)
    u1 = env.make_user("a3_u1")
    u2 = env.make_user("a3_u2")
    u3 = env.make_user("a3_u3")

    wf_id, stgs = _setup_leave_v1_signers(env, u1.uid, u2.uid)
    det = env.admin.get(f"/api/workflows/{wf_id}").json()
    stages = det["stages"]
    assert len(stages) == 3

    # 1. Single-stage endpoints bị khóa 409 với thay đổi cấu trúc
    assert env.admin.post(
        f"/api/workflows/{wf_id}/stages",
        json={"name": "Bước 4", "type": "normal", "assign_mode": "any", "member_ids": [u3.uid]},
    ).status_code == 409
    assert env.admin.delete(f"/api/workflows/{wf_id}/stages/{stgs[3]}").status_code == 409
    assert env.admin.put(
        f"/api/workflows/{wf_id}/stages/reorder",
        json={"stage_ids": [stgs[2], stgs[1], stgs[3]]},
    ).status_code == 409
    assert env.admin.request(
        "PATCH",
        f"/api/workflows/{wf_id}/stages/{stgs[2]}",
        json={"type": "normal"},
    ).status_code == 409
    assert env.admin.request(
        "PATCH",
        f"/api/workflows/{wf_id}/stages/{stgs[2]}",
        json={"assign_mode": "all"},
    ).status_code == 409
    assert env.admin.request(
        "PATCH",
        f"/api/workflows/{wf_id}/stages/{stgs[2]}",
        json={"is_active": False},
    ).status_code == 409

    # 2. Bulk PATCH /api/workflows/{id} với thay đổi cấu trúc stages -> 409
    def _stage_payload(s):
        return {
            "id": s["id"],
            "name": s["name"],
            "type": s["type"],
            "sla_hours": s["sla_hours"],
            "guide_html": s["guide_html"],
            "assign_mode": s["assign_mode"],
            "member_ids": [m["id"] for m in s["members"]],
            "is_active": True,
        }

    base_bulk = [_stage_payload(s) for s in stages]
    # Thêm mới
    assert env.admin.request(
        "PATCH", f"/api/workflows/{wf_id}",
        json={"stages": base_bulk + [{"name": "Extra", "type": "normal", "assign_mode": "any", "member_ids": [u3.uid]}]},
    ).status_code == 409
    # Xóa bớt (bỏ sót)
    assert env.admin.request(
        "PATCH", f"/api/workflows/{wf_id}",
        json={"stages": base_bulk[:2]},
    ).status_code == 409
    # Đổi thứ tự
    assert env.admin.request(
        "PATCH", f"/api/workflows/{wf_id}",
        json={"stages": [base_bulk[1], base_bulk[0], base_bulk[2]]},
    ).status_code == 409
    # Đổi type
    changed_type = [dict(x) for x in base_bulk]
    changed_type[1]["type"] = "approve"
    assert env.admin.request("PATCH", f"/api/workflows/{wf_id}", json={"stages": changed_type}).status_code == 409
    # Đổi assign_mode
    changed_mode = [dict(x) for x in base_bulk]
    changed_mode[2]["assign_mode"] = "all"
    assert env.admin.request("PATCH", f"/api/workflows/{wf_id}", json={"stages": changed_mode}).status_code == 409
    # Ẩn stage
    hidden = [dict(x) for x in base_bulk]
    hidden[2]["is_active"] = False
    assert env.admin.request("PATCH", f"/api/workflows/{wf_id}", json={"stages": hidden}).status_code == 409

    # 3. Vẫn cho sửa tên, SLA, guide, và thành viên trên single-stage lẫn bulk PATCH
    r_patch_meta = env.admin.request(
        "PATCH",
        f"/api/workflows/{wf_id}/stages/{stgs[2]}",
        json={"name": "Văn phòng rà soát", "sla_hours": 12, "guide_html": "<p>Hướng dẫn mới</p>", "member_ids": [u1.uid, u3.uid]},
    )
    assert r_patch_meta.status_code == 200, r_patch_meta.text
    s2 = next(s for s in r_patch_meta.json()["stages"] if s["id"] == stgs[2])
    assert s2["name"] == "Văn phòng rà soát"
    assert s2["sla_hours"] == 12
    assert {m["id"] for m in s2["members"]} == {u1.uid, u3.uid}

    # Bulk PATCH giữ nguyên cấu trúc nhưng sửa tên/guide -> 200
    same_struct = [_stage_payload(s) for s in r_patch_meta.json()["stages"]]
    same_struct[2]["name"] = "Ban Giám đốc phê duyệt"
    same_struct[2]["sla_hours"] = 24
    assert env.admin.request("PATCH", f"/api/workflows/{wf_id}", json={"stages": same_struct}).status_code == 200

    # 4. Workflow khác KHÔNG bị ảnh hưởng khóa
    other_wf = env.admin.post(
        "/api/workflows",
        json={
            "name": "Quy trình bình thường",
            "slug": "normal-wf-a3",
            "stages": [{"name": "Bước A", "type": "normal", "assign_mode": "any", "member_ids": [u1.uid]}],
        },
    ).json()
    ow_id = other_wf["id"]
    assert env.admin.post(
        f"/api/workflows/{ow_id}/stages",
        json={"name": "Bước B", "type": "approve", "assign_mode": "all", "member_ids": [u2.uid]},
    ).status_code == 201


def test_e1_and_e6_happy_path_3_real_pyhanko_signatures_verify_download_and_tamper(tmp_path):
    """E1 + E6: Nộp -> 3 chữ ký thật pyHanko -> approved -> tải PDF -> verify -> sửa 1 byte fail."""
    from app.models import AuditLog, Document, LeaveRequestVersion, StoredFile

    cm, env, emp, office, boss, outsider, _wf_id, _stages = _setup_real_leave_actors(tmp_path)
    try:
        r_crt = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-09-07", end_date="2026-09-09"))
        assert r_crt.status_code == 201, r_crt.text
        req_id = r_crt.json()["id"]

        r_sub = emp.post(f"/api/leave/requests/{req_id}/submit")
        assert r_sub.status_code == 200, r_sub.text
        d_sub = r_sub.json()
        assert d_sub["status"] == "pending_employee_sign"
        assert d_sub["can_sign"] is True
        assert d_sub["can_withdraw"] is True
        assert d_sub["can_return"] is False
        task_id = d_sub["active_version"]["task_id"]

        # Nhân viên ký Node 01 (bằng slot mặc định server ép)
        assert emp.post(
            f"/api/tasks/{task_id}/sign",
            json=_sign_body(env.certs["carol"], mode="both", image_id=emp.sig_img_id, level="B-B"),
        ).status_code == 200

        # Kiểm tra scope=inbox & scope=mine & chi tiết cho Văn phòng
        assert [x["id"] for x in office.get("/api/leave/requests?scope=inbox").json()["items"]] == [req_id]
        assert boss.get("/api/leave/requests?scope=inbox").json()["items"] == []
        d_off = office.get(f"/api/leave/requests/{req_id}").json()
        assert d_off["status"] == "pending_office"
        assert d_off["can_sign"] is True and d_off["can_return"] is True and d_off["can_reject"] is False

        # Văn phòng ký Node 02
        assert office.post(
            f"/api/tasks/{task_id}/sign",
            json=_sign_body(env.certs["bob"], mode="both", image_id=office.sig_img_id, level="B-B"),
        ).status_code == 200

        assert [x["id"] for x in office.get("/api/leave/requests?scope=history").json()["items"]] == [req_id]
        assert [x["id"] for x in boss.get("/api/leave/requests?scope=inbox").json()["items"]] == [req_id]
        d_boss = boss.get(f"/api/leave/requests/{req_id}").json()
        assert d_boss["status"] == "pending_approval"
        assert d_boss["can_sign"] is True and d_boss["can_reject"] is True and d_boss["can_return"] is False

        # Sếp ký duyệt Node 03 -> approved
        assert boss.post(
            f"/api/tasks/{task_id}/sign",
            json=_sign_body(env.certs["dave"], mode="both", image_id=boss.sig_img_id, level="B-B"),
        ).status_code == 200

        d_done = emp.get(f"/api/leave/requests/{req_id}").json()
        assert d_done["status"] == "approved"
        assert d_done["can_sign"] is False and d_done["can_withdraw"] is False and d_done["can_resubmit"] is False
        assert [x["id"] for x in boss.get("/api/leave/requests?scope=history").json()["items"]] == [req_id]

        # Người ngoài & admin KHÔNG thấy được file hay chi tiết -> 404
        assert outsider.get(f"/api/leave/requests/{req_id}/file").status_code == 404
        assert env.admin.get(f"/api/leave/requests/{req_id}/file").status_code == 404

        # Tải PDF cuối & xác minh 3 chữ ký pyHanko thật đều ok=True
        r_dl = emp.get(f"/api/leave/requests/{req_id}/file")
        assert r_dl.status_code == 200
        assert r_dl.headers["content-type"] == "application/pdf"
        final_pdf = r_dl.content
        assert final_pdf.startswith(b"%PDF-")

        r_ver = boss.post(f"/api/leave/requests/{req_id}/verify")
        assert r_ver.status_code == 200, r_ver.text
        vdata = r_ver.json()
        assert vdata["all_ok"] is True
        assert len(vdata["signatures"]) == 3
        assert all(s["ok"] and s["intact"] and s["valid"] for s in vdata["signatures"])

        # Timeline có đủ sự kiện theo thứ tự thời gian không giảm
        r_tl = emp.get(f"/api/leave/requests/{req_id}/timeline")
        assert r_tl.status_code == 200
        tl = r_tl.json()
        ts_list = [e["ts"] for e in tl["events"]]
        assert ts_list == sorted(ts_list)
        actions = [e["action"] for e in tl["events"]]
        assert "leave_request_created" in actions
        assert "leave_request_submitted" in actions
        assert "doc_complete" in actions or "task_completed" in actions
        assert "download" in actions and "verify" in actions

        # E.6: Sửa 1 byte trên PDF đã ký -> verify báo lỗi (all_ok=False, intact=False)
        sf = env.app.state.session_factory
        db = sf()
        try:
            ver_row = db.scalar(select(LeaveRequestVersion).where(LeaveRequestVersion.request_id == req_id))
            doc_row = db.get(Document, ver_row.document_id)
            f_row = db.get(StoredFile, doc_row.current_file_id)
            file_path = os.path.join(env.app.state.settings.upload_dir, f_row.id)
            raw = bytearray(open(file_path, "rb").read())
            raw[400] ^= 0x01
            open(file_path, "wb").write(raw)
        finally:
            db.close()

        r_tamper = emp.post(f"/api/leave/requests/{req_id}/verify")
        assert r_tamper.status_code == 200
        tdata = r_tamper.json()
        assert tdata["all_ok"] is False
        assert any(not s["intact"] or not s["ok"] for s in tdata["signatures"])
    finally:
        cm.__exit__(None, None, None)


def test_e2_return_resubmit_v2_approved_and_v1_immutable_real_pyhanko(tmp_path):
    """E2: Return ở Node 02 -> Resubmit v2 -> hủy nháp thử vẫn giữ returned -> Resubmit v2 -> submit -> 3 ký approved; v1 immutable."""
    cm, env, emp, office, boss, _outsider, _wf_id, _stages = _setup_real_leave_actors(tmp_path)
    try:
        r_crt = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-09-14", end_date="2026-09-15"))
        req_id = r_crt.json()["id"]

        # Đính kèm 1 ảnh để kiểm tra resubmit v2 giữ nguyên tham chiếu đính kèm
        up_att = emp.post(
            "/api/leave/attachments",
            data={"request_id": str(req_id)},
            files={"file": ("evidence.png", _make_sig_png(), "image/png")},
        )
        assert up_att.status_code == 201, up_att.text
        att_id = up_att.json()["file_id"]

        # Submit v1 & NV ký
        t1 = emp.post(f"/api/leave/requests/{req_id}/submit").json()["active_version"]["task_id"]
        assert emp.post(f"/api/tasks/{t1}/sign", json=_sign_body(env.certs["carol"], level="B-B")).status_code == 200

        # Văn phòng Return bằng POST /api/leave/requests/{id}/return
        r_ret = office.post(
            f"/api/leave/requests/{req_id}/return",
            json={"reason": "Ngày bàn giao chưa khớp lịch trực", "pin": TEST_SIGN_PIN},
        )
        assert r_ret.status_code == 200, r_ret.text
        d_ret = emp.get(f"/api/leave/requests/{req_id}").json()
        assert d_ret["status"] == "returned"
        assert d_ret["can_resubmit"] is True
        v1_info = d_ret["versions"][0]
        assert v1_info["state"] == "returned"
        assert v1_info["return_reason"] == "Ngày bàn giao chưa khớp lịch trực"
        assert v1_info["returned_by"]["id"] == office.uid
        assert v1_info["returned_at"] is not None

        # Lưu bytes & hash của PDF v1 trước khi resubmit để đối chứng bất biến tuyệt đối
        v1_bytes_before = emp.get(f"/api/leave/requests/{req_id}/file?version=1").content
        v1_sha_before = hashlib.sha256(v1_bytes_before).hexdigest()
        v1_doc_id = v1_info["document_id"]

        # Resubmit tạo draft v2 -> thử hủy draft v2 -> v1 phải VẪN là returned!
        r_res_tmp = emp.post(f"/api/leave/requests/{req_id}/resubmit")
        assert r_res_tmp.status_code == 200
        assert r_res_tmp.json()["current_version"] == 2
        assert r_res_tmp.json()["status"] == "draft"
        r_del_draft = emp.delete(f"/api/leave/requests/{req_id}/draft")
        assert r_del_draft.status_code == 200
        assert r_del_draft.json()["current_version"] == 1
        assert r_del_draft.json()["status"] == "returned"
        assert r_del_draft.json()["versions"][0]["state"] == "returned"

        # Resubmit lại để tạo draft v2, kiểm tra v1 vẫn "returned" cho tới khi submit thành công
        r_res = emp.post(f"/api/leave/requests/{req_id}/resubmit")
        assert r_res.status_code == 200
        res_data = r_res.json()
        assert res_data["current_version"] == 2
        assert res_data["versions"][0]["state"] == "returned"
        assert res_data["versions"][1]["state"] == "active"
        assert res_data["versions"][1]["supersedes_version"] == 1
        assert any(a["file_id"] == att_id for a in res_data["versions"][1]["attachments"])

        # PUT draft sửa lý do trên v2 (vẫn giữ nguyên file đính kèm att_id!)
        r_upd = emp.put(
            f"/api/leave/requests/{req_id}/draft",
            json=_leave_payload(
                start_date="2026-09-14",
                end_date="2026-09-16",
                reason="Đã cập nhật lịch bàn giao theo góp ý của Văn phòng.",
            ),
        )
        assert r_upd.status_code == 200, r_upd.text
        assert r_upd.json()["active_version"]["working_days"] == 3
        assert any(a["file_id"] == att_id for a in r_upd.json()["active_version"]["form_data"]["attachments"])

        # Submit v2 -> v1 chuyển superseded trong cùng transaction, sinh PDF/Doc/Task mới
        r_sub2 = emp.post(f"/api/leave/requests/{req_id}/submit")
        assert r_sub2.status_code == 200, r_sub2.text
        d_sub2 = r_sub2.json()
        assert d_sub2["status"] == "pending_employee_sign"
        assert d_sub2["versions"][0]["state"] == "superseded"
        assert d_sub2["versions"][1]["state"] == "active"
        assert d_sub2["versions"][1]["document_id"] != v1_doc_id
        t2 = d_sub2["active_version"]["task_id"]
        assert t2 != t1

        # Ký đủ 3 bước trên v2
        assert emp.post(f"/api/tasks/{t2}/sign", json=_sign_body(env.certs["carol"], level="B-B")).status_code == 200
        assert office.post(f"/api/tasks/{t2}/sign", json=_sign_body(env.certs["bob"], level="B-B")).status_code == 200
        assert boss.post(f"/api/tasks/{t2}/sign", json=_sign_body(env.certs["dave"], level="B-B")).status_code == 200

        d_final = emp.get(f"/api/leave/requests/{req_id}").json()
        assert d_final["status"] == "approved"
        assert d_final["versions"][0]["state"] == "superseded"
        assert d_final["versions"][0]["return_reason"] == "Ngày bàn giao chưa khớp lịch trực"

        # v1 vẫn tải và xác minh được (1 chữ ký của NV), và KHÔNG đổi 1 byte nào!
        v1_bytes_after = emp.get(f"/api/leave/requests/{req_id}/file?version=1").content
        assert hashlib.sha256(v1_bytes_after).hexdigest() == v1_sha_before
        ver_v1 = emp.post(f"/api/leave/requests/{req_id}/verify?version=1")
        assert ver_v1.status_code == 200 and ver_v1.json()["all_ok"] is True
        assert len(ver_v1.json()["signatures"]) == 1

        # v2 có 3 chữ ký hợp lệ và là file PDF khác hoàn toàn
        v2_bytes = emp.get(f"/api/leave/requests/{req_id}/file?version=2").content
        assert v2_bytes != v1_bytes_after
        ver_v2 = emp.post(f"/api/leave/requests/{req_id}/verify?version=2")
        assert ver_v2.status_code == 200 and ver_v2.json()["all_ok"] is True
        assert len(ver_v2.json()["signatures"]) == 3
    finally:
        cm.__exit__(None, None, None)


def test_e3_reject_at_node_3_keeps_2_sigs_and_no_new_version_real_pyhanko(tmp_path):
    """E3: Reject ở Node 03 -> rejected, không tạo bản mới, PDF giữ nguyên 2 chữ ký hợp lệ, hiển thị lý do."""
    cm, env, emp, office, boss, _outsider, _wf_id, _stages = _setup_real_leave_actors(tmp_path)
    try:
        req_id = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-09-21", end_date="2026-09-22")).json()["id"]
        t_id = emp.post(f"/api/leave/requests/{req_id}/submit").json()["active_version"]["task_id"]

        assert emp.post(f"/api/tasks/{t_id}/sign", json=_sign_body(env.certs["carol"], level="B-B")).status_code == 200
        assert office.post(f"/api/tasks/{t_id}/sign", json=_sign_body(env.certs["bob"], level="B-B")).status_code == 200

        r_rej = boss.post(
            f"/api/leave/requests/{req_id}/reject",
            json={"reason": "Trùng đợt kiểm toán quý 3", "pin": TEST_SIGN_PIN},
        )
        assert r_rej.status_code == 200, r_rej.text
        d = emp.get(f"/api/leave/requests/{req_id}").json()
        assert d["status"] == "rejected"
        assert d["can_resubmit"] is False
        assert len(d["versions"]) == 1
        assert d["versions"][0]["reject_reason"] == "Trùng đợt kiểm toán quý 3"
        assert d["versions"][0]["rejected_by"]["id"] == boss.uid
        assert d["versions"][0]["rejected_at"] is not None

        # Không được resubmit đơn đã bị Sếp từ chối
        assert emp.post(f"/api/leave/requests/{req_id}/resubmit").status_code == 409

        # PDF giữ đúng 2 chữ ký hợp lệ đầu
        r_ver = emp.post(f"/api/leave/requests/{req_id}/verify")
        assert r_ver.status_code == 200
        vdata = r_ver.json()
        assert vdata["all_ok"] is True
        assert len(vdata["signatures"]) == 2
    finally:
        cm.__exit__(None, None, None)


def test_e4_withdraw_node1_node2_and_blocked_node3(tmp_path, monkeypatch):
    """E4: Rút đơn ở Node 01 & Node 02 thành công; rút ở Node 03 hoặc sau kết thúc bị chặn 409."""
    env = build_env(tmp_path, with_services=False)
    _patch_fake_signer(monkeypatch)
    emp = env.make_user("wd_emp")
    office = env.make_user("wd_off")
    boss = env.make_user("wd_boss")
    c_emp = _assign_cert_db(env, emp.uid, "carol")
    c_off = _assign_cert_db(env, office.uid, "bob")
    _assign_cert_db(env, boss.uid, "dave")
    _setup_leave_v1_signers(env, office.uid, boss.uid)

    # 1. Rút ở Node 01 (chưa ký)
    r1 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-10-05", end_date="2026-10-05")).json()
    assert emp.post(f"/api/leave/requests/{r1['id']}/submit").status_code == 200
    w1 = emp.post(f"/api/leave/requests/{r1['id']}/withdraw", json={"reason": "Hủy kế hoạch nghỉ"})
    assert w1.status_code == 200, w1.text
    assert w1.json()["status"] == "withdrawn"
    assert w1.json()["versions"][0]["state"] == "withdrawn"
    assert w1.json()["versions"][0]["withdraw_reason"] == "Hủy kế hoạch nghỉ"
    # Đã kết thúc -> thử rút tiếp phải 409
    assert emp.post(f"/api/leave/requests/{r1['id']}/withdraw").status_code == 409

    # 2. Rút ở Node 02 (NV đã ký, VP chưa xử lý)
    r2 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-10-07", end_date="2026-10-07")).json()
    t2 = emp.post(f"/api/leave/requests/{r2['id']}/submit").json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t2}/sign", json=_sign_body(c_emp)).status_code == 200
    w2 = emp.post(f"/api/leave/requests/{r2['id']}/withdraw", json={"reason": "Thay đổi công tác"})
    assert w2.status_code == 200, w2.text
    assert w2.json()["status"] == "withdrawn"

    # 3. Thử rút ở Node 03 (VP đã ký nháy) -> 409
    r3 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-10-09", end_date="2026-10-09")).json()
    t3 = emp.post(f"/api/leave/requests/{r3['id']}/submit").json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t3}/sign", json=_sign_body(c_emp)).status_code == 200
    assert office.post(f"/api/tasks/{t3}/sign", json=_sign_body(c_off)).status_code == 200
    d3 = emp.get(f"/api/leave/requests/{r3['id']}").json()
    assert d3["status"] == "pending_approval"
    assert d3["can_withdraw"] is False
    assert emp.post(f"/api/leave/requests/{r3['id']}/withdraw").status_code == 409


def test_e5_generic_endpoints_server_enforced_and_access_control(tmp_path, monkeypatch):
    """E5: Endpoint chung bị ép rule stage/reason (409), chặn cancel (409), và 404/403 phân quyền chặt."""
    env = build_env(tmp_path, with_services=False)
    _patch_fake_signer(monkeypatch)
    emp = env.make_user("e5_emp")
    office = env.make_user("e5_off")
    boss = env.make_user("e5_boss")
    outsider = env.make_user("e5_out")
    c_emp = _assign_cert_db(env, emp.uid, "carol")
    c_off = _assign_cert_db(env, office.uid, "bob")
    _assign_cert_db(env, boss.uid, "dave")
    wf_id, _ = _setup_leave_v1_signers(env, office.uid, boss.uid)

    from app.models import WorkflowFailureReason

    sf = env.app.state.session_factory
    db = sf()
    try:
        reasons = db.scalars(
            select(WorkflowFailureReason).where(WorkflowFailureReason.workflow_id == wf_id)
        ).all()
        ret_id = next(r.id for r in reasons if r.code == "leave_return")
        rej_id = next(r.id for r in reasons if r.code == "leave_reject")
    finally:
        db.close()

    req = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-10-12", end_date="2026-10-13")).json()
    req_id = req["id"]
    sub = emp.post(f"/api/leave/requests/{req_id}/submit").json()
    t_id = sub["active_version"]["task_id"]
    doc_id = sub["active_version"]["document_id"]
    td_emp = _current_task_todo(emp, t_id)

    # Người ngoài không có quyền xem -> 404 toàn bộ endpoint Leave
    for fn in (
        lambda: outsider.get(f"/api/leave/requests/{req_id}"),
        lambda: outsider.post(f"/api/leave/requests/{req_id}/return", json={"reason": "x", "pin": TEST_SIGN_PIN}),
        lambda: outsider.post(f"/api/leave/requests/{req_id}/reject", json={"reason": "x", "pin": TEST_SIGN_PIN}),
        lambda: outsider.post(f"/api/leave/requests/{req_id}/withdraw"),
        lambda: outsider.post(f"/api/leave/requests/{req_id}/resubmit"),
        lambda: outsider.get(f"/api/leave/requests/{req_id}/file"),
        lambda: outsider.post(f"/api/leave/requests/{req_id}/verify"),
        lambda: outsider.get(f"/api/leave/requests/{req_id}/timeline"),
    ):
        assert fn().status_code == 404

    # Stage 1: cấm reject/fail trên mọi endpoint chung -> 409; outsider -> 404/403
    assert outsider.post(f"/api/tasks/{t_id}/reject", json={"reason": "x", "pin": TEST_SIGN_PIN, "failure_reason_id": rej_id}).status_code == 404
    assert emp.post(f"/api/tasks/{t_id}/reject", json={"reason": "x", "pin": TEST_SIGN_PIN, "failure_reason_id": ret_id}).status_code == 409
    assert emp.post(f"/api/documents/{doc_id}/reject", json={"reason": "x", "pin": TEST_SIGN_PIN, "failure_reason_id": rej_id}).status_code == 409
    assert emp.post(f"/api/todos/{td_emp['id']}/fail", json={"failure_reason_id": ret_id, "note": "x", "pin": TEST_SIGN_PIN}).status_code == 409
    assert emp.post(f"/api/tasks/{t_id}/cancel", json={"reason": "x"}).status_code == 409
    assert emp.post(f"/api/documents/{doc_id}/cancel", json={"reason": "x", "pin": TEST_SIGN_PIN}).status_code == 409

    # Sang Stage 2:
    assert emp.post(f"/api/tasks/{t_id}/sign", json=_sign_body(c_emp)).status_code == 200
    td_off = _current_task_todo(office, t_id)
    # Nhân viên gọi /return -> 403; Văn phòng gọi /reject -> 409
    assert emp.post(f"/api/leave/requests/{req_id}/return", json={"reason": "tự trả", "pin": TEST_SIGN_PIN}).status_code == 403
    assert office.post(f"/api/leave/requests/{req_id}/reject", json={"reason": "nhầm bước", "pin": TEST_SIGN_PIN}).status_code == 409
    # Endpoint chung ở Stage 2 dùng nhầm leave_reject -> 409
    assert office.post(f"/api/tasks/{t_id}/reject", json={"reason": "sai lý do", "pin": TEST_SIGN_PIN, "failure_reason_id": rej_id}).status_code == 409
    assert office.post(f"/api/todos/{td_off['id']}/fail", json={"failure_reason_id": rej_id, "note": "sai", "pin": TEST_SIGN_PIN}).status_code == 409
    assert emp.post(f"/api/documents/{doc_id}/cancel", json={"reason": "x", "pin": TEST_SIGN_PIN}).status_code == 409
    assert outsider.post(f"/api/todos/{td_off['id']}/fail", json={"failure_reason_id": ret_id, "note": "x", "pin": TEST_SIGN_PIN}).status_code == 404

    # Sang Stage 3 (trên đơn thứ 2): Stage 3 dùng nhầm leave_return -> 409
    req2 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-10-15", end_date="2026-10-16")).json()
    t2 = emp.post(f"/api/leave/requests/{req2['id']}/submit").json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t2}/sign", json=_sign_body(c_emp)).status_code == 200
    assert office.post(f"/api/tasks/{t2}/sign", json=_sign_body(c_off)).status_code == 200
    td_boss = _current_task_todo(boss, t2)
    assert boss.post(f"/api/tasks/{t2}/reject", json={"reason": "sai lý do", "pin": TEST_SIGN_PIN, "failure_reason_id": ret_id}).status_code == 409
    assert boss.post(f"/api/todos/{td_boss['id']}/fail", json={"failure_reason_id": ret_id, "note": "sai", "pin": TEST_SIGN_PIN}).status_code == 409
    assert boss.post(f"/api/leave/requests/{req2['id']}/return", json={"reason": "nhầm bước", "pin": TEST_SIGN_PIN}).status_code == 409
    # Người ngoài không phải thành viên Stage 3 gọi /reject -> 403 (nếu từng ở node 2 thì thấy đơn nhưng 403)
    assert office.post(f"/api/leave/requests/{req2['id']}/reject", json={"reason": "x", "pin": TEST_SIGN_PIN}).status_code == 403
    assert emp.post(f"/api/leave/requests/{req2['id']}/reject", json={"reason": "x", "pin": TEST_SIGN_PIN}).status_code == 403


def test_e7_overlap_ignores_returned_withdrawn_rejected_and_superseded_but_blocks_active(tmp_path, monkeypatch):
    """E7: returned / withdrawn / rejected / superseded không chặn trùng ngày; active (nháp/đang ký/approved) chặn."""
    env = build_env(tmp_path, with_services=False)
    _patch_fake_signer(monkeypatch)
    emp = env.make_user("ov_emp")
    office = env.make_user("ov_off")
    boss = env.make_user("ov_boss")
    c_emp = _assign_cert_db(env, emp.uid, "carol")
    c_off = _assign_cert_db(env, office.uid, "bob")
    c_boss = _assign_cert_db(env, boss.uid, "dave")
    _setup_leave_v1_signers(env, office.uid, boss.uid)

    rng = {"start_date": "2026-11-02", "end_date": "2026-11-04"}

    # 1. Đơn bị trả lại (returned) không chặn đơn mới trùng ngày
    r1 = emp.post("/api/leave/requests", json=_leave_payload(**rng)).json()
    # Đang là draft (active) -> chặn!
    assert emp.post("/api/leave/requests", json=_leave_payload(**rng)).status_code == 400
    t1 = emp.post(f"/api/leave/requests/{r1['id']}/submit").json()["active_version"]["task_id"]
    # Đang ký -> chặn!
    assert emp.post("/api/leave/requests", json=_leave_payload(**rng)).status_code == 400
    assert emp.post(f"/api/tasks/{t1}/sign", json=_sign_body(c_emp)).status_code == 200
    assert office.post(f"/api/leave/requests/{r1['id']}/return", json={"reason": "Sửa lại", "pin": TEST_SIGN_PIN}).status_code == 200

    # Đã returned -> tạo được đơn r2 trùng ngày
    r2_res = emp.post("/api/leave/requests", json=_leave_payload(**rng))
    assert r2_res.status_code == 201, r2_res.text
    r2_id = r2_res.json()["id"]
    assert emp.post(f"/api/leave/requests/{r2_id}/submit").status_code == 200
    assert emp.post(f"/api/leave/requests/{r2_id}/withdraw", json={"reason": "Rút"}).status_code == 200

    # 2. Đã withdrawn -> tạo được đơn r3 trùng ngày, rồi cho Sếp reject
    r3_res = emp.post("/api/leave/requests", json=_leave_payload(**rng))
    assert r3_res.status_code == 201
    r3_id = r3_res.json()["id"]
    t3 = emp.post(f"/api/leave/requests/{r3_id}/submit").json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t3}/sign", json=_sign_body(c_emp)).status_code == 200
    assert office.post(f"/api/tasks/{t3}/sign", json=_sign_body(c_off)).status_code == 200
    assert boss.post(f"/api/leave/requests/{r3_id}/reject", json={"reason": "Không duyệt", "pin": TEST_SIGN_PIN}).status_code == 200

    # 3. Đã rejected -> tạo được đơn r4 trùng ngày và duyệt thành approved -> sau đó PHẢI chặn!
    r4_res = emp.post("/api/leave/requests", json=_leave_payload(**rng))
    assert r4_res.status_code == 201
    r4_id = r4_res.json()["id"]
    t4 = emp.post(f"/api/leave/requests/{r4_id}/submit").json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t4}/sign", json=_sign_body(c_emp)).status_code == 200
    assert office.post(f"/api/tasks/{t4}/sign", json=_sign_body(c_off)).status_code == 200
    assert boss.post(f"/api/tasks/{t4}/sign", json=_sign_body(c_boss)).status_code == 200
    assert emp.get(f"/api/leave/requests/{r4_id}").json()["status"] == "approved"

    r5_blocked = emp.post("/api/leave/requests", json=_leave_payload(**rng))
    assert r5_blocked.status_code == 400
    assert any(e["code"] == "date_overlap" for e in r5_blocked.json()["detail"]["errors"])


def test_e8_notifications_and_email_task_links_across_actions(tmp_path, monkeypatch):
    """E8: Trả lại, từ chối, phê duyệt, rút ở Node 02 gửi đúng người nhận kèm link /tasks/{id}."""
    import app.routes_leave as rl
    import app.routes_workflow as rw
    from app.models import Notification

    env = build_env(tmp_path, with_services=False)
    _patch_fake_signer(monkeypatch)
    emp = env.make_user("n_emp")
    office = env.make_user("n_off")
    boss = env.make_user("n_boss")
    c_emp = _assign_cert_db(env, emp.uid, "carol")
    c_off = _assign_cert_db(env, office.uid, "bob")
    c_boss = _assign_cert_db(env, boss.uid, "dave")
    _setup_leave_v1_signers(env, office.uid, boss.uid)

    assert env.admin.put(f"/api/admin/users/{emp.uid}/email", json={"email": "n_emp@smart-rail.vn"}).status_code == 200
    assert env.admin.put(f"/api/admin/users/{office.uid}/email", json={"email": "n_off@smart-rail.vn"}).status_code == 200
    assert env.admin.put(f"/api/admin/users/{boss.uid}/email", json={"email": "n_boss@smart-rail.vn"}).status_code == 200

    st = env.app.state.settings
    st.smtp_host = "smtp.internal.local"
    st.app_base_url = "https://esign.smart-rail.vn"
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(rl, "dispatch_emails", lambda _st, items: sent.extend(items))
    monkeypatch.setattr(rw, "dispatch_emails", lambda _st, items: sent.extend(items))

    # Kịch bản 1: Return ở Node 02 -> email & notif tới nhân viên kèm /tasks/{t1}
    r1 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-11-09", end_date="2026-11-09")).json()
    t1 = emp.post(f"/api/leave/requests/{r1['id']}/submit").json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t1}/sign", json=_sign_body(c_emp)).status_code == 200
    sent.clear()
    assert office.post(f"/api/leave/requests/{r1['id']}/return", json={"reason": "Bổ sung lý do", "pin": TEST_SIGN_PIN}).status_code == 200
    assert any(to == "n_emp@smart-rail.vn" and f"/tasks/{t1}" in body for to, _s, body in sent)

    # Kịch bản 2: Reject ở Node 03 -> email tới nhân viên + Văn phòng kèm /tasks/{t2}
    r2 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-11-11", end_date="2026-11-11")).json()
    t2 = emp.post(f"/api/leave/requests/{r2['id']}/submit").json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t2}/sign", json=_sign_body(c_emp)).status_code == 200
    assert office.post(f"/api/tasks/{t2}/sign", json=_sign_body(c_off)).status_code == 200
    sent.clear()
    assert boss.post(f"/api/leave/requests/{r2['id']}/reject", json={"reason": "Từ chối", "pin": TEST_SIGN_PIN}).status_code == 200
    to_addrs_rej = {to for to, _s, body in sent if f"/tasks/{t2}" in body}
    assert {"n_emp@smart-rail.vn", "n_off@smart-rail.vn"} <= to_addrs_rej

    # Kịch bản 3: Approved -> email tới nhân viên + Văn phòng kèm /tasks/{t3}
    r3 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-11-13", end_date="2026-11-13")).json()
    t3 = emp.post(f"/api/leave/requests/{r3['id']}/submit").json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t3}/sign", json=_sign_body(c_emp)).status_code == 200
    assert office.post(f"/api/tasks/{t3}/sign", json=_sign_body(c_off)).status_code == 200
    sent.clear()
    assert boss.post(f"/api/tasks/{t3}/sign", json=_sign_body(c_boss)).status_code == 200
    to_addrs_ok = {to for to, _s, body in sent if f"/tasks/{t3}" in body}
    assert {"n_emp@smart-rail.vn", "n_off@smart-rail.vn"} <= to_addrs_ok

    # Kịch bản 4: Withdraw ở Node 02 -> email tới Văn phòng kèm /tasks/{t4}
    r4 = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-11-16", end_date="2026-11-16")).json()
    t4 = emp.post(f"/api/leave/requests/{r4['id']}/submit").json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t4}/sign", json=_sign_body(c_emp)).status_code == 200
    sent.clear()
    assert emp.post(f"/api/leave/requests/{r4['id']}/withdraw", json={"reason": "Rút"}).status_code == 200
    assert any(to == "n_off@smart-rail.vn" and f"/tasks/{t4}" in body for to, _s, body in sent)

    # Kiểm tra in-app notifications có task_id đúng
    sf = env.app.state.session_factory
    db = sf()
    try:
        emp_notifs = db.scalars(select(Notification).where(Notification.user_id == emp.uid)).all()
        assert {n.task_id for n in emp_notifs if n.task_id} >= {t1, t2, t3}
        off_notifs = db.scalars(select(Notification).where(Notification.user_id == office.uid)).all()
        assert {n.task_id for n in off_notifs if n.task_id} >= {t2, t3, t4}
    finally:
        db.close()


def test_d_attachments_exif_resize_limits_spoof_isolation_and_not_embedded(tmp_path, monkeypatch):
    """D: Ảnh EXIF xoay đúng + gỡ EXIF + thu nhỏ <=2000px + PDF 1 trang; chặn >10MB, giả đuôi, JS PDF, >5 file, 404."""
    env = build_env(tmp_path, with_services=False)
    _patch_fake_signer(monkeypatch)
    emp = env.make_user("att_emp")
    office = env.make_user("att_off")
    boss = env.make_user("att_boss")
    outsider = env.make_user("att_out")
    c_emp = _assign_cert_db(env, emp.uid, "carol")
    _assign_cert_db(env, office.uid, "bob")
    _assign_cert_db(env, boss.uid, "dave")
    _setup_leave_v1_signers(env, office.uid, boss.uid)

    # Tạo đơn nháp
    req_id = emp.post("/api/leave/requests", json=_leave_payload(start_date="2026-12-07", end_date="2026-12-08")).json()["id"]

    # 1. Ảnh EXIF Orientation=6 (ảnh gốc 800x400, sau xoay 90° thành 400x800) + chuỗi EXIF nhạy cảm phải bị gỡ
    jpg_exif = _make_jpeg_bytes(800, 400, orientation=6, comment=b"SECRET-CAMERA-MAKE-GPS")
    r_exif = emp.post(
        "/api/leave/attachments",
        data={"request_id": str(req_id)},
        files={"file": ("exif_rotated.jpg", jpg_exif, "image/jpeg")},
    )
    assert r_exif.status_code == 201, r_exif.text
    att1_id = r_exif.json()["file_id"]
    assert r_exif.json()["pages"] == 1

    # Tải lại đính kèm và kiểm tra xoay đúng chiều dọc (width < height) & không còn chuỗi EXIF
    dl_att1 = emp.get(f"/api/leave/requests/{req_id}/attachments/{att1_id}")
    assert dl_att1.status_code == 200
    assert b"SECRET-CAMERA-MAKE-GPS" not in dl_att1.content
    pr1 = PdfReader(io.BytesIO(dl_att1.content))
    assert len(pr1.pages) == 1
    assert float(pr1.pages[0].mediabox.width) < float(pr1.pages[0].mediabox.height)

    # 2. Ảnh quá khổ (3200x1600) -> thu nhỏ cạnh dài tối đa 2000pt
    jpg_big = _make_jpeg_bytes(3200, 1600)
    r_big = emp.post(
        "/api/leave/attachments",
        data={"request_id": str(req_id)},
        files={"file": ("big_photo.jpeg", jpg_big, "image/jpeg")},
    )
    assert r_big.status_code == 201, r_big.text
    att2_id = r_big.json()["file_id"]
    dl_att2 = emp.get(f"/api/leave/requests/{req_id}/attachments/{att2_id}")
    pr2 = PdfReader(io.BytesIO(dl_att2.content))
    w2, h2 = float(pr2.pages[0].mediabox.width), float(pr2.pages[0].mediabox.height)
    assert max(w2, h2) <= 2000.5
    assert round(w2) == 2000 and round(h2) == 1000

    # 3. File > 10MB -> 413 (middleware cho phép đi qua vì /api/leave/attachments nằm trong UPLOAD_PATHS!)
    over_10mb = b"%PDF-1.4\n" + (b"0" * (10 * 1024 * 1024 + 100))
    r_over = emp.post(
        "/api/leave/attachments",
        data={"request_id": str(req_id)},
        files={"file": ("huge.pdf", over_10mb, "application/pdf")},
    )
    assert r_over.status_code == 413

    # 4. File giả đuôi & PDF chứa JavaScript & đuôi cấm -> từ chối
    assert emp.post(
        "/api/leave/attachments",
        data={"request_id": str(req_id)},
        files={"file": ("fake.jpg", _make_sig_png(), "image/jpeg")},
    ).status_code == 400
    assert emp.post(
        "/api/leave/attachments",
        data={"request_id": str(req_id)},
        files={"file": ("fake.pdf", jpg_exif, "application/pdf")},
    ).status_code == 400
    js_pdf = _make_pdf(1) + b"\n% /JavaScript /JS (alert(1))\n"
    assert emp.post(
        "/api/leave/attachments",
        data={"request_id": str(req_id)},
        files={"file": ("evil.pdf", js_pdf, "application/pdf")},
    ).status_code == 400
    assert emp.post(
        "/api/leave/attachments",
        data={"request_id": str(req_id)},
        files={"file": ("script.exe", b"MZ1234", "application/octet-stream")},
    ).status_code == 415

    # 5. Đính kèm PDF nhiều trang hợp lệ -> kiểm tra PDF đơn đã ký KHÔNG nhúng trang của đính kèm
    pdf_5p = _make_pdf(5)
    r_p5 = emp.post(
        "/api/leave/attachments",
        data={"request_id": str(req_id)},
        files={"file": ("appendix_5p.pdf", pdf_5p, "application/pdf")},
    )
    assert r_p5.status_code == 201 and r_p5.json()["pages"] == 5

    # Thêm 2 file nữa (tổng 5), file thứ 6 bị chặn 400
    for idx in (4, 5):
        ok_r = emp.post(
            "/api/leave/attachments",
            data={"request_id": str(req_id)},
            files={"file": (f"extra_{idx}.png", _make_sig_png(), "image/png")},
        )
        assert ok_r.status_code == 201
    r_6th = emp.post(
        "/api/leave/attachments",
        data={"request_id": str(req_id)},
        files={"file": ("extra_6.png", _make_sig_png(), "image/png")},
    )
    assert r_6th.status_code == 400

    # Người khác đính kèm vào đơn nháp -> 404
    assert outsider.post(
        "/api/leave/attachments",
        data={"request_id": str(req_id)},
        files={"file": ("intrude.png", _make_sig_png(), "image/png")},
    ).status_code == 404

    # Nộp đơn: sau khi nộp không được đính kèm thêm (409); PDF đơn liệt kê tên file nhưng KHÔNG nhúng trang
    r_sub = emp.post(f"/api/leave/requests/{req_id}/submit")
    assert r_sub.status_code == 200, r_sub.text
    assert emp.post(
        "/api/leave/attachments",
        data={"request_id": str(req_id)},
        files={"file": ("after_submit.png", _make_sig_png(), "image/png")},
    ).status_code == 409

    form_pdf = emp.get(f"/api/leave/requests/{req_id}/file").content
    form_reader = PdfReader(io.BytesIO(form_pdf))
    form_text = "\n".join(p.extract_text() or "" for p in form_reader.pages)
    assert len(form_reader.pages) <= 2  # Không chứa 5 trang của appendix_5p.pdf
    assert "exif_rotated.pdf" in form_text
    assert "appendix_5p.pdf" in form_text

    # Người ngoài & admin & Sếp chưa đến lượt -> 404 khi tải đính kèm; khi đến lượt Văn phòng -> tải được
    assert outsider.get(f"/api/leave/requests/{req_id}/attachments/{att1_id}").status_code == 404
    assert env.admin.get(f"/api/leave/requests/{req_id}/attachments/{att1_id}").status_code == 404
    assert office.get(f"/api/leave/requests/{req_id}/attachments/{att1_id}").status_code == 404

    t_id = r_sub.json()["active_version"]["task_id"]
    assert emp.post(f"/api/tasks/{t_id}/sign", json=_sign_body(c_emp)).status_code == 200
    assert office.get(f"/api/leave/requests/{req_id}/attachments/{att1_id}").status_code == 200
    assert boss.get(f"/api/leave/requests/{req_id}/attachments/{att1_id}").status_code == 404
