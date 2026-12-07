"use strict";

const assert = require("node:assert/strict");
const http = require("node:http");
const { once } = require("node:events");
const { after, before, beforeEach, test } = require("node:test");
const express = require("express");
const { createEmailSecurityRouter } = require("./email-security");

const SESSION = `hs_${"a".repeat(43)}`;
const KEY = `hk_${"b".repeat(43)}`;
let upstream;
let seen = [];
let reply = { status: 200, body: "[]", headers: { "content-type": "application/json", "x-correlation-id": "c1" } };
let servers = [];

async function listen(handler) {
  const server = http.createServer(handler);
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  servers.push(server);
  return `http://127.0.0.1:${server.address().port}`;
}

async function proxy(options = {}) {
  const app = express();
  app.use("/api", createEmailSecurityRouter({ baseUrl: upstream, ...options }));
  // Later routes see the body untouched by the forwarder.
  app.use(express.json());
  app.post("/api/other", (req, res) => res.json(req.body));
  return listen(app);
}

before(async () => {
  upstream = await listen((req, res) => {
    let body = "";
    req.on("data", (chunk) => { body += chunk; });
    req.on("end", () => {
      seen.push({ method: req.method, url: req.url, headers: req.headers, body });
      if (reply.redirect) { reply = { status: 200, body: "{}", headers: {} }; res.writeHead(302, { location: "/api/v1/somewhere-else" }); return res.end(); }
      res.writeHead(reply.status, reply.headers);
      res.end(reply.body);
    });
  });
});
beforeEach(() => { seen = []; reply = { status: 200, body: "[]", headers: { "content-type": "application/json", "x-correlation-id": "c1", "set-cookie": "x=y" } }; });
after(() => { for (const server of servers) server.close(); });

test("forwards the route, query, method and body", async () => {
  const base = await proxy();
  const answer = await fetch(`${base}/api/email-security/alerts/claim?state=all`, { method: "POST", headers: { authorization: `Bearer ${SESSION}`, "content-type": "application/json" }, body: JSON.stringify({ channel: "desktop" }) });
  assert.equal(answer.status, 200);
  assert.equal(answer.headers.get("x-correlation-id"), "c1");
  assert.equal(answer.headers.get("set-cookie"), null);
  assert.equal(answer.headers.get("cache-control"), "no-store");
  const [request] = seen;
  assert.equal(request.method, "POST");
  assert.equal(request.url, "/api/v1/alerts/claim?state=all");
  assert.equal(request.body, '{"channel":"desktop"}');
  assert.equal(request.headers.authorization, `Bearer ${SESSION}`);
});

test("passes the person's own credential and nothing else", async () => {
  const base = await proxy();
  await fetch(`${base}/api/email-security/alerts`, { headers: { cookie: `theme=dark; hannah_session=${SESSION}; other=1`, "x-groq-api-key": `gsk_${"c".repeat(40)}`, "x-custom": "1" } });
  await fetch(`${base}/api/email-security/alerts`, { headers: { authorization: `Bearer ${KEY}` } });
  await fetch(`${base}/api/email-security/alerts`, { headers: { authorization: "Bearer operator-token-0123456789abcdefghijklmnopqrstuvwxyz" } });
  assert.equal(seen[0].headers.cookie, `hannah_session=${SESSION}`);
  assert.equal(seen[0].headers["x-groq-api-key"], undefined);
  assert.equal(seen[0].headers["x-custom"], undefined);
  assert.equal(seen[1].headers.authorization, `Bearer ${KEY}`);
  // The operator token is never handed to another service.
  assert.equal(seen[2].headers.authorization, undefined);
  assert.equal(seen[2].headers.cookie, undefined);
});

test("passes the origin, for the service's own cross-site check", async () => {
  const base = await proxy();
  await fetch(`${base}/api/email-security/settings/security`, { method: "PATCH", headers: { cookie: `hannah_session=${SESSION}`, origin: "https://hannah.example", "content-type": "application/json" }, body: "{}" });
  assert.equal(seen[0].headers.origin, "https://hannah.example");
});

test("refuses addresses that would leave /api/v1", async () => {
  const base = await proxy();
  for (const path of ["/../health/live", "/%2e%2e/health/live", "/alerts/../../health", "/a b"]) {
    const answer = await fetch(`${base}/api/email-security${path}`);
    assert.ok([400, 404].includes(answer.status), `${path}: ${answer.status}`);
  }
  assert.ok(seen.every((request) => request.url.startsWith("/api/v1/")));
});

test("dot segments sent as they are never leave /api/v1", async () => {
  const base = new URL(await proxy());
  for (const path of ["/api/email-security/../../health/live", "/api/email-security/alerts/../../../health/live", "/api/email-security/./alerts"]) {
    const status = await new Promise((resolve, reject) => {
      // node:http sends the path exactly as written; fetch would tidy it first.
      http.get({ host: base.hostname, port: base.port, path }, (answer) => { answer.resume(); resolve(answer.statusCode); }).on("error", reject);
    });
    assert.equal(status, 400, path);
  }
  assert.ok(seen.every((request) => request.url.startsWith("/api/v1/")));
});

test("answers plainly when the service is missing, down or odd", async () => {
  const unset = await proxy({ baseUrl: "" });
  assert.equal((await (await fetch(`${unset}/api/email-security/alerts`)).json()).code, "not-configured");
  // Whether it's set up is answered here, so the app can ask without an error.
  assert.deepEqual(await (await fetch(`${unset}/api/email-security`)).json(), { configured: false });
  seen = [];
  const set = await proxy();
  assert.deepEqual(await (await fetch(`${set}/api/email-security/`)).json(), { configured: true });
  assert.equal(seen.length, 0);
  const down = await proxy({ baseUrl: "http://127.0.0.1:9" });
  assert.equal((await fetch(`${down}/api/email-security/alerts`)).status, 502);
  const base = await proxy();
  reply = { redirect: true };
  seen = [];
  assert.equal((await fetch(`${base}/api/email-security/alerts`, { redirect: "manual" })).status, 502);
  // A redirect is never followed: the service is asked once, and nowhere else.
  assert.equal(seen.length, 1);
  reply = { status: 429, body: '{"code":"rate-limited"}', headers: { "content-type": "application/json", "retry-after": "30" } };
  const limited = await fetch(`${base}/api/email-security/alerts`);
  assert.equal(limited.status, 429);
  assert.equal(limited.headers.get("retry-after"), "30");
  assert.equal((await fetch(`${base}/api/email-security/alerts`, { method: "PUT" })).status, 405);
});

test("a body over the limit isn't forwarded, and other routes still parse theirs", async () => {
  const base = await proxy();
  const big = await fetch(`${base}/api/email-security/alerts/claim`, { method: "POST", headers: { "content-type": "application/json" }, body: "x".repeat(300_000) });
  assert.equal(big.status, 413);
  assert.equal(seen.length, 0);
  const other = await fetch(`${base}/api/other`, { method: "POST", headers: { "content-type": "application/json" }, body: '{"a":1}' });
  assert.deepEqual(await other.json(), { a: 1 });
});

test("a bad EMAIL_SECURITY_URL stops the server from starting", () => {
  assert.throws(() => createEmailSecurityRouter({ baseUrl: "ftp://x" }));
  assert.throws(() => createEmailSecurityRouter({ baseUrl: "https://user:pass@x.example" }));
});
