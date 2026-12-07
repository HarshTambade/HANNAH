/**
 * The email security service (email-security/), through HANNAH's server at
 * /api/email-security. It checks the sign-in again itself; the app only needs
 * to be signed in. A server without it answers "not-configured", and the app
 * then shows nothing.
 */
import { accountRequest } from "./Account";

export type AlertSeverity = "info" | "low" | "medium" | "high" | "critical";

export type SecurityAlert = {
  id: string;
  kind: "email" | "daily_summary";
  severity: AlertSeverity;
  title: string;
  created_at: string;
  acknowledged_at: string | null;
  notification_status: string;
  email_id: string | null;
  subject: string | null;
  sender: string | null;
  account: string | null;
  category: string | null;
  confidence: number | null;
  reason: string;
  evidence: string[];
  action_taken: string;
  next_step: string;
  quarantine_id: string | null;
  /** Shortened, numbers hidden: safe for a lock screen. */
  notification_text: string;
  /** No subject, address or numbers: safe to say aloud. */
  spoken: string;
  deliver: { dashboard: boolean; desktop: boolean; android: boolean; voice: boolean };
};

export type MailAccount = {
  id: string; provider: "gmail" | "outlook"; email_address: string; connection_status: string; last_synced_at: string | null; last_error: string | null;
  created_at: string; updated_at: string; protection: boolean; filters: boolean;
};
export type MailAccountDetail = MailAccount & { push: string | null; messages: number; messages_not_read: number };
export type MailItem = {
  id: string; email_account_id: string; sender_email: string; sender_name: string; reply_to: string | null; subject: string; received_at: string;
  processing_status: string; classification: string | null; severity: AlertSeverity | null; recommended_action: string | null;
};
export type Attachment = { id: string; filename: string; file_size: number; scan_status: string };
export type MailDetail = MailItem & { attachments: Attachment[]; content_stored: boolean };
export type Evidence = { source: string; code: string; detail: string; severity: AlertSeverity };
export type Analysis = {
  classification: string; severity: AlertSeverity; confidence_score: number; explanation: string; recommended_action: string; evidence: Evidence[];
  authentication_results: { trusted?: boolean; spf?: string; dkim?: string; dmarc?: string; aligned?: boolean; sending_ip?: string | null; from_domain?: string };
  link_domains: string[]; model_version: string; awaiting_model: boolean; analyzed_at: string;
};
export type Quarantined = {
  id: string; email_id: string; email_account_id: string; sender_email: string; subject: string; received_at: string; quarantine_reason: string;
  quarantine_timestamp: string; quarantine_status: string; kind: string; released_at: string | null;
};
export type SecurityActionRecord = { id: string; action_type: string; action_status: string; action_reason: string; created_at: string; completed_at: string | null };
export type Threat = { email_id: string; email_account_id: string; sender_email: string; subject: string; received_at: string; classification: string; severity: AlertSeverity; recommended_action: string; analyzed_at: string };
export type ThreatDetail = Threat & { analysis: Analysis; actions: SecurityActionRecord[]; quarantine: Quarantined | null };
export type IndicatorType = "sender_email" | "sender_domain" | "url_hostname" | "infrastructure_ip" | "file_sha256" | "url";
export type Indicator = {
  id: string; indicator_type: IndicatorType; indicator_value: string; status: "observed" | "blocked" | "expired" | "removed"; evidence_source: string; threat_category: string | null;
  note: string; first_seen: string; last_seen: string; expires_at: string | null; provider_filters: number;
};
export type Overview = {
  days: number; analyzed: number; legitimate: number; suspicious: number; phishing: number; malware: number; unknown: number; quarantined: number; blocked_indicators: number;
  false_positive_reports: number; pending_reviews: number; open_alerts: number; accounts: number; accounts_needing_attention: number;
};
export type TrendDay = { day: string; analyzed: number; legitimate: number; suspicious: number; threats: number; unknown: number };
export type ScannedAttachment = Attachment & { email_id: string; subject: string; sender_email: string; detected_mime_type: string | null; sha256: string | null; scanners: Record<string, string>; found: string[]; received_at: string };
export type ScannedDomain = { domain: string; links: number; emails: number; worst_reputation: string; worst_status: string; last_seen: string };
export type Integration = { name: string; configured: boolean; note: string };
export type Severity = AlertSeverity;
export type SecuritySettings = {
  automatic_quarantine_enabled: boolean;
  uncertain_email_policy: "flag" | "review_quarantine";
  alert_preferences: { dashboard: boolean; desktop: boolean; android: boolean; voice: boolean; daily_summary: boolean; daily_summary_hour_utc: number; minimum_severity: AlertSeverity };
  privacy_settings: { threat_intelligence_lookups: boolean; expand_short_links: boolean; share_email_content_with_cloud_ai: boolean; upload_attachments_for_analysis: boolean };
  retention_settings: { email_content_days: number; analysis_days: number; audit_days: number };
  automation_disabled_by_operator: boolean;
};
export type SettingsChange = { [K in keyof Omit<SecuritySettings, "automation_disabled_by_operator">]?: SecuritySettings[K] extends object ? Partial<SecuritySettings[K]> : SecuritySettings[K] };
export type AuditEntry = { id: string; actor_type: string; action: string; target_type: string; target_id: string | null; result: string; detail: Record<string, unknown>; timestamp: string; correlation_id: string };
export type LocalModel = { configured: boolean; available: boolean; model: string | null; problem: string | null };

const BASE = "/api/email-security";
const json = (value: unknown) => JSON.stringify(value);
const id = (value: string) => encodeURIComponent(value);
const query = (values: Record<string, string | number | undefined | null>) => {
  const found = Object.entries(values).filter(([, value]) => value !== undefined && value !== null && value !== "");
  return found.length ? `?${new URLSearchParams(found.map(([key, value]) => [key, String(value)])).toString()}` : "";
};

export const emailSecurity = {
  /** Whether this server has the email security service set up (answered by the server itself). */
  configured: () => accountRequest<{ configured: boolean }>(BASE).then((answer) => answer.configured === true),
  /** Alerts this device should notify about. Each is given to one device only. */
  claim: (channel: "desktop" | "android") => accountRequest<SecurityAlert[]>(`${BASE}/alerts/claim`, { method: "POST", body: json({ channel }) }),
  alerts: (state: "open" | "all" = "open") => accountRequest<SecurityAlert[]>(`${BASE}/alerts?state=${state}`),
  acknowledge: (alertId: string) => accountRequest<SecurityAlert>(`${BASE}/alerts/${id(alertId)}/acknowledge`, { method: "POST" }),

  overview: (days = 30) => accountRequest<Overview>(`${BASE}/analytics/overview?days=${days}`),
  trends: (days = 30) => accountRequest<TrendDay[]>(`${BASE}/analytics/threat-trends?days=${days}`),
  daily: () => accountRequest<{ summary: string }>(`${BASE}/reports/daily`),

  accounts: () => accountRequest<MailAccount[]>(`${BASE}/email-accounts`),
  account: (accountId: string) => accountRequest<MailAccountDetail>(`${BASE}/email-accounts/${id(accountId)}`),
  /** The address to open for the provider's own sign-in. */
  connect: (provider: "gmail" | "outlook", options: { protection: boolean; filters: boolean }) => accountRequest<{ authorization_url: string }>(`${BASE}/email-accounts/${provider}/connect`, { method: "POST", body: json(options) }),
  /** The code the provider's sign-in page gave back, which proves it was this person who connected. */
  complete: (code: string) => accountRequest<MailAccount>(`${BASE}/email-accounts/complete`, { method: "POST", body: json({ code }) }),
  syncNow: (accountId: string) => accountRequest<{ status: string }>(`${BASE}/email-accounts/${id(accountId)}/sync`, { method: "POST" }),
  disconnect: (accountId: string) => accountRequest<{ disconnected: boolean; provider_access_revoked: boolean; note?: string }>(`${BASE}/email-accounts/${id(accountId)}`, { method: "DELETE" }),

  emails: (options: { accountId?: string; limit?: number; before?: string; beforeId?: string } = {}) => accountRequest<MailItem[]>(`${BASE}/emails${query({ account_id: options.accountId, limit: options.limit, before: options.before, before_id: options.beforeId })}`),
  email: (emailId: string) => accountRequest<MailDetail>(`${BASE}/emails/${id(emailId)}`),
  analysis: (emailId: string) => accountRequest<Analysis>(`${BASE}/emails/${id(emailId)}/analysis`),
  analyzeAgain: (emailId: string) => accountRequest<{ status: string }>(`${BASE}/emails/${id(emailId)}/analyze`, { method: "POST" }),
  quarantineEmail: (emailId: string) => accountRequest<Quarantined>(`${BASE}/emails/${id(emailId)}/quarantine`, { method: "POST" }),

  quarantine: (status: string | null = "quarantined") => accountRequest<Quarantined[]>(`${BASE}/quarantine${query({ status: status ?? undefined })}`),
  release: (quarantineId: string, notAThreat = false) => accountRequest<Quarantined>(`${BASE}/quarantine/${id(quarantineId)}/release`, { method: "POST", body: json({ not_a_threat: notAThreat }) }),
  report: (quarantineId: string) => accountRequest<{ reported: boolean; sender_blocked: boolean; note?: string }>(`${BASE}/quarantine/${id(quarantineId)}/report`, { method: "POST" }),
  toBin: (quarantineId: string) => accountRequest<Quarantined>(`${BASE}/quarantine/${id(quarantineId)}/delete`, { method: "POST" }),

  threats: () => accountRequest<Threat[]>(`${BASE}/threats`),
  threat: (emailId: string) => accountRequest<ThreatDetail>(`${BASE}/threats/${id(emailId)}`),
  indicators: (status?: Indicator["status"]) => accountRequest<Indicator[]>(`${BASE}/threat-indicators${query({ status })}`),
  block: (block: { indicator_type: Exclude<IndicatorType, "url">; value: string; days?: number | null; provider_filter: boolean; note?: string }) => accountRequest<Indicator>(`${BASE}/threat-indicators/block`, { method: "POST", body: json(block) }),
  unblock: (indicatorId: string) => accountRequest<Indicator>(`${BASE}/threat-indicators/${id(indicatorId)}`, { method: "DELETE" }),

  attachments: (status?: string) => accountRequest<ScannedAttachment[]>(`${BASE}/attachments${query({ status })}`),
  domains: () => accountRequest<ScannedDomain[]>(`${BASE}/urls`),
  integrations: () => accountRequest<Integration[]>(`${BASE}/integrations/status`),
  localModel: () => accountRequest<LocalModel>(`${BASE}/integrations/local-model`),
  settings: () => accountRequest<SecuritySettings>(`${BASE}/settings/security`),
  saveSettings: (change: SettingsChange) => accountRequest<SecuritySettings>(`${BASE}/settings/security`, { method: "PATCH", body: json(change) }),
  audit: (before?: string) => accountRequest<AuditEntry[]>(`${BASE}/audit-logs${query({ limit: 100, before })}`),

  /** Kept for the alert toast. */
  releaseFromAlert: (quarantineId: string) => emailSecurity.release(quarantineId),
};

/** A stable number for a native notification, so the same alert never shows twice. */
export function notificationNumber(alertId: string): number {
  return Math.abs([...alertId].reduce((hash, char) => (hash * 31 + char.charCodeAt(0)) | 0, 11)) % 2_000_000_000;
}

export function alertTitle(alert: SecurityAlert): string {
  if (alert.kind === "daily_summary") return "Email security summary";
  if (alert.quarantine_id) return "HANNAH quarantined an email";
  return alert.severity === "high" || alert.severity === "critical" ? "Dangerous email" : alert.severity === "medium" ? "Suspicious email" : "Email to review";
}

export function tone(severity: AlertSeverity | null | undefined): "danger" | "warning" | "calm" {
  return severity === "high" || severity === "critical" ? "danger" : severity === "medium" ? "warning" : "calm";
}

/** Words for the service's names. */
export function words(value: string | null | undefined): string {
  return (value || "").replace(/_/g, " ");
}

/** The code a provider's sign-in brought back in the page address (#email-connect=…), if any. */
export function connectCodeFrom(hash: string): string | null {
  const match = /(?:^#|&)email-connect=([A-Za-z0-9_-]{20,100})(?:&|$)/.exec(hash);
  return match ? match[1] : null;
}
