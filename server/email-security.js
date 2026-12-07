"use strict";

/**
 * The email security service (email-security/) behind HANNAH's own address.
 *
 * The app calls /api/email-security/<route>; this forwards it to
 * EMAIL_SECURITY_URL/api/v1/<route>. The service checks the person's sign-in
 * with HANNAH itself, so only the person's own HANNAH credential is passed on:
 * a session (cookie or bearer hs_) or a developer key (hk_). The operator token,
 * other cookies and other headers are never forwarded.
 *
 * Without EMAIL_SECURITY_URL every route answers 404 "not set up".
 * GET /api/email-security itself is answered here, never forwarded: whether the
 * service is set up, so the app can ask before it polls.
 */

const express = require("express");

const SESSION_COOKIE = /(?:^|;\s*)hannah_session=(hs_[A-Za-z0-9_-]{16,200})(?:;|$)/;
const PERSONAL_BEARER = /^Bearer\s+((?:hs|hk)_[A-Za-z0-9_-]{16,200})$/i;
const PATH = /^\/[A-Za-z0-9._~/-]{1,300}$/;
const PASSED_BACK = ["content-type", "retry-after", "x-correlation-id"];

function configuredBase(raw) {
  const value = String(raw || "").trim();
  if (!value) return null;
  const url = new URL(value);
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.search || url.hash) throw new Error("EMAIL_SECURITY_URL must be a plain http(s) address.");
  return url;
}

function createEmailSecurityRouter({ baseUrl = process.env.EMAIL_SECURITY_URL, fetchImpl = fetch, timeoutMs = 30_000 } = {}) {
  const base = configuredBase(baseUrl);
  const router = express.Router();
  // Before the app's JSON parser: the body is passed on exactly as it came.
  router.use("/email-security", express.raw({ type: () => true, limit: "256kb" }), async (req, res) => {
    if (req.method === "GET" && req.path === "/") return res.set("cache-control", "no-store").json({ configured: Boolean(base) });
    if (!base) return res.status(404).json({ error: "Email security isn't set up on this server.", code: "not-configured" });
    if (!["GET", "POST", "PATCH", "DELETE"].includes(req.method)) return res.status(405).json({ error: "Not allowed.", code: "method" });
    const [path, query = ""] = req.url.split("?", 2);
    if (!PATH.test(path) || path.split("/").some((part) => part === "." || part === "..")) return res.status(400).json({ error: "That address isn't valid.", code: "invalid" });
    const target = new URL(base.href);
    target.pathname = `${target.pathname.replace(/\/$/, "")}/api/v1${path}`;
    target.search = query.length <= 2000 ? query : "";
    if (!target.pathname.includes("/api/v1/")) return res.status(400).json({ error: "That address isn't valid.", code: "invalid" });

    const headers = { accept: "application/json", "x-forwarded-for": req.ip || req.socket.remoteAddress || "" };
    const bearer = PERSONAL_BEARER.exec(req.get("authorization") || "");
    const cookie = SESSION_COOKIE.exec(req.get("cookie") || "");
    if (bearer) headers.authorization = `Bearer ${bearer[1]}`;
    else if (cookie) headers.cookie = `hannah_session=${cookie[1]}`;
    // The service refuses a change made with the cookie from another site; it needs to see where this came from.
    if (req.get("origin")) headers.origin = req.get("origin");
    const hasBody = Buffer.isBuffer(req.body) && req.body.length > 0;
    if (hasBody) headers["content-type"] = req.get("content-type") || "application/json";

    let answer;
    try {
      answer = await fetchImpl(target, { method: req.method, headers, body: hasBody ? req.body : undefined, redirect: "manual", signal: AbortSignal.timeout(timeoutMs) });
    } catch {
      return res.status(502).json({ error: "The email security service can't be reached.", code: "email-security-unavailable" });
    }
    if (answer.status >= 300 && answer.status < 400) return res.status(502).json({ error: "The email security service answered unexpectedly.", code: "email-security-unavailable" });
    for (const name of PASSED_BACK) {
      const value = answer.headers.get(name);
      if (value) res.set(name, value);
    }
    res.set("cache-control", "no-store");
    res.status(answer.status).send(Buffer.from(await answer.arrayBuffer()));
  });
  return router;
}

module.exports = { createEmailSecurityRouter };
