const assert = require("node:assert/strict");
const { once } = require("node:events");
const { test, before, after } = require("node:test");
const express = require("express");

process.env.NODE_ENV = "production";
process.env.HANNAH_API_TOKEN = "test-token-for-hannah-pilot-access-0123456789";
delete process.env.HANNAH_PILOT_MODEL;
delete process.env.HANNAH_VISION_MODEL;

const { createPilotRouter, parseAnswers, pilotCandidates, planSystemPrompt, planUserText, readPlanBody, readQuestions } = require("./pilot");
const { normalizeRouting, privacyBlocks } = require("./router");

const PNG = Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), Buffer.alloc(60, 2)]).toString("base64");
const frame = { base64: PNG, mediaType: "image/png", width: 1280, height: 800 };
const groq = { provider: { id: "groq", label: "Groq", kind: "openai", baseUrl: "https://api.groq.com/openai/v1", models: [{ id: "text-only" }, { id: "meta-llama/llama-4-scout-17b-16e-instruct", vision: true }] }, apiKey: "gsk_x" };
const anthropic = { provider: { id: "anthropic", label: "Anthropic", kind: "anthropic", baseUrl: "https://api.anthropic.com", models: [{ id: "claude-sonnet-4-5", vision: true }, { id: "claude-haiku-4-5", vision: true }] }, apiKey: "sk-ant" };
const bedrock = { provider: { id: "bedrock", label: "Bedrock", kind: "bedrock", baseUrl: "https://bedrock", models: [{ id: "nova", vision: true }] }, apiKey: "k" };

function sse(events, { delayMs = 0 } = {}) {
  const encoder = new TextEncoder();
  return new ReadableStream({
    async start(controller) {
      for (const event of events) {
        controller.enqueue(encoder.encode(event));
        if (delayMs) await new Promise((resolve) => setTimeout(resolve, delayMs));
      }
      controller.close();
    },
  });
}
const openAiDelta = (text) => `data: ${JSON.stringify({ choices: [{ delta: { content: text } }] })}\n\n`;
const anthropicDelta = (text) => `event: content_block_delta\ndata: ${JSON.stringify({ type: "content_block_delta", delta: { type: "text_delta", text } })}\n\n`;

async function serve(options) {
  const app = express();
  app.use(express.json({ limit: "12mb" }));
  app.use("/api", createPilotRouter({ usableProviders: () => [groq], ...options }));
  const server = app.listen(0, "127.0.0.1");
  await once(server, "listening");
  return { url: `http://127.0.0.1:${server.address().port}`, close: () => new Promise((resolve) => server.close(resolve)) };
}
const post = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const planBody = (extra = {}) => ({ request: "open Downloads and sort by date", frame, elements: [{ n: 1, role: "button", label: "Sort" }], app: "Finder", mode: "background", notes: [], history: [], platform: "macos", ...extra });

// ----- auth, through the real app -----

let realServer;
let realUrl;
before(async () => {
  const app = require("./index");
  realServer = app.listen(0, "127.0.0.1");
  await once(realServer, "listening");
  realUrl = `http://127.0.0.1:${realServer.address().port}`;
});
after(async () => {
  if (!realServer) return;
  realServer.close();
  await once(realServer, "close");
});

test("the Pilot routes need a signed-in account or the operator: no credentials, a visitor key or a wrong token are refused", async () => {
  const { accountMayUse, BYOK_PATHS } = require("./api-security");
  for (const path of ["/pilot/plan", "/pilot/decide"]) {
    assert.equal(accountMayUse(path), true, `${path}: accounts use their own vision model`);
    assert.equal(BYOK_PATHS.has(path), false, `${path}: not for visitor keys`);
  }
  for (const path of ["/api/pilot/plan", "/api/pilot/decide"]) {
    const none = await fetch(realUrl + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    assert.equal(none.status, 401, path);
    const visitor = await fetch(realUrl + path, { method: "POST", headers: { "Content-Type": "application/json", "X-Groq-API-Key": "gsk_" + "a".repeat(48) }, body: "{}" });
    assert.equal(visitor.status, 401, `${path} with a visitor key`);
    const wrong = await fetch(realUrl + path, { method: "POST", headers: { "Content-Type": "application/json", Authorization: "Bearer an-incorrect-token-value-that-is-long-enough" }, body: "{}" });
    assert.equal(wrong.status, 401, `${path} with a wrong token`);
    const operator = await fetch(realUrl + path, { method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${process.env.HANNAH_API_TOKEN}` }, body: "{}" });
    assert.equal(operator.status, 400, `${path} reaches validation with the operator token`);
  }
});

// ----- validation -----

test("plan bodies are validated and trimmed; a secure field's value never goes to the model", () => {
  assert.throws(() => readPlanBody({}), /what Pilot should do/);
  assert.throws(() => readPlanBody(planBody({ request: "x".repeat(4097) })), /too long/);
  assert.throws(() => readPlanBody(planBody({ frame: undefined })), /screenshot/);
  assert.throws(() => readPlanBody(planBody({ frame: { ...frame, base64: "A".repeat(4 * 1024 * 1024 + 4) } })), /4 MB/);
  assert.throws(() => readPlanBody(planBody({ frame: { ...frame, mediaType: "image/jpeg" } })), /doesn't match/);
  assert.throws(() => readPlanBody(planBody({ frame: { ...frame, width: 0 } })), /width and height/);
  assert.throws(() => readPlanBody(planBody({ elements: Array.from({ length: 301 }, (_, i) => ({ n: i + 1, role: "button" })) })), /300 elements/);
  assert.throws(() => readPlanBody(planBody({ mode: "yolo" })), /mode/);
  assert.throws(() => readPlanBody(planBody({ platform: "beos" })), /platform/);
  assert.throws(() => readPlanBody(planBody({ notes: ["x".repeat(301)] })), /notes/);
  assert.throws(() => readPlanBody(planBody({ history: [{ line: 1 }] })), /history/);
  const plan = readPlanBody(planBody({ elements: [{ n: 1, role: "AXTextField", label: "Password", value: "hunter2", secure: true }, { n: 2, role: "button", label: "Sign in" }] }));
  assert.equal(plan.elements[0].value, undefined);
  const text = planUserText(plan);
  assert.doesNotMatch(text, /hunter2/);
  assert.match(text, /#1 AXTextField "Password" \(secure field\)/);
  assert.match(text, /#2 button "Sign in"/);
});

test("the prompt teaches the grammar, and Guide mode allows only showing", () => {
  const guide = planSystemPrompt("guide", "windows");
  assert.match(guide, /click X Y \[left\|right\|middle\] \[xN\]/);
  assert.match(guide, /GUIDE MODE/);
  assert.match(guide, /ONLY point, circle, arrow, highlight, clear, say and done/);
  assert.match(guide, /ctrl is the shortcut modifier/);
  assert.doesNotMatch(planSystemPrompt("background", "macos"), /GUIDE MODE/);
  assert.match(planSystemPrompt("background", "macos"), /cmd is the shortcut modifier/);
});

test("candidates: vision models only, streamable providers only, the caller's preferred provider first, Private routing respected", () => {
  const list = pilotCandidates([groq, anthropic, bedrock], { policy: null, privacyBlocks, preferred: "anthropic", override: "" });
  assert.deepEqual(list.map((item) => `${item.provider.id}:${item.model}`), ["anthropic:claude-sonnet-4-5", "anthropic:claude-haiku-4-5", "groq:meta-llama/llama-4-scout-17b-16e-instruct"]);
  const fast = pilotCandidates([anthropic], { policy: null, privacyBlocks, preferred: "anthropic", fast: true, override: "" });
  assert.equal(fast[0].model, "claude-haiku-4-5");
  assert.deepEqual(pilotCandidates([groq, anthropic], { policy: normalizeRouting({ mode: "private" }), privacyBlocks, preferred: "groq", override: "" }), []);
});

// ----- streaming -----

test("plan streams the model's text through as it arrives, in the provider's own request format", async () => {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, body: JSON.parse(init.body) });
    return new Response(sse([openAiDelta("press #1\nty"), openAiDelta("pe \"hello\"\n"), openAiDelta("done \"sorted\""), "data: [DONE]\n\n"]), { status: 200 });
  };
  const server = await serve({ fetchImpl });
  try {
    const response = await post(`${server.url}/api/pilot/plan`, planBody());
    assert.equal(response.status, 200);
    assert.match(response.headers.get("content-type"), /text\/plain/);
    assert.equal(await response.text(), "press #1\ntype \"hello\"\ndone \"sorted\"");
    assert.equal(calls.length, 1);
    assert.match(calls[0].url, /chat\/completions$/);
    assert.equal(calls[0].body.stream, true);
    assert.equal(calls[0].body.model, "meta-llama/llama-4-scout-17b-16e-instruct");
    const user = calls[0].body.messages[1].content;
    assert.equal(user[1].type, "image_url");
    assert.match(user[0].text, /Request: open Downloads/);
    assert.match(calls[0].body.messages[0].content, /HANNAH Pilot/);
  } finally {
    await server.close();
  }
});

test("Anthropic's event stream is passed through as plain text", async () => {
  const fetchImpl = async (url, init) => {
    const body = JSON.parse(init.body);
    assert.match(url, /\/v1\/messages$/);
    assert.equal(body.messages[0].content[0].type, "image");
    assert.equal(init.headers["x-api-key"], "sk-ant");
    return new Response(sse(["event: message_start\ndata: {\"type\":\"message_start\"}\n\n", anthropicDelta("say \"hi\"\n"), anthropicDelta("done")]), { status: 200 });
  };
  const server = await serve({ usableProviders: () => [anthropic], fetchImpl });
  try {
    const response = await post(`${server.url}/api/pilot/plan`, planBody());
    assert.equal(await response.text(), "say \"hi\"\ndone");
  } finally {
    await server.close();
  }
});

test("a failing model falls through to the next; when all fail the app gets a 502, and none at all is a 503", async () => {
  let calls = 0;
  const flaky = async () => {
    calls += 1;
    if (calls === 1) return new Response(JSON.stringify({ error: { message: "overloaded" } }), { status: 529 });
    return new Response(sse([anthropicDelta("done")]), { status: 200 });
  };
  let server = await serve({ usableProviders: () => [anthropic], fetchImpl: flaky });
  try {
    const response = await post(`${server.url}/api/pilot/plan`, planBody());
    assert.equal(await response.text(), "done");
    assert.equal(calls, 2);
  } finally {
    await server.close();
  }
  server = await serve({ fetchImpl: async () => new Response("{}", { status: 500 }) });
  try {
    const response = await post(`${server.url}/api/pilot/plan`, planBody());
    assert.equal(response.status, 502);
  } finally {
    await server.close();
  }
  server = await serve({ usableProviders: () => [bedrock] });
  try {
    const response = await post(`${server.url}/api/pilot/plan`, planBody());
    assert.equal(response.status, 503);
  } finally {
    await server.close();
  }
});

test("validation errors are 400s with plain messages and never reach a model", async () => {
  let called = false;
  const server = await serve({ fetchImpl: async () => { called = true; return new Response("{}"); } });
  try {
    const response = await post(`${server.url}/api/pilot/plan`, planBody({ request: "" }));
    assert.equal(response.status, 400);
    assert.match((await response.json()).error, /what Pilot should do/);
    const decide = await post(`${server.url}/api/pilot/decide`, { questions: [{ kind: "done" }] });
    assert.equal(decide.status, 400);
    assert.equal(called, false);
  } finally {
    await server.close();
  }
});

// ----- decision lane -----

test("decision questions and answers are checked strictly", () => {
  assert.throws(() => readQuestions([]), /1 to 8/);
  assert.throws(() => readQuestions([{ kind: "pick", question: "which?", options: [] }]), /malformed/);
  const questions = readQuestions([{ kind: "done", goal: "sorted", extra: "dropped" }, { kind: "pick", question: "which?", options: ["A", "B"] }]);
  assert.deepEqual(questions[0], { kind: "done", goal: "sorted" });
  assert.deepEqual(parseAnswers(questions, '```json\n{"answers":[{"kind":"done","answer":true,"confidence":0.9},{"kind":"pick","answer":"B","confidence":0.6}]}\n```'), [
    { kind: "done", answer: true, confidence: 0.9, via: "model" },
    { kind: "pick", answer: "B", confidence: 0.6, via: "model" },
  ]);
  assert.equal(parseAnswers(questions, '{"answers":[{"kind":"done","answer":"yes","confidence":0.9},{"kind":"pick","answer":"B","confidence":0.6}]}'), null, "a boolean question needs a boolean");
  assert.equal(parseAnswers(questions, '{"answers":[{"kind":"done","answer":true,"confidence":0.9},{"kind":"pick","answer":"C","confidence":0.6}]}'), null, "pick must be one of the options");
  assert.equal(parseAnswers(questions, '{"answers":[{"kind":"done","answer":true,"confidence":2}]}'), null);
  assert.equal(parseAnswers(questions, "not json"), null);
});

test("decide returns the model's answers, and a 503 when the provider fails or answers out of shape", async () => {
  const good = async () => new Response(JSON.stringify({ choices: [{ message: { content: '{"answers":[{"kind":"risky","answer":true,"confidence":0.8}]}' } }] }), { status: 200 });
  let server = await serve({ fetchImpl: good });
  try {
    const response = await post(`${server.url}/api/pilot/decide`, { questions: [{ kind: "risky", command: "press #4" }], frame });
    assert.equal(response.status, 200);
    assert.deepEqual((await response.json()).answers, [{ kind: "risky", answer: true, confidence: 0.8, via: "model" }]);
  } finally {
    await server.close();
  }
  for (const fetchImpl of [async () => new Response("{}", { status: 500 }), async () => new Response(JSON.stringify({ choices: [{ message: { content: "sure!" } }] }), { status: 200 })]) {
    server = await serve({ fetchImpl });
    try {
      const response = await post(`${server.url}/api/pilot/decide`, { questions: [{ kind: "done", goal: "x" }] });
      assert.equal(response.status, 503);
    } finally {
      await server.close();
    }
  }
});
