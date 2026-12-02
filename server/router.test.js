const assert = require("node:assert/strict");
const http = require("node:http");
const { once } = require("node:events");
const { test, before, after, beforeEach } = require("node:test");

process.env.NODE_ENV = "test";
process.env.HANNAH_API_TOKEN = "router-test-token-0123456789-abcdefghijklmnopq";
// Groq stays on its real HTTPS URL: these tests must prove it's never called in Private mode.
process.env.GROQ_API_KEY = "gsk_routerTestServerKey0123456789abcdefghij";

const router = require("./router");
const { getProvider } = require("./providers/catalog");

// One fake OpenAI-compatible server on loopback plays two self-hosted runtimes.
const requests = [];
const fake = http.createServer(async (req, res) => {
  let raw = "";
  for await (const chunk of req) raw += chunk;
  const body = raw ? JSON.parse(raw) : {};
  requests.push({ path: req.url, model: body.model });
  if (req.url.endsWith("/models")) return res.end(JSON.stringify({ data: [{ id: "fail-model" }, { id: "local-model" }] }));
  if (body.model === "fail-model") { res.statusCode = 503; return res.end(JSON.stringify({ error: { message: "warming up" } })); }
  res.end(JSON.stringify({ choices: [{ message: { role: "assistant", content: JSON.stringify({ reply: `from ${body.model}`, emotion: "neutral" }) } }], usage: { prompt_tokens: 9, completion_tokens: 3 } }));
});

let server;
let baseUrl;
const operator = { Authorization: `Bearer ${process.env.HANNAH_API_TOKEN}`, "Content-Type": "application/json" };
const post = (path, body, headers = operator) => fetch(`${baseUrl}${path}`, { method: "POST", headers, body: JSON.stringify(body) });
const hello = [{ role: "user", content: "hey, how are you?" }];
const noteTool = [{ type: "function", function: { name: "save_note", description: "Save a note", parameters: { type: "object", properties: { text: { type: "string" } } } } }];

before(async () => {
  fake.listen(0, "127.0.0.1");
  await once(fake, "listening");
  const url = `http://127.0.0.1:${fake.address().port}/v1`;
  process.env.CUSTOM_BASE_URL = url;
  process.env.CUSTOM_MODEL = "fail-model";
  process.env.LMSTUDIO_BASE_URL = url;
  const app = require("./index");
  server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  baseUrl = `http://127.0.0.1:${server.address().port}`;
});

after(() => {
  server?.close();
  fake.close();
});

beforeEach(() => {
  router.resetStats();
  requests.length = 0;
});

// ---------------------------------------------------------------------------
// Unit: policy and ranking on catalog providers

const groq = { ...getProvider("groq"), baseUrl: "https://api.groq.com/openai/v1" };
const openai = { ...getProvider("openai"), baseUrl: "https://api.openai.com/v1" };
const ollama = { ...getProvider("ollama"), baseUrl: "http://127.0.0.1:11434", models: [{ id: "llama3.2:3b", label: "Llama 3.2 3B", tools: true }] };
const coding = [{ role: "user", content: "Debug this and then refactor it:\n```js\nfunction add(a, b) { return a - b }\n```\n" + "x".repeat(400) }];

test("routing policies are validated", () => {
  assert.equal(router.normalizeRouting(undefined), null);
  assert.deepEqual(router.normalizeRouting({ mode: "private" }), { mode: "private", providers: null, maxTier: null, localOnly: true, boundary: "self-hosted" });
  assert.equal(router.normalizeRouting({ mode: "offline" }).localOnly, true);
  assert.equal(router.normalizeRouting({ mode: "offline" }).boundary, "this-device");
  assert.deepEqual(router.normalizeRouting({ mode: "local" }), { mode: "local", providers: null, maxTier: null, localOnly: true, boundary: "this-device" });
  assert.equal(router.normalizeRouting({ mode: "custom", localOnly: true }).boundary, "self-hosted");
  assert.deepEqual(router.normalizeRouting({ mode: "custom", providers: ["groq"], maxTier: "strong" }), { mode: "custom", providers: ["groq"], maxTier: "strong", localOnly: false, boundary: null });
  assert.deepEqual(router.MODES, ["quality", "balanced", "budget", "fastest", "local", "private", "offline", "custom"]);
  // Custom fields only apply in custom mode.
  assert.equal(router.normalizeRouting({ mode: "budget", providers: ["groq"] }).providers, null);
  assert.throws(() => router.normalizeRouting({ mode: "cheapest" }), { code: "invalid_routing" });
  assert.throws(() => router.normalizeRouting({ mode: "custom", maxTier: "huge" }), { code: "invalid_routing" });
  assert.throws(() => router.normalizeRouting({ mode: "custom", providers: ["../etc"] }), { code: "invalid_routing" });
  assert.throws(() => router.normalizeRouting("quality"), { code: "invalid_routing" });
});

test("each mode ranks models for its goal", () => {
  const usableProviders = [groq, openai, ollama];
  const quality = router.route({ messages: hello, policy: router.normalizeRouting({ mode: "quality" }), usableProviders });
  assert.equal(quality.tier, "frontier");

  const balanced = router.route({ messages: hello, policy: router.normalizeRouting({ mode: "balanced" }), usableProviders: [groq] });
  assert.equal(balanced.model, "llama-3.1-8b-instant");
  assert.match(balanced.reason, /^Balanced: /);

  const budget = router.route({ messages: coding, policy: router.normalizeRouting({ mode: "budget" }), usableProviders: [groq, openai] });
  assert.ok(["strong", "frontier"].includes(budget.tier), `budget still meets a complex request (got ${budget.tier})`);
  assert.equal(budget.providerId, "groq");

  const privateRoute = router.route({ messages: coding, policy: router.normalizeRouting({ mode: "private" }), usableProviders });
  assert.equal(privateRoute.providerId, "ollama");
  assert.equal(privateRoute.local, true);
  assert.equal(privateRoute.privacy, "local-only");
  assert.ok(privateRoute.alternatives.every((choice) => choice.local), "private alternatives are self-hosted too");

  const custom = router.route({ messages: coding, policy: router.normalizeRouting({ mode: "custom", providers: ["groq"], maxTier: "efficient" }), usableProviders });
  assert.equal(custom.providerId, "groq");
  assert.ok(["small", "efficient"].includes(custom.tier));
});

test("private mode refuses when no self-hosted model exists", () => {
  assert.throws(() => router.route({ messages: hello, policy: router.normalizeRouting({ mode: "private" }), usableProviders: [groq, openai] }), { code: "no_private_route", status: 409 });
  assert.throws(() => router.route({ messages: hello, policy: router.normalizeRouting({ mode: "custom", providers: ["anthropic"] }), usableProviders: [groq] }), { code: "no_route" });
});

test("fastest uses measured latency, and failing providers are avoided", () => {
  for (let index = 0; index < 3; index += 1) {
    router.recordOutcome("groq", { ok: true, latencyMs: 2400 });
    router.recordOutcome("openai", { ok: true, latencyMs: 300 });
  }
  const fastest = router.route({ messages: hello, policy: router.normalizeRouting({ mode: "fastest" }), usableProviders: [groq, openai] });
  assert.equal(fastest.providerId, "openai");
  assert.match(fastest.reason, /fastest measured model/);

  router.resetStats();
  for (let index = 0; index < 3; index += 1) router.recordOutcome("groq", { ok: false, retryable: true });
  assert.equal(router.providerHealth("groq").healthy, false);
  const avoided = router.route({ messages: hello, policy: router.normalizeRouting({ mode: "balanced" }), usableProviders: [groq, openai], preferredProviderId: "groq" });
  assert.equal(avoided.providerId, "openai");
  router.recordOutcome("groq", { ok: true, latencyMs: 100 });
  assert.equal(router.providerHealth("groq").healthy, true);
});

test("estimates appear only for verified prices", () => {
  const cloud = router.route({ messages: hello, policy: router.normalizeRouting({ mode: "balanced" }), usableProviders: [groq] });
  assert.equal(cloud.estimate.usd, null);
  assert.equal(cloud.estimate.basis, "unverified");
  assert.ok(cloud.estimate.inputTokens > 0);
  const local = router.route({ messages: hello, policy: router.normalizeRouting({ mode: "private" }), usableProviders: [ollama] });
  assert.equal(local.estimate.usd, 0);
  assert.equal(local.estimate.basis, "local");

  const { verifiedPriceFor } = require("./cost-tracking");
  assert.equal(verifiedPriceFor("gpt-4o-mini"), null, "carried-over prices have no verification date");
});

test("self-hosted means a local runtime, a private address, or an operator declaration", () => {
  assert.equal(router.selfHosted(ollama), true);
  assert.equal(router.selfHosted(groq), false);
  assert.equal(router.selfHosted({ id: "custom", baseUrl: "http://192.168.1.20:8000/v1" }), true);
  assert.equal(router.selfHosted({ id: "custom", baseUrl: "https://inference.example.com/v1" }), false);
  process.env.HANNAH_SELF_HOSTED_PROVIDERS = "custom";
  assert.equal(router.selfHosted({ id: "custom", baseUrl: "https://inference.example.com/v1" }), true);
  delete process.env.HANNAH_SELF_HOSTED_PROVIDERS;
  assert.equal(router.privacyBlocks(router.normalizeRouting({ mode: "private" }), groq), true);
  assert.equal(router.privacyBlocks(router.normalizeRouting({ mode: "quality" }), groq), false);
});

// ---------------------------------------------------------------------------
// Privacy boundaries: Local only, Private, Offline

// A vLLM box on the owner's LAN: self-hosted, but not this machine.
const lan = { ...getProvider("vllm"), baseUrl: "https://192.168.1.20:8000/v1", models: [{ id: "lan-model", label: "LAN model", tools: true, context: 32768 }] };
// A model served on this machine with a documented context.
const box = { ...getProvider("lmstudio"), baseUrl: "http://127.0.0.1:1234/v1", models: [{ id: "tiny", label: "Tiny", tools: true, context: 4096 }] };

test("this machine means loopback or a unix socket, nothing on the network", () => {
  for (const baseUrl of ["http://127.0.0.1:11434", "http://127.0.0.2:8080/v1", "http://localhost:1234/v1", "http://[::1]:8000/v1", "unix:/run/ollama.sock"]) {
    assert.equal(router.onThisDevice({ id: "x", baseUrl }), true, baseUrl);
  }
  for (const baseUrl of ["https://192.168.1.20:8000/v1", "https://10.0.0.5/v1", "https://box.local/v1", "https://api.groq.com/openai/v1", ""]) {
    assert.equal(router.onThisDevice({ id: "x", baseUrl }), false, baseUrl);
  }
  // An Ollama preset pointed at a LAN host is self-hosted, not this machine.
  assert.equal(router.onThisDevice({ ...getProvider("ollama"), baseUrl: "https://192.168.1.30:11434" }), false);
});

test("Local only rejects a LAN self-hosted model; Private accepts it", () => {
  const local = router.normalizeRouting({ mode: "local" });
  const priv = router.normalizeRouting({ mode: "private" });
  assert.equal(router.privacyBlocks(local, lan), true);
  assert.equal(router.privacyBlocks(priv, lan), false);
  assert.equal(router.privacyBlocks(local, ollama), false);
  assert.equal(router.privacyBlocks(local, groq), true);

  assert.throws(() => router.route({ messages: hello, policy: local, usableProviders: [groq, openai, lan] }), (error) => {
    assert.equal(error.code, "no_local_route");
    assert.equal(error.status, 409);
    assert.match(error.message, /running on this machine/);
    return true;
  });
  const onDevice = router.route({ messages: coding, policy: local, usableProviders: [groq, openai, lan, ollama] });
  assert.equal(onDevice.providerId, "ollama");
  assert.equal(onDevice.privacyClass, "this-device");
  assert.equal(onDevice.boundary, "this-device");
  assert.equal(onDevice.modeLabel, "Local only");
  assert.ok(onDevice.alternatives.every((choice) => choice.privacyClass === "this-device"), "no LAN or cloud alternative");

  const privateRoute = router.route({ messages: hello, policy: priv, usableProviders: [groq, openai, lan] });
  assert.equal(privateRoute.providerId, "vllm");
  assert.equal(privateRoute.privacyClass, "self-hosted");
  assert.match(privateRoute.reason, /hardware you control/);
});

test("Offline never picks the cloud or the LAN, even when its only model is failing", () => {
  const offline = router.normalizeRouting({ mode: "offline" });
  assert.throws(() => router.route({ messages: hello, policy: offline, usableProviders: [groq, openai, lan] }), { code: "no_offline_route", status: 409 });
  for (let index = 0; index < 3; index += 1) router.recordOutcome("ollama", { ok: false, retryable: true });
  assert.equal(router.providerHealth("ollama").healthy, false);
  const picked = router.route({ messages: hello, policy: offline, usableProviders: [groq, openai, lan, ollama] });
  assert.equal(picked.providerId, "ollama");
  assert.equal(picked.alternatives.length, 0, "no fallback across the boundary");
  assert.ok(picked.limitations.some((line) => /failed several times/.test(line)));
  assert.match(router.privacyBlockedMessage(offline, groq), /Offline mode is on/);
  assert.match(router.privacyBlockedMessage(router.normalizeRouting({ mode: "local" }), lan), /isn't running on this machine/);
});

// ---------------------------------------------------------------------------
// Capability negotiation

const withImage = [{ role: "user", content: [{ type: "text", text: "What is in this picture?" }, { type: "image_url", image_url: { url: "data:image/png;base64,AAAA" } }] }];
const schemaFormat = { type: "json_schema", name: "reply", schema: { type: "object" } };

test("an image goes only to a model that documents vision", () => {
  const picked = router.route({ messages: withImage, policy: router.normalizeRouting({ mode: "balanced" }), usableProviders: [groq, openai] });
  assert.equal(picked.capabilities.vision, true);
  assert.equal(picked.requirements.vision, true);
  assert.ok(picked.alternatives.length > 0);

  assert.throws(() => router.route({ messages: withImage, policy: router.normalizeRouting({ mode: "private" }), usableProviders: [groq, ollama, lan] }), (error) => {
    assert.equal(error.code, "capability_unavailable");
    assert.equal(error.status, 409);
    assert.deepEqual(error.details.missing, ["vision"]);
    assert.match(error.message, /image input/);
    assert.match(error.message, /on hardware you control/);
    return true;
  });
});

test("a JSON-schema request goes only to a model that documents structured output", () => {
  const plain = router.route({ messages: hello, policy: router.normalizeRouting({ mode: "balanced" }), usableProviders: [groq] });
  assert.equal(plain.model, "llama-3.1-8b-instant");
  const structured = router.route({ messages: hello, policy: router.normalizeRouting({ mode: "balanced" }), usableProviders: [groq], responseFormat: schemaFormat });
  assert.equal(structured.capabilities.structuredOutput, "json_schema");
  assert.notEqual(structured.model, "llama-3.1-8b-instant", "JSON mode alone isn't JSON-schema output");

  const deepseek = { ...getProvider("deepseek"), baseUrl: "https://api.deepseek.com/v1" };
  assert.throws(() => router.route({ messages: hello, policy: null, usableProviders: [deepseek], responseFormat: schemaFormat }), (error) => error.code === "capability_unavailable" && error.details.missing.includes("structuredOutput"));
  const jsonMode = router.route({ messages: hello, policy: null, usableProviders: [deepseek], responseFormat: { type: "json_object" } });
  assert.equal(jsonMode.model, "deepseek-chat");
  // A preview can state a need it can't carry.
  assert.throws(() => router.route({ messages: hello, policy: null, usableProviders: [deepseek], needs: { vision: true } }), { code: "capability_unavailable" });
});

test("a conversation larger than a model's context isn't sent to it", () => {
  const long = [{ role: "user", content: "summarize this: " + "word ".repeat(6000) }];
  const local = router.normalizeRouting({ mode: "local" });
  assert.throws(() => router.route({ messages: long, policy: local, usableProviders: [box] }), (error) => {
    assert.equal(error.code, "capability_unavailable");
    assert.deepEqual(error.details.missing, ["context"]);
    assert.match(error.message, /context window/);
    assert.match(error.message, /about [\d,]+ tokens/);
    return true;
  });
  // Ollama's model is profiled with a 128K context, so it takes the long request.
  const fits = router.route({ messages: long, policy: local, usableProviders: [box, ollama] });
  assert.equal(fits.providerId, "ollama");
  assert.equal(fits.capabilities.fieldSources.context, "profile");
  // An undocumented context isn't guessed: the route goes ahead and says so.
  const unknown = { ...getProvider("llamacpp"), baseUrl: "http://127.0.0.1:8080/v1", models: [{ id: "gguf", label: "GGUF" }] };
  const said = router.route({ messages: hello, policy: local, usableProviders: [unknown] });
  assert.ok(said.limitations.some((line) => /context size isn't documented/.test(line)));
  assert.equal(said.capabilities.context, null);
});

test("a pinned model is kept and its gaps are listed", () => {
  const gaps = router.manualLimitations({ provider: groq, model: "llama-3.1-8b-instant", messages: withImage, responseFormat: schemaFormat });
  assert.deepEqual(gaps.missing.sort(), ["structuredOutput", "vision"]);
  assert.ok(gaps.limitations.some((line) => /image input/.test(line)));
  assert.equal(router.manualLimitations({ provider: groq, model: "meta-llama/llama-4-scout-17b-16e-instruct", messages: withImage }).missing.length, 0);
});

test("the capability matrix reports measured health and latency, and unknown as null", () => {
  for (let index = 0; index < 3; index += 1) router.recordOutcome("groq", { ok: true, latencyMs: 400 });
  const [groqRow, ollamaRow] = router.capabilityMatrix([groq, ollama]);
  assert.equal(groqRow.privacy, "cloud");
  assert.equal(groqRow.healthy, true);
  assert.equal(groqRow.latencyMs, 400);
  const scout = groqRow.models.find((model) => model.model === "meta-llama/llama-4-scout-17b-16e-instruct");
  assert.equal(scout.vision, true);
  assert.equal(scout.latencyMs, 400);
  assert.equal(scout.fieldSources.latencyMs, "measured");
  assert.equal(scout.streaming, true);
  assert.ok(!groqRow.models.some((model) => model.model === "whisper-large-v3-turbo"), "speech models aren't chat models");
  assert.equal(ollamaRow.privacy, "this-device");
  assert.equal(ollamaRow.healthy, null, "never measured is unknown, not healthy");
  assert.equal(ollamaRow.models[0].costEstimate.basis, "self-hosted");
  assert.equal(ollamaRow.models[0].audioIn, null);
});

test("Qwen (DashScope) is a catalog provider, unrated until profiled", () => {
  const qwen = getProvider("qwen");
  assert.ok(qwen);
  assert.equal(qwen.kind, "openai");
  assert.equal(qwen.envKey, "DASHSCOPE_API_KEY");
  assert.match(qwen.baseUrl, /^https:\/\/dashscope-intl\.aliyuncs\.com\/compatible-mode\/v1$/);
  assert.ok(qwen.models.some((model) => model.vision === true));
  const picked = router.route({ messages: hello, policy: null, usableProviders: [{ ...qwen }] });
  assert.equal(picked.providerId, "qwen");
  assert.equal(picked.tier, "unrated");
  assert.equal(picked.capabilities.privacy, "cloud");
  assert.throws(() => router.route({ messages: hello, policy: router.normalizeRouting({ mode: "private" }), usableProviders: [qwen] }), { code: "no_private_route" });
  // An image request reaches its vision model, which joins the pool only for that.
  assert.equal(router.route({ messages: withImage, policy: null, usableProviders: [qwen] }).model, "qwen-vl-max");
});

// ---------------------------------------------------------------------------
// API

test("the route preview explains the choice without calling a model", async () => {
  const response = await post("/api/route/preview", { messages: hello, routing: { mode: "private" } });
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.ok(["custom", "lmstudio"].includes(body.providerId));
  assert.equal(body.local, true);
  assert.equal(body.estimate.usd, 0);
  assert.equal(typeof body.reason, "string");
  assert.equal(requests.length, 0, "preview never contacts a provider");

  const quality = await (await post("/api/route/preview", { messages: coding, routing: { mode: "quality" } })).json();
  assert.equal(quality.providerId, "groq");
  assert.equal(quality.tier, "frontier");
  assert.equal(quality.estimate.usd, null);

  assert.equal((await post("/api/route/preview", { messages: hello, routing: { mode: "nope" } })).status, 400);
  assert.equal((await post("/api/route/preview", { messages: [] })).status, 400);
});

test("private mode never sends a pinned request to a hosted provider", async () => {
  const response = await post("/api/agent", { mode: "cloud", provider: "groq", model: "llama-3.1-8b-instant", messages: hello, tools: noteTool, routing: { mode: "private" } });
  assert.equal(response.status, 403);
  assert.equal((await response.json()).code, "privacy_blocked");
  assert.equal(requests.length, 0);
});

test("routed requests fall back to the next allowed provider on a retryable failure", async () => {
  const response = await post("/api/agent", { mode: "cloud", provider: "custom", model: "auto", messages: hello, tools: noteTool, routing: { mode: "custom", providers: ["custom", "lmstudio"] } });
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(body.providerId, "lmstudio");
  assert.match(body.message.content, /from local-model/);
  assert.deepEqual(body.routing.fellBackFrom, [{ providerId: "custom", model: "fail-model", code: "unavailable" }]);
  assert.deepEqual(requests.filter((request) => request.path.endsWith("/chat/completions")).map((request) => request.model), ["fail-model", "local-model"]);
  assert.equal(body.routing.mode, "custom");
});

test("a visitor with only a Groq key gets a clear answer in private mode", async () => {
  const visitor = { "Content-Type": "application/json", "X-Groq-API-Key": "gsk_routerVisitorKey0123456789abcdefghijkl" };
  const response = await post("/api/route/preview", { messages: hello, routing: { mode: "private" } }, visitor);
  assert.equal(response.status, 409);
  assert.equal((await response.json()).code, "no_private_route");
  const balanced = await (await post("/api/route/preview", { messages: hello, routing: { mode: "balanced" } }, visitor)).json();
  assert.equal(balanced.providerId, "groq", "a visitor's key is only ever used with Groq");
});

test("/v1 accepts a routing policy for hannah-auto and enforces privacy", async () => {
  const routed = await post("/v1/chat/completions", { model: "hannah-auto", messages: hello, hannah: { routing: { mode: "custom", providers: ["lmstudio"] } } });
  assert.equal(routed.status, 200);
  const body = await routed.json();
  assert.equal(body.model, "lmstudio/local-model");
  assert.equal(body.hannah.routing.mode, "custom");

  const blocked = await post("/v1/chat/completions", { model: "groq/llama-3.1-8b-instant", messages: hello, hannah: { routing: { mode: "private" } } });
  assert.equal(blocked.status, 403);
  assert.equal((await blocked.json()).error.code, "privacy_blocked");
});

test("a routed /v1 request never falls back to a model route() didn't check", async () => {
  // The custom provider's own chain would retry with local-model after fail-model; route() never
  // checked local-model against the request, so a routed call must not use it.
  process.env.CUSTOM_MODELS = "local-model";
  try {
    const response = await post("/v1/chat/completions", { model: "hannah-auto", messages: hello, hannah: { routing: { mode: "custom", providers: ["custom"] } } });
    const chat = requests.filter((request) => request.path.endsWith("/chat/completions")).map((request) => request.model);
    assert.deepEqual(chat, ["fail-model"], "only the routed model is tried");
    assert.notEqual(response.status, 200);
  } finally {
    delete process.env.CUSTOM_MODELS;
  }
});

test("GET /api/models?view=capabilities returns the capability matrix without contacting a provider", async () => {
  router.recordOutcome("lmstudio", { ok: true, latencyMs: 50 });
  const response = await fetch(`${baseUrl}/api/models?view=capabilities`, { headers: operator });
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(requests.length, 0, "no provider was contacted");
  assert.deepEqual(body.modes.map((mode) => mode.id), ["quality", "balanced", "budget", "fastest", "local", "private", "offline", "custom"]);
  const lmstudio = body.matrix.find((row) => row.providerId === "lmstudio");
  assert.equal(lmstudio.privacy, "this-device");
  assert.equal(lmstudio.healthy, true);
  assert.equal(lmstudio.models[0].vision, null);
  assert.equal(lmstudio.models[0].structuredOutput, "json_schema");
  assert.equal(body.matrix.find((row) => row.providerId === "groq").privacy, "cloud");
});

test("Local only routes on this machine, and a pinned hosted model is refused", async () => {
  const routed = await post("/api/agent", { mode: "cloud", model: "auto", messages: hello, routing: { mode: "local" } });
  assert.equal(routed.status, 200);
  const body = await routed.json();
  assert.ok(["custom", "lmstudio"].includes(body.providerId));
  assert.equal(body.routing.boundary, "this-device");
  assert.ok(requests.every((request) => !/groq/.test(request.path)));

  const pinned = await post("/v1/chat/completions", { model: "groq/llama-3.1-8b-instant", messages: hello, hannah: { routing: { mode: "local" } } });
  assert.equal(pinned.status, 403);
  const error = (await pinned.json()).error;
  assert.equal(error.code, "privacy_blocked");
  assert.match(error.message, /Local only is on/);
});

test("requests that need a capability nobody allowed has get capability_unavailable", async () => {
  const preview = await post("/api/route/preview", { messages: hello, routing: { mode: "private" }, needs: { vision: true } });
  assert.equal(preview.status, 409);
  const body = await preview.json();
  assert.equal(body.code, "capability_unavailable");
  assert.deepEqual(body.missing, ["vision"]);

  const image = await post("/v1/chat/completions", { model: "hannah-auto", messages: [{ role: "user", content: [{ type: "image_url", image_url: { url: "data:image/png;base64,AAAA" } }] }], hannah: { routing: { mode: "offline" } } });
  assert.equal(image.status, 409);
  assert.equal((await image.json()).error.code, "capability_unavailable");
  assert.equal(requests.length, 0, "nothing was sent to a model that can't see images");

  // A JSON-schema request in Local only goes to the local runtime that documents it.
  const structured = await post("/v1/chat/completions", { model: "hannah-auto", messages: hello, response_format: { type: "json_schema", json_schema: { name: "reply", schema: { type: "object" } } }, hannah: { routing: { mode: "local" } } });
  assert.equal(structured.status, 200);
  const reply = await structured.json();
  assert.equal(reply.model, "lmstudio/local-model");
  assert.equal(reply.hannah.routing.capabilities.structuredOutput, "json_schema");
  assert.deepEqual(reply.hannah.structuredOutput, { mode: "prompt", parsed: true, schemaValidated: false });
});
