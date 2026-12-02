import React, { useCallback, useEffect, useState } from "react";
import {
  fetchLeaveConfig,
  fetchLeaveRequests,
  formatLeaveDateRange,
  type LeaveConfigResponse,
  type LeaveRequestSummary,
  type LeaveScope,
} from "../../lib/leaveApi";
import { useVisibilityPolling } from "../../lib/usePolling";
import { formatDateTime } from "../../lib/wfApi";
import { Bilingual, LeaveStatusPill } from "./Bilingual";

interface Props {
  onOpenRequest: (requestId: number) => void;
  onCreateNew: () => void;
}

const PAGE_SIZE = 20;

export function LeaveListView({ onOpenRequest, onCreateNew }: Props) {
  const [scope, setScope] = useState<LeaveScope>("mine");
  const [page, setPage] = useState(1);
  const [config, setConfig] = useState<LeaveConfigResponse | null>(null);
  const [items, setItems] = useState<LeaveRequestSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");

  const loadData = useCallback(async () => {
    try {
      const [cfg, list] = await Promise.all([
        fetchLeaveConfig(),
        fetchLeaveRequests(scope, page, PAGE_SIZE),
      ]);
      setConfig(cfg);
      setItems(list.items || []);
      setTotal(list.total || 0);
      setErr("");
      if (scope === "inbox" && !cfg.is_handler) {
        setScope("mine");
        setPage(1);
      }
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : "Không tải được danh sách đơn nghỉ phép");
    } finally {
      setLoading(false);
    }
  }, [scope, page]);

  useEffect(() => {
    setLoading(true);
    loadData();
  }, [loadData]);

  useVisibilityPolling(loadData, 25000, true);

  function switchScope(next: LeaveScope) {
    setScope(next);
    setPage(1);
  }

  const showEmployeeCol = scope === "inbox" || scope === "history";
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const canCreate = Boolean(config?.can_submit);

  return (
    <div className="stack" data-testid="leave-list-view">
      <div className="wf-topbar card">
        <div className="wf-topbar-main">
          <div>
            <h2 style={{ margin: 0 }}>
              <Bilingual vi="Đơn xin nghỉ phép" en="Leave Requests" />
            </h2>
          </div>
          <div className="row wrap">
            <button
              type="button"
              className="btn primary"
              disabled={!canCreate}
              onClick={onCreateNew}
              title={
                config && !config.can_submit && config.submit_blockers.length > 0
                  ? config.submit_blockers.join(" · ")
                  : undefined
              }
              data-testid="leave-new-btn"
            >
              <Bilingual vi="Tạo đơn mới" en="New leave request" />
            </button>
          </div>
        </div>

        <div className="wf-tabs-row" role="tablist" aria-label="Phạm vi đơn nghỉ phép">
          <button
            type="button"
            role="tab"
            aria-selected={scope === "mine"}
            className={`wf-tab-btn ${scope === "mine" ? "active" : ""}`}
            onClick={() => switchScope("mine")}
            data-testid="leave-tab-mine"
          >
            <Bilingual vi="Đơn của tôi" en="My requests" />
          </button>

          {config?.is_handler && (
            <button
              type="button"
              role="tab"
              aria-selected={scope === "inbox"}
              className={`wf-tab-btn ${scope === "inbox" ? "active" : ""}`}
              onClick={() => switchScope("inbox")}
              data-testid="leave-tab-inbox"
            >
              <span className="row" style={{ gap: 6 }}>
                <Bilingual vi="Chờ tôi xử lý" en="Awaiting me" />
                <span
                  className={`badge ${config.inbox_count > 0 ? "warn" : "muted"}`}
                  data-testid="leave-inbox-badge"
                >
                  {config.inbox_count}
                </span>
              </span>
            </button>
          )}

          <button
            type="button"
            role="tab"
            aria-selected={scope === "history"}
            className={`wf-tab-btn ${scope === "history" ? "active" : ""}`}
            onClick={() => switchScope("history")}
            data-testid="leave-tab-history"
          >
            <Bilingual vi="Đã xử lý" en="Handled" />
          </button>
        </div>
      </div>

      {config && !config.can_submit && config.submit_blockers.length > 0 && (
        <div className="alert warn stack" data-testid="leave-submit-blockers">
          <strong>
            <Bilingual
              vi="Chưa đủ điều kiện tạo/nộp đơn nghỉ phép mới:"
              en="Not yet eligible to create/submit a new leave request:"
            />
          </strong>
          <ul className="leave-blocker-list">
            {config.submit_blockers.map((b, idx) => (
              <li key={idx}>{b}</li>
            ))}
          </ul>
        </div>
      )}

      {config?.holidays_warning && (
        <div className="alert warn" data-testid="leave-holidays-warning">
          {config.holidays_warning}
        </div>
      )}

      {err && (
        <div className="alert error" role="alert" data-testid="leave-list-err">
          {err}
        </div>
      )}

      <div className="card">
        {loading && items.length === 0 ? (
          <div className="muted" style={{ padding: 16 }}>
            <Bilingual vi="Đang tải danh sách đơn..." en="Loading leave requests..." />
          </div>
        ) : items.length === 0 ? (
          <div className="wf-empty-state" data-testid="leave-empty-state">
            <Bilingual
              vi={
                scope === "inbox"
                  ? "Hiện không có đơn nào đang chờ bạn xử lý."
                  : scope === "history"
                    ? "Bạn chưa xử lý đơn nghỉ phép nào."
                    : "Bạn chưa có đơn xin nghỉ phép nào."
              }
              en={
                scope === "inbox"
                  ? "No leave requests are currently awaiting your action."
                  : scope === "history"
                    ? "You have not handled any leave requests yet."
                    : "You have no leave requests yet."
              }
            />
          </div>
        ) : (
          <div className="wf-table-scroll">
            <table className="tbl wf-clickable-table" data-testid="leave-table">
              <thead>
                <tr>
                  <th><Bilingual vi="Mã đơn" en="Code" /></th>
                  <th><Bilingual vi="Loại nghỉ" en="Leave type" /></th>
                  {showEmployeeCol && <th><Bilingual vi="Người nộp" en="Employee" /></th>}
                  <th><Bilingual vi="Từ – Đến" en="Date range" /></th>
                  <th><Bilingual vi="Số ngày" en="Days" /></th>
                  <th><Bilingual vi="Trạng thái" en="Status" /></th>
                  <th><Bilingual vi="Cập nhật lúc" en="Updated at" /></th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => {
                  const ver = item.active_version;
                  const empLabel =
                    item.employee?.display_name ||
                    item.employee?.username ||
                    `#${item.employee_id}`;
                  return (
                    <tr
                      key={item.id}
                      onClick={() => onOpenRequest(item.id)}
                      data-testid={`leave-row-${item.id}`}
                    >
                      <td>
                        <div className="row" style={{ gap: 6 }}>
                          <strong className="mono">{item.request_code}</strong>
                          <span className="badge muted">v{item.current_version}</span>
                        </div>
                      </td>
                      <td>
                        {item.leave_type ? (
                          <Bilingual vi={item.leave_type.name_vi} en={item.leave_type.name_en} />
                        ) : (
                          "—"
                        )}
                      </td>
                      {showEmployeeCol && (
                        <td>
                          <div>{empLabel}</div>
                          {item.employee?.department && (
                            <div className="muted" style={{ fontSize: 11 }}>{item.employee.department}</div>
                          )}
                        </td>
                      )}
                      <td className="mono">
                        {formatLeaveDateRange(ver?.start_date, ver?.end_date)}
                      </td>
                      <td className="mono">{ver ? `${ver.working_days}` : "—"}</td>
                      <td>
                        <LeaveStatusPill
                          status={item.status}
                          testId={`leave-row-status-${item.id}`}
                        />
                      </td>
                      <td className="mono">
                        {formatDateTime(item.updated_at || item.created_at)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {total > PAGE_SIZE && (
          <div className="row" style={{ justifyContent: "space-between", marginTop: 12 }}>
            <span className="muted">
              Trang {page} / {totalPages} · Tổng {total} đơn
            </span>
            <div className="row">
              <button
                type="button"
                className="btn small"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                Trang trước
              </button>
              <button
                type="button"
                className="btn small"
                disabled={page >= totalPages}
                onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              >
                Trang sau
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
