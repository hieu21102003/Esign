import React, { useEffect, useState } from "react";
import { ApiError, apiJson } from "../lib/api";
import {
  createLeaveHolidayAdmin,
  deleteLeaveHolidayAdmin,
  fetchLeaveConfig,
  fetchLeaveHolidaysAdmin,
  formatLeaveDate,
  type LeaveAdminWorkflowStatus,
  type LeaveHolidayItem,
} from "../lib/leaveApi";
import { Bilingual } from "./leave/Bilingual";

interface AdminUser {
  id: number;
  username: string;
  display_name: string;
  email: string | null;
  job_title?: string;
  department?: string;
  manager_name?: string;
  onboarding_completed?: boolean;
  accepted_terms_version?: string | null;
  role: "admin" | "user";
  is_active: boolean;
  totp_enabled: boolean;
  locked: boolean;
  has_signing_pin?: boolean;
  pin_locked?: boolean;
  pin_locked_until?: string | null;
  cert_refs?: string[];
}

interface AdminCert {
  id: number;
  key_ref: string;
  subject: string;
  serial: string;
  not_after: string;
  active: boolean;
}

interface AvailCert {
  key_ref: string;
  subject?: string;
  registered: boolean;
  error?: string;
}

interface AuditItem {
  id: number;
  ts: string;
  username: string;
  action: string;
  status: string;
  ip: string;
  cert_key_ref: string | null;
  detail: string | null;
}

interface ExpiryItem {
  kind: string;
  name: string;
  expires_at: string;
  days_left: number;
  status: string;
}

interface SmtpStatus {
  enabled: boolean;
  host: string;
  port: number;
  tls_mode: string;
  smtp_tls: boolean;
  from_email: string;
  password_set: boolean;
  app_base_url_configured: boolean;
}

interface SmtpTestResult {
  ok: boolean;
  to_email: string;
  error_code: string;
  message: string;
}

export function AdminView({
  currentUserId,
  onOpenWorkflowPeople,
}: {
  currentUserId?: number;
  onOpenWorkflowPeople?: (workflowId: number) => void;
} = {}) {
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [certs, setCerts] = useState<AdminCert[]>([]);
  const [avail, setAvail] = useState<AvailCert[]>([]);
  const [audit, setAudit] = useState<AuditItem[]>([]);
  const [warnings, setWarnings] = useState<ExpiryItem[]>([]);
  const [caEnabled, setCaEnabled] = useState(false);
  const [caHealthy, setCaHealthy] = useState(false);
  const [caStatusInited, setCaStatusInited] = useState(false);
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [issueCert, setIssueCert] = useState(false);
  const [certDays, setCertDays] = useState(365);
  const [busy, setBusy] = useState(false);
  const [editEmailUid, setEditEmailUid] = useState<number | null>(null);
  const [editEmailVal, setEditEmailVal] = useState("");
  const [smtpStatus, setSmtpStatus] = useState<SmtpStatus | null>(null);
  const [testEmailTo, setTestEmailTo] = useState("");
  const [smtpBusy, setSmtpBusy] = useState(false);
  const [smtpResult, setSmtpResult] = useState<SmtpTestResult | null>(null);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [deleteConflictUser, setDeleteConflictUser] = useState<AdminUser | null>(null);
  const [holidays, setHolidays] = useState<LeaveHolidayItem[]>([]);
  const [newHolidayDate, setNewHolidayDate] = useState("");
  const [newHolidayName, setNewHolidayName] = useState("");
  const [leaveWfStatus, setLeaveWfStatus] = useState<LeaveAdminWorkflowStatus | null>(null);
  const [leaveBusy, setLeaveBusy] = useState(false);

  async function loadAll() {
    const [u, c, av, au, ew, ca, sm, holRes, leaveCfg] = await Promise.all([
      apiJson<AdminUser[]>("/api/admin/users"),
      apiJson<AdminCert[]>("/api/admin/certificates"),
      apiJson<AvailCert[]>("/api/admin/certificates/available"),
      apiJson<AuditItem[]>("/api/admin/audit?limit=50"),
      apiJson<{ warnings: ExpiryItem[] }>("/api/admin/expiry-warnings?days=30").catch(() => ({ warnings: [] })),
      apiJson<{ enabled: boolean; healthy: boolean }>("/api/admin/ca/status").catch(() => ({
        enabled: false,
        healthy: false,
      })),
      apiJson<SmtpStatus>("/api/admin/smtp/status").catch(() => null),
      fetchLeaveHolidaysAdmin().catch(() => ({ items: [] })),
      fetchLeaveConfig().catch(() => null),
    ]);
    setUsers(u);
    setCerts(c);
    setAvail(av);
    setAudit(au);
    setWarnings(ew.warnings || []);
    setCaEnabled(Boolean(ca.enabled));
    setCaHealthy(Boolean(ca.healthy));
    setSmtpStatus(sm);
    setHolidays(holRes.items || []);
    setLeaveWfStatus(leaveCfg?.workflow_status ?? null);
    if (!caStatusInited) {
      setIssueCert(Boolean(ca.enabled && ca.healthy));
      setCaStatusInited(true);
    }
  }

  async function handleAddHoliday(e: React.FormEvent) {
    e.preventDefault();
    if (!newHolidayDate.trim() || !newHolidayName.trim()) return;
    setErr("");
    setMsg("");
    setLeaveBusy(true);
    try {
      await createLeaveHolidayAdmin(newHolidayDate.trim(), newHolidayName.trim());
      setNewHolidayDate("");
      setNewHolidayName("");
      setMsg("Đã thêm ngày lễ mới.");
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Thêm ngày lễ thất bại");
    } finally {
      setLeaveBusy(false);
    }
  }

  async function handleDeleteHoliday(holidayId: number) {
    setErr("");
    setMsg("");
    setLeaveBusy(true);
    try {
      await deleteLeaveHolidayAdmin(holidayId);
      setMsg("Đã xóa ngày lễ.");
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Xóa ngày lễ thất bại");
    } finally {
      setLeaveBusy(false);
    }
  }

  useEffect(() => {
    loadAll().catch((ex) => setErr(ex instanceof Error ? ex.message : "Không tải được trang quản trị"));
  }, []);

  async function handleCreateUser(e: React.FormEvent) {
    e.preventDefault();
    setErr("");
    setMsg("");
    setBusy(true);
    try {
      const res = await apiJson<AdminUser & { certificate?: AdminCert }>("/api/admin/users", {
        method: "POST",
        body: JSON.stringify({
          username,
          display_name: displayName,
          email: email.trim() || null,
          password,
          role: "user",
          issue_cert: issueCert,
          cert_days: certDays,
        }),
      });
      setUsername("");
      setDisplayName("");
      setEmail("");
      setPassword("");
      setMsg(
        res.certificate
          ? `Đã tạo user "${res.username}" và tự động cấp chứng thư "${res.certificate.key_ref}"`
          : "Đã tạo người dùng mới",
      );
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Lỗi tạo người dùng");
    } finally {
      setBusy(false);
    }
  }

  async function issueUserCert(u: AdminUser) {
    setErr("");
    setMsg("");
    setBusy(true);
    try {
      const res = await apiJson<{ certificate: AdminCert }>(`/api/admin/users/${u.id}/issue-certificate`, {
        method: "POST",
        body: JSON.stringify({ days: certDays }),
      });
      setMsg(`Đã cấp và gán chứng thư "${res.certificate.key_ref}" cho ${u.username}`);
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Cấp chứng thư thất bại");
    } finally {
      setBusy(false);
    }
  }

  async function revokeCert(c: AdminCert) {
    if (!window.confirm(`Thu hồi vĩnh viễn chứng thư "${c.key_ref}" (${c.subject})?`)) return;
    setErr("");
    setMsg("");
    setBusy(true);
    try {
      await apiJson(`/api/admin/certificates/${c.id}/revoke`, { method: "POST" });
      setMsg(`Đã thu hồi chứng thư "${c.key_ref}" và cập nhật CRL`);
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Thu hồi chứng thư thất bại");
    } finally {
      setBusy(false);
    }
  }

  async function deactivateCert(c: AdminCert) {
    if (!window.confirm(`Vô hiệu hóa chứng thư "${c.key_ref}" (${c.subject}) trong ứng dụng?`)) return;
    setErr("");
    setMsg("");
    setBusy(true);
    try {
      await apiJson(`/api/admin/certificates/${c.id}/deactivate`, { method: "POST" });
      setMsg(`Đã vô hiệu hóa chứng thư "${c.key_ref}" trong ứng dụng`);
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Vô hiệu hóa chứng thư thất bại");
    } finally {
      setBusy(false);
    }
  }

  async function toggleUserActive(u: AdminUser, active: boolean) {
    if (
      !active &&
      !window.confirm(
        `Vô hiệu hóa tài khoản "${u.username}"? Người dùng này sẽ bị đăng xuất và không thể đăng nhập hay được assign mới.`,
      )
    ) {
      return;
    }
    setErr("");
    setMsg("");
    setBusy(true);
    try {
      await apiJson(`/api/admin/users/${u.id}/${active ? "enable" : "disable"}`, { method: "POST" });
      setMsg(active ? `Đã kích hoạt lại tài khoản "${u.username}"` : `Đã vô hiệu hóa tài khoản "${u.username}"`);
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Cập nhật trạng thái user thất bại");
    } finally {
      setBusy(false);
    }
  }

  async function resetUser2fa(u: AdminUser) {
    if (!window.confirm(`Reset 2FA cho "${u.username}"? Người dùng sẽ phải quét mã QR 2FA mới ở lần đăng nhập sau.`)) return;
    setErr("");
    setMsg("");
    setBusy(true);
    try {
      await apiJson(`/api/admin/users/${u.id}/reset-2fa`, { method: "POST" });
      setMsg(`Đã reset 2FA cho "${u.username}"`);
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Reset 2FA thất bại");
    } finally {
      setBusy(false);
    }
  }

  async function unlockUserPin(u: AdminUser) {
    setErr("");
    setMsg("");
    setBusy(true);
    try {
      await apiJson(`/api/admin/users/${u.id}/unlock-pin`, { method: "POST" });
      setMsg(`Đã mở khóa PIN ký cho "${u.username}"`);
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Mở khóa PIN thất bại");
    } finally {
      setBusy(false);
    }
  }

  async function resetUserOnboarding(u: AdminUser) {
    if (!window.confirm(`Reset onboarding của "${u.username}"? Người dùng sẽ phải thực hiện lại quy trình kích hoạt ở lần đăng nhập kế tiếp.`)) return;
    setErr("");
    setMsg("");
    setBusy(true);
    try {
      await apiJson(`/api/admin/users/${u.id}/reset-onboarding`, { method: "POST" });
      setMsg(`Đã reset onboarding của "${u.username}"`);
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Reset onboarding thất bại");
    } finally {
      setBusy(false);
    }
  }

  async function resetUserPin(u: AdminUser) {
    if (!window.confirm(`Xóa mã PIN ký hiện tại của "${u.username}"? Người dùng sẽ không ký được cho tới khi đặt PIN mới.`)) return;
    setErr("");
    setMsg("");
    setBusy(true);
    try {
      await apiJson(`/api/admin/users/${u.id}/reset-pin`, { method: "POST" });
      setMsg(`Đã xóa PIN ký của "${u.username}"`);
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Reset PIN thất bại");
    } finally {
      setBusy(false);
    }
  }

  async function deleteUser(u: AdminUser) {
    const extra =
      u.cert_refs && u.cert_refs.length > 0
        ? ` Chứng thư (${u.cert_refs.join(", ")}) chỉ được gỡ khỏi user; nếu muốn hủy hiệu lực trên CRL hãy bấm "Thu hồi CA (Revoke)" ở bảng Chứng thư.`
        : "";
    if (!window.confirm(`Xóa vĩnh viễn user "${u.username}"?${extra}`)) return;
    setErr("");
    setMsg("");
    setDeleteConflictUser(null);
    setBusy(true);
    try {
      await apiJson(`/api/admin/users/${u.id}`, { method: "DELETE" });
      setMsg(`Đã xóa user "${u.username}"`);
      await loadAll();
    } catch (ex) {
      if (ex instanceof ApiError && ex.status === 409) {
        setDeleteConflictUser(u);
      }
      setErr(ex instanceof Error ? ex.message : "Xóa user thất bại");
    } finally {
      setBusy(false);
    }
  }

  async function saveUserEmail(uid: number) {
    setErr("");
    setMsg("");
    try {
      await apiJson(`/api/admin/users/${uid}/email`, {
        method: "PUT",
        body: JSON.stringify({ email: editEmailVal.trim() || null }),
      });
      setEditEmailUid(null);
      setMsg("Đã cập nhật email");
      await loadAll();
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Lỗi cập nhật email");
    }
  }

  async function registerCert(keyRef: string) {
    setErr("");
    await apiJson("/api/admin/certificates", { method: "POST", body: JSON.stringify({ key_ref: keyRef }) });
    await loadAll();
  }

  async function handleSmtpTest(e: React.FormEvent) {
    e.preventDefault();
    const target = testEmailTo.trim();
    if (!target) return;
    setSmtpBusy(true);
    setSmtpResult(null);
    try {
      const res = await apiJson<SmtpTestResult>("/api/admin/smtp/test", {
        method: "POST",
        body: JSON.stringify({ to_email: target }),
      });
      setSmtpResult(res);
      await loadAll();
    } catch (ex) {
      setSmtpResult({
        ok: false,
        to_email: target,
        error_code: "request_error",
        message: ex instanceof Error ? ex.message : "Gửi email thử thất bại",
      });
    } finally {
      setSmtpBusy(false);
    }
  }

  return (
    <div className="stack">
      {err && <div className="alert error" data-testid="admin-error-banner">{err}</div>}
      {deleteConflictUser && (
        <div className="alert error row wrap" style={{ justifyContent: "space-between" }} data-testid="admin-delete-conflict-hint">
          <span>
            Tài khoản <strong>@{deleteConflictUser.username}</strong> đã có tài liệu, chữ ký hoặc lịch sử quy trình nên không thể xóa vĩnh viễn. Khuyến nghị dùng <strong>Vô hiệu hóa</strong> để khóa đăng nhập và bảo toàn truy vết.
          </span>
          {deleteConflictUser.is_active && (
            <button
              type="button"
              className="btn tiny primary"
              onClick={async () => {
                const target = deleteConflictUser;
                setDeleteConflictUser(null);
                await toggleUserActive(target, false);
              }}
              data-testid="admin-conflict-disable-btn"
            >
              Vô hiệu hóa @{deleteConflictUser.username}
            </button>
          )}
        </div>
      )}
      {msg && <div className="alert ok">{msg}</div>}

      {warnings.length > 0 && (
        <div className="card stack" data-testid="expiry-warnings">
          <h3>Cảnh báo chứng thư & CRL sắp hết hạn (&lt;= 30 ngày)</h3>
          {warnings.map((w, idx) => (
            <div key={idx} className="alert error">
              [{w.kind}] {w.name}: còn {w.days_left} ngày (hết hạn: {w.expires_at.slice(0, 19)})
            </div>
          ))}
        </div>
      )}

      <div className="card stack">
        <div className="preview-toolbar">
          <h3>Tạo người dùng</h3>
          <span className={`badge ${caEnabled ? (caHealthy ? "ok" : "bad") : "muted"}`} data-testid="admin-ca-status">
            {caEnabled ? (caHealthy ? "CA tự động: Sẵn sàng" : "CA tự động: Không kết nối") : "CA tự động: Chưa cấu hình"}
          </span>
        </div>
        <form onSubmit={handleCreateUser} className="row wrap">
          <input value={username} onChange={(e) => setUsername(e.target.value)} placeholder="username" required style={{ maxWidth: 160 }} />
          <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} placeholder="Tên hiển thị" style={{ maxWidth: 180 }} />
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="Email (tùy chọn)" style={{ maxWidth: 210 }} />
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="Mật khẩu (>=10 ký tự)" required style={{ maxWidth: 200 }} />
          {caEnabled && (
            <>
              <label className="check-item" style={{ fontWeight: 600 }}>
                <input
                  type="checkbox"
                  checked={issueCert}
                  onChange={(e) => setIssueCert(e.target.checked)}
                  data-testid="admin-issue-cert-check"
                />
                <span>Tự động cấp &amp; gán chứng thư (.p12)</span>
              </label>
              <select
                value={certDays}
                onChange={(e) => setCertDays(Number(e.target.value))}
                style={{ width: "auto" }}
                data-testid="admin-cert-days"
              >
                <option value={365}>1 năm (365 ngày)</option>
                <option value={730}>2 năm (730 ngày)</option>
              </select>
            </>
          )}
          <button type="submit" className="btn primary small" disabled={busy}>
            {busy ? "Đang xử lý..." : "Tạo user"}
          </button>
        </form>
        <table className="tbl">
          <thead>
            <tr><th>User</th><th>Email</th><th>Chứng thư</th><th>Vai trò</th><th>2FA</th><th>Trạng thái</th><th>Thao tác</th></tr>
          </thead>
          <tbody>
            {users.map((u) => (
              <tr key={u.id}>
                <td>
                  <strong>{u.username}</strong>
                  {u.display_name && <div className="muted">{u.display_name}</div>}
                  {(u.job_title || u.department) && (
                    <div className="muted">{[u.job_title, u.department].filter(Boolean).join(" · ")}</div>
                  )}
                </td>
                <td>
                  {editEmailUid === u.id ? (
                    <div className="row">
                      <input
                        type="email"
                        value={editEmailVal}
                        onChange={(e) => setEditEmailVal(e.target.value)}
                        placeholder="email@domain"
                        style={{ minWidth: 160 }}
                      />
                      <button type="button" className="btn tiny primary" onClick={() => saveUserEmail(u.id)}>Lưu</button>
                      <button type="button" className="btn tiny" onClick={() => setEditEmailUid(null)}>Hủy</button>
                    </div>
                  ) : (
                    <div className="row">
                      <span>{u.email || "-"}</span>
                      <button
                        type="button"
                        className="btn tiny"
                        onClick={() => {
                          setEditEmailUid(u.id);
                          setEditEmailVal(u.email || "");
                        }}
                      >
                        Sửa
                      </button>
                    </div>
                  )}
                </td>
                <td>
                  {u.cert_refs && u.cert_refs.length > 0 ? (
                    <div className="row wrap">
                      {u.cert_refs.map((kr) => (
                        <span key={kr} className="badge ok">{kr}</span>
                      ))}
                    </div>
                  ) : (
                    <span className="muted">Chưa có</span>
                  )}
                </td>
                <td>{u.role}</td>
                <td>{u.totp_enabled ? "Bật" : "Chưa"}</td>
                <td>
                  <div>{u.is_active ? (u.locked ? "Đang khóa" : "Hoạt động") : "Vô hiệu"}</div>
                  <div className="muted">
                    PIN: {u.pin_locked ? "Đang khóa" : u.has_signing_pin ? "Đã đặt" : "Chưa đặt"}
                  </div>
                  <div className="muted">
                    Onboarding: {u.onboarding_completed ? "Đã xong" : "Chưa xong"}
                  </div>
                </td>
                <td className="row wrap">
                  {caEnabled && (
                    <button
                      type="button"
                      className="btn tiny primary"
                      disabled={busy}
                      onClick={() => issueUserCert(u)}
                      data-testid={`admin-issue-user-cert-${u.username}`}
                    >
                      Cấp cert mới
                    </button>
                  )}
                  {u.locked && (
                    <button type="button" className="btn tiny" onClick={() => apiJson(`/api/admin/users/${u.id}/unlock`, { method: "POST" }).then(loadAll)}>
                      Mở khóa
                    </button>
                  )}
                  {u.pin_locked && (
                    <button
                      type="button"
                      className="btn tiny primary"
                      disabled={busy}
                      onClick={() => unlockUserPin(u)}
                      data-testid={`admin-unlock-pin-${u.username}`}
                    >
                      Mở khóa PIN
                    </button>
                  )}
                  {u.id !== currentUserId && (
                    <>
                      {u.is_active ? (
                        <button
                          type="button"
                          className="btn tiny"
                          disabled={busy}
                          onClick={() => toggleUserActive(u, false)}
                          data-testid={`admin-disable-user-${u.username}`}
                        >
                          Vô hiệu hóa
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="btn tiny primary"
                          disabled={busy}
                          onClick={() => toggleUserActive(u, true)}
                          data-testid={`admin-enable-user-${u.username}`}
                        >
                          Kích hoạt
                        </button>
                      )}
                      {u.totp_enabled && (
                        <button
                          type="button"
                          className="btn tiny"
                          disabled={busy}
                          onClick={() => resetUser2fa(u)}
                          data-testid={`admin-reset2fa-user-${u.username}`}
                        >
                          Reset 2FA
                        </button>
                      )}
                      {u.has_signing_pin && (
                        <button
                          type="button"
                          className="btn tiny"
                          disabled={busy}
                          onClick={() => resetUserPin(u)}
                          data-testid={`admin-reset-pin-${u.username}`}
                        >
                          Reset PIN
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn tiny"
                        disabled={busy}
                        onClick={() => resetUserOnboarding(u)}
                        data-testid={`admin-reset-onboarding-${u.username}`}
                      >
                        Reset onboarding
                      </button>
                      <button
                        type="button"
                        className="btn tiny danger"
                        disabled={busy}
                        onClick={() => deleteUser(u)}
                        data-testid={`admin-delete-user-${u.username}`}
                      >
                        Xóa user
                      </button>
                    </>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="card stack" data-testid="admin-smtp-card">
        <div className="preview-toolbar">
          <h3>Cấu hình Email (SMTP) &amp; Gửi thử</h3>
          <span
            className={`badge ${smtpStatus?.enabled ? "ok" : "muted"}`}
            data-testid="admin-smtp-badge"
          >
            {smtpStatus ? (smtpStatus.enabled ? "SMTP: Đã bật" : "SMTP: Chưa bật") : "Đang kiểm tra..."}
          </span>
        </div>
        {smtpStatus && (
          <table className="tbl" data-testid="admin-smtp-info">
            <tbody>
              <tr>
                <th>Trạng thái</th>
                <td>{smtpStatus.enabled ? "Đã bật" : "Chưa bật (hệ thống bỏ qua gửi email)"}</td>
                <th>Máy chủ (Host)</th>
                <td className="mono">{smtpStatus.host || "-"}</td>
              </tr>
              <tr>
                <th>Cổng (Port)</th>
                <td className="mono">{smtpStatus.enabled ? smtpStatus.port : "-"}</td>
                <th>Kiểu TLS</th>
                <td>
                  {smtpStatus.enabled
                    ? `${smtpStatus.tls_mode} (xác minh chứng chỉ & tên host đầy đủ)`
                    : "-"}
                </td>
              </tr>
              <tr>
                <th>Địa chỉ gửi (From)</th>
                <td className="mono">{smtpStatus.from_email || "-"}</td>
                <th>Mật khẩu SMTP</th>
                <td>{smtpStatus.password_set ? "Đã cấu hình (ẩn)" : "Chưa cấu hình"}</td>
              </tr>
              <tr>
                <th>Link mở tài liệu (APP_BASE_URL)</th>
                <td colSpan={3}>
                  {smtpStatus.app_base_url_configured
                    ? "Đã cấu hình (email thông báo sẽ kèm link mở tài liệu)"
                    : "Chưa cấu hình (email gửi dạng chữ thuần, không kèm link)"}
                </td>
              </tr>
            </tbody>
          </table>
        )}
        <form onSubmit={handleSmtpTest} className="row wrap">
          <input
            type="email"
            value={testEmailTo}
            onChange={(e) => setTestEmailTo(e.target.value)}
            placeholder="Nhập email người nhận để gửi thử"
            required
            style={{ maxWidth: 280 }}
            data-testid="admin-smtp-test-input"
          />
          <button
            type="submit"
            className="btn primary small"
            disabled={smtpBusy}
            data-testid="admin-smtp-test-btn"
          >
            {smtpBusy ? "Đang gửi..." : "Gửi email thử"}
          </button>
        </form>
        {smtpResult && (
          <div
            className={`alert ${smtpResult.ok ? "ok" : "error"}`}
            data-testid="admin-smtp-test-result"
          >
            {smtpResult.message}
          </div>
        )}
      </div>

      <div className="card stack">
        <h3>Chứng thư đã đăng ký ({certs.length})</h3>
        {(!caEnabled || !caHealthy) && (
          <div className="muted">
            Lưu ý: nút "Thu hồi CA (Revoke)" cần service <code>ca</code> nội bộ đang chạy để cập nhật CRL; nút "Vô hiệu hóa" chặn sử dụng chứng thư ngay trong ứng dụng.
          </div>
        )}
        {certs.length === 0 ? (
          <div className="muted">Chưa có chứng thư nào được đăng ký.</div>
        ) : (
          <table className="tbl">
            <thead>
              <tr><th>key_ref</th><th>Chủ thể (CN)</th><th>Serial</th><th>Hết hạn</th><th>Trạng thái</th><th>Thao tác</th></tr>
            </thead>
            <tbody>
              {certs.map((c) => (
                <tr key={c.id}>
                  <td className="mono">{c.key_ref}</td>
                  <td>{c.subject}</td>
                  <td className="mono">{c.serial}</td>
                  <td className="mono">{c.not_after.slice(0, 10)}</td>
                  <td>
                    <span className={`badge ${c.active ? "ok" : "bad"}`}>
                      {c.active ? "Hoạt động" : "Đã thu hồi / vô hiệu"}
                    </span>
                  </td>
                  <td className="row wrap">
                    {c.active ? (
                      <>
                        <button
                          type="button"
                          className="btn tiny danger"
                          disabled={busy || !caEnabled || !caHealthy}
                          title={!caEnabled || !caHealthy ? "Cần bật service ca nội bộ để thu hồi trên CRL" : "Thu hồi vĩnh viễn chứng thư trên CA và cập nhật CRL"}
                          onClick={() => revokeCert(c)}
                          data-testid={`admin-revoke-cert-${c.key_ref}`}
                        >
                          Thu hồi CA (Revoke)
                        </button>
                        <button
                          type="button"
                          className="btn tiny"
                          disabled={busy}
                          title="Ngừng cho phép ký bằng chứng thư này trong ứng dụng"
                          onClick={() => deactivateCert(c)}
                          data-testid={`admin-deactivate-cert-${c.key_ref}`}
                        >
                          Vô hiệu hóa
                        </button>
                      </>
                    ) : (
                      <span className="muted">-</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <h4 style={{ margin: "6px 0 0 0", fontSize: 13 }}>Chứng thư từ service signer (đăng ký thủ công)</h4>
        <div className="row wrap">
          {avail.map((a) => (
            <div key={a.key_ref} className="badge-box">
              <span>{a.key_ref} ({a.subject || a.error})</span>
              {!a.registered && !a.error && (
                <button type="button" className="btn tiny" onClick={() => registerCert(a.key_ref)}>
                  Đăng ký
                </button>
              )}
            </div>
          ))}
        </div>
      </div>

      <div className="card stack" data-testid="admin-leave-card">
        <div className="row wrap" style={{ justifyContent: "space-between" }}>
          <h3 style={{ margin: 0 }}>
            <Bilingual vi="Đơn xin nghỉ phép: Quy trình & Ngày lễ" en="Leave Requests: Workflow & Holidays" />
          </h3>
          {leaveWfStatus?.workflow_id && onOpenWorkflowPeople && (
            <button
              type="button"
              className="btn small primary"
              onClick={() => onOpenWorkflowPeople(leaveWfStatus.workflow_id as number)}
              data-testid="admin-leave-people-link"
            >
              <Bilingual vi="Gán thành viên (People)" en="Assign stage members" inline />
            </button>
          )}
        </div>

        {leaveWfStatus ? (
          <div className="stack" data-testid="admin-leave-wf-status">
            <div className={`alert ${leaveWfStatus.ready ? "ok" : "warn"}`}>
              <strong>{leaveWfStatus.name} ({leaveWfStatus.slug}): </strong>
              {leaveWfStatus.ready
                ? "Quy trình sẵn sàng (Node 02 và Node 03 đã có thành viên đủ điều kiện ký)."
                : leaveWfStatus.issues.join(" · ")}
            </div>
            <div className="muted" style={{ fontSize: 12 }}>
              <Bilingual
                vi="Cấu trúc 3 bước của leave_v1 đã khóa; chỉ gán/thay đổi thành viên xử lý tại Node 02 (Văn phòng) và Node 03 (Lãnh đạo)."
                en="The 3-stage structure of leave_v1 is locked; only manage members for Node 02 & Node 03."
              />
            </div>
            <div className="wf-form-grid">
              {leaveWfStatus.stages
                .filter((st) => st.order === 2 || st.order === 3)
                .map((st) => (
                  <div key={st.id} className="wf-inactive-row" style={{ flexDirection: "column", alignItems: "flex-start" }}>
                    <strong>Node 0{st.order}: {st.name}</strong>
                    {st.members.length === 0 ? (
                      <span className="text-danger" style={{ fontSize: 12 }}>Chưa gán thành viên</span>
                    ) : (
                      <div className="stack" style={{ gap: 4 }}>
                        {st.members.map((m) => (
                          <span key={m.id} style={{ fontSize: 12 }}>
                            {m.display_name || m.username} (@{m.username}) —{" "}
                            {m.ready ? (
                              <span className="badge ok">Sẵn sàng</span>
                            ) : (
                              <span className="badge bad">{m.issues.join(", ")}</span>
                            )}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
            </div>
          </div>
        ) : (
          <div className="muted">Không lấy được trạng thái quy trình leave_v1.</div>
        )}

        <hr style={{ border: "none", borderTop: "1px solid var(--border)", width: "100%" }} />

        <h4 style={{ margin: 0 }}>
          <Bilingual vi="Danh sách ngày lễ (trừ khi tính số ngày nghỉ)" en="Configured public holidays" />
        </h4>
        <form className="row wrap" onSubmit={handleAddHoliday} style={{ alignItems: "flex-end", gap: 8 }}>
          <label className="field" style={{ minWidth: 150 }}>
            <span>Ngày / Date</span>
            <input
              type="date"
              value={newHolidayDate}
              onChange={(e) => setNewHolidayDate(e.target.value)}
              required
              data-testid="admin-holiday-date"
            />
          </label>
          <label className="field" style={{ flex: 1, minWidth: 200 }}>
            <span>Tên ngày lễ / Holiday name</span>
            <input
              type="text"
              maxLength={200}
              placeholder="Ví dụ: Quốc khánh 2/9"
              value={newHolidayName}
              onChange={(e) => setNewHolidayName(e.target.value)}
              required
              data-testid="admin-holiday-name"
            />
          </label>
          <button
            type="submit"
            className="btn small primary"
            disabled={leaveBusy}
            data-testid="admin-holiday-add-btn"
          >
            Thêm ngày lễ / Add
          </button>
        </form>

        {holidays.length === 0 ? (
          <div className="alert warn">
            Chưa cấu hình ngày lễ nào; hệ thống chỉ trừ Thứ 7 và Chủ nhật.
          </div>
        ) : (
          <div className="wf-table-scroll">
            <table className="tbl" data-testid="admin-holidays-table">
              <thead>
                <tr>
                  <th>Ngày / Date</th>
                  <th>Tên ngày lễ / Name</th>
                  <th>Thao tác</th>
                </tr>
              </thead>
              <tbody>
                {holidays.map((h) => (
                  <tr key={h.id} data-testid={`admin-holiday-row-${h.id}`}>
                    <td className="mono">{formatLeaveDate(h.date)} ({h.date})</td>
                    <td>{h.name}</td>
                    <td>
                      <button
                        type="button"
                        className="btn tiny danger"
                        disabled={leaveBusy}
                        onClick={() => handleDeleteHoliday(h.id)}
                        data-testid={`admin-holiday-del-${h.id}`}
                      >
                        Xóa / Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <div className="card stack">
        <h3>Nhật ký kiểm toán (Audit Log — chỉ đọc)</h3>
        <table className="tbl">
          <thead>
            <tr><th>Thời gian</th><th>User</th><th>Hành động</th><th>Trạng thái</th><th>Chứng thư</th><th>IP</th></tr>
          </thead>
          <tbody>
            {audit.map((a) => (
              <tr key={a.id}>
                <td className="mono">{a.ts.slice(0, 19)}</td>
                <td>{a.username}</td>
                <td>{a.action}</td>
                <td>{a.status}</td>
                <td>{a.cert_key_ref || "-"}</td>
                <td className="mono">{a.ip}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
