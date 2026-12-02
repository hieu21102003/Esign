import { ApiError, apiBytes, apiJson, type SignatureVerifyItem, type TimelineEvent } from "./api";

export type LeaveRequestStatus =
  | "draft"
  | "pending_employee_sign"
  | "pending_office"
  | "pending_approval"
  | "approved"
  | "returned"
  | "rejected"
  | "withdrawn";

export type LeaveScope = "mine" | "inbox" | "history";

export type LeaveFieldType = "text" | "textarea" | "number" | "select" | "date" | "file";

export interface LeaveFieldOption {
  value: string;
  label_vi: string;
  label_en: string;
}

export interface LeaveFieldSpec {
  key: string;
  type: LeaveFieldType;
  required?: boolean;
  label_vi: string;
  label_en: string;
  min?: number;
  max?: number;
  max_len?: number;
  options?: LeaveFieldOption[];
}

export interface LeaveTypeItem {
  id: number;
  code: string;
  name_vi: string;
  name_en: string;
  paid: boolean;
  requires_attachment: boolean;
  field_schema: LeaveFieldSpec[];
  is_active: boolean;
  order: number;
}

export interface LeaveAttachmentItem {
  key: string;
  file_id: string;
  file_name: string;
}

export interface LeaveActorBrief {
  id: number;
  username: string;
  display_name: string;
  job_title?: string;
  department?: string;
}

export interface LeaveFormData {
  leave_type_code: string;
  start_date: string | null;
  end_date: string | null;
  working_days?: number | null;
  reason: string;
  contact_info: string;
  handover_user_id: number | null;
  handover_name: string;
  handover_notes: string;
  commitment_accepted: boolean;
  extra_fields: Record<string, unknown>;
  attachments?: LeaveAttachmentItem[];
}

export interface LeaveSignSlot {
  stage_order: number;
  page: number;
  box: [number, number, number, number];
  label_vi?: string;
  label_en?: string;
  reason_vi?: string;
  reason_en?: string;
}

export interface LeaveVersionBase {
  id: number;
  version_no: number;
  form_data: LeaveFormData;
  start_date: string;
  end_date: string;
  working_days: number;
  task_id: number | null;
  document_id: string | null;
  sign_slots: LeaveSignSlot[] | null;
  state: string;
  supersedes_version: number | null;
  created_at: string;
}

export interface LeaveVersionEnriched extends LeaveVersionBase {
  status: string;
  has_pdf: boolean;
  attachments: LeaveAttachmentItem[];
  failure_reason_code: string | null;
  failure_reason_label: string | null;
  return_reason: string | null;
  returned_by: LeaveActorBrief | null;
  returned_at: string | null;
  reject_reason: string | null;
  rejected_by: LeaveActorBrief | null;
  rejected_at: string | null;
  withdraw_reason: string | null;
  withdrawn_at: string | null;
}

export interface LeavePermissions {
  can_sign: boolean;
  can_return: boolean;
  can_reject: boolean;
  can_withdraw: boolean;
  can_resubmit: boolean;
  can_edit_draft: boolean;
}

export interface LeaveRequestSummary {
  id: number;
  request_code: string;
  employee_id: number;
  leave_type_id: number;
  leave_type: LeaveTypeItem | null;
  current_version: number;
  status: LeaveRequestStatus;
  status_cache: string | null;
  created_at: string;
  updated_at?: string;
  active_version: LeaveVersionBase | null;
  current_sign_slot: LeaveSignSlot | null;
  employee?: LeaveActorBrief | null;
  permissions?: LeavePermissions;
  can_sign?: boolean;
  can_return?: boolean;
  can_reject?: boolean;
  can_withdraw?: boolean;
  can_resubmit?: boolean;
}

export interface LeaveRequestDetail extends LeaveRequestSummary {
  employee: LeaveActorBrief | null;
  versions: LeaveVersionEnriched[];
}

export interface LeaveRequestListResponse {
  items: LeaveRequestSummary[];
  total: number;
  page: number;
  page_size: number;
}

export interface LeaveAdminStageMemberStatus {
  id: number;
  username: string;
  display_name: string;
  ready: boolean;
  issues: string[];
}

export interface LeaveAdminStageStatus {
  id: number;
  order: number;
  name: string;
  type: string;
  assign_mode: string;
  members_count: number;
  members: LeaveAdminStageMemberStatus[];
}

export interface LeaveAdminWorkflowStatus {
  workflow_id: number | null;
  slug: string;
  name: string;
  exists: boolean;
  status: string | null;
  ready: boolean;
  issues: string[];
  stages: LeaveAdminStageStatus[];
}

export interface LeaveConfigResponse {
  leave_types: LeaveTypeItem[];
  attachment_limits: {
    max_files: number;
    max_bytes: number;
    allowed_extensions: string[];
  };
  max_span_days: number;
  holidays_configured: boolean;
  holidays_count: number;
  holidays_warning: string | null;
  can_submit: boolean;
  user_ready: boolean;
  user_issues: string[];
  workflow_ready: boolean;
  workflow_issues: string[];
  submit_blockers: string[];
  is_handler: boolean;
  is_current_handler: boolean;
  inbox_count: number;
  workflow_status: LeaveAdminWorkflowStatus | null;
}

export interface LeavePayloadInput {
  leave_type_code: string;
  start_date: string;
  end_date: string;
  reason: string;
  contact_info: string;
  handover_user_id: number | null;
  handover_name: string;
  handover_notes: string;
  commitment_accepted: boolean;
  extra_fields: Record<string, unknown>;
  attachment_file_ids?: string[];
}

export interface LeavePreviewIssue {
  field: string;
  code: string;
  message: string;
}

export interface LeavePreviewResponse {
  valid: boolean;
  working_days: number | null;
  errors: LeavePreviewIssue[];
  warnings: LeavePreviewIssue[];
  normalized_form_data: LeaveFormData;
  leave_type: LeaveTypeItem | null;
}

export interface LeaveUploadedAttachment {
  id: string;
  file_id: string;
  request_id: number | null;
  version_no: number | null;
  name: string;
  size: number;
  sha256: string;
  pages: number;
  attachments_count?: number;
}

export interface LeaveTimelineEvent extends TimelineEvent {
  version_no: number | null;
}

export interface LeaveTimelineResponse {
  request_id: number;
  request_code: string;
  status: LeaveRequestStatus;
  current_version: number;
  versions: LeaveVersionEnriched[];
  events: LeaveTimelineEvent[];
}

export interface LeaveVerifyResponse {
  request_id: number;
  request_code: string;
  version_no: number;
  document_id: string;
  file_id: string;
  sha256: string;
  signatures: SignatureVerifyItem[];
  all_ok: boolean;
}

export interface LeaveHolidayItem {
  id: number;
  date: string;
  name: string;
}

export const LEAVE_STATUS_META: Record<
  LeaveRequestStatus,
  { vi: string; en: string; tone: "muted" | "warn" | "ok" | "bad" }
> = {
  draft: { vi: "Nháp", en: "Draft", tone: "muted" },
  pending_employee_sign: { vi: "Chờ nhân viên ký", en: "Awaiting employee signature", tone: "warn" },
  pending_office: { vi: "Chờ Văn phòng", en: "Awaiting office review", tone: "warn" },
  pending_approval: { vi: "Chờ phê duyệt", en: "Awaiting final approval", tone: "warn" },
  approved: { vi: "Đã duyệt", en: "Approved", tone: "ok" },
  returned: { vi: "Bị trả lại", en: "Returned for revision", tone: "bad" },
  rejected: { vi: "Bị từ chối", en: "Rejected", tone: "bad" },
  withdrawn: { vi: "Đã rút", en: "Withdrawn", tone: "muted" },
};

export const LEAVE_VERSION_STATE_META: Record<
  string,
  { vi: string; en: string; tone: "muted" | "warn" | "ok" | "bad" }
> = {
  draft: { vi: "Nháp", en: "Draft", tone: "muted" },
  pending_employee_sign: { vi: "Chờ nhân viên ký", en: "Awaiting employee signature", tone: "warn" },
  pending_office: { vi: "Chờ Văn phòng", en: "Awaiting office", tone: "warn" },
  pending_approval: { vi: "Chờ phê duyệt", en: "Awaiting approval", tone: "warn" },
  approved: { vi: "Đã duyệt", en: "Approved", tone: "ok" },
  returned: { vi: "Bị trả lại", en: "Returned", tone: "bad" },
  rejected: { vi: "Bị từ chối", en: "Rejected", tone: "bad" },
  withdrawn: { vi: "Đã rút", en: "Withdrawn", tone: "muted" },
  superseded: { vi: "Đã thay thế", en: "Superseded", tone: "muted" },
  active: { vi: "Đang hiệu lực", en: "Active", tone: "ok" },
};

export function getLeaveStatusMeta(status: string): { vi: string; en: string; tone: "muted" | "warn" | "ok" | "bad" } {
  if (status in LEAVE_STATUS_META) {
    return LEAVE_STATUS_META[status as LeaveRequestStatus];
  }
  if (status in LEAVE_VERSION_STATE_META) {
    return LEAVE_VERSION_STATE_META[status];
  }
  return { vi: status, en: status, tone: "muted" };
}

export function getVisibleLeaveActions(
  req: Pick<
    LeaveRequestSummary,
    "permissions" | "can_sign" | "can_return" | "can_reject" | "can_withdraw" | "can_resubmit"
  > | null | undefined,
): LeavePermissions {
  if (!req) {
    return {
      can_sign: false,
      can_return: false,
      can_reject: false,
      can_withdraw: false,
      can_resubmit: false,
      can_edit_draft: false,
    };
  }
  const p = req.permissions;
  return {
    can_sign: Boolean(p ? p.can_sign : req.can_sign),
    can_return: Boolean(p ? p.can_return : req.can_return),
    can_reject: Boolean(p ? p.can_reject : req.can_reject),
    can_withdraw: Boolean(p ? p.can_withdraw : req.can_withdraw),
    can_resubmit: Boolean(p ? p.can_resubmit : req.can_resubmit),
    can_edit_draft: Boolean(p?.can_edit_draft),
  };
}

export function formatLeaveDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const m = iso.trim().match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (m) return `${m[3]}/${m[2]}/${m[1]}`;
  return iso;
}

export function formatLeaveDateRange(startIso: string | null | undefined, endIso: string | null | undefined): string {
  const s = formatLeaveDate(startIso);
  const e = formatLeaveDate(endIso);
  if (s === "—" && e === "—") return "—";
  if (s === e) return s;
  return `${s} – ${e}`;
}

export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function validateLeaveFormClient(
  input: LeavePayloadInput,
  leaveType: LeaveTypeItem | null,
): Record<string, string> {
  const errs: Record<string, string> = {};
  if (!input.leave_type_code.trim()) {
    errs.leave_type_code = "Vui lòng chọn loại nghỉ phép";
  }
  if (!input.start_date.trim()) {
    errs.start_date = "Vui lòng chọn ngày bắt đầu";
  }
  if (!input.end_date.trim()) {
    errs.end_date = "Vui lòng chọn ngày kết thúc";
  }
  if (input.start_date && input.end_date && input.start_date > input.end_date) {
    errs.end_date = "Ngày kết thúc không được trước ngày bắt đầu";
  }
  const reason = input.reason.trim();
  if (!reason) {
    errs.reason = "Vui lòng nhập lý do xin nghỉ";
  } else if (reason.length > 2000) {
    errs.reason = "Lý do xin nghỉ tối đa 2000 ký tự";
  }
  const contact = input.contact_info.trim();
  if (!contact) {
    errs.contact_info = "Vui lòng nhập thông tin liên hệ khi nghỉ";
  } else if (contact.length > 250) {
    errs.contact_info = "Thông tin liên hệ tối đa 250 ký tự";
  }

  const isSick = leaveType?.code === "sick";
  const hasHandoverPerson = Boolean(input.handover_user_id) || Boolean(input.handover_name.trim());
  const hasHandoverNotes = Boolean(input.handover_notes.trim());
  if (!isSick) {
    if (!hasHandoverPerson) {
      errs.handover_person = "Vui lòng chọn hoặc nhập người nhận bàn giao công việc";
    }
    if (!hasHandoverNotes) {
      errs.handover_notes = "Vui lòng nhập nội dung bàn giao công việc";
    }
  }

  if (leaveType) {
    for (const spec of leaveType.field_schema || []) {
      const val = input.extra_fields[spec.key];
      const label = spec.label_vi || spec.key;
      if (spec.required) {
        if (spec.type === "number") {
          if (val === undefined || val === null || val === "" || Number.isNaN(Number(val))) {
            errs[`extra.${spec.key}`] = `Vui lòng nhập ${label}`;
            continue;
          }
        } else if (typeof val !== "string" || !val.trim()) {
          errs[`extra.${spec.key}`] = `Vui lòng nhập ${label}`;
          continue;
        }
      }
      if (spec.type === "number" && val !== undefined && val !== null && val !== "") {
        const num = Number(val);
        if (!Number.isFinite(num)) {
          errs[`extra.${spec.key}`] = `${label} phải là số hợp lệ`;
        } else if (spec.min !== undefined && num < spec.min) {
          errs[`extra.${spec.key}`] = `${label} tối thiểu là ${spec.min}`;
        } else if (spec.max !== undefined && num > spec.max) {
          errs[`extra.${spec.key}`] = `${label} tối đa là ${spec.max}`;
        }
      }
    }
  }

  if (!input.commitment_accepted) {
    errs.commitment_accepted = "Bạn cần xác nhận cam kết trước khi gửi đơn";
  }
  return errs;
}

export function isLeaveConflictError(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409;
}

export function isLeaveNotFoundError(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404;
}

export function fetchLeaveConfig(): Promise<LeaveConfigResponse> {
  return apiJson<LeaveConfigResponse>("/api/leave/config");
}

export function fetchLeaveRequestByTask(taskId: number): Promise<{ request_id: number }> {
  return apiJson<{ request_id: number }>(`/api/leave/requests/by-task/${taskId}`);
}

export function fetchLeaveRequests(scope: LeaveScope, page = 1, pageSize = 20): Promise<LeaveRequestListResponse> {
  const qs = new URLSearchParams({ scope, page: String(page), page_size: String(pageSize) });
  return apiJson<LeaveRequestListResponse>(`/api/leave/requests?${qs.toString()}`);
}

export function fetchLeaveRequestDetail(requestId: number): Promise<LeaveRequestDetail> {
  return apiJson<LeaveRequestDetail>(`/api/leave/requests/${requestId}`);
}

export function fetchLeaveRequestTimeline(requestId: number): Promise<LeaveTimelineResponse> {
  return apiJson<LeaveTimelineResponse>(`/api/leave/requests/${requestId}/timeline`);
}

export function previewLeaveRequestApi(payload: LeavePayloadInput): Promise<LeavePreviewResponse> {
  return apiJson<LeavePreviewResponse>("/api/leave/requests/preview", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function createLeaveDraftApi(payload: LeavePayloadInput): Promise<LeaveRequestDetail> {
  return apiJson<LeaveRequestDetail>("/api/leave/requests", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateLeaveDraftApi(requestId: number, payload: LeavePayloadInput): Promise<LeaveRequestDetail> {
  return apiJson<LeaveRequestDetail>(`/api/leave/requests/${requestId}/draft`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function submitLeaveRequestApi(requestId: number): Promise<LeaveRequestDetail> {
  return apiJson<LeaveRequestDetail>(`/api/leave/requests/${requestId}/submit`, {
    method: "POST",
  });
}

export function uploadLeaveAttachmentApi(
  file: File,
  opts: { requestId?: number; fieldKey?: string } = {},
): Promise<LeaveUploadedAttachment> {
  const fd = new FormData();
  fd.append("file", file);
  if (opts.requestId !== undefined) fd.append("request_id", String(opts.requestId));
  if (opts.fieldKey) fd.append("field_key", opts.fieldKey);
  return apiJson<LeaveUploadedAttachment>("/api/leave/attachments", {
    method: "POST",
    body: fd,
  });
}

export function removeLeaveDraftAttachmentApi(requestId: number, fileId: string): Promise<LeaveRequestDetail> {
  return apiJson<LeaveRequestDetail>(`/api/leave/requests/${requestId}/attachments/${fileId}`, {
    method: "DELETE",
  });
}

export function cancelLeaveDraftApi(requestId: number): Promise<LeaveRequestDetail> {
  return apiJson<LeaveRequestDetail>(`/api/leave/requests/${requestId}/draft`, {
    method: "DELETE",
  });
}

export function returnLeaveRequestApi(requestId: number, reason: string, pin: string): Promise<LeaveRequestDetail> {
  return apiJson<LeaveRequestDetail>(`/api/leave/requests/${requestId}/return`, {
    method: "POST",
    body: JSON.stringify({ reason, pin }),
  });
}

export function rejectLeaveRequestApi(requestId: number, reason: string, pin: string): Promise<LeaveRequestDetail> {
  return apiJson<LeaveRequestDetail>(`/api/leave/requests/${requestId}/reject`, {
    method: "POST",
    body: JSON.stringify({ reason, pin }),
  });
}

export function withdrawLeaveRequestApi(requestId: number, reason = ""): Promise<LeaveRequestDetail> {
  return apiJson<LeaveRequestDetail>(`/api/leave/requests/${requestId}/withdraw`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

export function resubmitLeaveRequestApi(requestId: number): Promise<LeaveRequestDetail> {
  return apiJson<LeaveRequestDetail>(`/api/leave/requests/${requestId}/resubmit`, {
    method: "POST",
  });
}

export function fetchLeavePdfBytes(requestId: number, version?: number): Promise<Uint8Array> {
  const qs = version !== undefined ? `?version=${version}` : "";
  return apiBytes(`/api/leave/requests/${requestId}/file${qs}`);
}

export function verifyLeavePdfApi(requestId: number, version?: number): Promise<LeaveVerifyResponse> {
  const qs = version !== undefined ? `?version=${version}` : "";
  return apiJson<LeaveVerifyResponse>(`/api/leave/requests/${requestId}/verify${qs}`, {
    method: "POST",
  });
}

export function fetchLeaveAttachmentBytes(requestId: number, fileId: string): Promise<Uint8Array> {
  return apiBytes(`/api/leave/requests/${requestId}/attachments/${fileId}`);
}

export function fetchLeaveHolidaysAdmin(year?: number): Promise<{ items: LeaveHolidayItem[] }> {
  const qs = year !== undefined ? `?year=${year}` : "";
  return apiJson<{ items: LeaveHolidayItem[] }>(`/api/admin/leave-holidays${qs}`);
}

export function createLeaveHolidayAdmin(date: string, name: string): Promise<LeaveHolidayItem> {
  return apiJson<LeaveHolidayItem>("/api/admin/leave-holidays", {
    method: "POST",
    body: JSON.stringify({ date, name }),
  });
}

export function deleteLeaveHolidayAdmin(holidayId: number): Promise<{ deleted: number }> {
  return apiJson<{ deleted: number }>(`/api/admin/leave-holidays/${holidayId}`, {
    method: "DELETE",
  });
}
