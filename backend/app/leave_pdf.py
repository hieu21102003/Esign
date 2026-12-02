"""Bộ sinh PDF song ngữ (VI/EN) chuẩn A4 cho Đơn xin nghỉ phép dùng ReportLab + font NotoSans nhúng (OFL-1.1)."""
from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Optional
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import BaseDocTemplate, Flowable, Frame, KeepTogether, PageTemplate, Paragraph, Spacer, Table, TableStyle

PAGE_W, PAGE_H = A4  # 595.28 x 841.89 pt
MARGIN_L = 34.0
MARGIN_R = 34.0
MARGIN_T = 24.0
MARGIN_B = 30.0
CONTENT_W = PAGE_W - MARGIN_L - MARGIN_R  # ~527.28 pt

SIGN_SLOT_DEFS: tuple[dict[str, Any], ...] = (
    {
        "stage_order": 1,
        "title_vi": "1. Người đề nghị",
        "title_en": "Applicant",
        "reason_vi": "Đã lập và xác nhận đơn",
        "reason_en": "Submitted and confirmed",
    },
    {
        "stage_order": 2,
        "title_vi": "2. Văn phòng kiểm tra",
        "title_en": "Office verification",
        "reason_vi": "Đã kiểm tra thông tin",
        "reason_en": "Verified",
    },
    {
        "stage_order": 3,
        "title_vi": "3. Người phê duyệt",
        "title_en": "Approver",
        "reason_vi": "Phê duyệt",
        "reason_en": "Approved",
    },
)

_FONTS_REGISTERED = False


def _fonts_dir() -> Path:
    candidates = [
        Path(__file__).resolve().parent.parent / "fonts",
        Path("/app/fonts"),
    ]
    for p in candidates:
        if (p / "NotoSans-Regular.ttf").is_file() and (p / "NotoSans-Italic.ttf").is_file():
            return p
    raise RuntimeError(
        "Thiếu bộ font NotoSans (NotoSans-Regular.ttf / NotoSans-Italic.ttf) trong backend/fonts/"
    )


def _ensure_fonts() -> None:
    global _FONTS_REGISTERED
    if _FONTS_REGISTERED and "NotoSans" in pdfmetrics.getRegisteredFontNames():
        return
    fdir = _fonts_dir()
    pdfmetrics.registerFont(TTFont("NotoSans", str(fdir / "NotoSans-Regular.ttf")))
    bold_p = fdir / "NotoSans-Bold.ttf"
    italic_p = fdir / "NotoSans-Italic.ttf"
    bi_p = fdir / "NotoSans-BoldItalic.ttf"
    pdfmetrics.registerFont(TTFont("NotoSans-Bold", str(bold_p if bold_p.is_file() else fdir / "NotoSans-Regular.ttf")))
    pdfmetrics.registerFont(TTFont("NotoSans-Italic", str(italic_p)))
    pdfmetrics.registerFont(
        TTFont("NotoSans-BoldItalic", str(bi_p if bi_p.is_file() else italic_p))
    )
    pdfmetrics.registerFontFamily(
        "NotoSans",
        normal="NotoSans",
        bold="NotoSans-Bold",
        italic="NotoSans-Italic",
        boldItalic="NotoSans-BoldItalic",
    )
    _FONTS_REGISTERED = True


def _esc(val: Any) -> str:
    txt = "" if val is None else str(val)
    return escape(txt).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")


def _bilingual_cell(vi: str, en: str, style_vi: ParagraphStyle, style_en: ParagraphStyle) -> list[Paragraph]:
    return [Paragraph(_esc(vi), style_vi), Paragraph(_esc(en), style_en)]


class _SignatureSectionFlowable(Flowable):
    """Khối Mục V (tiêu đề song ngữ + 3 khung ký cố định 170x70pt) không bị ngắt trang giữa chừng."""

    def __init__(self, width: float, out_slots: list[dict[str, Any]]):
        super().__init__()
        self.width = float(width)
        self._out_slots = out_slots
        self.heading_h = 28.0
        self.header_band_h = 26.0
        self.sign_box_h = 74.0
        self.footer_caption_h = 12.0
        self.card_h = self.header_band_h + self.sign_box_h + self.footer_caption_h
        self.height = self.heading_h + self.card_h
        self.col_w = 172.0
        self.gap = max(2.0, (self.width - 3.0 * self.col_w) / 2.0)

    def wrap(self, availWidth, availHeight):  # noqa: N802
        return self.width, self.height

    def draw(self):
        c = self.canv
        page_num = int(c.getPageNumber())
        c.saveState()

        # Thanh tiêu đề Mục V
        bar_y = self.height - 23.0
        c.setFillColor(colors.HexColor("#E8EEF5"))
        c.rect(0, bar_y, self.width, 22.0, stroke=0, fill=1)
        c.setFillColor(colors.HexColor("#1E3A5F"))
        c.setFont("NotoSans-Bold", 9.2)
        c.drawString(6, bar_y + 12.0, "V. XÁC NHẬN VÀ PHÊ DUYỆT")
        c.setFillColor(colors.HexColor("#4B5563"))
        c.setFont("NotoSans-Italic", 7.5)
        c.drawString(6, bar_y + 3.0, "CONFIRMATION AND APPROVAL")

        self._out_slots.clear()
        for idx, slot_def in enumerate(SIGN_SLOT_DEFS):
            x = idx * (self.col_w + self.gap)
            # Khung ngoài cột ký
            c.setStrokeColor(colors.HexColor("#94A3B8"))
            c.setLineWidth(0.75)
            c.rect(x, 0, self.col_w, self.card_h, stroke=1, fill=0)

            # Vùng tiêu đề vai trò (trên cùng, tách biệt khỏi vùng chữ ký)
            hdr_y = self.footer_caption_h + self.sign_box_h
            c.setFillColor(colors.HexColor("#F8FAFC"))
            c.rect(x, hdr_y, self.col_w, self.header_band_h, stroke=1, fill=1)
            c.setFillColor(colors.HexColor("#0F172A"))
            c.setFont("NotoSans-Bold", 8.4)
            c.drawCentredString(x + self.col_w / 2.0, hdr_y + 15.0, slot_def["title_vi"])
            c.setFillColor(colors.HexColor("#4B5563"))
            c.setFont("NotoSans-Italic", 7.3)
            c.drawCentredString(x + self.col_w / 2.0, hdr_y + 4.5, slot_def["title_en"])

            # Đường phân cách vùng hướng dẫn nhỏ ở đáy ngoài khung ký thực tế
            c.setStrokeColor(colors.HexColor("#CBD5E1"))
            c.setLineWidth(0.5)
            c.line(x, self.footer_caption_h, x + self.col_w, self.footer_caption_h)
            c.setFillColor(colors.HexColor("#64748B"))
            c.setFont("NotoSans-Italic", 6.6)
            c.drawCentredString(
                x + self.col_w / 2.0, 3.8, "Ký số nội bộ / Digital signature area"
            )

            # Tọa độ tuyệt đối trang PDF (pt, gốc dưới-trái): kích thước chuẩn 170 x 70 pt
            lx1 = x + 1.0
            ly1 = self.footer_caption_h + 2.0
            lx2 = lx1 + 170.0
            ly2 = ly1 + 70.0
            ax1, ay1 = c.absolutePosition(lx1, ly1)
            ax2, ay2 = c.absolutePosition(lx2, ly2)

            self._out_slots.append(
                {
                    "stage_order": slot_def["stage_order"],
                    "page": page_num,
                    "box": [round(ax1, 2), round(ay1, 2), round(ax2, 2), round(ay2, 2)],
                    "reason_vi": slot_def["reason_vi"],
                    "reason_en": slot_def["reason_en"],
                }
            )

        c.restoreState()


def _format_extra_value(spec: dict[str, Any], raw_val: Any, attachment_names: dict[str, str]) -> tuple[str, str]:
    """Chuyển đổi giá trị trường động sang cặp nhãn hiển thị (VI, EN)."""
    ftype = spec.get("type", "text")
    if raw_val is None or raw_val == "":
        return "—", "—"
    if ftype == "select":
        for opt in spec.get("options") or []:
            if opt.get("value") == raw_val:
                return str(opt.get("label_vi") or raw_val), str(opt.get("label_en") or raw_val)
        return str(raw_val), str(raw_val)
    if ftype == "file":
        fname = attachment_names.get(str(raw_val)) or f"Tệp đính kèm ({raw_val})"
        return fname, fname
    if ftype == "boolean":
        return ("Có", "Yes") if raw_val else ("Không", "No")
    return str(raw_val), str(raw_val)


def render_leave_pdf(
    request,
    version,
    employee,
    leave_type,
    *,
    attachment_names: Optional[dict[str, str]] = None,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Sinh PDF đơn xin nghỉ phép A4 song ngữ (VI/EN) cùng tọa độ 3 khung chữ ký cố định."""
    _ensure_fonts()

    form_data: dict[str, Any] = dict(getattr(version, "form_data", None) or {})
    att_map: dict[str, str] = {}
    for item in form_data.get("attachments") or []:
        if isinstance(item, dict) and item.get("file_id") and item.get("file_name"):
            att_map[str(item["file_id"])] = str(item["file_name"])
    if attachment_names:
        for k, v in attachment_names.items():
            if v:
                att_map[str(k)] = str(v)

    s_title_vi = ParagraphStyle(
        "LeaveTitleVi", fontName="NotoSans-Bold", fontSize=14, leading=18,
        alignment=1, textColor=colors.HexColor("#0F172A"),
    )
    s_title_en = ParagraphStyle(
        "LeaveTitleEn", fontName="NotoSans-Italic", fontSize=10, leading=13,
        alignment=1, textColor=colors.HexColor("#4B5563"),
    )
    s_meta = ParagraphStyle(
        "LeaveMeta", fontName="NotoSans", fontSize=8.5, leading=12,
        alignment=1, textColor=colors.HexColor("#334155"),
    )
    s_sec_vi = ParagraphStyle(
        "SecVi", fontName="NotoSans-Bold", fontSize=9.5, leading=12,
        textColor=colors.HexColor("#1E3A5F"),
    )
    s_sec_en = ParagraphStyle(
        "SecEn", fontName="NotoSans-Italic", fontSize=7.8, leading=10,
        textColor=colors.HexColor("#4B5563"),
    )
    s_lbl_vi = ParagraphStyle(
        "LblVi", fontName="NotoSans-Bold", fontSize=8.6, leading=11.5,
        textColor=colors.HexColor("#1E293B"),
    )
    s_lbl_en = ParagraphStyle(
        "LblEn", fontName="NotoSans-Italic", fontSize=7.4, leading=9.5,
        textColor=colors.HexColor("#4B5563"),
    )
    s_val_vi = ParagraphStyle(
        "ValVi", fontName="NotoSans", fontSize=9.0, leading=12.5,
        textColor=colors.HexColor("#0F172A"),
    )
    s_val_en = ParagraphStyle(
        "ValEn", fontName="NotoSans-Italic", fontSize=7.6, leading=10.0,
        textColor=colors.HexColor("#4B5563"),
    )

    def _section_header(vi: str, en: str) -> Table:
        tbl = Table(
            [[[Paragraph(_esc(vi), s_sec_vi), Paragraph(_esc(en), s_sec_en)]]],
            colWidths=[CONTENT_W],
        )
        tbl.setStyle(
            TableStyle(
                [
                    ("FONTNAME", (0, 0), (-1, -1), "NotoSans"),
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#E8EEF5")),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                ]
            )
        )
        return tbl

    def _kv_table(rows_data: list[tuple[str, str, str, str]]) -> Table:
        tbl_rows = []
        for l_vi, l_en, v_vi, v_en in rows_data:
            left = _bilingual_cell(l_vi, l_en, s_lbl_vi, s_lbl_en)
            right = [Paragraph(_esc(v_vi), s_val_vi)]
            if v_en and v_en != v_vi:
                right.append(Paragraph(_esc(v_en), s_val_en))
            tbl_rows.append([left, right])
        tbl = Table(tbl_rows, colWidths=[168.0, CONTENT_W - 168.0], repeatRows=0)
        tbl.setStyle(
            TableStyle(
                [
                    ("FONTNAME", (0, 0), (-1, -1), "NotoSans"),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("GRID", (0, 0), (-1, -1), 0.45, colors.HexColor("#CBD5E1")),
                    ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F8FAFC")),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                ]
            )
        )
        return tbl

    req_code = getattr(request, "request_code", "")
    ver_no = getattr(version, "version_no", 1)
    created_at = getattr(version, "created_at", None) or getattr(request, "created_at", None)
    created_str = created_at.strftime("%d/%m/%Y %H:%M UTC") if created_at else "—"

    story: list[Any] = [
        Paragraph("ĐƠN XIN NGHỈ PHÉP", s_title_vi),
        Paragraph("LEAVE REQUEST FORM", s_title_en),
        Spacer(1, 2),
        Paragraph(
            f"Mã đơn / Code: <b>{_esc(req_code)}</b> &nbsp;|&nbsp; Phiên bản / Version: <b>v{int(ver_no)}</b>"
            f" &nbsp;|&nbsp; Ngày tạo / Created: <b>{_esc(created_str)}</b>",
            s_meta,
        ),
        Spacer(1, 5),
    ]

    # I. Thông tin nhân viên
    emp_name = (getattr(employee, "display_name", "") or "").strip() or getattr(employee, "username", "")
    emp_title = (getattr(employee, "job_title", "") or "").strip() or "—"
    emp_dept = (getattr(employee, "department", "") or "").strip() or "—"
    emp_uname = getattr(employee, "username", "")
    story.append(_section_header("I. THÔNG TIN NHÂN VIÊN", "I. EMPLOYEE INFORMATION"))
    story.append(
        _kv_table(
            [
                ("Họ và tên", "Full name", emp_name, ""),
                ("Chức danh", "Job title", emp_title, ""),
                ("Phòng ban", "Department", emp_dept, ""),
                ("Tên đăng nhập", "Username", emp_uname, ""),
            ]
        )
    )
    story.append(Spacer(1, 4))

    # II. Thông tin nghỉ phép
    start_d = getattr(version, "start_date", None)
    end_d = getattr(version, "end_date", None)
    wdays = int(getattr(version, "working_days", 0) or 0)
    paid_vi, paid_en = ("Hưởng lương", "Paid") if getattr(leave_type, "paid", False) else ("Không hưởng lương", "Unpaid")

    leave_rows: list[tuple[str, str, str, str]] = [
        ("Loại nghỉ phép", "Leave type", getattr(leave_type, "name_vi", ""), getattr(leave_type, "name_en", "")),
        ("Chế độ lương", "Pay status", paid_vi, paid_en),
        (
            "Thời gian nghỉ",
            "Leave period",
            f"Từ {start_d.strftime('%d/%m/%Y')} đến {end_d.strftime('%d/%m/%Y')}" if start_d and end_d else "—",
            f"From {start_d.isoformat()} to {end_d.isoformat()}" if start_d and end_d else "",
        ),
        ("Số ngày làm việc", "Working days", f"{wdays} ngày làm việc", f"{wdays} working day(s)"),
    ]

    def _sub_band(vi: str, en: str) -> Table:
        tbl = Table(
            [[_bilingual_cell(vi, en, s_lbl_vi, s_lbl_en)]],
            colWidths=[CONTENT_W],
        )
        tbl.setStyle(
            TableStyle(
                [
                    ("FONTNAME", (0, 0), (-1, -1), "NotoSans"),
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
                    ("LINEABOVE", (0, 0), (-1, 0), 0.45, colors.HexColor("#CBD5E1")),
                    ("LINEBELOW", (0, 0), (-1, -1), 0.45, colors.HexColor("#CBD5E1")),
                    ("LINEBEFORE", (0, 0), (0, -1), 0.45, colors.HexColor("#CBD5E1")),
                    ("LINEAFTER", (-1, 0), (-1, -1), 0.45, colors.HexColor("#CBD5E1")),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                ]
            )
        )
        tbl.keepWithNext = True
        return tbl

    s_body_para = ParagraphStyle(
        "BodyPara", fontName="NotoSans", fontSize=9.0, leading=13.0,
        leftIndent=8, rightIndent=8, spaceBefore=2, spaceAfter=2,
        textColor=colors.HexColor("#0F172A"),
    )
    s_body_para_en = ParagraphStyle(
        "BodyParaEn", fontName="NotoSans-Italic", fontSize=7.6, leading=10.5,
        leftIndent=8, rightIndent=8, spaceBefore=0, spaceAfter=3,
        textColor=colors.HexColor("#4B5563"),
    )

    def _append_narrative(vi_label: str, en_label: str, raw_text: str, en_text: str = "") -> None:
        story.append(_sub_band(vi_label, en_label))
        lines = (raw_text or "—").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        for ln in lines:
            txt = ln.strip()
            if txt:
                story.append(Paragraph(escape(txt), s_body_para))
        if en_text:
            story.append(Paragraph(escape(en_text), s_body_para_en))
        story.append(Spacer(1, 3))

    extra_values = form_data.get("extra_fields") or {}
    file_names_listed: list[str] = []
    for spec in (getattr(leave_type, "field_schema", None) or []):
        key = spec["key"]
        raw_v = extra_values.get(key)
        if spec.get("type") == "file" and raw_v:
            resolved_name = att_map.get(str(raw_v)) or str(raw_v)
            file_names_listed.append(resolved_name)
        v_vi, v_en = _format_extra_value(spec, raw_v, att_map)
        leave_rows.append((spec.get("label_vi") or key, spec.get("label_en") or "", v_vi, v_en))

    for item in form_data.get("attachments") or []:
        if isinstance(item, dict) and item.get("file_name") and item["file_name"] not in file_names_listed:
            file_names_listed.append(str(item["file_name"]))

    leave_rows.append(
        ("Thông tin liên hệ khi nghỉ", "Contact during leave", str(form_data.get("contact_info") or "—"), "")
    )
    if file_names_listed:
        files_text = "\n".join(f"- {name}" for name in file_names_listed)
        leave_rows.append(("Tài liệu đính kèm", "Attached files", files_text, ""))

    story.append(_section_header("II. THÔNG TIN NGHỈ PHÉP", "II. LEAVE DETAILS"))
    story.append(_kv_table(leave_rows))
    _append_narrative("Lý do xin nghỉ", "Reason for leave", str(form_data.get("reason") or "—"))
    story.append(Spacer(1, 4))

    # III. Bàn giao công việc
    handover_name = (form_data.get("handover_name") or "").strip() or "Không chỉ định"
    handover_name_en = "" if (form_data.get("handover_name") or "").strip() else "Not specified"
    handover_notes = (form_data.get("handover_notes") or "").strip() or "Không có"
    handover_notes_en = "" if (form_data.get("handover_notes") or "").strip() else "None"

    story.append(_section_header("III. BÀN GIAO CÔNG VIỆC", "III. WORK HANDOVER"))
    story.append(
        _kv_table(
            [
                ("Người nhận bàn giao", "Handover recipient", handover_name, handover_name_en),
            ]
        )
    )
    _append_narrative("Nội dung bàn giao", "Handover notes", handover_notes, handover_notes_en)
    story.append(Spacer(1, 4))

    # IV. Cam kết của người đề nghị
    accepted = bool(form_data.get("commitment_accepted"))
    commit_vi = (
        "Tôi cam kết mọi thông tin khai báo trong đơn là đúng sự thật và đã sắp xếp bàn giao "
        "công việc trước khi nghỉ phép."
    )
    commit_en = (
        "I certify that all information stated in this request is accurate and work handover "
        "has been properly arranged prior to my leave."
    )
    status_vi, status_en = ("Đã xác nhận cam kết", "Commitment accepted") if accepted else ("Chưa xác nhận", "Not confirmed")
    sec4_hdr = _section_header("IV. CAM KẾT CỦA NGƯỜI ĐỀ NGHỊ", "IV. APPLICANT DECLARATION")
    sec4_hdr.keepWithNext = True
    commit_tbl = Table(
        [
            [
                [
                    Paragraph(_esc(commit_vi), s_val_vi),
                    Paragraph(_esc(commit_en), s_val_en),
                    Spacer(1, 3),
                    Paragraph(f"<b>{_esc(status_vi)}</b> / <i>{_esc(status_en)}</i>", s_lbl_en),
                ]
            ]
        ],
        colWidths=[CONTENT_W],
    )
    commit_tbl.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), "NotoSans"),
                ("BOX", (0, 0), (-1, -1), 0.45, colors.HexColor("#CBD5E1")),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    commit_tbl.keepWithNext = True

    # V. Xác nhận và phê duyệt (luôn giữ cùng Mục IV trên một trang, không bao giờ đứng một mình)
    sign_slots: list[dict[str, Any]] = []
    story.append(
        KeepTogether(
            [
                sec4_hdr,
                commit_tbl,
                Spacer(1, 5),
                _SignatureSectionFlowable(CONTENT_W, sign_slots),
            ]
        )
    )

    buf = io.BytesIO()

    def _draw_footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont("NotoSans", 7.5)
        canvas.setFillColor(colors.HexColor("#64748B"))
        canvas.drawString(MARGIN_L, 14.0, f"{req_code} (v{int(ver_no)}) - Hệ thống ký số nội bộ esign")
        canvas.drawRightString(PAGE_W - MARGIN_R, 14.0, f"Trang / Page {canvas.getPageNumber()}")
        canvas.restoreState()

    frame = Frame(
        MARGIN_L,
        MARGIN_B,
        CONTENT_W,
        PAGE_H - MARGIN_T - MARGIN_B,
        leftPadding=0,
        bottomPadding=0,
        rightPadding=0,
        topPadding=0,
        id="main",
    )
    doc = BaseDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=MARGIN_L,
        rightMargin=MARGIN_R,
        topMargin=MARGIN_T,
        bottomMargin=MARGIN_B,
        title=f"{req_code} v{ver_no}",
        author=emp_name,
        pageTemplates=[PageTemplate(id="main", frames=[frame], onPage=_draw_footer)],
    )
    def _make_canvas(*args, **kwargs):
        kwargs["initialFontName"] = "NotoSans"
        kwargs["initialFontSize"] = 9
        return Canvas(*args, **kwargs)

    doc.build(story, canvasmaker=_make_canvas)
    if len(sign_slots) != 3:
        raise RuntimeError(f"Không thu được đủ 3 khung ký cố định (chỉ có {len(sign_slots)})")
    return buf.getvalue(), sign_slots
