import React, { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, apiJson, type AssignableUser, type MeResponse } from "../../lib/api";
import {
  createLeaveDraftApi,
  fetchLeaveConfig,
  fetchLeaveRequestDetail,
  formatFileSize,
  formatLeaveDateRange,
  previewLeaveRequestApi,
  removeLeaveDraftAttachmentApi,
  submitLeaveRequestApi,
  updateLeaveDraftApi,
  uploadLeaveAttachmentApi,
  validateLeaveFormClient,
  type LeaveAttachmentItem,
  type LeaveConfigResponse,
  type LeaveFieldSpec,
  type LeavePayloadInput,
  type LeavePreviewIssue,
  type LeavePreviewResponse,
  type LeaveRequestDetail,
  type LeaveTypeItem,
} from "../../lib/leaveApi";
import { Bilingual, LeaveStatusPill } from "./Bilingual";

interface Props {
  me: MeResponse;
  requestId?: number;
  onBack: () => void;
  onSavedDraft: (requestId: number) => void;
  onSubmitted: (requestId: number) => void;
  onDirtyChange?: (dirty: boolean) => void;
}

const COMMITMENT_VI =
  "Tôi cam kết những thông tin khai báo trên là đúng sự thật và đã hoàn thành việc sắp xếp, bàn giao công việc trong thời gian nghỉ phép.";
const COMMITMENT_EN =
  "I confirm that the above information is true and that all work responsibilities have been properly arranged and handed over during my leave.";

export function LeaveFormView({
  me,
  requestId,
  onBack,
  onSavedDraft,
  onSubmitted,
  onDirtyChange,
}: Props) {
  const isEdit = requestId !== undefined;
  const [config, setConfig] = useState<LeaveConfigResponse | null>(null);
  const [users, setUsers] = useState<AssignableUser[]>([]);
  const [existingDetail, setExistingDetail] = useState<LeaveRequestDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadErr, setLoadErr] = useState("");

  // Form fields
  const [leaveTypeCode, setLeaveTypeCode] = useState("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [reason, setReason] = useState("");
  const [contactInfo, setContactInfo] = useState("");
  const [handoverUserId, setHandoverUserId] = useState<number | null>(null);
  const [handoverName, setHandoverName] = useState("");
  const [handoverNotes, setHandoverNotes] = useState("");
  const [commitmentAccepted, setCommitmentAccepted] = useState(false);
  const [extraFields, setExtraFields] = useState<Record<string, unknown>>({});
  const [schemaFiles, setSchemaFiles] = useState<Record<string, LeaveAttachmentItem>>({});
  const [generalAttachments, setGeneralAttachments] = useState<LeaveAttachmentItem[]>([]);

  // Server preview & feedback
  const [preview, setPreview] = useState<LeavePreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [uploadErr, setUploadErr] = useState("");
  const [uploadingKey, setUploadingKey] = useState<string | null>(null);
  const [formErr, setFormErr] = useState("");
  const [formMsg, setFormMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [reviewOpen, setReviewOpen] = useState(false);
  const previewSeqRef = useRef(0);
  const savedDraftIdRef = useRef<number | undefined>(requestId);

  useEffect(() => {
    savedDraftIdRef.current = requestId;
  }, [requestId]);

  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);

  useEffect(() => {
    if (!dirty) return;
    function handleBeforeUnload(e: BeforeUnloadEvent) {
      e.preventDefault();
      e.returnValue = "";
    }
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [dirty]);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setLoading(true);
      setLoadErr("");
      try {
        const [cfg, uList, det] = await Promise.all([
          fetchLeaveConfig(),
          apiJson<AssignableUser[]>("/api/users/assignable").catch(() => []),
          requestId !== undefined ? fetchLeaveRequestDetail(requestId) : Promise.resolve(null),
        ]);
        if (cancelled) return;
        setConfig(cfg);
        setUsers((uList || []).filter((u) => u.id !== me.id));
        if (det) {
          setExistingDetail(det);
          const av = det.active_version;
          const fd = av?.form_data;
          if (!av || av.state !== "active" || av.task_id !== null || av.document_id !== null) {
            setLoadErr("Đơn này không còn ở trạng thái nháp để chỉnh sửa.");
          } else if (fd) {
            setLeaveTypeCode(fd.leave_type_code || det.leave_type?.code || cfg.leave_types[0]?.code || "");
            setStartDate(fd.start_date || av.start_date || "");
            setEndDate(fd.end_date || av.end_date || "");
            setReason(fd.reason || "");
            setContactInfo(fd.contact_info || "");
            setHandoverUserId(fd.handover_user_id ?? null);
            setHandoverName(fd.handover_user_id ? "" : (fd.handover_name || ""));
            setHandoverNotes(fd.handover_notes || "");
            setCommitmentAccepted(Boolean(fd.commitment_accepted));
            setExtraFields({ ...(fd.extra_fields || {}) });
            const allAtt = fd.attachments || [];
            const nextSchemaFiles: Record<string, LeaveAttachmentItem> = {};
            const nextGeneral: LeaveAttachmentItem[] = [];
            for (const att of allAtt) {
              if (att.key && att.key !== "attachment") {
                nextSchemaFiles[att.key] = att;
              } else {
                nextGeneral.push(att);
              }
            }
            setSchemaFiles(nextSchemaFiles);
            setGeneralAttachments(nextGeneral);
          }
        } else {
          setLeaveTypeCode(cfg.leave_types[0]?.code || "");
        }
        setDirty(false);
      } catch (ex) {
        if (!cancelled) {
          setLoadErr(
            ex instanceof ApiError && ex.status === 404
              ? "Không tìm thấy đơn xin nghỉ phép."
              : ex instanceof Error
                ? ex.message
                : "Không tải được biểu mẫu đơn nghỉ phép",
          );
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    load();
    return () => {
      cancelled = true;
    };
  }, [requestId, me.id]);

  const leaveTypes = config?.leave_types || [];
  const selectedType: LeaveTypeItem | null = useMemo(
    () => leaveTypes.find((lt) => lt.code === leaveTypeCode) || null,
    [leaveTypes, leaveTypeCode],
  );

  const schemaFileCount = Object.values(schemaFiles).filter((a) => Boolean(a?.file_id)).length;
  const totalAttachmentCount = schemaFileCount + generalAttachments.length;
  const maxFiles = config?.attachment_limits.max_files ?? 5;
  const maxBytes = config?.attachment_limits.max_bytes ?? 10 * 1024 * 1024;
  const allowedExts = config?.attachment_limits.allowed_extensions ?? [".jpg", ".jpeg", ".png", ".pdf"];

  function buildPayload(): LeavePayloadInput {
    return {
      leave_type_code: leaveTypeCode,
      start_date: startDate,
      end_date: endDate,
      reason,
      contact_info: contactInfo,
      handover_user_id: handoverUserId,
      handover_name: handoverUserId ? "" : handoverName,
      handover_notes: handoverNotes,
      commitment_accepted: commitmentAccepted,
      extra_fields: extraFields,
      attachment_file_ids: generalAttachments.map((a) => a.file_id),
    };
  }

  // Debounced preview call (~500ms) for server working_days calculation and warnings
  useEffect(() => {
    if (loading || !leaveTypeCode || !startDate || !endDate) {
      setPreview(null);
      return;
    }
    const seq = ++previewSeqRef.current;
    const timer = window.setTimeout(async () => {
      setPreviewLoading(true);
      try {
        const res = await previewLeaveRequestApi(buildPayload());
        if (seq === previewSeqRef.current) {
          setPreview(res);
        }
      } catch {
        // Ignore background preview errors; full errors are surfaced on action submit
      } finally {
        if (seq === previewSeqRef.current) setPreviewLoading(false);
      }
    }, 500);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loading, leaveTypeCode, startDate, endDate, extraFields, generalAttachments]);

  function markDirty() {
    setDirty(true);
    setFormMsg("");
    setFormErr("");
  }

  function handleSelectType(nextCode: string) {
    setLeaveTypeCode(nextCode);
    setExtraFields({});
    setSchemaFiles({});
    setFieldErrors({});
    markDirty();
  }

  function setExtraValue(key: string, val: unknown) {
    setExtraFields((prev) => ({ ...prev, [key]: val }));
    setFieldErrors((prev) => {
      if (!prev[`extra.${key}`]) return prev;
      const copy = { ...prev };
      delete copy[`extra.${key}`];
      return copy;
    });
    markDirty();
  }

  function validateFileBeforeUpload(file: File): string | null {
    const lower = file.name.toLowerCase();
    const dot = lower.lastIndexOf(".");
    const ext = dot >= 0 ? lower.slice(dot) : "";
    if (!allowedExts.includes(ext)) {
      return `Định dạng tệp không hợp lệ (${ext || "không rõ"}). Chỉ cho phép ${allowedExts.join(", ")}.`;
    }
    if (file.size <= 0) {
      return "Tệp rỗng, vui lòng chọn tệp khác.";
    }
    if (file.size > maxBytes) {
      return `Tệp "${file.name}" vượt quá dung lượng tối đa ${formatFileSize(maxBytes)}.`;
    }
    return null;
  }

  async function handleFileUpload(file: File | undefined, fieldKey?: string) {
    if (!file) return;
    setUploadErr("");
    const clientErr = validateFileBeforeUpload(file);
    if (clientErr) {
      setUploadErr(clientErr);
      return;
    }
    const replacing = Boolean(fieldKey && schemaFiles[fieldKey]);
    if (!replacing && totalAttachmentCount >= maxFiles) {
      setUploadErr(`Mỗi đơn nghỉ phép chỉ được đính kèm tối đa ${maxFiles} tệp.`);
      return;
    }
    setUploadingKey(fieldKey || "__general__");
    try {
      const up = await uploadLeaveAttachmentApi(file, {
        requestId,
        fieldKey,
      });
      const item: LeaveAttachmentItem = {
        key: fieldKey || "attachment",
        file_id: up.file_id,
        file_name: up.name,
      };
      if (fieldKey) {
        setSchemaFiles((prev) => ({ ...prev, [fieldKey]: item }));
        setExtraFields((prev) => ({ ...prev, [fieldKey]: up.file_id }));
        setFieldErrors((prev) => {
          const copy = { ...prev };
          delete copy[`extra.${fieldKey}`];
          return copy;
        });
      } else {
        setGeneralAttachments((prev) => [...prev, item]);
      }
      markDirty();
    } catch (ex) {
      setUploadErr(ex instanceof Error ? ex.message : "Tải tệp đính kèm thất bại");
    } finally {
      setUploadingKey(null);
    }
  }

  async function handleRemoveAttachment(fileId: string, fieldKey?: string) {
    setUploadErr("");
    if (requestId !== undefined) {
      setBusy(true);
      try {
        await removeLeaveDraftAttachmentApi(requestId, fileId);
      } catch (ex) {
        // If file was uploaded only to local state before saving draft, fall through on 404
        if (!(ex instanceof ApiError && ex.status === 404)) {
          setUploadErr(ex instanceof Error ? ex.message : "Không thể gỡ tệp đính kèm");
          setBusy(false);
          return;
        }
      } finally {
        setBusy(false);
      }
    }
    if (fieldKey) {
      setSchemaFiles((prev) => {
        const copy = { ...prev };
        delete copy[fieldKey];
        return copy;
      });
      setExtraFields((prev) => {
        const copy = { ...prev };
        delete copy[fieldKey];
        return copy;
      });
    } else {
      setGeneralAttachments((prev) => prev.filter((a) => a.file_id !== fileId));
    }
    markDirty();
  }

  function applyServerIssues(issues: LeavePreviewIssue[]) {
    const next: Record<string, string> = {};
    for (const iss of issues) {
      if (iss.field.startsWith("extra_fields") && iss.message) {
        next.extra_fields = iss.message;
      } else {
        next[iss.field] = iss.message;
      }
    }
    setFieldErrors(next);
    if (issues.length > 0) {
      setFormErr(issues[0].message);
    }
  }

  function validateBeforeAction(): boolean {
    const payload = buildPayload();
    const clientErrs = validateLeaveFormClient(payload, selectedType);
    if (Object.keys(clientErrs).length > 0) {
      setFieldErrors(clientErrs);
      const firstMsg = Object.values(clientErrs)[0];
      setFormErr(firstMsg || "Vui lòng kiểm tra lại thông tin bắt buộc.");
      return false;
    }
    setFieldErrors({});
    setFormErr("");
    return true;
  }

  async function saveDraftInternal(): Promise<LeaveRequestDetail | null> {
    const payload = buildPayload();
    const targetId = requestId ?? savedDraftIdRef.current;
    try {
      const saved = targetId !== undefined
        ? await updateLeaveDraftApi(targetId, payload)
        : await createLeaveDraftApi(payload);
      savedDraftIdRef.current = saved.id;
      return saved;
    } catch (ex) {
      if (ex instanceof ApiError && ex.details && typeof ex.details === "object" && "errors" in (ex.details as Record<string, unknown>)) {
        const rawErrs = (ex.details as { errors?: LeavePreviewIssue[] }).errors || [];
        applyServerIssues(rawErrs);
      } else {
        setFormErr(ex instanceof Error ? ex.message : "Lưu đơn nghỉ phép thất bại");
      }
      return null;
    }
  }

  async function handleSaveDraft() {
    if (busy) return;
    if (!validateBeforeAction()) return;
    setBusy(true);
    setFormErr("");
    setFormMsg("");
    try {
      const saved = await saveDraftInternal();
      if (!saved) return;
      setDirty(false);
      onDirtyChange?.(false);
      setFormMsg(`Đã lưu bản nháp ${saved.request_code} (v${saved.current_version})`);
      if (!isEdit) {
        onSavedDraft(saved.id);
      } else {
        setExistingDetail(saved);
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleSubmit() {
    if (busy) return;
    if (!validateBeforeAction()) return;
    setBusy(true);
    setFormErr("");
    setFormMsg("");
    try {
      const saved = await saveDraftInternal();
      if (!saved) return;
      const submitted = await submitLeaveRequestApi(saved.id);
      setDirty(false);
      onDirtyChange?.(false);
      setReviewOpen(false);
      onSubmitted(submitted.id);
    } catch (ex) {
      setFormErr(ex instanceof Error ? ex.message : "Nộp đơn thất bại");
    } finally {
      setBusy(false);
    }
  }

  function handleOpenReview() {
    if (!validateBeforeAction()) return;
    setReviewOpen(true);
  }

  const returnNotice = useMemo(() => {
    if (!existingDetail) return null;
    const prevNo = existingDetail.active_version?.supersedes_version;
    if (!prevNo) return null;
    const prev = existingDetail.versions.find((v) => v.version_no === prevNo);
    if (!prev || !prev.return_reason) return null;
    return prev;
  }, [existingDetail]);

  const dateOverlapErrors = useMemo(
    () => (preview?.errors || []).filter((e) => e.code === "date_overlap" || e.code === "invalid_date_range"),
    [preview],
  );

  function renderDynamicField(spec: LeaveFieldSpec) {
    const val = extraFields[spec.key];
    const errText = fieldErrors[`extra.${spec.key}`];
    if (spec.type === "file") {
      const uploaded = schemaFiles[spec.key];
      const isUploading = uploadingKey === spec.key;
      return (
        <div key={spec.key} className="field" data-testid={`leave-extra-${spec.key}`}>
          <span>
            <Bilingual vi={`${spec.label_vi}${spec.required ? " *" : ""}`} en={spec.label_en} />
          </span>
          {uploaded ? (
            <div className="leave-file-chip">
              <span>{uploaded.file_name}</span>
              <button
                type="button"
                className="btn tiny danger"
                disabled={busy}
                onClick={() => handleRemoveAttachment(uploaded.file_id, spec.key)}
                data-testid={`leave-remove-extra-file-${spec.key}`}
              >
                Gỡ tệp
              </button>
            </div>
          ) : (
            <input
              type="file"
              accept={allowedExts.join(",")}
              disabled={busy || isUploading}
              onChange={(e) => {
                const f = e.target.files?.[0];
                e.target.value = "";
                handleFileUpload(f, spec.key);
              }}
              data-testid={`leave-file-input-${spec.key}`}
            />
          )}
          {isUploading && <span className="muted">Đang tải lên và chuẩn hóa PDF...</span>}
          {errText && <span className="leave-field-err">{errText}</span>}
        </div>
      );
    }

    if (spec.type === "select") {
      return (
        <label key={spec.key} className="field">
          <span>
            <Bilingual vi={`${spec.label_vi}${spec.required ? " *" : ""}`} en={spec.label_en} />
          </span>
          <select
            value={typeof val === "string" ? val : ""}
            onChange={(e) => setExtraValue(spec.key, e.target.value)}
            data-testid={`leave-extra-${spec.key}`}
          >
            <option value="">-- Chọn / Select --</option>
            {(spec.options || []).map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label_vi} / {opt.label_en}
              </option>
            ))}
          </select>
          {errText && <span className="leave-field-err">{errText}</span>}
        </label>
      );
    }

    if (spec.type === "textarea") {
      return (
        <label key={spec.key} className="field">
          <span>
            <Bilingual vi={`${spec.label_vi}${spec.required ? " *" : ""}`} en={spec.label_en} />
          </span>
          <textarea
            rows={3}
            maxLength={spec.max_len}
            value={typeof val === "string" ? val : ""}
            onChange={(e) => setExtraValue(spec.key, e.target.value)}
            data-testid={`leave-extra-${spec.key}`}
          />
          {errText && <span className="leave-field-err">{errText}</span>}
        </label>
      );
    }

    if (spec.type === "number") {
      return (
        <label key={spec.key} className="field">
          <span>
            <Bilingual vi={`${spec.label_vi}${spec.required ? " *" : ""}`} en={spec.label_en} />
          </span>
          <input
            type="number"
            min={spec.min}
            max={spec.max}
            step="any"
            value={val === undefined || val === null ? "" : String(val)}
            onChange={(e) => setExtraValue(spec.key, e.target.value === "" ? "" : Number(e.target.value))}
            data-testid={`leave-extra-${spec.key}`}
          />
          {errText && <span className="leave-field-err">{errText}</span>}
        </label>
      );
    }

    return (
      <label key={spec.key} className="field">
        <span>
          <Bilingual vi={`${spec.label_vi}${spec.required ? " *" : ""}`} en={spec.label_en} />
        </span>
        <input
          type={spec.type === "date" ? "date" : "text"}
          maxLength={spec.max_len}
          value={typeof val === "string" ? val : ""}
          onChange={(e) => setExtraValue(spec.key, e.target.value)}
          data-testid={`leave-extra-${spec.key}`}
        />
        {errText && <span className="leave-field-err">{errText}</span>}
      </label>
    );
  }

  if (loading) {
    return (
      <div className="card">
        <Bilingual vi="Đang tải biểu mẫu đơn nghỉ phép..." en="Loading leave request form..." />
      </div>
    );
  }

  if (loadErr) {
    return (
      <div className="stack">
        <div className="alert error" role="alert" data-testid="leave-form-load-err">
          {loadErr}
        </div>
        <div>
          <button type="button" className="btn" onClick={onBack}>
            <Bilingual vi="Quay lại" en="Back" />
          </button>
        </div>
      </div>
    );
  }

  const allDisplayAttachments: LeaveAttachmentItem[] = [
    ...Object.values(schemaFiles),
    ...generalAttachments,
  ];
  const selectedHandoverUser = users.find((u) => u.id === handoverUserId) || null;
  const handoverDisplayText = selectedHandoverUser
    ? `${selectedHandoverUser.display_name || selectedHandoverUser.username}${selectedHandoverUser.department ? ` (${selectedHandoverUser.department})` : ""}`
    : handoverName.trim() || "—";

  return (
    <div className="stack" data-testid="leave-form-view">
      <div className="wf-topbar card">
        <div className="wf-topbar-main">
          <div>
            <button
              type="button"
              className="btn small ghost"
              onClick={() => {
                if (dirty && !window.confirm("Bạn có thay đổi chưa lưu. Bạn có chắc chắn muốn rời trang? / You have unsaved changes. Leave this page?")) {
                  return;
                }
                onDirtyChange?.(false);
                onBack();
              }}
              data-testid="leave-form-back-btn"
            >
              ← <Bilingual vi="Quay lại danh sách" en="Back to list" inline />
            </button>
            <h2 style={{ margin: "6px 0 0 0" }}>
              <Bilingual
                vi={
                  isEdit && existingDetail
                    ? `Chỉnh sửa đơn ${existingDetail.request_code} (v${existingDetail.current_version})`
                    : "Tạo đơn xin nghỉ phép mới"
                }
                en={
                  isEdit && existingDetail
                    ? `Edit leave request ${existingDetail.request_code} (v${existingDetail.current_version})`
                    : "Create new leave request"
                }
              />
            </h2>
          </div>
          {existingDetail && <LeaveStatusPill status={existingDetail.status} />}
        </div>
      </div>

      {returnNotice && (
        <div className="alert warn stack" data-testid="leave-edit-return-reason">
          <strong>
            <Bilingual
              vi={`Lý do Văn phòng trả lại ở phiên bản v${returnNotice.version_no}:`}
              en={`Returned by Office in v${returnNotice.version_no}:`}
            />
          </strong>
          <div>{returnNotice.return_reason}</div>
        </div>
      )}

      {config && !config.can_submit && config.submit_blockers.length > 0 && (
        <div className="alert warn stack" data-testid="leave-form-blockers">
          <strong>
            <Bilingual
              vi="Lưu ý: hiện tại chưa thể nộp đơn vào quy trình vì:"
              en="Cannot submit request yet due to:"
            />
          </strong>
          <ul className="leave-blocker-list">
            {config.submit_blockers.map((b, i) => (
              <li key={i}>{b}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Read-only employee info */}
      <div className="card stack">
        <h3 style={{ margin: 0 }}>
          <Bilingual vi="I. Thông tin nhân viên (từ hồ sơ)" en="I. Employee information (read-only)" />
        </h3>
        <div className="wf-form-grid">
          <div className="field">
            <span className="muted"><Bilingual vi="Họ và tên" en="Full name" /></span>
            <strong data-testid="leave-emp-name">{me.display_name || me.username}</strong>
          </div>
          <div className="field">
            <span className="muted"><Bilingual vi="Chức danh" en="Job title" /></span>
            <span>{me.job_title || "—"}</span>
          </div>
          <div className="field">
            <span className="muted"><Bilingual vi="Phòng ban" en="Department" /></span>
            <span>{me.department || "—"}</span>
          </div>
          <div className="field">
            <span className="muted"><Bilingual vi="Tên đăng nhập" en="Username" /></span>
            <span className="mono">{me.username}</span>
          </div>
        </div>
      </div>

      {/* Section II */}
      <div className="card stack">
        <h3 style={{ margin: 0 }}>
          <Bilingual vi="II. Thông tin nghỉ phép" en="II. Leave details" />
        </h3>

        <label className="field">
          <span><Bilingual vi="Loại nghỉ phép *" en="Leave type *" /></span>
          <select
            value={leaveTypeCode}
            onChange={(e) => handleSelectType(e.target.value)}
            data-testid="leave-type-select"
          >
            <option value="">-- Chọn loại nghỉ / Select leave type --</option>
            {leaveTypes.map((lt) => (
              <option key={lt.code} value={lt.code}>
                {lt.name_vi} — {lt.name_en} ({lt.paid ? "Có lương / Paid" : "Không lương / Unpaid"})
              </option>
            ))}
          </select>
          {fieldErrors.leave_type_code && <span className="leave-field-err">{fieldErrors.leave_type_code}</span>}
        </label>

        <div className="wf-form-grid">
          <label className="field">
            <span><Bilingual vi="Từ ngày *" en="Start date *" /></span>
            <input
              type="date"
              value={startDate}
              onChange={(e) => {
                setStartDate(e.target.value);
                markDirty();
              }}
              data-testid="leave-start-date"
            />
            {fieldErrors.start_date && <span className="leave-field-err">{fieldErrors.start_date}</span>}
          </label>

          <label className="field">
            <span><Bilingual vi="Đến ngày *" en="End date *" /></span>
            <input
              type="date"
              value={endDate}
              onChange={(e) => {
                setEndDate(e.target.value);
                markDirty();
              }}
              data-testid="leave-end-date"
            />
            {fieldErrors.end_date && <span className="leave-field-err">{fieldErrors.end_date}</span>}
          </label>

          <div className="field">
            <span><Bilingual vi="Số ngày làm việc (server tính)" en="Working days (computed by server)" /></span>
            <div className="leave-days-box" data-testid="leave-working-days">
              {previewLoading ? (
                <span className="muted">Đang tính...</span>
              ) : preview?.working_days !== null && preview?.working_days !== undefined ? (
                <strong>{preview.working_days} ngày làm việc / working day(s)</strong>
              ) : (
                <span className="muted">—</span>
              )}
            </div>
          </div>
        </div>

        {dateOverlapErrors.length > 0 && (
          <div className="alert error" role="alert" data-testid="leave-preview-errors">
            {dateOverlapErrors.map((e, i) => (
              <div key={i}>{e.message}</div>
            ))}
          </div>
        )}

        {preview && preview.warnings.length > 0 && (
          <div className="alert warn stack" data-testid="leave-soft-warnings">
            <strong><Bilingual vi="Cảnh báo mềm:" en="Advisory notice:" inline /></strong>
            <ul className="leave-blocker-list">
              {preview.warnings.map((w, i) => (
                <li key={i}>{w.message}</li>
              ))}
            </ul>
          </div>
        )}

        {selectedType && selectedType.field_schema.length > 0 && (
          <div className="leave-schema-box stack">
            {selectedType.field_schema.map((spec) => renderDynamicField(spec))}
          </div>
        )}

        <label className="field">
          <span><Bilingual vi="Lý do xin nghỉ *" en="Reason for leave *" /></span>
          <textarea
            rows={3}
            maxLength={2000}
            value={reason}
            onChange={(e) => {
              setReason(e.target.value);
              markDirty();
            }}
            data-testid="leave-reason"
          />
          {fieldErrors.reason && <span className="leave-field-err">{fieldErrors.reason}</span>}
        </label>

        <label className="field">
          <span><Bilingual vi="Thông tin liên hệ khi nghỉ *" en="Contact details during leave *" /></span>
          <input
            type="text"
            maxLength={250}
            placeholder="Số điện thoại / Email dự phòng..."
            value={contactInfo}
            onChange={(e) => {
              setContactInfo(e.target.value);
              markDirty();
            }}
            data-testid="leave-contact-info"
          />
          {fieldErrors.contact_info && <span className="leave-field-err">{fieldErrors.contact_info}</span>}
        </label>
      </div>

      {/* Section III */}
      <div className="card stack">
        <h3 style={{ margin: 0 }}>
          <Bilingual
            vi={selectedType?.code === "sick" ? "III. Bàn giao công việc (không bắt buộc với Nghỉ ốm)" : "III. Bàn giao công việc *"}
            en={selectedType?.code === "sick" ? "III. Work handover (optional for Sick Leave)" : "III. Work handover *"}
          />
        </h3>

        <div className="wf-form-grid">
          <label className="field">
            <span><Bilingual vi="Người nhận bàn giao (trong hệ thống)" en="Handover recipient (system user)" /></span>
            <select
              value={handoverUserId === null ? "" : String(handoverUserId)}
              onChange={(e) => {
                const v = e.target.value ? Number(e.target.value) : null;
                setHandoverUserId(v);
                if (v !== null) setHandoverName("");
                markDirty();
              }}
              data-testid="leave-handover-user"
            >
              <option value="">-- Chọn người nhận / Select recipient --</option>
              {users.map((u) => (
                <option key={u.id} value={String(u.id)}>
                  {u.display_name || u.username}
                  {u.department ? ` (${u.department})` : ""}
                </option>
              ))}
            </select>
          </label>

          <label className="field">
            <span><Bilingual vi="Hoặc nhập họ tên người nhận" en="Or enter recipient name" /></span>
            <input
              type="text"
              maxLength={120}
              disabled={handoverUserId !== null}
              value={handoverName}
              onChange={(e) => {
                setHandoverName(e.target.value);
                markDirty();
              }}
              placeholder={handoverUserId !== null ? "Đang dùng tài khoản hệ thống ở bên" : "Nguyễn Văn A"}
              data-testid="leave-handover-name"
            />
          </label>
        </div>
        {fieldErrors.handover_person && <span className="leave-field-err">{fieldErrors.handover_person}</span>}

        <label className="field">
          <span><Bilingual vi="Nội dung công việc bàn giao" en="Handover details / notes" /></span>
          <textarea
            rows={3}
            maxLength={2000}
            value={handoverNotes}
            onChange={(e) => {
              setHandoverNotes(e.target.value);
              markDirty();
            }}
            data-testid="leave-handover-notes"
          />
          {fieldErrors.handover_notes && <span className="leave-field-err">{fieldErrors.handover_notes}</span>}
        </label>
      </div>

      {/* Attachments */}
      <div className="card stack">
        <div className="row wrap" style={{ justifyContent: "space-between" }}>
          <h3 style={{ margin: 0 }}>
            <Bilingual
              vi={`Tài liệu đính kèm bổ sung (${totalAttachmentCount}/${maxFiles})`}
              en={`Additional attachments (${totalAttachmentCount}/${maxFiles})`}
            />
          </h3>
          <span className="muted">
            {allowedExts.join(", ")} · ≤ {formatFileSize(maxBytes)}
          </span>
        </div>

        <div className="muted" style={{ fontSize: 12 }}>
          <Bilingual
            vi="Giấy tờ đính kèm được Văn phòng và người phê duyệt xem."
            en="Attachments are visible to Office and Approver."
          />
        </div>

        <div className="row wrap">
          <input
            type="file"
            accept={allowedExts.join(",")}
            disabled={busy || uploadingKey === "__general__" || totalAttachmentCount >= maxFiles}
            onChange={(e) => {
              const f = e.target.files?.[0];
              e.target.value = "";
              handleFileUpload(f);
            }}
            data-testid="leave-general-attachment-input"
          />
          {uploadingKey === "__general__" && <span className="muted">Đang tải tệp...</span>}
        </div>

        {uploadErr && (
          <div className="alert error" role="alert" data-testid="leave-upload-err">
            {uploadErr}
          </div>
        )}

        {generalAttachments.length > 0 && (
          <div className="stack">
            {generalAttachments.map((att) => (
              <div key={att.file_id} className="leave-file-chip" data-testid={`leave-att-chip-${att.file_id}`}>
                <span>{att.file_name}</span>
                <button
                  type="button"
                  className="btn tiny danger"
                  disabled={busy}
                  onClick={() => handleRemoveAttachment(att.file_id)}
                  data-testid={`leave-remove-att-${att.file_id}`}
                >
                  Xóa / Remove
                </button>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Section IV Commitment */}
      <div className="card stack">
        <h3 style={{ margin: 0 }}>
          <Bilingual vi="IV. Cam kết của người đề nghị" en="IV. Applicant confirmation" />
        </h3>
        <label className="row" style={{ alignItems: "flex-start", gap: 8 }}>
          <input
            type="checkbox"
            checked={commitmentAccepted}
            onChange={(e) => {
              setCommitmentAccepted(e.target.checked);
              markDirty();
            }}
            data-testid="leave-commitment-checkbox"
          />
          <Bilingual vi={COMMITMENT_VI} en={COMMITMENT_EN} />
        </label>
        {fieldErrors.commitment_accepted && <span className="leave-field-err">{fieldErrors.commitment_accepted}</span>}
      </div>

      {formErr && (
        <div className="alert error" role="alert" data-testid="leave-form-err">
          {formErr}
        </div>
      )}
      {formMsg && (
        <div className="alert ok" data-testid="leave-form-msg">
          {formMsg}
        </div>
      )}

      <div className="row wrap leave-form-actions" style={{ justifyContent: "flex-end", gap: 10 }}>
        <button
          type="button"
          className="btn"
          disabled={busy || Boolean(uploadingKey)}
          onClick={handleSaveDraft}
          data-testid="leave-save-draft-btn"
        >
          <Bilingual vi="Lưu nháp" en="Save draft" />
        </button>

        <button
          type="button"
          className="btn"
          disabled={busy || Boolean(uploadingKey)}
          onClick={handleOpenReview}
          data-testid="leave-review-btn"
        >
          <Bilingual vi="Xem lại" en="Review" />
        </button>

        <button
          type="button"
          className="btn primary"
          disabled={busy || Boolean(uploadingKey) || Boolean(config && !config.can_submit)}
          onClick={handleSubmit}
          data-testid="leave-submit-btn"
        >
          <Bilingual vi={busy ? "Đang nộp..." : "Nộp đơn"} en={busy ? "Submitting..." : "Submit"} />
        </button>
      </div>

      {reviewOpen && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" data-testid="leave-review-modal">
          <div className="modal-card wide wf-modal-scroll stack">
            <h3 style={{ margin: 0 }}>
              <Bilingual vi="Xem lại nội dung đơn nghỉ phép" en="Review Leave Request" />
            </h3>
            <div className="wf-detail-kv">
              <div className="wf-kv-item">
                <span className="muted">Nhân viên / Employee</span>
                <strong>{me.display_name || me.username}</strong>
              </div>
              <div className="wf-kv-item">
                <span className="muted">Loại nghỉ / Leave type</span>
                <strong>{selectedType ? `${selectedType.name_vi} / ${selectedType.name_en}` : leaveTypeCode}</strong>
              </div>
              <div className="wf-kv-item">
                <span className="muted">Thời gian / Dates</span>
                <strong>{formatLeaveDateRange(startDate, endDate)}</strong>
              </div>
              <div className="wf-kv-item">
                <span className="muted">Số ngày làm việc / Working days</span>
                <strong>{preview?.working_days ?? "—"}</strong>
              </div>
              <div className="wf-kv-item">
                <span className="muted">Lý do / Reason</span>
                <span>{reason}</span>
              </div>
              <div className="wf-kv-item">
                <span className="muted">Liên hệ / Contact</span>
                <span>{contactInfo}</span>
              </div>
              <div className="wf-kv-item">
                <span className="muted">Bàn giao cho / Handover to</span>
                <span>{handoverDisplayText}</span>
              </div>
              <div className="wf-kv-item">
                <span className="muted">Tệp đính kèm / Attachments</span>
                <span>
                  {allDisplayAttachments.length > 0
                    ? allDisplayAttachments.map((a) => a.file_name).join(", ")
                    : "Không có / None"}
                </span>
              </div>
            </div>
            <div className="row wrap" style={{ justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="btn" disabled={busy} onClick={() => setReviewOpen(false)}>
                <Bilingual vi="Quay lại chỉnh sửa" en="Back to edit" />
              </button>
              <button
                type="button"
                className="btn primary"
                disabled={busy || Boolean(config && !config.can_submit)}
                onClick={handleSubmit}
                data-testid="leave-review-confirm-submit"
              >
                <Bilingual vi="Xác nhận nộp đơn" en="Confirm & submit" />
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
