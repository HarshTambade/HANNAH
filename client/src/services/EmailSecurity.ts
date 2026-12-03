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

const BASE = "/api/email-security";
const json = (value: unknown) => JSON.stringify(value);

export const emailSecurity = {
  /** Alerts this device should notify about. Each is given to one device only. */
  claim: (channel: "desktop" | "android") => accountRequest<SecurityAlert[]>(`${BASE}/alerts/claim`, { method: "POST", body: json({ channel }) }),
  alerts: (state: "open" | "all" = "open") => accountRequest<SecurityAlert[]>(`${BASE}/alerts?state=${state}`),
  acknowledge: (id: string) => accountRequest<SecurityAlert>(`${BASE}/alerts/${encodeURIComponent(id)}/acknowledge`, { method: "POST" }),
  release: (quarantineId: string, notAThreat = false) => accountRequest<{ quarantine_status: string }>(`${BASE}/quarantine/${encodeURIComponent(quarantineId)}/release`, { method: "POST", body: json({ not_a_threat: notAThreat }) }),
};

/** A stable number for a native notification, so the same alert never shows twice. */
export function notificationNumber(id: string): number {
  return Math.abs([...id].reduce((hash, char) => (hash * 31 + char.charCodeAt(0)) | 0, 11)) % 2_000_000_000;
}

export function alertTitle(alert: SecurityAlert): string {
  if (alert.kind === "daily_summary") return "Email security summary";
  if (alert.quarantine_id) return "HANNAH quarantined an email";
  return alert.severity === "high" || alert.severity === "critical" ? "Dangerous email" : alert.severity === "medium" ? "Suspicious email" : "Email to review";
}

export function tone(severity: AlertSeverity): "danger" | "warning" | "calm" {
  return severity === "high" || severity === "critical" ? "danger" : severity === "medium" ? "warning" : "calm";
}
