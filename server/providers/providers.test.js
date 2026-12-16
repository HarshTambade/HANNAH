const assert = require("node:assert/strict");
const { test, afterEach } = require("node:test");

const catalog = require("./catalog");
const runtime = require("./runtime");

const saved = { VERCEL: process.env.VERCEL, OLLAMA_BASE_URL: process.env.OLLAMA_BASE_URL, VLLM_BASE_URL: process.env.VLLM_BASE_URL };
afterEach(() => {
  for (const [key, value] of Object.entries(saved)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
});

test("every 'use any model' provider is in the catalog with the right wire protocol", () => {
  const expected = { openrouter: "openai", deepseek: "openai", ollama: "ollama", lmstudio: "openai", vllm: "openai", custom: "openai" };
  for (const [id, kind] of Object.entries(expected)) {
    const provider = catalog.getProvider(id);
    assert.ok(provider, `${id} is in the catalog`);
    assert.equal(provider.kind, kind, id);
  }
  for (const id of ["ollama", "lmstudio", "vllm"]) assert.equal(catalog.getProvider(id).local, true, `${id} is local`);
});

test("vision is marked where Pilot needs it", () => {
  const vision = (id) => catalog.getProvider(id).models.filter((model) => model.vision === true).map((model) => model.id);
  assert.ok(vision("openrouter").length >= 3, "OpenRouter has vision models");
  assert.deepEqual(catalog.getProvider("deepseek").models.map((model) => model.vision), [false, false], "DeepSeek's API takes text only");
  assert.deepEqual(vision("ollama"), ["qwen2.5vl:7b", "gemma3:12b", "llama3.2-vision"]);
  assert.equal(catalog.getProvider("ollama").models[0].id, "qwen3:8b", "the default Ollama model is unchanged");
  for (const id of ["lmstudio", "vllm", "custom"]) {
    assert.equal(catalog.getProvider(id).models.every((model) => model.vision === undefined), true, `${id}: unknown until the served model is known`);
  }
});

test("Ollama gets screenshots as images, not OpenAI content parts", () => {
  const png = "iVBORw0KGgo=";
  const converted = runtime.toOllamaMessages([
    { role: "system", content: "Plan." },
    { role: "user", content: [{ type: "text", text: "What's on screen?" }, { type: "image_url", image_url: { url: `data:image/png;base64,${png}` } }, { type: "image_url", image_url: { url: "https://example.com/x.png" } }] },
  ]);
  assert.deepEqual(converted, [
    { role: "system", content: "Plan." },
    { role: "user", content: "What's on screen?", images: [png] },
  ]);
  assert.deepEqual(runtime.toOllamaMessages([{ role: "user", content: [{ type: "text", text: "a" }, { type: "text", text: "b" }] }]), [{ role: "user", content: "a\nb" }]);
});

test("the Ollama adapter sends images on the wire", async (t) => {
  const bodies = [];
  t.mock.method(globalThis, "fetch", async (_url, init) => {
    bodies.push(JSON.parse(init.body));
    return new Response(JSON.stringify({ message: { role: "assistant", content: "click 10 20" }, prompt_eval_count: 5, eval_count: 3 }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  const provider = { ...catalog.getProvider("ollama"), baseUrl: "http://127.0.0.1:11434" };
  const result = await runtime.callProviderMeasured({ provider, apiKey: "", model: "qwen2.5vl:7b", messages: [{ role: "user", content: [{ type: "text", text: "Next step?" }, { type: "image_url", image_url: { url: "data:image/jpeg;base64,/9j/AA==" } }] }], systemPrompt: "", timeoutMs: 1000 });
  assert.equal(result.message.content, "click 10 20");
  assert.deepEqual(bodies[0].messages, [{ role: "user", content: "Next step?", images: ["/9j/AA=="] }]);
});

test("local and private addresses are recognized", () => {
  for (const url of ["http://127.0.0.1:11434", "http://localhost:1234/v1", "http://[::1]:8000", "http://192.168.1.20:11434", "http://10.0.0.5:8000/v1", "http://ollama.local:11434", "http://169.254.169.254"]) {
    assert.equal(catalog.isLocalAddress(url), true, url);
  }
  for (const url of ["https://api.openai.com/v1", "https://ollama.example.com", "https://8.8.8.8"]) {
    assert.equal(catalog.isLocalAddress(url), false, url);
  }
});

test("the hosted server refuses model servers on someone's own computer or network", () => {
  process.env.VERCEL = "1";
  process.env.OLLAMA_BASE_URL = "http://127.0.0.1:11434";
  const listed = (id) => catalog.listProviders().find((provider) => provider.id === id);
  assert.equal(listed("ollama").configured, false);
  assert.equal(runtime.providerConfigured(catalog.resolveProvider({ id: "ollama" })), false);
  assert.throws(() => runtime.resolveConfiguredProvider("ollama"), (error) => error.status === 400 && /can't reach/.test(error.message));
  // A model server the operator exposes on a public HTTPS address still works when hosted.
  process.env.OLLAMA_BASE_URL = "https://ollama.example.com";
  assert.equal(listed("ollama").configured, true);
  assert.equal(runtime.providerConfigured(catalog.resolveProvider({ id: "ollama" })), true);
  // A self-hosted server keeps its local models.
  delete process.env.VERCEL;
  process.env.OLLAMA_BASE_URL = "http://127.0.0.1:11434";
  assert.equal(listed("ollama").configured, true);
  assert.equal(runtime.providerConfigured(catalog.resolveProvider({ id: "ollama" })), true);
});
