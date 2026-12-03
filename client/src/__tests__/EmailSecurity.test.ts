import { beforeEach, describe, expect, it, vi } from "vitest";

const calls: Array<{ url: string; method: string; body: unknown; headers: Record<string, string> }> = [];
let reply: { status: number; body: unknown } = { status: 200, body: [] };

vi.mock("../services/api", () => ({
  apiUrl: (path: string) => path,
  usesBearerSession: () => true,
  setAccountHint: vi.fn(),
  apiFetch: vi.fn(async (input: string, init: RequestInit = {}) => {
    calls.push({ url: String(input), method: init.method || "GET", body: init.body ? JSON.parse(String(init.body)) : undefined, headers: init.headers as Record<string, string> });
    return new Response(JSON.stringify(reply.body), { status: reply.status, headers: { "content-type": "application/json" } });
  }),
}));

import { alertTitle, connectCodeFrom, emailSecurity, notificationNumber, tone, words, type SecurityAlert } from "../services/EmailSecurity";

const alert = (overrides: Partial<SecurityAlert> = {}): SecurityAlert => ({
  id: "a1", kind: "email", severity: "high", title: "Dangerous email", created_at: "2026-12-03T10:00:00Z", acknowledged_at: null, email_id: "e1", subject: "Your account", sender: "x@evil.example", account: "me@example.com",
  category: "phishing", confidence: 0.9, reason: "Several checks found a threat.", evidence: [], action_taken: "Quarantined: moved out of your inbox.", next_step: "Nothing to do.", quarantine_id: "q1",
  notification_text: "Quarantined.", spoken: "HANNAH security alert.", deliver: { dashboard: true, desktop: true, android: false, voice: false }, ...overrides,
});

beforeEach(() => {
  calls.length = 0;
  reply = { status: 200, body: [] };
});

describe("the email security client", () => {
  it("goes through HANNAH's server with the person's own sign-in", async () => {
    await emailSecurity.claim("desktop");
    await emailSecurity.alerts("all");
    await emailSecurity.acknowledge("a/1");
    await emailSecurity.release("q1", true);
    expect(calls.map(({ url, method, body }) => ({ url, method, body }))).toEqual([
      { url: "/api/email-security/alerts/claim", method: "POST", body: { channel: "desktop" } },
      { url: "/api/email-security/alerts?state=all", method: "GET", body: undefined },
      { url: "/api/email-security/alerts/a%2F1/acknowledge", method: "POST", body: undefined },
      { url: "/api/email-security/quarantine/q1/release", method: "POST", body: { not_a_threat: true } },
    ]);
    expect(calls[0].headers["X-HANNAH-Session"]).toBe("bearer");
  });

  it("reports a server without email security in a way the app can recognise", async () => {
    reply = { status: 404, body: { error: "Email security isn't set up on this server.", code: "not-configured" } };
    await expect(emailSecurity.claim("android")).rejects.toMatchObject({ status: 404 });
  });

  it("titles and tones follow what happened and how bad it is", () => {
    expect(alertTitle(alert())).toBe("HANNAH quarantined an email");
    expect(alertTitle(alert({ quarantine_id: null }))).toBe("Dangerous email");
    expect(alertTitle(alert({ quarantine_id: null, severity: "medium" }))).toBe("Suspicious email");
    expect(alertTitle(alert({ kind: "daily_summary", quarantine_id: null }))).toBe("Email security summary");
    expect([tone("critical"), tone("medium"), tone("info")]).toEqual(["danger", "warning", "calm"]);
  });

  it("gives each alert one stable native notification number", () => {
    expect(notificationNumber("a1")).toBe(notificationNumber("a1"));
    expect(notificationNumber("a1")).not.toBe(notificationNumber("a2"));
    expect(notificationNumber("x".repeat(500))).toBeGreaterThanOrEqual(0);
    expect(notificationNumber("x".repeat(500))).toBeLessThan(2_000_000_000);
  });

  it("calls the dashboard's endpoints with encoded ids and only the query it was given", async () => {
    await emailSecurity.overview(7);
    await emailSecurity.trends(90);
    await emailSecurity.emails({ accountId: "acc 1", limit: 30, before: "2026-12-01T00:00:00Z", beforeId: "e9" });
    await emailSecurity.emails();
    await emailSecurity.email("e/1");
    await emailSecurity.threat("e1");
    await emailSecurity.quarantine("released");
    await emailSecurity.report("q1");
    await emailSecurity.toBin("q1");
    await emailSecurity.block({ indicator_type: "sender_email", value: "x@evil.example", days: null, provider_filter: true });
    await emailSecurity.unblock("i1");
    await emailSecurity.attachments("malicious");
    await emailSecurity.connect("gmail", { protection: true, filters: false });
    await emailSecurity.complete("c".repeat(32));
    await emailSecurity.saveSettings({ alert_preferences: { voice: false } });
    await emailSecurity.disconnect("acc1");
    expect(calls.map(({ url, method, body }) => [method, url, body])).toEqual([
      ["GET", "/api/email-security/analytics/overview?days=7", undefined],
      ["GET", "/api/email-security/analytics/threat-trends?days=90", undefined],
      ["GET", "/api/email-security/emails?account_id=acc+1&limit=30&before=2026-12-01T00%3A00%3A00Z&before_id=e9", undefined],
      ["GET", "/api/email-security/emails", undefined],
      ["GET", "/api/email-security/emails/e%2F1", undefined],
      ["GET", "/api/email-security/threats/e1", undefined],
      ["GET", "/api/email-security/quarantine?status=released", undefined],
      ["POST", "/api/email-security/quarantine/q1/report", undefined],
      ["POST", "/api/email-security/quarantine/q1/delete", undefined],
      ["POST", "/api/email-security/threat-indicators/block", { indicator_type: "sender_email", value: "x@evil.example", days: null, provider_filter: true }],
      ["DELETE", "/api/email-security/threat-indicators/i1", undefined],
      ["GET", "/api/email-security/attachments?status=malicious", undefined],
      ["POST", "/api/email-security/email-accounts/gmail/connect", { protection: true, filters: false }],
      ["POST", "/api/email-security/email-accounts/complete", { code: "c".repeat(32) }],
      ["PATCH", "/api/email-security/settings/security", { alert_preferences: { voice: false } }],
      ["DELETE", "/api/email-security/email-accounts/acc1", undefined],
    ]);
  });

  it("finds a mailbox connection code only where the service puts it", () => {
    const code = "Ab3_-".repeat(6);
    expect(connectCodeFrom(`#email-connect=${code}`)).toBe(code);
    expect(connectCodeFrom(`#other=1&email-connect=${code}`)).toBe(code);
    expect(connectCodeFrom(`#email-connect=${code}&x=1`)).toBe(code);
    expect(connectCodeFrom("#email-connect=short")).toBeNull();
    expect(connectCodeFrom(`#email-connect=${code}<script>`)).toBeNull();
    expect(connectCodeFrom(`#xemail-connect=${code}`)).toBeNull();
    expect(connectCodeFrom("")).toBeNull();
    expect(words("business_email_compromise")).toBe("business email compromise");
  });
});
