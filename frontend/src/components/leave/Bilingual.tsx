import React from "react";
import { getLeaveStatusMeta } from "../../lib/leaveApi";

export function Bilingual({
  vi,
  en,
  inline = false,
  className = "",
}: {
  vi: string;
  en: string;
  inline?: boolean;
  className?: string;
}) {
  if (inline) {
    return (
      <span className={`bi-inline ${className}`.trim()}>
        <span className="bi-vi">{vi}</span>
        <span className="bi-en-inline"> ({en})</span>
      </span>
    );
  }
  return (
    <span className={`bi ${className}`.trim()}>
      <span className="bi-vi">{vi}</span>
      <span className="bi-en">{en}</span>
    </span>
  );
}

export function LeaveStatusPill({
  status,
  testId,
}: {
  status: string;
  testId?: string;
}) {
  const meta = getLeaveStatusMeta(status);
  return (
    <span className={`badge ${meta.tone} leave-status-pill`} data-testid={testId}>
      <span className="leave-pill-vi">{meta.vi}</span>
      <span className="leave-pill-en">{meta.en}</span>
    </span>
  );
}
