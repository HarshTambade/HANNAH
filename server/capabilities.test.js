const assert = require("node:assert/strict");
const { test } = require("node:test");

const capabilities = require("./capabilities");
const { getProvider } = require("./providers/catalog");

const groq = { ...getProvider("groq"), baseUrl: "https://api.groq.com/openai/v1" };
const ollama = { ...getProvider("ollama"), baseUrl: "http://127.0.0.1:11434" };
const lan = { ...getProvider("vllm"), baseUrl: "https://192.168.1.20:8000/v1" };
const vps = { ...getProvider("custom"), baseUrl: "https://inference.example.com/v1" };

test("privacy classes: this device, hardware the owner controls, or cloud", () => {
  assert.equal(capabilities.privacyClass(ollama), "this-device");
  assert.equal(capabilities.privacyClass({ id: "x", baseUrl: "unix:/run/llm.sock" }), "this-device");
  assert.equal(capabilities.privacyClass(lan), "self-hosted");
  assert.equal(capabilities.privacyClass({ id: "custom", baseUrl: "https://gpu.local/v1" }), "self-hosted");
  assert.equal(capabilities.privacyClass(vps), "cloud");
  process.env.HANNAH_SELF_HOSTED_PROVIDERS = "custom";
  try {
    assert.equal(capabilities.privacyClass(vps), "self-hosted", "an operator-declared VPS is self-hosted, never this device");
  } finally {
    delete process.env.HANNAH_SELF_HOSTED_PROVIDERS;
  }
  assert.equal(capabilities.privacyClass(groq), "cloud");
  assert.equal(capabilities.privacyClass(null), "cloud");
});

test("response_format is validated", () => {
  assert.equal(capabilities.normalizeResponseFormat(undefined), null);
  assert.equal(capabilities.normalizeResponseFormat({ type: "text" }), null);
  assert.deepEqual(capabilities.normalizeResponseFormat({ type: "json_object" }), { type: "json_object" });
  assert.deepEqual(capabilities.normalizeResponseFormat({ type: "json_schema", json_schema: { name: "place", schema: { type: "object" } } }), { type: "json_schema", name: "place", schema: { type: "object" } });
  assert.equal(capabilities.normalizeResponseFormat({ type: "json_schema", json_schema: { name: "bad name!", schema: {} } }).name, "response");
  assert.throws(() => capabilities.normalizeResponseFormat({ type: "json_schema" }), TypeError);
  assert.throws(() => capabilities.normalizeResponseFormat({ type: "xml" }), TypeError);
  assert.throws(() => capabilities.normalizeResponseFormat("json"), TypeError);
});

test("requirements come from the request itself", () => {
  const image = [{ role: "user", content: [{ type: "text", text: "what's this?" }, { type: "image_url", image_url: { url: "data:image/png;base64,AA" } }] }];
  const audio = [{ role: "user", content: [{ type: "input_audio", input_audio: { data: "AA", format: "wav" } }] }];
  assert.deepEqual(capabilities.requirementsFor({ messages: [{ role: "user", content: "hi" }] }), { vision: false, audioIn: false, tools: false, structuredOutput: null, streaming: false, contextTokens: 0 });
  assert.equal(capabilities.requirementsFor({ messages: image }).vision, true);
  assert.equal(capabilities.requirementsFor({ messages: audio }).audioIn, true);
  const full = capabilities.requirementsFor({ messages: image, tools: [{}], responseFormat: { type: "json_schema" }, stream: true, contextTokens: 1234.2 });
  assert.equal(full.tools, true);
  assert.equal(full.structuredOutput, "json_schema");
  assert.equal(full.streaming, true);
  assert.equal(full.contextTokens, 1235);
  // Needs a caller states can only add requirements.
  const merged = capabilities.mergeNeeds(full, { vision: false, structuredOutput: "json_object", streaming: false });
  assert.equal(merged.vision, true);
  assert.equal(merged.structuredOutput, "json_schema");
  assert.equal(capabilities.mergeNeeds(capabilities.requirementsFor({}), { vision: true, structuredOutput: "json_object" }).structuredOutput, "json_object");
  assert.deepEqual(capabilities.mergeNeeds(full, "vision"), full);
});

test("descriptors come from the catalog, the profiles or measurement, and unknown stays null", () => {
  const scout = capabilities.describeCandidate(groq, "meta-llama/llama-4-scout-17b-16e-instruct");
  assert.equal(scout.source, "catalog");
  assert.equal(scout.vision, true);
  assert.equal(scout.tools, true);
  assert.equal(scout.context, 131072);
  assert.equal(scout.structuredOutput, "json_schema");
  assert.equal(scout.streaming, true);
  assert.equal(scout.audioIn, null);
  assert.equal(scout.fieldSources.audioIn, "unknown");
  assert.equal(scout.privacy, "cloud");
  assert.equal(scout.local, false);
  assert.equal(scout.healthy, null, "no outcome seen yet");
  assert.equal(scout.latencyMs, null);
  assert.equal(scout.costEstimate, null, "no verified price, no number");
  assert.equal(scout.tier, "efficient");

  // Groq's JSON mode is documented for all its models; JSON-schema output only for some.
  assert.equal(capabilities.describeCandidate(groq, "llama-3.1-8b-instant").structuredOutput, "json_object");

  // An Ollama model HANNAH profiles: facts come from the profile.
  const profiled = capabilities.describeCandidate({ ...ollama, models: [] }, "qwen3:8b");
  assert.equal(profiled.source, "profile");
  assert.equal(profiled.context, 40960);
  assert.equal(profiled.fieldSources.context, "profile");
  assert.equal(profiled.vision, false);
  assert.equal(profiled.privacy, "this-device");
  assert.equal(profiled.local, true);
  assert.deepEqual(profiled.costEstimate, { inputPerMTok: 0, outputPerMTok: 0, basis: "self-hosted" });

  // A model nobody documented: nothing guessed.
  const unknown = capabilities.describeCandidate({ id: "custom", baseUrl: "https://inference.example.com/v1", models: [] }, "mystery-1");
  assert.equal(unknown.source, "unknown");
  for (const field of ["context", "tools", "structuredOutput", "streaming", "vision", "audioIn", "latencyMs", "costEstimate", "healthy"]) assert.equal(unknown[field], null, field);
  assert.equal(unknown.tier, "unrated");

  // Measured health and latency.
  const measured = capabilities.describeCandidate({ id: "custom", baseUrl: "https://inference.example.com/v1", models: [] }, "mystery-1", { healthy: false, latencyMs: 812, samples: 4, observed: true });
  assert.equal(measured.source, "measured");
  assert.equal(measured.healthy, false);
  assert.equal(measured.latencyMs, 812);
  assert.equal(measured.fieldSources.latencyMs, "measured");
});

test("unmet: a documented gap or an undocumented image/schema need blocks; other unknowns are stated", () => {
  const base = { context: 8192, tools: true, structuredOutput: "json_object", streaming: true, vision: null, audioIn: null };
  const need = (over) => ({ vision: false, audioIn: false, tools: false, structuredOutput: null, streaming: false, contextTokens: 0, ...over });
  assert.deepEqual(capabilities.unmet(base, need({ vision: true })), { missing: ["vision"], unknown: [] });
  assert.deepEqual(capabilities.unmet(base, need({ audioIn: true })).missing, ["audioIn"]);
  assert.deepEqual(capabilities.unmet(base, need({ structuredOutput: "json_object" })).missing, []);
  assert.deepEqual(capabilities.unmet(base, need({ structuredOutput: "json_schema" })).missing, ["structuredOutput"]);
  assert.deepEqual(capabilities.unmet({ ...base, structuredOutput: "json_schema" }, need({ structuredOutput: "json_object" })).missing, []);
  assert.deepEqual(capabilities.unmet(base, need({ contextTokens: 9000 })).missing, ["context"]);
  assert.deepEqual(capabilities.unmet({ ...base, context: null }, need({ contextTokens: 9000 })), { missing: [], unknown: ["context"] });
  assert.deepEqual(capabilities.unmet({ ...base, tools: false }, need({ tools: true })).missing, ["tools"]);
  assert.deepEqual(capabilities.unmet({ ...base, tools: null }, need({ tools: true })), { missing: [], unknown: ["tools"] });
  assert.deepEqual(capabilities.unmet({ ...base, streaming: null }, need({ streaming: true })), { missing: [], unknown: ["streaming"] });
  assert.deepEqual(capabilities.unmet({ ...base, streaming: false }, need({ streaming: true })).missing, ["streaming"]);
  assert.deepEqual(capabilities.unmet(base, null), { missing: [], unknown: [] });

  const lines = capabilities.describeGaps({ missing: ["context", "vision"], unknown: ["streaming"] }, need({ contextTokens: 9000 }), base);
  assert.match(lines[0], /about 9,000 tokens\) is larger than this model's 8,192-token context/);
  assert.match(lines[1], /no documented image input/);
  assert.match(lines[2], /^Streaming isn't documented/);
});
