import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  apiBytes,
  apiJson,
  type CertificateItem,
  type MeResponse,
  type SignatureVerifyItem,
} from "../../lib/api";
import {
  cancelLeaveDraftApi,
  fetchLeaveAttachmentBytes,
  fetchLeavePdfBytes,
  fetchLeaveRequestDetail,
  fetchLeaveRequestTimeline,
  formatLeaveDate,
  formatLeaveDateRange,
  getVisibleLeaveActions,
  isLeaveConflictError,
  isLeaveNotFoundError,
  rejectLeaveRequestApi,
  resubmitLeaveRequestApi,
  returnLeaveRequestApi,
  withdrawLeaveRequestApi,
  verifyLeavePdfApi,
  type LeaveRequestDetail,
  type LeaveTimelineResponse,
  type LeaveVerifyResponse,
} from "../../lib/leaveApi";
import { useVisibilityPolling } from "../../lib/usePolling";
import { formatDateTime } from "../../lib/wfApi";
import { PdfPreviewBox } from "../PdfPreviewBox";
import { PinModal } from "../PinModal";
import { ActivityTimeline } from "../wf/ActivityTimeline";
import { Bilingual, LeaveStatusPill } from "./Bilingual";

interface Props {
  me: MeResponse;
  requestId: number;
  justSubmitted?: boolean;
  onBack: () => void;
  onOpenEdit: (requestId: number) => void;
  onGoAccount: () => void;
  onRefreshMe: () => Promise<void> | void;
  onNotifyRefresh: () => void;
}

function triggerBlobDownload(bytes: Uint8Array, filename: string, mime = "application/pdf") {
  const blob = new Blob([new Uint8Array(bytes)], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function LeaveDetailView({
  me,
  requestId,
  justSubmitted = false,
  onBack,
  onOpenEdit,
  onGoAccount,
  onRefreshMe,
  onNotifyRefresh,
}: Props) {
  const [detail, setDetail] = useState<LeaveRequestDetail | null>(null);
  const [timeline, setTimeline] = useState<LeaveTimelineResponse | null>(null);
  const [selectedVersion, setSelectedVersion] = useState<number | null>(null);
  const [pdfBytesByVersion, setPdfBytesByVersion] = useState<Record<number, Uint8Array>>({});
  const [docPage, setDocPage] = useState(1);
  const [docVerify, setDocVerify] = useState<LeaveVerifyResponse | null>(null);

  const [certs, setCerts] = useState<CertificateItem[]>([]);
  const [certId, setCertId] = useState<number | "">("");
  const [signMode, setSignMode] = useState<"text" | "image" | "both">(
    me.signature_image_file_id ? "both" : "text",
  );
  const [signLevel, setSignLevel] = useState<"B-B" | "B-T" | "B-LT">("B-T");
  const [sigImageUrl, setSigImageUrl] = useState<string | null>(null);

  const [loading, setLoading] = useState(true);
  const [notFound, setNotFound] = useState(false);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);

  // Modals
  const [signPinOpen, setSignPinOpen] = useState(false);
  const [signPinErr, setSignPinErr] = useState("");
  const [signPinErrKind, setSignPinErrKind] = useState<string | undefined>(undefined);

  const [returnOpen, setReturnOpen] = useState(false);
  const [returnReason, setReturnReason] = useState("");
  const [returnPin, setReturnPin] = useState("");
  const [returnErr, setReturnErr] = useState("");

  const [rejectOpen, setRejectOpen] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const [rejectPin, setRejectPin] = useState("");
  const [rejectErr, setRejectErr] = useState("");

  const [withdrawOpen, setWithdrawOpen] = useState(false);
  const [withdrawReason, setWithdrawReason] = useState("");

  const loadAll = useCallback(async () => {
    try {
      const [det, tl] = await Promise.all([
        fetchLeaveRequestDetail(requestId),
        fetchLeaveRequestTimeline(requestId).catch(() => null),
      ]);
      setDetail(det);
      setTimeline(tl);
      setNotFound(false);
      setSelectedVersion((prev) => {
        if (prev !== null && det.versions.some((v) => v.version_no === prev)) return prev;
        return det.current_version;
      });
      if (det.active_version?.document_id) {
        const curNo = det.current_version;
        const curPdf = await fetchLeavePdfBytes(requestId, curNo).catch(() => null);
        if (curPdf) {
          setPdfBytesByVersion((prev) => ({ ...prev, [curNo]: curPdf }));
        }
      }
    } catch (ex) {
      if (isLeaveNotFoundError(ex)) {
        setDetail(null);
        setNotFound(true);
      } else {
        setErr(ex instanceof Error ? ex.message : "Không tải được chi tiết đơn nghỉ phép");
      }
    } finally {
      setLoading(false);
    }
  }, [requestId]);

  useEffect(() => {
    setLoading(true);
    setNotFound(false);
    setErr("");
    setMsg("");
    setDocVerify(null);
    setPdfBytesByVersion({});
    setSelectedVersion(null);
    loadAll();
  }, [loadAll]);

  const anyModalOpen = signPinOpen || returnOpen || rejectOpen || withdrawOpen;
  useVisibilityPolling(
    loadAll,
    25000,
    Boolean(detail && !notFound && !busy && !anyModalOpen),
  );

  // Load selected version PDF bytes on demand when tab switches
  useEffect(() => {
    if (!detail || selectedVersion === null) return;
    const ver = detail.versions.find((v) => v.version_no === selectedVersion);
    if (!ver || !ver.has_pdf) return;
    if (pdfBytesByVersion[selectedVersion]) return;
    let cancelled = false;
    fetchLeavePdfBytes(detail.id, selectedVersion)
      .then((bytes) => {
        if (!cancelled) {
          setPdfBytesByVersion((prev) => ({ ...prev, [selectedVersion]: bytes }));
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [detail, selectedVersion, pdfBytesByVersion]);

  // Load certificates & signature image when signing is allowed
  const perms = useMemo(() => getVisibleLeaveActions(detail), [detail]);
  useEffect(() => {
    if (!perms.can_sign) return;
    let cancelled = false;
    apiJson<CertificateItem[]>("/api/certificates")
      .then((list) => {
        if (cancelled) return;
        const active = list || [];
        setCerts(active);
        setCertId((prev) => {
          if (prev !== "" && active.some((c) => c.id === prev)) return prev;
          return active.length > 0 ? active[0].id : "";
        });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [perms.can_sign]);

  useEffect(() => {
    if (!me.signature_image_file_id) {
      setSignMode("text");
      return;
    }
    setSignMode("both");
    let cancelled = false;
    apiBytes(`/api/signature-images/${me.signature_image_file_id}`)
      .then((bytes) => {
        if (cancelled) return;
        const url = URL.createObjectURL(new Blob([new Uint8Array(bytes)], { type: "image/png" }));
        setSigImageUrl((prev) => {
          if (prev) URL.revokeObjectURL(prev);
          return url;
        });
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [me.signature_image_file_id]);

  useEffect(() => {
    return () => {
      if (sigImageUrl) URL.revokeObjectURL(sigImageUrl);
    };
  }, [sigImageUrl]);

  async function handleActionError(ex: unknown, setter?: (s: string) => void) {
    if (isLeaveConflictError(ex)) {
      const m = ex instanceof Error ? ex.message : "Trạng thái đơn đã thay đổi bởi thao tác khác.";
      const friendly = `${m} (Dữ liệu đã được tải lại mới nhất)`;
      if (setter) setter(friendly);
      setErr(friendly);
      await loadAll();
      return;
    }
    const m = ex instanceof Error ? ex.message : "Thao tác thất bại";
    if (setter) setter(m);
    else setErr(m);
  }

  function openSignPinModal() {
    setErr("");
    setMsg("");
    setSignPinErr(me.pin_locked ? "Chức năng ký đang tạm khóa do nhập sai PIN quá nhiều lần." : "");
    setSignPinErrKind(me.has_signing_pin ? (me.pin_locked ? "pin_locked" : undefined) : "pin_not_set");
    setSignPinOpen(true);
  }

  async function handleConfirmSign(pin: string) {
    if (!detail || !detail.active_version?.task_id || !detail.current_sign_slot) return;
    if (certId === "") {
      setSignPinOpen(false);
      setErr("Bạn chưa có chứng thư số đang hoạt động.");
      return;
    }
    const slot = detail.current_sign_slot;
    const reasonTxt = [slot.reason_vi, slot.reason_en].filter(Boolean).join(" / ") || "Ký đơn xin nghỉ phép";
    setBusy(true);
    setSignPinErr("");
    setSignPinErrKind(undefined);
    try {
      await apiJson(`/api/tasks/${detail.active_version.task_id}/sign`, {
        method: "POST",
        body: JSON.stringify({
          cert_id: Number(certId),
          mode: signMode,
          image_id: signMode === "text" ? null : me.signature_image_file_id,
          page: slot.page,
          box: slot.box,
          reason: reasonTxt,
          show: ["name", "date", "reason"],
          level: signLevel,
          pin,
        }),
      });
      setSignPinOpen(false);
      setMsg("Đã ký số xác nhận đơn thành công.");
      setPdfBytesByVersion({});
      setDocVerify(null);
      await loadAll();
      onNotifyRefresh();
    } catch (ex) {
      if (ex instanceof ApiError && ex.pinError) {
        setSignPinErr(ex.message);
        setSignPinErrKind(ex.pinError);
        if (ex.pinError === "pin_locked" || ex.pinError === "pin_not_set") {
          await onRefreshMe();
        }
      } else {
        setSignPinOpen(false);
        await handleActionError(ex);
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleSubmitReturn(e: React.FormEvent) {
    e.preventDefault();
    if (!detail) return;
    const rsn = returnReason.trim();
    if (!rsn) {
      setReturnErr("Vui lòng nhập lý do trả lại đơn");
      return;
    }
    if (!/^\d{6}$/.test(returnPin)) {
      setReturnErr("Vui lòng nhập đúng mã PIN 6 chữ số");
      return;
    }
    setBusy(true);
    setReturnErr("");
    try {
      const updated = await returnLeaveRequestApi(detail.id, rsn, returnPin);
      setDetail(updated);
      setReturnOpen(false);
      setReturnReason("");
      setReturnPin("");
      setMsg("Đã trả lại đơn để nhân viên chỉnh sửa và nộp lại.");
      await loadAll();
      onNotifyRefresh();
    } catch (ex) {
      if (ex instanceof ApiError && ex.pinError) {
        setReturnErr(ex.message);
        if (ex.pinError === "pin_locked" || ex.pinError === "pin_not_set") {
          await onRefreshMe();
        }
      } else if (isLeaveConflictError(ex)) {
        setReturnOpen(false);
        await handleActionError(ex);
      } else {
        setReturnErr(ex instanceof Error ? ex.message : "Trả lại đơn thất bại");
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleSubmitReject(e: React.FormEvent) {
    e.preventDefault();
    if (!detail) return;
    const rsn = rejectReason.trim();
    if (!rsn) {
      setRejectErr("Vui lòng nhập lý do từ chối đơn");
      return;
    }
    if (!/^\d{6}$/.test(rejectPin)) {
      setRejectErr("Vui lòng nhập đúng mã PIN 6 chữ số");
      return;
    }
    setBusy(true);
    setRejectErr("");
    try {
      const updated = await rejectLeaveRequestApi(detail.id, rsn, rejectPin);
      setDetail(updated);
      setRejectOpen(false);
      setRejectReason("");
      setRejectPin("");
      setMsg("Đã từ chối đơn nghỉ phép.");
      await loadAll();
      onNotifyRefresh();
    } catch (ex) {
      if (ex instanceof ApiError && ex.pinError) {
        setRejectErr(ex.message);
        if (ex.pinError === "pin_locked" || ex.pinError === "pin_not_set") {
          await onRefreshMe();
        }
      } else if (isLeaveConflictError(ex)) {
        setRejectOpen(false);
        await handleActionError(ex);
      } else {
        setRejectErr(ex instanceof Error ? ex.message : "Từ chối đơn thất bại");
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirmWithdraw() {
    if (!detail) return;
    setBusy(true);
    setErr("");
    try {
      const updated = await withdrawLeaveRequestApi(detail.id, withdrawReason.trim());
      setDetail(updated);
      setWithdrawOpen(false);
      setWithdrawReason("");
      setMsg("Đã rút đơn xin nghỉ phép.");
      await loadAll();
      onNotifyRefresh();
    } catch (ex) {
      setWithdrawOpen(false);
      await handleActionError(ex);
    } finally {
      setBusy(false);
    }
  }

  async function handleResubmit() {
    if (!detail || busy) return;
    setBusy(true);
    setErr("");
    try {
      await resubmitLeaveRequestApi(detail.id);
      onOpenEdit(detail.id);
    } catch (ex) {
      await handleActionError(ex);
    } finally {
      setBusy(false);
    }
  }

  async function handleDiscardDraft() {
    if (!detail || busy) return;
    if (!window.confirm("Bạn chắc chắn muốn hủy bản nháp này? / Discard this draft?")) return;
    setBusy(true);
    setErr("");
    try {
      const updated = await cancelLeaveDraftApi(detail.id);
      if (updated.status === "returned") {
        setDetail(updated);
        setMsg("Đã hủy bản nháp và khôi phục phiên bản bị trả lại.");
        await loadAll();
      } else {
        onBack();
      }
    } catch (ex) {
      await handleActionError(ex);
    } finally {
      setBusy(false);
    }
  }

  async function handleDownloadPdf(versionNo?: number) {
    if (!detail) return;
    try {
      const vNo = versionNo ?? selectedVersion ?? detail.current_version;
      const bytes = pdfBytesByVersion[vNo] || (await fetchLeavePdfBytes(detail.id, vNo));
      triggerBlobDownload(bytes, `${detail.request_code}-v${vNo}.pdf`);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Không tải được tệp PDF");
    }
  }

  async function handleVerifyPdf() {
    if (!detail) return;
    const vNo = selectedVersion ?? detail.current_version;
    setBusy(true);
    setErr("");
    try {
      const res = await verifyLeavePdfApi(detail.id, vNo);
      setDocVerify(res);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Không xác minh được chữ ký PDF");
    } finally {
      setBusy(false);
    }
  }

  async function handleDownloadAttachment(fileId: string, fileName: string) {
    if (!detail) return;
    try {
      const bytes = await fetchLeaveAttachmentBytes(detail.id, fileId);
      triggerBlobDownload(bytes, fileName || `attachment-${fileId}.pdf`);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Không tải được tệp đính kèm");
    }
  }

  if (loading) {
    return (
      <div className="card">
        <Bilingual vi="Đang tải chi tiết đơn nghỉ phép..." en="Loading leave request..." />
      </div>
    );
  }

  if (notFound || !detail) {
    return (
      <div className="stack" data-testid="leave-detail-404">
        <div className="alert error" role="alert">
          <Bilingual vi="Không tìm thấy đơn xin nghỉ phép." en="Leave request not found." />
        </div>
        <div>
          <button type="button" className="btn" onClick={onBack} data-testid="leave-404-back-btn">
            <Bilingual vi="Quay lại danh sách" en="Back to list" />
          </button>
        </div>
      </div>
    );
  }

  const activeVer = detail.active_version;
  const shownVersionNo = selectedVersion ?? detail.current_version;
  const shownVersion = detail.versions.find((v) => v.version_no === shownVersionNo) || detail.versions[detail.versions.length - 1];
  const shownPdfBytes = shownVersion?.has_pdf ? (pdfBytesByVersion[shownVersion.version_no] ?? null) : null;
  const activePdfBytes = activeVer?.document_id ? (pdfBytesByVersion[activeVer.version_no] ?? null) : null;

  const hasAnyAction =
    perms.can_sign ||
    perms.can_return ||
    perms.can_reject ||
    perms.can_withdraw ||
    perms.can_resubmit ||
    perms.can_edit_draft;

  const curEnriched = detail.versions.find((v) => v.version_no === detail.current_version);
  const slot = detail.current_sign_slot;
  const slotReason = slot ? [slot.reason_vi, slot.reason_en].filter(Boolean).join(" / ") : "";
  const extraEntries = Object.entries(shownVersion?.form_data?.extra_fields || {});
  const schemaByKey = new Map(
    (detail.leave_type?.field_schema || []).map((s) => [s.key, s]),
  );

  return (
    <div className="stack" data-testid="leave-detail-view">
      {/* 1. Header */}
      <div className="wf-topbar card">
        <div className="wf-topbar-main">
          <div>
            <button type="button" className="btn small ghost" onClick={onBack} data-testid="leave-detail-back-btn">
              ← <Bilingual vi="Đơn nghỉ phép" en="Leave Requests" inline />
            </button>
            <div className="row wrap" style={{ marginTop: 6, gap: 10 }}>
              <h2 style={{ margin: 0 }} className="mono" data-testid="leave-detail-code">
                {detail.request_code}
              </h2>
              <LeaveStatusPill status={detail.status} testId="leave-detail-status" />
              <span className="badge muted" data-testid="leave-detail-version">
                v{detail.current_version}
              </span>
            </div>
          </div>

          {detail.status === "approved" && (
            <button
              type="button"
              className="btn primary"
              onClick={() => handleDownloadPdf(detail.current_version)}
              data-testid="leave-download-final-pdf"
            >
              <Bilingual vi="Tải PDF cuối đã duyệt" en="Download approved PDF" />
            </button>
          )}
        </div>

        <div className="wf-detail-kv" style={{ marginTop: 8 }}>
          <div className="wf-kv-item">
            <span className="muted"><Bilingual vi="Nhân viên" en="Employee" /></span>
            <strong>{detail.employee?.display_name || detail.employee?.username || `#${detail.employee_id}`}</strong>
            {(detail.employee?.job_title || detail.employee?.department) && (
              <span className="muted" style={{ fontSize: 12 }}>
                {[detail.employee?.job_title, detail.employee?.department].filter(Boolean).join(" · ")}
              </span>
            )}
          </div>
          <div className="wf-kv-item">
            <span className="muted"><Bilingual vi="Loại nghỉ" en="Leave type" /></span>
            {detail.leave_type ? (
              <strong>
                {detail.leave_type.name_vi} / <em>{detail.leave_type.name_en}</em>
              </strong>
            ) : (
              <span>—</span>
            )}
          </div>
          <div className="wf-kv-item">
            <span className="muted"><Bilingual vi="Thời gian" en="Dates" /></span>
            <strong className="mono">
              {formatLeaveDateRange(shownVersion?.start_date, shownVersion?.end_date)} ({shownVersion?.working_days ?? 0} ngày)
            </strong>
          </div>
          <div className="wf-kv-item">
            <span className="muted"><Bilingual vi="Cập nhật lúc" en="Updated" /></span>
            <span className="mono">{formatDateTime(detail.updated_at || detail.created_at)}</span>
          </div>
        </div>
      </div>

      {/* Banners */}
      {justSubmitted && perms.can_sign && (
        <div className="alert ok" data-testid="leave-sign-guidance">
          <Bilingual
            vi="Đơn đã nộp vào quy trình thành công. Hãy ký xác nhận ở khung bên dưới để chuyển cho Văn phòng kiểm tra."
            en="Request submitted. Please sign below to confirm and forward to Office verification."
          />
        </div>
      )}

      {detail.status === "approved" && (
        <div className="alert ok row wrap" style={{ justifyContent: "space-between" }} data-testid="leave-approved-banner">
          <strong>
            <Bilingual
              vi="Đã phê duyệt hoàn tất! Toàn bộ 3 chữ ký số đã được ghi trên tài liệu PDF chính thức."
              en="Approved! All 3 digital signatures are embedded in the official PDF."
            />
          </strong>
          <button
            type="button"
            className="btn small primary"
            onClick={() => handleDownloadPdf(detail.current_version)}
          >
            Tải PDF cuối
          </button>
        </div>
      )}

      {detail.status === "returned" && curEnriched?.return_reason && (
        <div className="alert warn stack" data-testid="leave-return-reason-banner">
          <strong>
            <Bilingual
              vi={`Đơn bị trả lại ở v${curEnriched.version_no}:`}
              en={`Returned for revision (v${curEnriched.version_no}):`}
            />
          </strong>
          <div>{curEnriched.return_reason}</div>
          {curEnriched.returned_by && (
            <div className="muted" style={{ fontSize: 12 }}>
              Người trả lại: {curEnriched.returned_by.display_name || curEnriched.returned_by.username}
              {curEnriched.returned_at ? ` · ${formatDateTime(curEnriched.returned_at)}` : ""}
            </div>
          )}
        </div>
      )}

      {detail.status === "rejected" && curEnriched?.reject_reason && (
        <div className="alert error stack" data-testid="leave-reject-reason-banner">
          <strong>
            <Bilingual vi="Đơn đã bị từ chối:" en="Leave request rejected:" />
          </strong>
          <div>{curEnriched.reject_reason}</div>
          {curEnriched.rejected_by && (
            <div className="muted" style={{ fontSize: 12 }}>
              Người từ chối: {curEnriched.rejected_by.display_name || curEnriched.rejected_by.username}
              {curEnriched.rejected_at ? ` · ${formatDateTime(curEnriched.rejected_at)}` : ""}
            </div>
          )}
        </div>
      )}

      {detail.status === "withdrawn" && curEnriched && (
        <div className="alert warn stack" data-testid="leave-withdrawn-banner">
          <strong>
            <Bilingual vi="Đơn đã được rút bởi người đề nghị." en="Withdrawn by the applicant." />
          </strong>
          {curEnriched.withdraw_reason && <div>Lý do: {curEnriched.withdraw_reason}</div>}
        </div>
      )}

      {msg && <div className="alert ok" data-testid="leave-detail-msg">{msg}</div>}
      {err && (
        <div
          className="alert error"
          role="alert"
          data-testid={err.includes("thay đổi") ? "leave-conflict-err" : "leave-detail-err"}
        >
          {err}
        </div>
      )}

      {/* 2. Action block strictly driven by server flags */}
      {hasAnyAction && (
        <div className="card stack" data-testid="leave-action-card">
          <div className="row wrap" style={{ justifyContent: "space-between" }}>
            <h3 style={{ margin: 0 }}>
              <Bilingual vi="Việc cần làm" en="Action required" />
            </h3>
            <div className="row wrap" style={{ gap: 8 }}>
              {perms.can_edit_draft && (
                <>
                  <button
                    type="button"
                    className="btn primary"
                    onClick={() => onOpenEdit(detail.id)}
                    data-testid="leave-edit-draft-btn"
                  >
                    <Bilingual vi="Chỉnh sửa nháp" en="Edit draft" />
                  </button>
                  <button
                    type="button"
                    className="btn danger"
                    disabled={busy}
                    onClick={handleDiscardDraft}
                    data-testid="leave-discard-draft-btn"
                  >
                    <Bilingual vi="Hủy nháp" en="Discard draft" />
                  </button>
                </>
              )}

              {perms.can_resubmit && (
                <button
                  type="button"
                  className="btn primary"
                  disabled={busy}
                  onClick={handleResubmit}
                  data-testid="leave-resubmit-btn"
                >
                  <Bilingual vi="Sửa và nộp lại" en="Edit & resubmit (new version)" />
                </button>
              )}

              {perms.can_return && (
                <button
                  type="button"
                  className="btn warn-outline"
                  disabled={busy}
                  onClick={() => {
                    setReturnErr("");
                    setReturnOpen(true);
                  }}
                  data-testid="leave-return-open-btn"
                >
                  <Bilingual vi="Trả lại để sửa" en="Return for revision" />
                </button>
              )}

              {perms.can_reject && (
                <button
                  type="button"
                  className="btn danger"
                  disabled={busy}
                  onClick={() => {
                    setRejectErr("");
                    setRejectOpen(true);
                  }}
                  data-testid="leave-reject-open-btn"
                >
                  <Bilingual vi="Từ chối đơn" en="Reject request" />
                </button>
              )}

              {perms.can_withdraw && (
                <button
                  type="button"
                  className="btn"
                  disabled={busy}
                  onClick={() => setWithdrawOpen(true)}
                  data-testid="leave-withdraw-open-btn"
                >
                  <Bilingual vi="Rút đơn" en="Withdraw request" />
                </button>
              )}
            </div>
          </div>

          {perms.can_sign && slot && (
            <div className="wf-sign-split" data-testid="leave-sign-panel">
              <div className="stack card" style={{ padding: 12 }}>
                <h4 style={{ margin: 0 }}>
                  <Bilingual
                    vi={`Thông số ký số — ${slot.label_vi || `Bước ${slot.stage_order}`}`}
                    en={slot.label_en || `Stage ${slot.stage_order}`}
                  />
                </h4>

                <div className="field">
                  <span className="muted"><Bilingual vi="Lý do ký (cố định theo quy trình)" en="Signing reason (fixed)" /></span>
                  <div className="leave-readonly-box" data-testid="leave-sign-reason">
                    {slotReason}
                  </div>
                </div>

                <label className="field">
                  <span><Bilingual vi="Chứng thư số" en="Certificate" /></span>
                  <select
                    value={certId === "" ? "" : String(certId)}
                    onChange={(e) => setCertId(e.target.value ? Number(e.target.value) : "")}
                    data-testid="leave-sign-cert"
                  >
                    <option value="">-- Chọn chứng thư --</option>
                    {certs.map((c) => (
                      <option key={c.id} value={String(c.id)}>
                        {c.subject} ({c.serial})
                      </option>
                    ))}
                  </select>
                </label>

                <div className="field">
                  <span><Bilingual vi="Hiển thị chữ ký" en="Signature appearance" /></span>
                  <div className="row wrap">
                    {(["both", "text", "image"] as const).map((m) => (
                      <button
                        key={m}
                        type="button"
                        className={`btn small ${signMode === m ? "mode" : ""}`}
                        onClick={() => setSignMode(m)}
                        data-testid={`leave-sign-mode-${m}`}
                      >
                        {m === "both" ? "Ảnh + Chữ" : m === "text" ? "Chữ" : "Ảnh"}
                      </button>
                    ))}
                  </div>
                  {(signMode === "both" || signMode === "image") && !me.signature_image_file_id && (
                    <div className="alert warn" style={{ marginTop: 4 }}>
                      Bạn chưa tải ảnh chữ ký cá nhân.{" "}
                      <button type="button" className="link-btn" onClick={onGoAccount}>
                        Tải ảnh chữ ký
                      </button>{" "}
                      hoặc chọn chế độ &ldquo;Chữ&rdquo;.
                    </div>
                  )}
                </div>

                <label className="field">
                  <span><Bilingual vi="Chuẩn chữ ký PAdES" en="Signature level" /></span>
                  <select
                    value={signLevel}
                    onChange={(e) => setSignLevel(e.target.value as "B-B" | "B-T" | "B-LT")}
                    data-testid="leave-sign-level"
                  >
                    <option value="B-T">PAdES-B-T (có dấu thời gian TSA)</option>
                    <option value="B-B">PAdES-B-B (cơ bản)</option>
                    <option value="B-LT">PAdES-B-LT (lưu trữ dài hạn)</option>
                  </select>
                </label>

                <div className="alert ok">
                  <Bilingual
                    vi="Vị trí và trang ký được cố định theo mẫu PDF đơn nghỉ phép."
                    en="Signature box and page are locked to the leave PDF slot."
                  />
                </div>

                <button
                  type="button"
                  className="btn primary"
                  disabled={busy || certId === "" || ((signMode === "image" || signMode === "both") && !me.signature_image_file_id)}
                  onClick={openSignPinModal}
                  data-testid="leave-sign-btn"
                >
                  <Bilingual vi="Ký số xác nhận" en="Sign to confirm" />
                </button>
              </div>

              <div>
                <PdfPreviewBox
                  pdfBytes={activePdfBytes}
                  page={slot.page}
                  onPageChange={() => {}}
                  box={slot.box}
                  onBoxChange={() => {}}
                  mode={signMode}
                  reason={slotReason}
                  signerName={me.display_name || me.username}
                  imagePreviewUrl={sigImageUrl}
                  interactive={false}
                  lockedBox
                  lockedPage
                />
              </div>
            </div>
          )}
        </div>
      )}

      {/* Request details & extra fields */}
      {shownVersion && (
        <div className="card stack">
          <h3 style={{ margin: 0 }}>
            <Bilingual vi={`Nội dung đơn (v${shownVersion.version_no})`} en={`Request details (v${shownVersion.version_no})`} />
          </h3>
          <div className="wf-detail-kv">
            <div className="wf-kv-item">
              <span className="muted"><Bilingual vi="Lý do xin nghỉ" en="Reason" /></span>
              <span>{shownVersion.form_data.reason || "—"}</span>
            </div>
            <div className="wf-kv-item">
              <span className="muted"><Bilingual vi="Thông tin liên hệ" en="Contact info" /></span>
              <span>{shownVersion.form_data.contact_info || "—"}</span>
            </div>
            <div className="wf-kv-item">
              <span className="muted"><Bilingual vi="Bàn giao cho" en="Handover to" /></span>
              <span>{shownVersion.form_data.handover_name || "—"}</span>
            </div>
            <div className="wf-kv-item">
              <span className="muted"><Bilingual vi="Nội dung bàn giao" en="Handover notes" /></span>
              <span>{shownVersion.form_data.handover_notes || "—"}</span>
            </div>
            {extraEntries.map(([k, v]) => {
              const spec = schemaByKey.get(k);
              if (spec?.type === "file") return null;
              let displayVal = v === null || v === undefined || v === "" ? "—" : String(v);
              if (spec?.type === "select" && spec.options) {
                const opt = spec.options.find((o) => o.value === displayVal);
                if (opt) displayVal = `${opt.label_vi} / ${opt.label_en}`;
              } else if (spec?.type === "date" && typeof v === "string") {
                displayVal = formatLeaveDate(v);
              }
              return (
                <div key={k} className="wf-kv-item">
                  <span className="muted">
                    {spec ? <Bilingual vi={spec.label_vi} en={spec.label_en} /> : k}
                  </span>
                  <span>{displayVal}</span>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* 3. PDF versions + Verify */}
      <div className="card stack" data-testid="leave-pdf-section">
        <div className="row wrap" style={{ justifyContent: "space-between" }}>
          <h3 style={{ margin: 0 }}>
            <Bilingual vi="Tài liệu PDF & Xác minh chữ ký" en="Official PDF & Signature Verification" />
          </h3>
          {shownVersion?.has_pdf && (
            <div className="row wrap">
              <button
                type="button"
                className="btn small"
                onClick={() => handleDownloadPdf(shownVersion.version_no)}
                data-testid="leave-download-pdf-btn"
              >
                <Bilingual vi={`Tải PDF (v${shownVersion.version_no})`} en="Download PDF" inline />
              </button>
              <button
                type="button"
                className="btn small primary"
                disabled={busy}
                onClick={handleVerifyPdf}
                data-testid="leave-verify-btn"
              >
                <Bilingual vi="Xác minh chữ ký" en="Verify signatures" inline />
              </button>
            </div>
          )}
        </div>

        <div className="wf-tabs-row" role="tablist" aria-label="Phiên bản đơn">
          {detail.versions.map((v) => (
            <button
              key={v.version_no}
              type="button"
              role="tab"
              aria-selected={shownVersion?.version_no === v.version_no}
              className={`wf-tab-btn ${shownVersion?.version_no === v.version_no ? "active" : ""}`}
              onClick={() => {
                setSelectedVersion(v.version_no);
                setDocPage(1);
                setDocVerify(null);
              }}
              data-testid={`leave-version-tab-${v.version_no}`}
            >
              <span className="row" style={{ gap: 6 }}>
                <span className="mono">v{v.version_no}</span>
                <LeaveStatusPill status={v.status} testId={`leave-version-status-${v.version_no}`} />
              </span>
            </button>
          ))}
        </div>

        {shownVersion?.has_pdf ? (
          <PdfPreviewBox
            pdfBytes={shownPdfBytes}
            page={docPage}
            onPageChange={setDocPage}
            box={[0, 0, 10, 10]}
            onBoxChange={() => {}}
            mode="text"
            reason=""
            signerName=""
            imagePreviewUrl={null}
            interactive={false}
          />
        ) : (
          <div className="muted">
            <Bilingual
              vi="Phiên bản này đang ở trạng thái nháp và chưa sinh tài liệu PDF chính thức."
              en="This version is a draft and has not generated a PDF yet."
            />
          </div>
        )}

        {docVerify && (
          <div className="stack" data-testid="leave-verify-results">
            <div className={`alert ${docVerify.all_ok ? "ok" : "error"}`}>
              {docVerify.all_ok
                ? `Tất cả ${docVerify.signatures.length} chữ ký đều hợp lệ và nguyên vẹn.`
                : `Phát hiện ${docVerify.signatures.length} chữ ký — kiểm tra chi tiết bên dưới.`}
            </div>
            {docVerify.signatures.length > 0 && (
              <div className="wf-table-scroll">
                <table className="tbl">
                  <thead>
                    <tr>
                      <th>Người ký / Signer</th>
                      <th>Hợp lệ / Valid</th>
                      <th>Toàn vẹn / Intact</th>
                      <th>Tin cậy / Trusted</th>
                      <th>Thời điểm / Time</th>
                      <th>Lý do / Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {docVerify.signatures.map((sig: SignatureVerifyItem, idx: number) => (
                      <tr key={idx}>
                        <td>{sig.signer || sig.field}</td>
                        <td>{sig.ok ? "Hợp lệ" : "Không hợp lệ"}</td>
                        <td>{sig.intact ? "Có" : "Không"}</td>
                        <td>{sig.trusted ? "Tin cậy" : "Không"}</td>
                        <td className="mono">{sig.signed_at || "—"}</td>
                        <td>{sig.reason || sig.summary || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}
      </div>

      {/* 4. Attachments */}
      <div className="card stack" data-testid="leave-attachments-card">
        <h3 style={{ margin: 0 }}>
          <Bilingual vi="Tệp đính kèm" en="Attachments" />
        </h3>
        {!shownVersion?.attachments || shownVersion.attachments.length === 0 ? (
          <div className="muted">
            <Bilingual vi="Không có tệp đính kèm." en="No attachments." />
          </div>
        ) : (
          <div className="stack">
            {shownVersion.attachments.map((att) => (
              <div key={att.file_id} className="leave-file-chip">
                <span>{att.file_name}</span>
                <button
                  type="button"
                  className="btn small"
                  onClick={() => handleDownloadAttachment(att.file_id, att.file_name)}
                  data-testid={`leave-download-att-${att.file_id}`}
                >
                  <Bilingual vi="Tải xuống" en="Download" inline />
                </button>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 5. Timeline */}
      <div className="card stack" data-testid="leave-timeline-card">
        <h3 style={{ margin: 0 }}>
          <Bilingual vi="Dòng thời gian xử lý" en="Activity Timeline" />
        </h3>
        <ActivityTimeline
          events={(timeline?.events || []).filter(
            (e) => e.action !== "download" && e.action !== "pin_verify_ok",
          )}
        />
      </div>

      {/* Sign PinModal */}
      <PinModal
        open={signPinOpen}
        title="Xác thực mã PIN ký số / Enter Signing PIN"
        description={
          detail.current_sign_slot
            ? `${detail.current_sign_slot.label_vi || ""} — ${slotReason}`
            : undefined
        }
        busy={busy}
        error={signPinErr}
        pinErrorKind={signPinErrKind}
        hasSigningPin={me.has_signing_pin}
        onClose={() => !busy && setSignPinOpen(false)}
        onConfirm={handleConfirmSign}
        onGoSettings={() => {
          setSignPinOpen(false);
          onGoAccount();
        }}
      />

      {/* Return dialog */}
      {returnOpen && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" data-testid="leave-return-modal">
          <form className="modal-card stack" onSubmit={handleSubmitReturn}>
            <h3 style={{ margin: 0 }}>
              <Bilingual vi="Trả lại đơn để nhân viên sửa" en="Return leave request for revision" />
            </h3>
            <p className="muted" style={{ margin: 0 }}>
              <Bilingual
                vi="Đơn sẽ chuyển về trạng thái Bị trả lại để nhân viên chỉnh sửa và nộp phiên bản mới (v2+)."
                en="The request will be returned so the employee can revise and resubmit a new version."
              />
            </p>
            <label className="field">
              <span><Bilingual vi="Lý do trả lại (bắt buộc) *" en="Return reason (required) *" /></span>
              <textarea
                rows={3}
                maxLength={500}
                value={returnReason}
                onChange={(e) => setReturnReason(e.target.value)}
                required
                data-testid="leave-return-reason-input"
              />
            </label>
            <label className="field">
              <span><Bilingual vi="Mã PIN ký (6 chữ số) *" en="6-digit signing PIN *" /></span>
              <input
                type="password"
                inputMode="numeric"
                maxLength={6}
                autoComplete="off"
                value={returnPin}
                onChange={(e) => setReturnPin(e.target.value.replace(/\D/g, "").slice(0, 6))}
                required
                data-testid="leave-return-pin-input"
              />
            </label>
            {returnErr && <div className="alert error" role="alert">{returnErr}</div>}
            <div className="row wrap" style={{ justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="btn" disabled={busy} onClick={() => setReturnOpen(false)}>
                Hủy / Cancel
              </button>
              <button
                type="submit"
                className="btn primary"
                disabled={busy}
                data-testid="leave-return-submit-btn"
              >
                {busy ? "Đang xử lý..." : "Xác nhận trả lại / Confirm return"}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Reject dialog */}
      {rejectOpen && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" data-testid="leave-reject-modal">
          <form className="modal-card stack" onSubmit={handleSubmitReject}>
            <h3 style={{ margin: 0 }}>
              <Bilingual vi="Từ chối phê duyệt đơn" en="Reject leave request" />
            </h3>
            <div className="alert error">
              <Bilingual
                vi="Xác nhận: từ chối sẽ kết thúc đơn này và không thể nộp lại."
                en="Confirm: rejecting will permanently end this leave request without resubmission."
              />
            </div>
            <label className="field">
              <span><Bilingual vi="Lý do từ chối (bắt buộc) *" en="Rejection reason (required) *" /></span>
              <textarea
                rows={3}
                maxLength={500}
                value={rejectReason}
                onChange={(e) => setRejectReason(e.target.value)}
                required
                data-testid="leave-reject-reason-input"
              />
            </label>
            <label className="field">
              <span><Bilingual vi="Mã PIN ký (6 chữ số) *" en="6-digit signing PIN *" /></span>
              <input
                type="password"
                inputMode="numeric"
                maxLength={6}
                autoComplete="off"
                value={rejectPin}
                onChange={(e) => setRejectPin(e.target.value.replace(/\D/g, "").slice(0, 6))}
                required
                data-testid="leave-reject-pin-input"
              />
            </label>
            {rejectErr && <div className="alert error" role="alert">{rejectErr}</div>}
            <div className="row wrap" style={{ justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="btn" disabled={busy} onClick={() => setRejectOpen(false)}>
                Hủy / Cancel
              </button>
              <button
                type="submit"
                className="btn danger"
                disabled={busy}
                data-testid="leave-reject-submit-btn"
              >
                {busy ? "Đang xử lý..." : "Xác nhận từ chối (kết thúc đơn)"}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Withdraw dialog */}
      {withdrawOpen && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" data-testid="leave-withdraw-modal">
          <div className="modal-card stack">
            <h3 style={{ margin: 0 }}>
              <Bilingual vi="Xác nhận rút đơn nghỉ phép" en="Withdraw leave request" />
            </h3>
            <p className="muted" style={{ margin: 0 }}>
              <Bilingual
                vi="Đơn sẽ bị hủy và kết thúc. Bạn có thể tạo đơn mới nếu cần."
                en="The request will be cancelled. You can create a new request later if needed."
              />
            </p>
            <label className="field">
              <span><Bilingual vi="Lý do rút đơn (không bắt buộc)" en="Reason (optional)" /></span>
              <textarea
                rows={2}
                maxLength={500}
                value={withdrawReason}
                onChange={(e) => setWithdrawReason(e.target.value)}
                data-testid="leave-withdraw-reason-input"
              />
            </label>
            <div className="row wrap" style={{ justifyContent: "flex-end", gap: 8 }}>
              <button type="button" className="btn" disabled={busy} onClick={() => setWithdrawOpen(false)}>
                Hủy / Cancel
              </button>
              <button
                type="button"
                className="btn danger"
                disabled={busy}
                onClick={handleConfirmWithdraw}
                data-testid="leave-withdraw-submit-btn"
              >
                {busy ? "Đang xử lý..." : "Xác nhận rút đơn / Confirm withdraw"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
