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

import { alertTitle, emailSecurity, notificationNumber, tone, type SecurityAlert } from "../services/EmailSecurity";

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
});
