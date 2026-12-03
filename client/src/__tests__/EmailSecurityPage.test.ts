import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

let signedIn = false;
vi.mock("../services/api", () => ({
  apiUrl: (path: string) => path,
  usesBearerSession: () => true,
  setAccountHint: vi.fn(),
  isAccountSession: () => signedIn,
  apiFetch: vi.fn(async () => new Response("[]", { status: 200, headers: { "content-type": "application/json" } })),
}));

import EmailSecurityPage from "../components/EmailSecurityPage";
import { describeAudit } from "../components/email-security/HistoryTab";
import { AnalysisView } from "../components/email-security/MailTab";
import { TrendBars } from "../components/email-security/OverviewTab";
import type { Analysis, AuditEntry } from "../services/EmailSecurity";

const analysis = (overrides: Partial<Analysis> = {}): Analysis => ({
  classification: "phishing", severity: "high", confidence_score: 0.92, recommended_action: "quarantine",
  explanation: "The sender's name borrows PayPal.\nIts links go to paypa1.com.",
  evidence: [
    { source: "links", code: "lookalike", detail: "A link goes to paypa1.com, which imitates paypal.com.", severity: "high" },
    { source: "auth", code: "spf_pass", detail: "SPF passed.", severity: "info" },
  ],
  authentication_results: { trusted: true, spf: "fail", dkim: "none", dmarc: "fail", aligned: false, sending_ip: "203.0.113.9", from_domain: "paypa1.com" },
  link_domains: ["paypa1.com"], model_version: "rules-1 + qwen3.5:9b", awaiting_model: false, analyzed_at: "2026-12-03T10:00:00Z",
  ...overrides,
} as Analysis);

describe("the email security screen", () => {
  it("shows what the checks found, with the sender checks and where links go, but no link to follow", () => {
    const html = renderToStaticMarkup(createElement(AnalysisView, { found: analysis() }));
    expect(html).toContain("phishing");
    expect(html).toContain("certainty of the rules 92%");
    expect(html).toContain("imitates paypal.com");
    expect(html).not.toContain("SPF passed.");
    expect(html).toContain("SPF fail, DKIM none, DMARC fail, doesn&#x27;t match the sender · sent from 203.0.113.9");
    expect(html).toContain("Links go to: paypa1.com");
    expect(html).not.toMatch(/<a\b|<img\b|\shref="|\ssrc="/);
  });

  it("keeps anything an email managed to put in the explanation as text", () => {
    const hostile = '<a href="https://evil.example/login">Verify</a><img src="https://evil.example/p.gif"><script>alert(1)</script>';
    const html = renderToStaticMarkup(createElement(AnalysisView, { found: analysis({ explanation: hostile, link_domains: ['evil.example"><img src=x>'], evidence: [{ source: "content", code: "x", detail: hostile, severity: "medium" }] }) }));
    // Real tags or attributes only: the escaped text (&lt;a href=…) is meant to be there.
    expect(html).not.toMatch(/<a\b|<img\b|<script\b|\shref="|\ssrc="/);
    expect(html).toContain("&lt;a href=");
    expect(html).toContain("&lt;script&gt;");
  });

  it("says when the local model hasn't read an email yet", () => {
    expect(renderToStaticMarkup(createElement(AnalysisView, { found: analysis({ awaiting_model: true }) }))).toContain("hasn&#x27;t read this email yet");
  });

  it("draws each day's trend in proportion to the busiest day, with a summary for screen readers", () => {
    const html = renderToStaticMarkup(createElement(TrendBars, { days: [
      { day: "2026-12-01", analyzed: 4, legitimate: 2, suspicious: 1, threats: 1, unknown: 0 },
      { day: "2026-12-02", analyzed: 0, legitimate: 0, suspicious: 0, threats: 0, unknown: 0 },
      { day: "2026-12-03", analyzed: 2, legitimate: 0, suspicious: 0, threats: 2, unknown: 0 },
    ] }));
    expect(html).toContain('aria-label="Emails checked per day: 6 in 3 days, 3 threats"');
    expect(html).toContain("height:25%");
    expect(html).toContain("height:50%");
    expect(html).not.toContain("height:0%");
    expect(html).not.toContain("NaN");
  });

  it("turns an audit entry into a line a person can read", () => {
    const entry: AuditEntry = { id: "1", actor_type: "user", action: "indicator_blocked", target_type: "indicator", target_id: "i1", result: "ok", detail: { type: "sender_email", value: "x@evil.example", expires_at: null, nested: { a: 1 } }, timestamp: "2026-12-03T10:00:00Z", correlation_id: "c" } as AuditEntry;
    expect(describeAudit(entry)).toBe("indicator blocked · type: sender_email · value: x@evil.example");
    expect(describeAudit({ ...entry, result: "failed", detail: {} })).toBe("indicator blocked (failed)");
  });

  it("asks someone who isn't signed in to sign in, and shows no tabs", () => {
    signedIn = false;
    const html = renderToStaticMarkup(createElement(EmailSecurityPage));
    expect(html).toContain("Sign in to your HANNAH account");
    expect(html).not.toContain('role="tablist"');
  });

  it("opens on the overview for a signed-in person", () => {
    signedIn = true;
    const html = renderToStaticMarkup(createElement(EmailSecurityPage));
    expect(html).toContain('role="tablist"');
    expect(html).toMatch(/aria-selected="true"[^>]*>.*?Overview/);
    for (const tab of ["Incoming", "Quarantine", "Blocks", "Scanners", "History", "Settings"]) expect(html).toContain(tab);
    expect(html).toContain("Loading the figures");
  });
});
