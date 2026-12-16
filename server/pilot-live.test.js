const assert = require("node:assert/strict");
const { once } = require("node:events");
const { test, before, after } = require("node:test");
const express = require("express");

process.env.NODE_ENV = "test";
process.env.HANNAH_API_TOKEN = "pilot-live-test-token-0123456789-abcdefghijk";
delete process.env.DATABASE_URL;
process.env.OPENAI_API_KEY = "sk-server-openai-pilot-live";
process.env.GEMINI_API_KEY = "server-gemini-pilot-live";

const { createPilotLiveRouter, openaiSessionConfig, geminiSetup, PILOT_LIVE_TOOLS } = require("./pilot-live");
const { accountMayUse, BYOK_PATHS } = require("./api-security");

const calls = [];
let reply = () => ({ status: 200, body: {} });
async function stubFetch(url, init) {
  calls.push({ url: String(url), init, body: JSON.parse(init.body) });
  const { status, body } = reply(String(url));
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const providers = {
  openai: { provider: { id: "openai", baseUrl: "https://api.openai.com/v1" }, apiKey: "sk-user-openai" },
  gemini: { provider: { id: "gemini", baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai" }, apiKey: "user-gemini-key" },
};
let allowed = null;

let server;
let base;
let appServer;
let appBase;
const logged = [];
const originalError = console.error;

before(async () => {
  console.error = (...args) => { logged.push(args.join(" ")); };
  const app = express();
  app.use(express.json());
  app.use("/api", createPilotLiveRouter({
    getRequestProvider: (_req, id) => {
      if (!providers[id]) throw Object.assign(new Error("no key"), { status: 503 });
      return providers[id];
    },
    allowedProviderIds: () => allowed,
    fetchImpl: stubFetch,
    now: () => Date.parse("2026-12-16T10:00:00Z"),
  }));
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  base = `http://127.0.0.1:${server.address().port}/api/pilot/live/session`;

  const real = require("./index");
  appServer = real.listen(0, "127.0.0.1");
  await once(appServer, "listening");
  appBase = `http://127.0.0.1:${appServer.address().port}`;
});

after(() => {
  console.error = originalError;
  server?.close();
  appServer?.close();
});

const post = (body) => fetch(base, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

test("OpenAI: mints a client secret bound to the Pilot session; the key stays on the server", async () => {
  calls.length = 0;
  reply = () => ({ status: 200, body: { value: "ek_test_secret", expires_at: 1_800_000_000, session: {} } });
  const response = await post({ provider: "openai" });
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("cache-control"), "no-store");
  const body = await response.json();
  assert.equal(body.provider, "openai");
  assert.equal(body.clientSecret, "ek_test_secret");
  assert.equal(body.expiresAt, 1_800_000_000_000);
  assert.equal(body.model, "gpt-realtime-2.1");
  assert.equal(body.url, "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1");
  assert.equal(body.audioRate, 24000);
  assert.ok(!JSON.stringify(body).includes("sk-user-openai"));

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://api.openai.com/v1/realtime/client_secrets");
  assert.equal(calls[0].init.headers.Authorization, "Bearer sk-user-openai");
  assert.deepEqual(calls[0].body.expires_after, { anchor: "created_at", seconds: 600 });
  const session = calls[0].body.session;
  assert.equal(session.type, "realtime");
  assert.deepEqual(session.tools.map((tool) => tool.name), ["act", "find", "check", "say", "task"]);
  assert.ok(session.tools.every((tool) => tool.type === "function"));
  assert.match(session.instructions, /act only through tools/);
  assert.match(session.instructions, /Raw coordinates are allowed only near something find returned/);
  assert.deepEqual(session.audio.input.format, { type: "audio/pcm", rate: 24000 });
});

test("Gemini: mints a one-use ephemeral token with the setup locked", async () => {
  calls.length = 0;
  reply = () => ({ status: 200, body: { name: "auth_tokens/abc123", expireTime: "2026-12-16T10:30:00Z" } });
  const response = await post({ provider: "gemini" });
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(body.provider, "gemini");
  assert.equal(body.token, "auth_tokens/abc123");
  assert.equal(body.model, "gemini-4-live");
  assert.equal(body.expiresAt, Date.parse("2026-12-16T10:30:00Z"));
  assert.equal(body.url, "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContentConstrained");
  assert.equal(body.setup.model, "models/gemini-4-live");
  assert.equal(body.audioRate, 16000);

  assert.equal(calls[0].url, "https://generativelanguage.googleapis.com/v1beta/auth_tokens");
  assert.equal(calls[0].init.headers["x-goog-api-key"], "user-gemini-key");
  assert.equal(calls[0].body.uses, 1);
  assert.equal(calls[0].body.newSessionExpireTime, "2026-12-16T10:01:00.000Z");
  assert.equal(calls[0].body.expireTime, "2026-12-16T10:30:00.000Z");
  assert.deepEqual(calls[0].body.bidiGenerateContentSetup.tools[0].functionDeclarations.map((tool) => tool.name), ["act", "find", "check", "say", "task"]);
});

test("validates the provider and refuses plainly without a key", async () => {
  assert.equal((await post({ provider: "anthropic" })).status, 400);
  assert.equal((await post({})).status, 400);
  allowed = new Set(["groq"]);
  try {
    const response = await post({ provider: "openai" });
    assert.equal(response.status, 400);
    const body = await response.json();
    assert.equal(body.reason, "live-key-required");
    assert.match(body.error, /needs an API key for OpenAI/);
  } finally {
    allowed = null;
  }
});

test("upstream failures map to plain errors and never log tokens", async () => {
  logged.length = 0;
  reply = () => ({ status: 401, body: { error: { message: "bad key sk-user-openai" } } });
  let response = await post({ provider: "openai" });
  assert.equal(response.status, 401);
  assert.doesNotMatch(await response.text(), /sk-user/);
  reply = () => ({ status: 429, body: {} });
  assert.equal((await post({ provider: "gemini" })).status, 429);
  reply = () => ({ status: 200, body: {} });
  response = await post({ provider: "openai" });
  assert.equal(response.status, 502);
  reply = () => { throw new Error("network down ek_leak"); };
  response = await post({ provider: "openai" });
  assert.equal(response.status, 502);
  assert.ok(logged.every((line) => !/ek_|sk-|auth_tokens/.test(line)));
});

test("session configs carry the same five tools", () => {
  assert.equal(PILOT_LIVE_TOOLS.length, 5);
  assert.equal(openaiSessionConfig("m").model, "m");
  assert.equal(geminiSetup("g").model, "models/g");
});

test("the route is protected: signed-in accounts may use it, visitors and anonymous callers may not", async () => {
  assert.equal(accountMayUse("/pilot/live/session"), true);
  assert.equal(BYOK_PATHS.has("/pilot/live/session"), false);
  const anonymous = await fetch(`${appBase}/api/pilot/live/session`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ provider: "openai" }) });
  assert.equal(anonymous.status, 401);
  const visitor = await fetch(`${appBase}/api/pilot/live/session`, { method: "POST", headers: { "Content-Type": "application/json", "x-groq-api-key": "gsk_" + "a".repeat(40) }, body: JSON.stringify({ provider: "openai" }) });
  assert.equal(visitor.status, 401);
  const operator = await fetch(`${appBase}/api/pilot/live/session`, { method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${process.env.HANNAH_API_TOKEN}` }, body: JSON.stringify({ provider: "nope" }) });
  assert.equal(operator.status, 400);
  assert.ok(operator.headers.get("ratelimit-limit"), "rate limited like the desktop routes");
});
