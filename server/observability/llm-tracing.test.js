"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");
const { createLlmTrace, flushLlmTraces } = require("./llm-tracing");

test("the local trace log is cut at its size limit instead of growing forever", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "hannah-traces-"));
  const file = path.join(dir, "traces.jsonl");
  const saved = { log: process.env.LLM_TRACE_LOG, max: process.env.LLM_TRACE_LOG_MAX_MB, off: process.env.LLM_TRACING_DISABLED, lf: process.env.LANGFUSE_PUBLIC_KEY };
  process.env.LLM_TRACE_LOG = file;
  process.env.LLM_TRACE_LOG_MAX_MB = String(1 / 1024); // 1 KB
  delete process.env.LLM_TRACING_DISABLED;
  delete process.env.LANGFUSE_PUBLIC_KEY;
  t.after(() => {
    for (const [name, key] of [["log", "LLM_TRACE_LOG"], ["max", "LLM_TRACE_LOG_MAX_MB"], ["off", "LLM_TRACING_DISABLED"], ["lf", "LANGFUSE_PUBLIC_KEY"]]) {
      if (saved[name] === undefined) delete process.env[key]; else process.env[key] = saved[name];
    }
    fs.rmSync(dir, { recursive: true, force: true });
  });
  for (let index = 0; index < 20; index += 1) {
    createLlmTrace({ provider: { id: "groq", label: "Groq" }, requestedModel: "model" }).succeed({ model: "model", durationMs: 10 });
  }
  await flushLlmTraces();
  assert.ok(fs.statSync(file).size < 2048, "the live file stays near the limit");
  assert.ok(fs.existsSync(`${file}.1`), "the earlier traces are kept once");
});
