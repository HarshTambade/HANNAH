const assert = require("node:assert/strict");
const { once } = require("node:events");
const { test } = require("node:test");
const express = require("express");

process.env.HANNAH_API_TOKEN = "test-token-for-pilot-doctor-0123456789abcdef";
const { requireApiToken } = require("./api-security");
const { createPilotDoctorRouter, modelVision, probeError } = require("./pilot-doctor");
const { getProvider } = require("./providers/catalog");

const anthropic = { provider: { ...getProvider("anthropic"), baseUrl: "https://api.anthropic.com" }, apiKey: "sk-ant-secret-value" };
const deepseek = { provider: { ...getProvider("deepseek"), baseUrl: "https://api.deepseek.com/v1" }, apiKey: "sk-deepseek-secret" };

async function serve(router, { tokenId = "operator" } = {}) {
  const app = express();
  app.use("/api", (req, res, next) => { res.locals.hannahApiTokenId = tokenId; next(); }, router);
  const server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const url = `http://127.0.0.1:${server.address().port}/api/pilot/doctor`;
  const post = (body = {}) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  return { post, close: () => new Promise((resolve) => server.close(resolve)) };
}

function router({ usable = [anthropic, deepseek], preferred = "anthropic", call, limit } = {}) {
  const calls = [];
  const byId = new Map(usable.map((item) => [item.provider.id, item]));
  return {
    calls,
    router: createPilotDoctorRouter({
      usableProviders: () => usable,
      preferredProviderId: () => preferred,
      getRequestProvider: (_req, id) => {
        const found = byId.get(id);
        if (!found) throw Object.assign(new Error("Configure a key"), { status: 503 });
        return found;
      },
      call: async (args) => { calls.push(args); return call ? call(args) : { message: { content: "OK" } }; },
      ...(limit ? { limit } : {}),
    }),
  };
}

test("lists providers by name with vision, never keys, and probes the planner once", async () => {
  const { router: doctor, calls } = router();
  const { post, close } = await serve(doctor);
  try {
    const response = await post({});
    assert.equal(response.status, 200);
    const text = await response.text();
    assert.equal(text.includes("secret"), false, "no key in the answer");
    const body = JSON.parse(text);
    assert.deepEqual(body.providers, [{ id: "anthropic", label: "Anthropic", vision: true }, { id: "deepseek", label: "DeepSeek", vision: false }]);
    assert.equal(body.planner.provider.id, "anthropic");
    assert.equal(body.planner.answered, true);
    assert.equal(body.planner.vision, true);
    assert.equal(typeof body.planner.latencyMs, "number");
    assert.equal(calls.length, 1);
    assert.equal(calls[0].maxTokens, 8);
    assert.equal(calls[0].apiKey, "sk-ant-secret-value");
  } finally {
    await close();
  }
});

test("uses the person's pick only when they can use that provider", async () => {
  const { router: doctor, calls } = router();
  const { post, close } = await serve(doctor);
  try {
    const picked = await (await post({ provider: "deepseek", model: "deepseek-chat" })).json();
    assert.equal(picked.planner.provider.id, "deepseek");
    assert.equal(picked.planner.model, "deepseek-chat");
    assert.equal(picked.planner.vision, false);
    const refused = await (await post({ provider: "openai", model: "gpt-4o" })).json();
    assert.equal(refused.planner.provider.id, "anthropic", "falls back to the default, not a provider the caller can't use");
    assert.notEqual(refused.planner.model, "gpt-4o");
    const junk = await (await post({ provider: "../../etc", model: "a b" })).json();
    assert.equal(junk.planner.provider.id, "anthropic");
    assert.equal(calls.length, 3);
  } finally {
    await close();
  }
});

test("a failing planner is reported in plain words, without the provider's raw error", async () => {
  const { router: doctor } = router({ call: async () => { throw Object.assign(new Error("invalid x-api-key sk-ant-secret-value"), { status: 401 }); } });
  const { post, close } = await serve(doctor);
  try {
    const body = await (await post({})).json();
    assert.equal(body.planner.answered, false);
    assert.equal(body.planner.error, "The provider refused the key.");
  } finally {
    await close();
  }
});

test("no usable provider means no planner and no call", async () => {
  const { router: doctor, calls } = router({ usable: [], preferred: "groq" });
  const { post, close } = await serve(doctor);
  try {
    assert.deepEqual(await (await post({})).json(), { providers: [], planner: null });
    assert.equal(calls.length, 0);
  } finally {
    await close();
  }
});

test("each credential gets a few checks a minute", async () => {
  const { router: doctor } = router({ limit: 2 });
  const { post, close } = await serve(doctor);
  try {
    assert.equal((await post({})).status, 200);
    assert.equal((await post({})).status, 200);
    assert.equal((await post({})).status, 429);
  } finally {
    await close();
  }
});

test("the route needs a credential, and a visitor's own Groq key is enough", async () => {
  const app = express();
  app.use("/api", requireApiToken, (_req, res) => res.json({ passed: true, byok: Boolean(res.locals.hannahByok) }));
  const server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  const url = `http://127.0.0.1:${server.address().port}/api/pilot/doctor`;
  try {
    assert.equal((await fetch(url, { method: "POST" })).status, 401);
    const visitor = await fetch(url, { method: "POST", headers: { "x-groq-api-key": `gsk_${"a".repeat(40)}` } });
    assert.deepEqual(await visitor.json(), { passed: true, byok: true });
    const operator = await fetch(url, { method: "POST", headers: { Authorization: `Bearer ${process.env.HANNAH_API_TOKEN}` } });
    assert.deepEqual(await operator.json(), { passed: true, byok: false });
    assert.equal((await fetch(url, { method: "POST", headers: { Authorization: "Bearer wrong-token-wrong-token-wrong-token" } })).status, 401);
  } finally {
    server.close();
  }
});

test("helpers", () => {
  assert.equal(modelVision(getProvider("anthropic"), "claude-haiku-4-5"), true);
  assert.equal(modelVision(getProvider("anthropic"), "unknown-model"), null);
  assert.equal(probeError(Object.assign(new Error("x"), { name: "TimeoutError" })), "No answer within 15 seconds.");
  assert.equal(probeError(new TypeError("fetch failed")), "The provider couldn't be reached.");
  assert.equal(probeError(Object.assign(new Error("x"), { status: 503 })), "The provider had an error (HTTP 503).");
});
