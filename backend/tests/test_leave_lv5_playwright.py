"""Kiểm thử Playwright E2E cho LV5: giao diện song ngữ, 9 kịch bản đơn nghỉ phép, bảo mật tĩnh/CSP và ảnh chụp desktop + mobile."""
from __future__ import annotations

import os
import re
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from conftest import ADMIN_PASS, ADMIN_USER, ROOT, TEST_SIGN_PIN, USER_PASS, build_env
from test_leave_submit_sign import _make_sig_png, _setup_leave_v1_signers
from test_w7_wfengine_playwright import _launch_browser, _make_spa_asgi, _open_local_session, _wait_for_port
from test_workflow_signing import _local_real_signer

FRONTEND_DIST = os.path.join(ROOT, "frontend", "dist")


def _attach_console_tracker(page) -> list[str]:
    bad_msgs: list[str] = []

    def on_console(msg):
        txt = msg.text or ""
        low = txt.lower()
        if "content security policy" in low or "refused to" in low or "violates the following content security policy" in low:
            bad_msgs.append(f"CSP console: {txt}")
        elif msg.type == "error" and "404 (not found)" not in low and "failed to load resource" not in low:
            bad_msgs.append(f"Console error: {txt}")

    page.on("console", on_console)
    return bad_msgs


def _snap_desktop_and_mobile(page, shot_dir: Path, name: str) -> None:
    page.set_viewport_size({"width": 1366, "height": 960})
    page.wait_for_timeout(300)
    page.screenshot(path=str(shot_dir / f"lv5_desktop_{name}.png"), full_page=True)

    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(350)
    overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 12, f"Phát hiện tràn ngang trên mobile 390px tại màn hình '{name}': overflow={overflow}px"
    page.screenshot(path=str(shot_dir / f"lv5_mobile_{name}.png"), full_page=True)

    page.set_viewport_size({"width": 1366, "height": 960})
    page.wait_for_timeout(200)


def _sign_leave_in_ui(page, pin: str = TEST_SIGN_PIN) -> None:
    panel = page.get_by_test_id("leave-sign-panel")
    panel.wait_for(state="visible", timeout=15000)
    panel.get_by_test_id("pdf-canvas").wait_for(state="visible", timeout=15000)
    panel.get_by_test_id("sig-box").wait_for(state="visible", timeout=15000)
    # Khung ký phải là khung cố định (.locked), không có tay kéo resize
    assert panel.locator(".sig-box.locked").count() == 1
    assert panel.get_by_test_id("sig-resize").count() == 0
    panel.get_by_test_id("leave-sign-level").select_option("B-B")
    panel.get_by_test_id("leave-sign-btn").click()
    page.get_by_test_id("pin-modal-input").wait_for(state="visible", timeout=10000)
    page.get_by_test_id("pin-modal-input").fill(pin)
    with page.expect_response(lambda r: r.url.endswith("/sign") and r.request.method == "POST") as resp:
        page.get_by_test_id("pin-modal-input").press("Enter")
    assert resp.value.status == 200
    page.get_by_test_id("pin-modal").wait_for(state="detached", timeout=15000)


@pytest.mark.skipif(
    not os.path.isfile(os.path.join(FRONTEND_DIST, "index.html")),
    reason="Cần frontend/dist đã build (npm run build)",
)
def test_leave_lv5_full_e2e_and_screenshots_playwright(tmp_path):
    """E2E LV5 trên Chromium thật + pyHanko thật: đủ 9 kịch bản, mobile 390px và 10 ảnh màn hình."""
    from playwright.sync_api import expect, sync_playwright

    env_shot_dir = os.environ.get("LEAVE_SCREENSHOT_DIR", "").strip()
    shot_dir = Path(env_shot_dir) if env_shot_dir else (tmp_path / "shots")
    shot_dir.mkdir(parents=True, exist_ok=True)

    # Tạo 1 ảnh y tế PNG tạm bên ngoài repo
    med_png = tmp_path / "giay-kham-benh.png"
    med_png.write_bytes(_make_sig_png((20, 90, 140)))

    with _local_real_signer(tmp_path) as (signer_url, tok, _pub_dir):
        env = build_env(tmp_path / "app", with_services=False, signer_url=signer_url, signer_token=tok)
        env.register_certs("carol", "bob", "dave", "frank")

        emp = env.make_user("lv5_emp", cert_keys=["carol"], pin=TEST_SIGN_PIN)
        office = env.make_user("lv5_office", cert_keys=["bob"], pin=TEST_SIGN_PIN)
        boss = env.make_user("lv5_boss", cert_keys=["dave"], pin=TEST_SIGN_PIN)
        outsider = env.make_user("lv5_out", cert_keys=["frank"], pin=TEST_SIGN_PIN)

        from app.models import User as _User
        _sf = env.app.state.session_factory
        with _sf() as _db:
            for uid, dname, jt, dept in (
                (emp.uid, "Nguyễn An", "Kỹ sư", "Kỹ thuật"),
                (office.uid, "Trần Văn Phòng", "Hành chính", "Văn phòng"),
                (boss.uid, "Lê Giám Đốc", "Giám đốc", "Ban Giám đốc"),
                (outsider.uid, "Người Ngoài", "Nhân viên", "Kinh doanh"),
            ):
                u = _db.get(_User, uid)
                u.display_name = dname
                u.job_title = jt
                u.department = dept
            _db.commit()

        for u_api, clr in ((emp, (20, 70, 160)), (office, (15, 118, 110)), (boss, (140, 30, 30))):
            r_img = u_api.post("/api/signature-images", files={"file": ("sig.png", _make_sig_png(clr), "image/png")})
            assert r_img.status_code == 201, r_img.text
            with _sf() as _db:
                _u = _db.get(_User, u_api.uid)
                _u.signature_image_file_id = r_img.json()["id"]
                _db.commit()

        wf_id, _stages = _setup_leave_v1_signers(env, office.uid, boss.uid)

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        config = uvicorn.Config(_make_spa_asgi(env.app), host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        t = threading.Thread(target=server.run, daemon=True)
        t.start()
        try:
            _wait_for_port("127.0.0.1", port)
            base_url = f"http://127.0.0.1:{port}"

            with sync_playwright() as p:
                browser = _launch_browser(p)
                sessions = {}
                console_issues: dict[str, list[str]] = {}
                try:
                    for key, uname, pw, sec in (
                        ("admin", ADMIN_USER, ADMIN_PASS, env.admin.secret),
                        ("emp", "lv5_emp", USER_PASS, emp.secret),
                        ("office", "lv5_office", USER_PASS, office.secret),
                        ("boss", "lv5_boss", USER_PASS, boss.secret),
                        ("out", "lv5_out", USER_PASS, outsider.secret),
                    ):
                        sess = _open_local_session(browser, base_url, env.clock, username=uname, password=pw, secret=sec)
                        sessions[key] = sess
                        console_issues[key] = _attach_console_tracker(sess[1])

                    p_adm = sessions["admin"][1]
                    p_emp = sessions["emp"][1]
                    p_off = sessions["office"][1]
                    p_boss = sessions["boss"][1]
                    p_out = sessions["out"][1]

                    # 0. Kiểm tra AdminView: trạng thái leave_v1 + link People + thêm/xóa ngày lễ
                    p_adm.get_by_test_id("tab-admin").click()
                    p_adm.get_by_test_id("admin-leave-card").wait_for(state="visible", timeout=10000)
                    expect(p_adm.get_by_test_id("admin-leave-wf-status")).to_contain_text("Quy trình sẵn sàng")
                    p_adm.get_by_test_id("admin-holiday-date").fill("2026-09-02")
                    p_adm.get_by_test_id("admin-holiday-name").fill("Quốc khánh 2/9")
                    p_adm.get_by_test_id("admin-holiday-add-btn").click()
                    expect(p_adm.get_by_test_id("admin-holidays-table")).to_contain_text("Quốc khánh 2/9", timeout=10000)
                    p_adm.locator('[data-testid^="admin-holiday-del-"]').first.click()
                    expect(p_adm.get_by_test_id("admin-leave-card")).not_to_contain_text("Quốc khánh 2/9", timeout=10000)
                    p_adm.get_by_test_id("admin-leave-people-link").click()
                    p_adm.get_by_test_id("workflow-people-view").wait_for(state="visible", timeout=10000)

                    # 1. Nhân viên vào Nghỉ phép -> Tạo đơn Sick kèm ảnh -> xem số ngày server -> Xem lại -> Nộp -> Ký -> Chờ Văn phòng
                    p_emp.get_by_test_id("nav-leave").click()
                    p_emp.get_by_test_id("leave-list-view").wait_for(state="visible", timeout=10000)
                    expect(p_emp.get_by_test_id("leave-tab-inbox")).to_have_count(0)  # nhân viên thường không có tab Chờ tôi xử lý

                    p_emp.get_by_test_id("leave-new-btn").click()
                    p_emp.get_by_test_id("leave-form-view").wait_for(state="visible", timeout=10000)
                    expect(p_emp.get_by_test_id("leave-emp-name")).to_contain_text("Nguyễn An")

                    p_emp.get_by_test_id("leave-type-select").select_option("sick")
                    p_emp.get_by_test_id("leave-start-date").fill("2026-08-03")
                    p_emp.get_by_test_id("leave-end-date").fill("2026-08-04")
                    expect(p_emp.get_by_test_id("leave-working-days")).to_contain_text("2 ngày làm việc", timeout=10000)

                    with p_emp.expect_response(lambda r: "/api/leave/attachments" in r.url and r.request.method == "POST") as up_res:
                        p_emp.get_by_test_id("leave-file-input-medical_certificate_file_id").set_input_files(str(med_png))
                    assert up_res.value.status == 201
                    p_emp.get_by_test_id("leave-remove-extra-file-medical_certificate_file_id").wait_for(state="visible", timeout=10000)

                    p_emp.get_by_test_id("leave-reason").fill("Sốt siêu vi, có giấy chỉ định nghỉ 2 ngày của bác sĩ.")
                    p_emp.get_by_test_id("leave-contact-info").fill("0909123456")
                    p_emp.get_by_test_id("leave-commitment-checkbox").check()

                    # Ảnh 1 & 2: Form (desktop + mobile)
                    _snap_desktop_and_mobile(p_emp, shot_dir, "form")

                    # Nút Xem lại rồi Xác nhận nộp đơn
                    p_emp.get_by_test_id("leave-review-btn").click()
                    p_emp.get_by_test_id("leave-review-modal").wait_for(state="visible")
                    with p_emp.expect_response(lambda r: "/api/leave/requests/" in r.url and r.url.endswith("/submit")) as sub_res:
                        p_emp.get_by_test_id("leave-review-confirm-submit").click()
                    assert sub_res.value.status == 200
                    p_emp.get_by_test_id("leave-detail-view").wait_for(state="visible", timeout=15000)
                    p_emp.wait_for_url(re.compile(r".*/leave/\d+$"), timeout=10000)
                    req1_id = int(re.search(r"/leave/(\d+)$", p_emp.url).group(1))
                    p_emp.get_by_test_id("leave-sign-guidance").wait_for(state="visible", timeout=10000)
                    expect(p_emp.get_by_test_id("leave-detail-status")).to_contain_text("Chờ nhân viên ký")

                    # Ảnh 3 & 4: Chi tiết đang chờ ký (desktop + mobile)
                    _snap_desktop_and_mobile(p_emp, shot_dir, "detail_pending_sign")

                    # Ký Bước 1
                    _sign_leave_in_ui(p_emp, TEST_SIGN_PIN)
                    expect(p_emp.get_by_test_id("leave-detail-status")).to_contain_text("Chờ Văn phòng", timeout=15000)
                    expect(p_emp.get_by_test_id("leave-action-card")).to_be_visible()  # vẫn còn nút Rút đơn ở Node 02

                    # 7 & 2. Văn phòng bấm thông báo chuông -> điều hướng thẳng /leave/{req1_id}, và kiểm tra tab Chờ tôi xử lý
                    p_off.get_by_test_id("tab-leave").click()
                    p_off.get_by_test_id("leave-list-view").wait_for(state="visible", timeout=10000)
                    p_off.get_by_test_id("leave-tab-inbox").wait_for(state="visible", timeout=10000)
                    expect(p_off.get_by_test_id("leave-inbox-badge")).to_have_text("1")
                    p_off.get_by_test_id("leave-tab-inbox").click()
                    p_off.get_by_test_id(f"leave-row-{req1_id}").wait_for(state="visible", timeout=10000)

                    # Ảnh 5 & 6: Danh sách đơn (desktop + mobile)
                    _snap_desktop_and_mobile(p_off, shot_dir, "list")

                    p_off.get_by_test_id("notif-bell").click()
                    p_off.get_by_test_id("notif-dropdown").wait_for(state="visible", timeout=10000)
                    p_off.locator('[data-testid^="notif-item-"]').first.click()
                    p_off.get_by_test_id("leave-detail-view").wait_for(state="visible", timeout=15000)
                    assert p_off.url.endswith(f"/leave/{req1_id}"), f"Expected /leave/{req1_id}, got {p_off.url}"

                    # Văn phòng ký Bước 2 -> Chờ phê duyệt
                    _sign_leave_in_ui(p_off, TEST_SIGN_PIN)
                    expect(p_off.get_by_test_id("leave-detail-status")).to_contain_text("Chờ phê duyệt", timeout=15000)

                    # Nhân viên khi đơn đã qua Node 03 -> không còn nút Rút/Ký nào
                    p_emp.reload(wait_until="networkidle")
                    expect(p_emp.get_by_test_id("leave-detail-status")).to_contain_text("Chờ phê duyệt", timeout=10000)
                    expect(p_emp.get_by_test_id("leave-action-card")).to_have_count(0)

                    # 3. Sếp duyệt Bước 3 -> Đã duyệt, tải PDF, xác minh thấy 3 chữ ký hợp lệ
                    p_boss.get_by_test_id("nav-leave").click()
                    p_boss.get_by_test_id("leave-tab-inbox").click()
                    p_boss.get_by_test_id(f"leave-row-{req1_id}").wait_for(state="visible", timeout=10000)
                    p_boss.get_by_test_id(f"leave-row-{req1_id}").click()
                    p_boss.get_by_test_id("leave-detail-view").wait_for(state="visible", timeout=15000)

                    _sign_leave_in_ui(p_boss, TEST_SIGN_PIN)
                    p_boss.get_by_test_id("leave-approved-banner").wait_for(state="visible", timeout=15000)
                    expect(p_boss.get_by_test_id("leave-detail-status")).to_contain_text("Đã duyệt")

                    with p_boss.expect_download() as dl_info:
                        p_boss.get_by_test_id("leave-download-final-pdf").click()
                    dl_path = dl_info.value.path()
                    assert dl_path is not None and Path(dl_path).read_bytes().startswith(b"%PDF-")

                    p_boss.get_by_test_id("leave-verify-btn").click()
                    p_boss.get_by_test_id("leave-verify-results").wait_for(state="visible", timeout=15000)
                    expect(p_boss.get_by_test_id("leave-verify-results")).to_contain_text("Tất cả 3 chữ ký đều hợp lệ")

                    # Ảnh 7 & 8: Chi tiết đã duyệt (desktop + mobile)
                    _snap_desktop_and_mobile(p_boss, shot_dir, "detail_approved")

                    # 4. Nhánh Trả lại -> Nhân viên thấy lý do -> Sửa & nộp lại v2 -> Ký -> Duyệt -> v1 vẫn xem/tải & Đã thay thế
                    p_emp.get_by_test_id("nav-leave").click()
                    p_emp.get_by_test_id("leave-new-btn").click()
                    p_emp.get_by_test_id("leave-type-select").select_option("annual")
                    p_emp.get_by_test_id("leave-start-date").fill("2026-08-10")
                    p_emp.get_by_test_id("leave-end-date").fill("2026-08-12")
                    p_emp.get_by_test_id("leave-extra-remaining_annual_days").fill("1")
                    expect(p_emp.get_by_test_id("leave-soft-warnings")).to_contain_text("vượt quá", timeout=10000)
                    p_emp.get_by_test_id("leave-reason").fill("Nghỉ phép năm thăm gia đình")
                    p_emp.get_by_test_id("leave-contact-info").fill("0909777888")
                    p_emp.get_by_test_id("leave-handover-user").select_option(str(office.uid))
                    p_emp.get_by_test_id("leave-handover-notes").fill("Bàn giao sơ bộ")
                    p_emp.get_by_test_id("leave-commitment-checkbox").check()
                    p_emp.get_by_test_id("leave-submit-btn").click()
                    p_emp.get_by_test_id("leave-sign-panel").wait_for(state="visible", timeout=15000)
                    p_emp.wait_for_url(re.compile(r".*/leave/\d+$"), timeout=10000)
                    req2_id = int(re.search(r"/leave/(\d+)$", p_emp.url).group(1))
                    _sign_leave_in_ui(p_emp, TEST_SIGN_PIN)
                    expect(p_emp.get_by_test_id("leave-detail-status")).to_contain_text("Chờ Văn phòng", timeout=15000)

                    # Văn phòng mở hộp thoại Trả lại
                    p_off.goto(f"{base_url}/leave/{req2_id}", wait_until="networkidle")
                    p_off.get_by_test_id("leave-return-open-btn").click()
                    p_off.get_by_test_id("leave-return-modal").wait_for(state="visible")
                    p_off.get_by_test_id("leave-return-reason-input").fill("Cần ghi rõ đầu mối tiếp nhận bàn giao từng hạng mục.")

                    # Ảnh 9 & 10: Hộp thoại Trả lại (desktop + mobile)
                    _snap_desktop_and_mobile(p_off, shot_dir, "return_dialog")

                    p_off.get_by_test_id("leave-return-pin-input").fill(TEST_SIGN_PIN)
                    p_off.get_by_test_id("leave-return-submit-btn").click()
                    p_off.get_by_test_id("leave-return-modal").wait_for(state="detached", timeout=15000)
                    expect(p_off.get_by_test_id("leave-detail-status")).to_contain_text("Bị trả lại")

                    # Nhân viên xem lý do trả lại, bấm Sửa và nộp lại -> v2
                    p_emp.reload(wait_until="networkidle")
                    expect(p_emp.get_by_test_id("leave-return-reason-banner")).to_contain_text("Cần ghi rõ đầu mối")
                    p_emp.get_by_test_id("leave-resubmit-btn").click()
                    p_emp.get_by_test_id("leave-form-view").wait_for(state="visible", timeout=15000)
                    expect(p_emp.get_by_test_id("leave-edit-return-reason")).to_contain_text("Cần ghi rõ đầu mối")
                    p_emp.get_by_test_id("leave-handover-notes").fill("Đã cập nhật chi tiết từng đầu mối bàn giao.")
                    p_emp.get_by_test_id("leave-submit-btn").click()
                    p_emp.get_by_test_id("leave-detail-view").wait_for(state="visible", timeout=15000)
                    p_emp.wait_for_url(re.compile(r".*/leave/\d+$"), timeout=10000)
                    expect(p_emp.get_by_test_id("leave-detail-version")).to_have_text("v2", timeout=10000)

                    # Ký v2 qua 3 bước
                    _sign_leave_in_ui(p_emp, TEST_SIGN_PIN)
                    p_off.reload(wait_until="networkidle")
                    _sign_leave_in_ui(p_off, TEST_SIGN_PIN)
                    p_boss.goto(f"{base_url}/leave/{req2_id}", wait_until="networkidle")
                    _sign_leave_in_ui(p_boss, TEST_SIGN_PIN)
                    expect(p_boss.get_by_test_id("leave-detail-status")).to_contain_text("Đã duyệt", timeout=15000)

                    # v1 vẫn xem/tải được & gắn nhãn Đã thay thế
                    expect(p_boss.get_by_test_id("leave-version-status-1")).to_contain_text("Đã thay thế")
                    p_boss.get_by_test_id("leave-version-tab-1").click()
                    p_boss.get_by_test_id("leave-pdf-section").get_by_test_id("pdf-canvas").wait_for(state="visible", timeout=15000)
                    with p_boss.expect_download() as dl_v1:
                        p_boss.get_by_test_id("leave-download-pdf-btn").click()
                    assert dl_v1.value.suggested_filename == f"{p_boss.get_by_test_id('leave-detail-code').inner_text().strip()}-v1.pdf"

                    # 5a. Nhánh Từ chối ở Node 03
                    r3 = emp.post("/api/leave/requests", json={
                        "leave_type_code": "unpaid",
                        "start_date": "2026-08-18",
                        "end_date": "2026-08-18",
                        "reason": "Xin nghỉ 1 ngày việc gia đình",
                        "contact_info": "0909333444",
                        "handover_name": "Trần Văn Phòng",
                        "handover_notes": "Đã bàn giao",
                        "commitment_accepted": True,
                        "extra_fields": {},
                    }).json()
                    req3_id = r3["id"]
                    emp.post(f"/api/leave/requests/{req3_id}/submit")
                    p_emp.goto(f"{base_url}/leave/{req3_id}", wait_until="networkidle")
                    _sign_leave_in_ui(p_emp, TEST_SIGN_PIN)
                    p_off.goto(f"{base_url}/leave/{req3_id}", wait_until="networkidle")
                    _sign_leave_in_ui(p_off, TEST_SIGN_PIN)
                    p_boss.goto(f"{base_url}/leave/{req3_id}", wait_until="networkidle")
                    p_boss.get_by_test_id("leave-reject-open-btn").click()
                    p_boss.get_by_test_id("leave-reject-modal").wait_for(state="visible")
                    p_boss.get_by_test_id("leave-reject-reason-input").fill("Không đủ nhân sự trực ngày 18/08")
                    p_boss.get_by_test_id("leave-reject-pin-input").fill(TEST_SIGN_PIN)
                    p_boss.get_by_test_id("leave-reject-submit-btn").click()
                    p_boss.get_by_test_id("leave-reject-modal").wait_for(state="detached", timeout=15000)
                    expect(p_boss.get_by_test_id("leave-detail-status")).to_contain_text("Bị từ chối")
                    expect(p_boss.get_by_test_id("leave-reject-reason-banner")).to_contain_text("Không đủ nhân sự trực")

                    # 5b. Nhánh Rút đơn ở Node 02
                    r4 = emp.post("/api/leave/requests", json={
                        "leave_type_code": "unpaid",
                        "start_date": "2026-08-25",
                        "end_date": "2026-08-25",
                        "reason": "Xin nghỉ 1 ngày dự kiến",
                        "contact_info": "0909555666",
                        "handover_name": "Trần Văn Phòng",
                        "handover_notes": "Đã bàn giao",
                        "commitment_accepted": True,
                        "extra_fields": {},
                    }).json()
                    req4_id = r4["id"]
                    emp.post(f"/api/leave/requests/{req4_id}/submit")
                    p_emp.goto(f"{base_url}/leave/{req4_id}", wait_until="networkidle")
                    _sign_leave_in_ui(p_emp, TEST_SIGN_PIN)
                    expect(p_emp.get_by_test_id("leave-detail-status")).to_contain_text("Chờ Văn phòng")
                    p_emp.get_by_test_id("leave-withdraw-open-btn").click()
                    p_emp.get_by_test_id("leave-withdraw-modal").wait_for(state="visible")
                    p_emp.get_by_test_id("leave-withdraw-reason-input").fill("Thay đổi kế hoạch cá nhân")
                    p_emp.get_by_test_id("leave-withdraw-submit-btn").click()
                    p_emp.get_by_test_id("leave-withdraw-modal").wait_for(state="detached", timeout=15000)
                    expect(p_emp.get_by_test_id("leave-detail-status")).to_contain_text("Đã rút")

                    # 6. Người ngoài mở /leave/{req1_id} -> 404 + không hiện nút hành động
                    p_out.goto(f"{base_url}/leave/{req1_id}", wait_until="networkidle")
                    p_out.get_by_test_id("leave-detail-404").wait_for(state="visible", timeout=10000)
                    expect(p_out.get_by_test_id("leave-action-card")).to_have_count(0)

                    # 8. Không external network, không uncaught error, không lỗi CSP, không localStorage/sessionStorage
                    for k, (ctx_s, page_s, ext, errs) in sessions.items():
                        assert ext == [], f"[{k}] External requests leaked: {ext}"
                        assert errs == [], f"[{k}] Uncaught page errors: {errs}"
                        assert console_issues[k] == [], f"[{k}] Console/CSP errors: {console_issues[k]}"
                        assert page_s.evaluate("() => localStorage.length + sessionStorage.length") == 0

                    # Kiểm tra đủ 10 file ảnh đã chụp
                    expected_shots = [
                        f"lv5_{vp}_{sc}.png"
                        for vp in ("desktop", "mobile")
                        for sc in ("form", "list", "detail_pending_sign", "detail_approved", "return_dialog")
                    ]
                    for fname in expected_shots:
                        fp = shot_dir / fname
                        assert fp.is_file() and fp.stat().st_size > 5000, f"Thiếu ảnh chụp {fp}"
                finally:
                    for ctx_s, *_ in sessions.values():
                        ctx_s.close()
                    browser.close()
        finally:
            server.should_exit = True
            t.join(timeout=5)
