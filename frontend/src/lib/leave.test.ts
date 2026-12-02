import { describe, expect, it } from "vitest";
import {
  formatFileSize,
  formatLeaveDate,
  formatLeaveDateRange,
  getLeaveStatusMeta,
  getVisibleLeaveActions,
  LEAVE_STATUS_META,
  validateLeaveFormClient,
  type LeavePayloadInput,
  type LeaveRequestStatus,
  type LeaveTypeItem,
} from "./leaveApi";

describe("LV5 leave status, actions, formatting & validation", () => {
  it("provides bilingual Vietnamese and English labels for all 8 statuses", () => {
    const statuses: LeaveRequestStatus[] = [
      "draft",
      "pending_employee_sign",
      "pending_office",
      "pending_approval",
      "approved",
      "returned",
      "rejected",
      "withdrawn",
    ];
    expect(Object.keys(LEAVE_STATUS_META).sort()).toEqual([...statuses].sort());
    for (const s of statuses) {
      const m = getLeaveStatusMeta(s);
      expect(m.vi.length).toBeGreaterThan(0);
      expect(m.en.length).toBeGreaterThan(0);
      expect(["muted", "warn", "ok", "bad"]).toContain(m.tone);
    }
    expect(getLeaveStatusMeta("superseded").vi).toContain("thay thế");
  });

  it("derives visible action buttons strictly from server flags", () => {
    expect(getVisibleLeaveActions(null)).toEqual({
      can_sign: false,
      can_return: false,
      can_reject: false,
      can_withdraw: false,
      can_resubmit: false,
      can_edit_draft: false,
    });

    expect(
      getVisibleLeaveActions({
        permissions: {
          can_sign: true,
          can_return: true,
          can_reject: false,
          can_withdraw: false,
          can_resubmit: false,
          can_edit_draft: false,
        },
        can_sign: false,
      }),
    ).toEqual({
      can_sign: true,
      can_return: true,
      can_reject: false,
      can_withdraw: false,
      can_resubmit: false,
      can_edit_draft: false,
    });

    expect(
      getVisibleLeaveActions({
        can_sign: false,
        can_return: false,
        can_reject: true,
        can_withdraw: true,
        can_resubmit: false,
      }),
    ).toEqual({
      can_sign: false,
      can_return: false,
      can_reject: true,
      can_withdraw: true,
      can_resubmit: false,
      can_edit_draft: false,
    });
  });

  it("formats ISO dates, ranges, and file sizes consistently", () => {
    expect(formatLeaveDate("2026-08-03")).toBe("03/08/2026");
    expect(formatLeaveDate("")).toBe("—");
    expect(formatLeaveDateRange("2026-08-03", "2026-08-03")).toBe("03/08/2026");
    expect(formatLeaveDateRange("2026-08-03", "2026-08-05")).toBe("03/08/2026 – 05/08/2026");
    expect(formatFileSize(512)).toBe("512 B");
    expect(formatFileSize(2048)).toBe("2.0 KB");
    expect(formatFileSize(2 * 1024 * 1024)).toBe("2.00 MB");
  });

  it("validates leave payload client-side and allows optional handover only on sick leave", () => {
    const annualType: LeaveTypeItem = {
      id: 1,
      code: "annual",
      name_vi: "Nghỉ phép năm",
      name_en: "Annual Leave",
      paid: true,
      requires_attachment: false,
      is_active: true,
      order: 1,
      field_schema: [
        {
          key: "remaining_annual_days",
          type: "number",
          required: true,
          label_vi: "Số ngày phép năm còn lại",
          label_en: "Remaining annual days",
          min: 0,
          max: 365,
        },
      ],
    };
    const sickType: LeaveTypeItem = {
      id: 2,
      code: "sick",
      name_vi: "Nghỉ ốm",
      name_en: "Sick Leave",
      paid: true,
      requires_attachment: true,
      is_active: true,
      order: 2,
      field_schema: [
        {
          key: "medical_certificate_file_id",
          type: "file",
          required: true,
          label_vi: "Giấy chứng nhận y tế",
          label_en: "Medical certificate",
        },
      ],
    };

    const baseAnnual: LeavePayloadInput = {
      leave_type_code: "annual",
      start_date: "2026-08-10",
      end_date: "2026-08-05",
      reason: "",
      contact_info: "",
      handover_user_id: null,
      handover_name: "",
      handover_notes: "",
      commitment_accepted: false,
      extra_fields: {},
    };

    const errs1 = validateLeaveFormClient(baseAnnual, annualType);
    expect(errs1.end_date).toBeTruthy();
    expect(errs1.reason).toBeTruthy();
    expect(errs1.contact_info).toBeTruthy();
    expect(errs1.handover_person).toBeTruthy();
    expect(errs1.handover_notes).toBeTruthy();
    expect(errs1["extra.remaining_annual_days"]).toBeTruthy();
    expect(errs1.commitment_accepted).toBeTruthy();

    const validSick: LeavePayloadInput = {
      leave_type_code: "sick",
      start_date: "2026-08-10",
      end_date: "2026-08-11",
      reason: "Nghỉ khám bệnh theo chỉ định bác sĩ",
      contact_info: "0909111222",
      handover_user_id: null,
      handover_name: "",
      handover_notes: "",
      commitment_accepted: true,
      extra_fields: { medical_certificate_file_id: "file-uuid-1" },
    };
    expect(validateLeaveFormClient(validSick, sickType)).toEqual({});
  });
});
