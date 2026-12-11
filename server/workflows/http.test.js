"use strict";

const assert = require("node:assert/strict");
const http = require("node:http");
const { after, before, test } = require("node:test");
const { safeRequest } = require("./http");

// Two local servers are two origins. Reaching them needs the self-hosting switch.
let saved;
let first;
let second;
const seen = [];
const listen = (handler) => new Promise((resolve) => { const server = http.createServer(handler); server.listen(0, "127.0.0.1", () => resolve(server)); });
const base = (server) => `http://127.0.0.1:${server.address().port}`;

before(async () => {
  saved = process.env.WORKFLOW_ALLOW_PRIVATE_NETWORK;
  process.env.WORKFLOW_ALLOW_PRIVATE_NETWORK = "true";
  second = await listen((req, res) => {
    let body = "";
    req.on("data", (chunk) => { body += chunk; });
    req.on("end", () => { seen.push({ method: req.method, headers: req.headers, body }); res.end("ok"); });
  });
  first = await listen((req, res) => {
    req.resume();
    const where = req.url === "/same" ? "/landing" : `${base(second)}/landing`;
    if (req.url === "/landing") { seen.push({ method: req.method, headers: req.headers, body: "" }); return res.end("ok"); }
    res.writeHead(req.url === "/see-other" ? 303 : 302, { Location: req.url === "/see-other" ? `${base(second)}/landing` : where }).end();
  });
});

after(() => {
  first.close();
  second.close();
  if (saved === undefined) delete process.env.WORKFLOW_ALLOW_PRIVATE_NETWORK; else process.env.WORKFLOW_ALLOW_PRIVATE_NETWORK = saved;
});

test("a redirect to another origin carries no credential, whatever header it is in", async () => {
  seen.length = 0;
  const headers = { Authorization: "Bearer one", "Ocp-Apim-Subscription-Key": "two", "X-Shop": "three", Accept: "application/json" };
  const result = await safeRequest(`${base(first)}/away`, { headers });
  assert.equal(result.status, 200);
  const landed = seen.at(-1).headers;
  assert.equal(landed.authorization, undefined);
  assert.equal(landed["ocp-apim-subscription-key"], undefined);
  assert.equal(landed["x-shop"], undefined);
  assert.equal(landed.accept, "application/json");
  assert.equal(headers.Authorization, "Bearer one", "the caller's headers are left as they were");
});

test("a redirect on the same origin keeps the headers", async () => {
  seen.length = 0;
  await safeRequest(`${base(first)}/same`, { headers: { "X-Shop": "three" } });
  assert.equal(seen.at(-1).headers["x-shop"], "three");
});

test("a POST turned into a GET by a 303 doesn't announce a body it no longer has", async () => {
  seen.length = 0;
  const body = JSON.stringify({ a: 1 });
  const result = await safeRequest(`${base(first)}/see-other`, { method: "POST", body, headers: { "Content-Type": "application/json", "Content-Length": String(Buffer.byteLength(body)) }, timeoutMs: 3000 });
  assert.equal(result.status, 200);
  assert.equal(seen.at(-1).method, "GET");
  assert.equal(seen.at(-1).headers["content-length"], undefined);
});
