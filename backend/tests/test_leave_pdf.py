"""Kiểm thử LV2 — Bộ sinh PDF song ngữ (VI/EN) cho Đơn xin nghỉ phép với ReportLab & font NotoSans nhúng."""
from __future__ import annotations

import io
import subprocess
from datetime import date, datetime
from types import SimpleNamespace

from pypdf import PdfReader

from app.leave import BUILTIN_LEAVE_TYPES, seed_leave_types
from app.leave_pdf import render_leave_pdf
from app.models import LeaveRequest, LeaveRequestVersion, LeaveType, User


def _extract_embedded_fonts(reader: PdfReader) -> tuple[set[str], set[str]]:
    """Trả (tên_font_nhúng_ttf, mọi_tên_BaseFont) từ tài nguyên font các trang."""
    ttf_fonts: set[str] = set()
    all_basefonts: set[str] = set()
    for page in reader.pages:
        res = page.get("/Resources")
        if res is None:
            continue
        fonts = res.get("/Font")
        if not fonts:
            continue
        for fref in fonts.values():
            fobj = fref.get_object()
            base = str(fobj.get("/BaseFont") or "")
            all_basefonts.add(base)
            desc = fobj.get("/FontDescriptor")
            if desc is not None:
                dobj = desc.get_object()
                if dobj.get("/FontFile2") is not None or dobj.get("/FontFile3") is not None:
                    ttf_fonts.add(base)
            # Kiểm tra Type0 /DescendantFonts (TrueType Unicode subset của ReportLab)
            if str(fobj.get("/Subtype")) == "/Type0":
                for cid_ref in fobj.get("/DescendantFonts") or []:
                    cid_obj = cid_ref.get_object()
                    cid_desc = cid_obj.get("/FontDescriptor")
                    if cid_desc is not None and cid_desc.get_object().get("/FontFile2") is not None:
                        ttf_fonts.add(base)
    return ttf_fonts, all_basefonts


def _extract_all_text(pdf_bytes: bytes) -> str:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    txt = "\n".join(p.extract_text() or "" for p in reader.pages)
    # Kiểm tra chéo bằng pdftotext (poppler) nếu có trong môi trường test
    try:
        proc = subprocess.run(
            ["pdftotext", "-", "-"],
            input=pdf_bytes,
            capture_output=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            txt += "\n" + proc.stdout.decode("utf-8", "replace")
    except FileNotFoundError:
        pass
    return txt


def _assert_slots_valid(reader: PdfReader, slots: list[dict]) -> None:
    assert len(slots) == 3
    assert [s["stage_order"] for s in slots] == [1, 2, 3]
    assert slots[0]["reason_vi"] == "Đã lập và xác nhận đơn"
    assert slots[0]["reason_en"] == "Submitted and confirmed"
    assert slots[1]["reason_vi"] == "Đã kiểm tra thông tin"
    assert slots[1]["reason_en"] == "Verified"
    assert slots[2]["reason_vi"] == "Phê duyệt"
    assert slots[2]["reason_en"] == "Approved"

    pages_set = {s["page"] for s in slots}
    assert len(pages_set) == 1
    target_page = next(iter(pages_set))
    assert target_page == len(reader.pages)  # 3 khung ký nằm trọn trên trang cuối

    pobj = reader.pages[target_page - 1]
    crop = pobj.cropbox or pobj.mediabox
    bx1, by1 = float(crop.left), float(crop.bottom)
    bx2, by2 = float(crop.right), float(crop.top)

    boxes = []
    for s in slots:
        x1, y1, x2, y2 = s["box"]
        assert x2 - x1 >= 165.0 and y2 - y1 >= 65.0
        assert x1 >= bx1 + 1.0 and y1 >= by1 + 1.0 and x2 <= bx2 - 1.0 and y2 <= by2 - 1.0
        boxes.append((x1, y1, x2, y2))

    # Các ô không chồng lấn nhau theo phương ngang
    for i in range(len(boxes) - 1):
        assert boxes[i][2] < boxes[i + 1][0]


def test_render_all_7_leave_types_vietnamese_and_fonts():
    extra_by_code = {
        "annual": {"remaining_annual_days": 12},
        "sick": {"medical_certificate_file_id": "11111111-1111-1111-1111-111111111111", "medical_facility": "Bệnh viện Bạch Mai"},
        "unpaid": {},
        "personal": {"personal_reason_type": "marriage_self"},
        "compensatory": {"overtime_reference": "Trực vận hành cuối tuần 28/11", "remaining_comp_days": 3},
        "maternity": {"supporting_document_file_id": "22222222-2222-2222-2222-222222222222", "due_or_birth_date": "2027-01-20"},
        "other": {"other_type_description": "Tham dự hội thảo chuyên đề kỹ thuật"},
    }
    att_names = {
        "11111111-1111-1111-1111-111111111111": "giay_kham_benh_vien_bach_mai.pdf",
        "22222222-2222-2222-2222-222222222222": "ho_so_thai_san_khai_sinh.pdf",
    }
    employee = User(
        id=10,
        username="nguyen.van.an",
        display_name="Nguyễn Văn Ân",
        job_title="Kỹ sư Trưởng phòng Thử nghiệm",
        department="Phòng Kỹ thuật & Công nghệ",
        password_hash="x",
    )

    for idx, spec in enumerate(BUILTIN_LEAVE_TYPES, start=1):
        code = spec["code"]
        lt = LeaveType(
            id=idx,
            code=code,
            name_vi=spec["name_vi"],
            name_en=spec["name_en"],
            paid=spec["paid"],
            requires_attachment=spec["requires_attachment"],
            field_schema=spec["field_schema"],
            is_active=True,
            order=spec["order"],
        )
        req = LeaveRequest(
            id=idx,
            request_code=f"LR-2026-{idx:04d}",
            employee_id=employee.id,
            leave_type_id=lt.id,
            current_version=1,
            created_at=datetime(2026, 12, 2, 9, 15),
        )
        ver = LeaveRequestVersion(
            id=idx,
            request_id=req.id,
            version_no=1,
            start_date=date(2026, 12, 7),
            end_date=date(2026, 12, 9),
            working_days=3,
            form_data={
                "leave_type_code": code,
                "reason": f"Nghỉ phép theo quy định ({code}): điều chỉnh kế hoạch công tác & <kiểm tra> dấu tiếng Việt.",
                "contact_info": "0909-123-456 / an.nguyen@example.local",
                "handover_name": "Trần Thị Bình",
                "handover_notes": "Đã bàn giao hồ sơ vận hành & nhật ký hệ thống.",
                "commitment_accepted": True,
                "extra_fields": extra_by_code[code],
                "attachments": [
                    {"file_id": k, "file_name": v}
                    for k, v in att_names.items()
                    if k in extra_by_code[code].values()
                ],
            },
            created_at=datetime(2026, 12, 2, 9, 15),
        )

        pdf_bytes, slots = render_leave_pdf(req, ver, employee, lt, attachment_names=att_names)
        assert pdf_bytes.startswith(b"%PDF-")

        reader = PdfReader(io.BytesIO(pdf_bytes))
        _assert_slots_valid(reader, slots)

        ttf_fonts, all_fonts = _extract_embedded_fonts(reader)
        assert ttf_fonts, f"Không thấy font TrueType nhúng cho {code}: {all_fonts}"
        assert all("NotoSans" in f for f in all_fonts), f"Phát hiện font lạ ngoài NotoSans: {all_fonts}"

        extracted = _extract_all_text(pdf_bytes)
        assert "ĐƠN XIN NGHỈ PHÉP" in extracted
        assert "LEAVE REQUEST FORM" in extracted
        assert f"LR-2026-{idx:04d}" in extracted
        assert "Nguyễn Văn Ân" in extracted
        assert "Trần Thị Bình" in extracted
        assert spec["name_vi"] in extracted

        if code == "sick":
            assert "giay_kham_benh_vien_bach_mai.pdf" in extracted
            assert "Bệnh viện Bạch Mai" in extracted
        if code == "maternity":
            assert "ho_so_thai_san_khai_sinh.pdf" in extracted

        # Lặp lại cho cùng dữ liệu phải ra đúng tọa độ sign_slots giống hệt
        _, slots_repeat = render_leave_pdf(req, ver, employee, lt, attachment_names=att_names)
        assert slots_repeat == slots


def test_render_long_reason_wraps_to_second_page_keeping_3_boxes_together():
    lt = LeaveType(
        id=2,
        code="sick",
        name_vi="Nghỉ ốm / Bệnh tật",
        name_en="Sick Leave",
        paid=True,
        requires_attachment=True,
        field_schema=BUILTIN_LEAVE_TYPES[1]["field_schema"],
        is_active=True,
        order=2,
    )
    employee = SimpleNamespace(
        id=1,
        username="tran.minh.tuan",
        display_name="Trần Minh Tuấn",
        job_title="Chuyên viên Cao cấp",
        department="Ban Quản lý Dự án",
    )
    req = SimpleNamespace(id=1, request_code="LR-2026-0099", created_at=datetime(2026, 12, 2, 10, 0))
    long_reason = "\n".join(
        f"Đoạn {i}: Lý do nghỉ ốm dài ngày để điều trị ngoại trú và theo dõi phục hồi sức khỏe theo chỉ định bác sĩ chuyên khoa & bệnh viện tuyến trung ương (<mẫu kiểm tra {i}>)."
        for i in range(1, 22)
    )
    ver = SimpleNamespace(
        version_no=1,
        start_date=date(2026, 12, 7),
        end_date=date(2026, 12, 18),
        working_days=10,
        created_at=datetime(2026, 12, 2, 10, 0),
        form_data={
            "reason": long_reason,
            "contact_info": "0912345678 - Liên hệ người nhà 0987654321",
            "handover_name": "Lê Hoàng Nam",
            "handover_notes": "\n".join(f"- Hạng mục bàn giao số {k}: theo dõi tiến độ nghiệm thu." for k in range(1, 10)),
            "commitment_accepted": True,
            "extra_fields": {
                "medical_certificate_file_id": "33333333-3333-3333-3333-333333333333",
                "medical_facility": "Bệnh viện Hữu Nghị Việt Đức",
            },
            "attachments": [{"file_id": "33333333-3333-3333-3333-333333333333", "file_name": "giay_xac_nhan_y_te.pdf"}],
        },
    )

    pdf_bytes, slots = render_leave_pdf(req, ver, employee, lt)
    reader = PdfReader(io.BytesIO(pdf_bytes))
    assert len(reader.pages) >= 2
    _assert_slots_valid(reader, slots)
    assert all(s["page"] == len(reader.pages) for s in slots)
    txt = _extract_all_text(pdf_bytes)
    assert "Đoạn 21:" in txt
    assert "giay_xac_nhan_y_te.pdf" in txt


def test_keep_section_iv_and_v_together_short_sick_and_long_reason():
    """Mục IV (Cam kết) và Mục V (3 khung ký) luôn nằm cùng một trang; khung ký không bao giờ đứng cô lập."""
    lt_sick = LeaveType(
        id=2,
        code="sick",
        name_vi="Nghỉ ốm / Bệnh tật",
        name_en="Sick Leave",
        paid=True,
        requires_attachment=True,
        field_schema=BUILTIN_LEAVE_TYPES[1]["field_schema"],
        is_active=True,
        order=2,
    )
    employee = SimpleNamespace(
        id=2,
        username="le.thi.mai",
        display_name="Lê Thị Mai",
        job_title="Kỹ sư Vận hành",
        department="Phòng Điều độ",
    )

    # 1. Đơn sick ngắn gọn -> IV & V cùng trên trang ký
    req_short = SimpleNamespace(id=10, request_code="LR-2026-0201", created_at=datetime(2026, 12, 2, 8, 30))
    ver_short = SimpleNamespace(
        version_no=1,
        start_date=date(2026, 12, 10),
        end_date=date(2026, 12, 10),
        working_days=1,
        created_at=datetime(2026, 12, 2, 8, 30),
        form_data={
            "reason": "Sốt siêu vi cần nghỉ ngơi theo đơn thuốc.",
            "contact_info": "0901234567",
            "handover_name": "Phạm Văn Hải",
            "handover_notes": "Bàn giao ca trực.",
            "commitment_accepted": True,
            "extra_fields": {"medical_certificate_file_id": "aaaaaaaa-0000-0000-0000-000000000001"},
            "attachments": [{"file_id": "aaaaaaaa-0000-0000-0000-000000000001", "file_name": "giay_nghi_om.pdf"}],
        },
    )
    pdf_short, slots_short = render_leave_pdf(req_short, ver_short, employee, lt_sick)
    r_short = PdfReader(io.BytesIO(pdf_short))
    _assert_slots_valid(r_short, slots_short)
    sign_page_short = r_short.pages[slots_short[0]["page"] - 1].extract_text() or ""
    assert "APPLICANT DECLARATION" in sign_page_short
    assert "CONFIRMATION AND APPROVAL" in sign_page_short

    # 2. Quét nhiều độ dài lý do quanh ranh giới ngắt trang -> IV & V không bao giờ tách trang
    req_long = SimpleNamespace(id=11, request_code="LR-2026-0202", created_at=datetime(2026, 12, 2, 8, 45))
    for num_lines in (4, 8, 12, 16, 20, 24, 30):
        long_reason = "\n".join(
            f"Dòng lý do chi tiết số {k}: Nghỉ điều trị phục hồi sức khỏe theo chỉ định bệnh viện tuyến trung ương và theo dõi tái khám."
            for k in range(1, num_lines + 1)
        )
        ver_long = SimpleNamespace(
            version_no=1,
            start_date=date(2026, 12, 14),
            end_date=date(2026, 12, 18),
            working_days=5,
            created_at=datetime(2026, 12, 2, 8, 45),
            form_data={
                "reason": long_reason,
                "contact_info": "0901234567",
                "handover_name": "Phạm Văn Hải",
                "handover_notes": "Bàn giao công việc cho nhóm trực.",
                "commitment_accepted": True,
                "extra_fields": {"medical_certificate_file_id": "aaaaaaaa-0000-0000-0000-000000000002"},
                "attachments": [{"file_id": "aaaaaaaa-0000-0000-0000-000000000002", "file_name": "benh_an.pdf"}],
            },
        )
        pdf_long, slots_long = render_leave_pdf(req_long, ver_long, employee, lt_sick)
        r_long = PdfReader(io.BytesIO(pdf_long))
        _assert_slots_valid(r_long, slots_long)
        sign_page_idx = slots_long[0]["page"] - 1
        sign_page_txt = r_long.pages[sign_page_idx].extract_text() or ""
        assert "IV. CAM" in sign_page_txt or "APPLICANT DECLARATION" in sign_page_txt, (
            f"Với num_lines={num_lines}, Mục V đứng một mình mà thiếu Mục IV trên trang {sign_page_idx + 1}"
        )
        assert "V. XÁC NH" in sign_page_txt or "CONFIRMATION AND APPROVAL" in sign_page_txt
