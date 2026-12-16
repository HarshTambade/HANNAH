// HANNAH Pilot's MCP server (electron/dist/pilot-mcp.mjs): the token, the
// loopback-only checks, JSON-RPC over real HTTP on 127.0.0.1 with a fake app
// page, limits and timeouts, remote requests in the policy, and the stdio
// launcher (scripts/hannah-pilot-mcp.mjs) relaying to it.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, statSync, writeFileSync } from "node:fs";
import http from "node:http";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { bearerToken, createPageBridge, createPilotMcp, loopbackHost, loopbackOrigin, PILOT_MCP_TOOLS, sameToken, toolResult, validateArguments } from "./electron/dist/pilot-mcp.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const launcher = path.resolve(here, "..", "..", "scripts", "hannah-pilot-mcp.mjs");

const run = (overrides = {}) => ({ id: "run-1", request: "open notes", mode: "background", state: "acting", startedAt: 1, finishedAt: null, steps: [], summary: null, error: null, sharing: null, ...overrides });

/** A fake app page: answers bridge requests from a table of handlers. */
function fakePage(handlers = {}) {
  const calls = [];
  const bridge = createPageBridge({
    send(request) {
      calls.push(request);
      const handler = handlers[request.tool];
      if (handler === "never") return true;
      setImmediate(async () => {
        try {
          const result = handler ? await handler(request.args, calls) : {};
          bridge.respond({ id: request.id, ok: true, result });
        } catch (error) {
          bridge.respond({ id: request.id, ok: false, error: error.message });
        }
      });
      return true;
    },
  });
  bridge.setReady(true);
  return { bridge, calls };
}

function fakePolicy() {
  const events = [];
  return {
    events,
    beginRemoteRequest: async ({ id, from }) => { events.push(["begin", id, from]); return { id, remote: true }; },
    endRemoteRequest: async ({ id }) => { events.push(["end", id]); return { ended: true, remote: false }; },
  };
}

async function startServer({ handlers, policy = fakePolicy(), limits = {} } = {}) {
  const dir = mkdtempSync(path.join(tmpdir(), "pilot-mcp-"));
  const storePath = path.join(dir, "pilot-mcp.json");
  const page = fakePage(handlers);
  const mcp = createPilotMcp({ storePath, bridge: page.bridge, policy, defaultPort: 0, limits: { pollMs: 10, ...limits } });
  await mcp.load();
  const status = await mcp.configure({ enabled: true });
  assert.equal(status.state, "listening", status.error ?? "");
  const { token } = mcp.token();
  return { mcp, page, policy, token, port: status.listeningPort, storePath, dir };
}

function post(port, { body, token, headers = {}, path: urlPath = "/mcp", method = "POST", raw } = {}) {
  return new Promise((resolve, reject) => {
    const payload = raw ?? (body === undefined ? "" : JSON.stringify(body));
    const request = http.request({ host: "127.0.0.1", port, path: urlPath, method, headers: { "Content-Type": "application/json", Host: `127.0.0.1:${port}`, ...(token ? { Authorization: `Bearer ${token}` } : {}), ...headers } }, (response) => {
      let text = "";
      response.setEncoding("utf8");
      response.on("data", (chunk) => { text += chunk; });
      response.on("end", () => resolve({ status: response.statusCode, headers: response.headers, json: text ? JSON.parse(text) : null }));
    });
    request.on("error", reject);
    request.end(payload);
  });
}

const rpc = (id, method, params) => ({ jsonrpc: "2.0", id, method, ...(params ? { params } : {}) });
const call = (id, name, args) => rpc(id, "tools/call", { name, arguments: args });
const parsed = (response) => JSON.parse(response.json.result.content.at(-1).text);

test("tokens compare in constant time and only as bearer tokens", () => {
  assert.equal(sameToken("a".repeat(64), "a".repeat(64)), true);
  assert.equal(sameToken("a".repeat(64), "b".repeat(64)), false);
  assert.equal(sameToken("short", "a".repeat(64)), false);
  assert.equal(sameToken("", ""), false);
  assert.equal(bearerToken("Bearer abc123"), "abc123");
  assert.equal(bearerToken("bearer abc123"), "abc123");
  assert.equal(bearerToken("Basic abc123"), "");
  assert.equal(bearerToken("Bearer abc 123"), "");
});

test("only loopback Host names on our port, and only loopback origins", () => {
  assert.equal(loopbackHost("127.0.0.1:8766", 8766), true);
  assert.equal(loopbackHost("localhost:8766", 8766), true);
  assert.equal(loopbackHost("[::1]:8766", 8766), true);
  assert.equal(loopbackHost("127.0.0.1:8767", 8766), false);
  assert.equal(loopbackHost("evil.example:8766", 8766), false);
  assert.equal(loopbackHost("127.0.0.1.nip.io:8766", 8766), false);
  assert.equal(loopbackHost("127.0.0.1", 8766), false);
  assert.equal(loopbackHost(undefined, 8766), false);
  assert.equal(loopbackOrigin(undefined), true);
  assert.equal(loopbackOrigin("http://localhost:3000"), true);
  assert.equal(loopbackOrigin("https://evil.example"), false);
  assert.equal(loopbackOrigin("null"), false);
});

test("arguments are checked before anything reaches the app", () => {
  assert.deepEqual(validateArguments("hannah_run_task", { text: " open notes ", mode: "guide" }), { ok: true, value: { text: " open notes ", mode: "guide" } });
  assert.equal(validateArguments("hannah_run_task", { text: "" }).ok, false);
  assert.equal(validateArguments("hannah_run_task", { text: "x", mode: "god" }).ok, false);
  assert.equal(validateArguments("hannah_run_task", { text: "x", bypass: true }).ok, false);
  assert.equal(validateArguments("hannah_act", { lines: ["click 1 2\npress enter"] }).ok, false);
  assert.equal(validateArguments("hannah_act", { lines: Array(41).fill("wait 1") }).ok, false);
  assert.equal(validateArguments("hannah_set_mode", {}).ok, false);
  assert.deepEqual(validateArguments("hannah_decide", { questions: [{ kind: "pick", question: "Which?", options: ["a", "b"] }] }).value, { questions: [{ kind: "pick", question: "Which?", options: ["a", "b"] }] });
  assert.equal(validateArguments("hannah_decide", { questions: [{ kind: "pick", question: "Which?" }] }).ok, false);
  assert.equal(validateArguments("hannah_nope", {}).ok, false);
  assert.equal(PILOT_MCP_TOOLS.length, 8);
});

test("observe returns the frame as an image block", () => {
  const result = toolResult("hannah_observe", { frame: { base64: "AAAA", mediaType: "image/jpeg", width: 10, height: 5, capturedAt: 3 }, app: "Notes", mode: "background", current: null });
  assert.deepEqual(result.content[0], { type: "image", data: "AAAA", mimeType: "image/jpeg" });
  assert.deepEqual(JSON.parse(result.content[1].text), { app: "Notes", mode: "background", current: null, frame: { width: 10, height: 5, capturedAt: 3 } });
});

test("off by default; turning it on makes a token stored for this user only", async () => {
  const dir = mkdtempSync(path.join(tmpdir(), "pilot-mcp-"));
  const storePath = path.join(dir, "pilot-mcp.json");
  const { bridge } = fakePage();
  const mcp = createPilotMcp({ storePath, bridge, defaultPort: 0 });
  assert.equal((await mcp.load()).state, "off");
  const on = await mcp.configure({ enabled: true });
  try {
    assert.equal(on.state, "listening");
    const stored = JSON.parse(readFileSync(storePath, "utf8"));
    assert.match(stored.token, /^[0-9a-f]{64}$/);
    assert.equal(stored.listeningPort, on.listeningPort);
    if (process.platform !== "win32") assert.equal(statSync(storePath).mode & 0o777, 0o600);
    const before = stored.token;
    await mcp.rotateToken();
    assert.notEqual(JSON.parse(readFileSync(storePath, "utf8")).token, before);
    await assert.rejects(mcp.configure({ port: 80 }), /1024/);
  } finally {
    const off = await mcp.configure({ enabled: false });
    assert.equal(off.state, "off");
  }
});

test("every request needs the token, a loopback Host and no foreign Origin", async () => {
  const { mcp, port, token } = await startServer();
  try {
    assert.equal((await post(port, { body: rpc(1, "ping") })).status, 401);
    const wrong = await post(port, { body: rpc(1, "ping"), token: "f".repeat(64) });
    assert.equal(wrong.status, 401);
    assert.equal(wrong.headers["www-authenticate"], "Bearer");
    assert.equal((await post(port, { body: rpc(1, "ping"), token, headers: { Host: `attacker.example:${port}` } })).status, 403);
    assert.equal((await post(port, { body: rpc(1, "ping"), token, headers: { Origin: "https://attacker.example" } })).status, 403);
    assert.equal((await post(port, { body: rpc(1, "ping"), token, path: "/other" })).status, 404);
    assert.equal((await post(port, { token, method: "GET" })).status, 405);
    assert.equal((await post(port, { body: rpc(1, "ping"), token, headers: { "Content-Type": "text/plain" } })).status, 415);
    const ok = await post(port, { body: rpc(1, "ping"), token });
    assert.equal(ok.status, 200);
    assert.deepEqual(ok.json, { jsonrpc: "2.0", id: 1, result: {} });
    // The old token stops working at once after a rotation.
    await mcp.rotateToken();
    assert.equal((await post(port, { body: rpc(2, "ping"), token })).status, 401);
    assert.equal((await post(port, { body: rpc(2, "ping"), token: mcp.token().token })).status, 200);
  } finally {
    await mcp.close();
  }
});

test("bodies over the limit, bad JSON and batches are refused", async () => {
  const { mcp, port, token } = await startServer({ limits: { bodyBytes: 1024 } });
  try {
    const big = await post(port, { token, raw: JSON.stringify(call(1, "hannah_run_task", { text: "x".repeat(4000) })) });
    assert.equal(big.status, 413);
    assert.equal((await post(port, { token, raw: "{not json" })).json.error.code, -32700);
    assert.equal((await post(port, { token, body: [rpc(1, "ping")] })).json.error.code, -32600);
    assert.equal((await post(port, { token, body: { jsonrpc: "2.0", method: "notifications/initialized" } })).status, 202);
    assert.equal((await post(port, { token, body: rpc(3, "resources/list") })).json.error.code, -32601);
    assert.equal((await post(port, { token, body: rpc(4, "ping"), headers: { "MCP-Protocol-Version": "1999-01-01" } })).status, 400);
  } finally {
    await mcp.close();
  }
});

test("initialize, tools/list and tools/call round trip through the app page", async () => {
  const handlers = {
    hannah_observe: async () => ({ frame: { base64: "QUJD", mediaType: "image/png", width: 4, height: 3, capturedAt: 9 }, app: "Notes", mode: "background", current: null }),
    hannah_tasks: async () => ({ runs: [run({ state: "done" })], current: null }),
    hannah_decide: async ({ questions }) => ({ answers: questions.map((question) => ({ kind: question.kind, answer: true, confidence: 0.9, via: "heuristic" })) }),
  };
  const { mcp, port, token, page } = await startServer({ handlers });
  try {
    const init = await post(port, { token, body: rpc(1, "initialize", { protocolVersion: "2025-03-26", capabilities: {}, clientInfo: { name: "test", version: "1" } }) });
    assert.equal(init.json.result.protocolVersion, "2025-03-26");
    assert.equal(init.json.result.serverInfo.name, "hannah-pilot");
    assert.deepEqual(init.json.result.capabilities, { tools: { listChanged: false } });
    const newest = await post(port, { token, body: rpc(2, "initialize", { protocolVersion: "2099-01-01" }) });
    assert.equal(newest.json.result.protocolVersion, "2025-06-18");
    const list = await post(port, { token, body: rpc(3, "tools/list") });
    assert.deepEqual(list.json.result.tools.map((tool) => tool.name), ["hannah_observe", "hannah_run_task", "hannah_task_status", "hannah_tasks", "hannah_act", "hannah_decide", "hannah_stop", "hannah_set_mode"]);
    const seen = await post(port, { token, body: call(4, "hannah_observe", {}) });
    assert.equal(seen.json.result.content[0].type, "image");
    assert.equal(seen.json.result.content[0].mimeType, "image/png");
    assert.equal(parsed(await post(port, { token, body: call(5, "hannah_tasks", {}) })).runs[0].state, "done");
    const decided = parsed(await post(port, { token, body: call(6, "hannah_decide", { questions: [{ kind: "done", goal: "Notes is open" }] }) }));
    assert.equal(decided.answers[0].answer, true);
    const unknown = await post(port, { token, body: call(7, "hannah_format_disk", {}) });
    assert.equal(unknown.json.error.code, -32602);
    const invalid = await post(port, { token, body: call(8, "hannah_run_task", { text: "" }) });
    assert.equal(invalid.json.result.isError, true);
    assert.equal(page.calls.some((item) => item.tool === "hannah_run_task"), false, "an invalid call never reaches the app");
  } finally {
    await mcp.close();
  }
});

test("acting calls are remote requests until their run ends", async () => {
  let state = "acting";
  const handlers = {
    hannah_run_task: async ({ text }) => ({ run: run({ request: text }) }),
    hannah_task_status: async () => ({ run: run({ state }) }),
    hannah_act: async () => ({ run: run({ id: "run-2", state: "done" }) }),
  };
  const { mcp, port, token, policy } = await startServer({ handlers });
  try {
    const started = parsed(await post(port, { token, body: call(1, "hannah_run_task", { text: "open notes" }) }));
    assert.equal(started.run.id, "run-1");
    assert.equal(policy.events[0][0], "begin");
    assert.match(policy.events[0][2], /MCP/);
    await new Promise((resolve) => setTimeout(resolve, 40));
    assert.equal(policy.events.filter(([kind]) => kind === "end").length, 0, "still remote while the run goes on");
    state = "done";
    await new Promise((resolve) => setTimeout(resolve, 60));
    assert.deepEqual(policy.events.filter(([kind]) => kind === "end").map(([, id]) => id), [policy.events[0][1]]);
    await post(port, { token, body: call(2, "hannah_act", { lines: ["press cmd+t"] }) });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(policy.events.filter(([kind]) => kind === "begin").length, 2);
    assert.equal(policy.events.filter(([kind]) => kind === "end").length, 2);
    // Reading never becomes a remote request.
    await post(port, { token, body: call(3, "hannah_task_status", { id: "run-1" }) });
    assert.equal(policy.events.filter(([kind]) => kind === "begin").length, 2);
  } finally {
    await mcp.close();
  }
});

test("no policy to mark the call remote means no acting", async () => {
  const policy = { beginRemoteRequest: async () => { throw new Error("policy unavailable"); }, endRemoteRequest: async () => ({}) };
  const { mcp, port, token, page } = await startServer({ policy, handlers: { hannah_act: async () => ({ run: run() }) } });
  try {
    const refused = await post(port, { token, body: call(1, "hannah_act", { lines: ["click 1 2"] }) });
    assert.equal(refused.json.result.isError, true);
    assert.match(refused.json.result.content[0].text, /won't act/);
    assert.equal(page.calls.some((item) => item.tool === "hannah_act"), false);
  } finally {
    await mcp.close();
  }
});

test("the mode can change only while Pilot is idle", async () => {
  let current = run({ state: "planning" });
  const handlers = { state: async () => ({ current }), hannah_set_mode: async ({ mode }) => ({ mode }) };
  const { mcp, port, token, page } = await startServer({ handlers });
  try {
    const refused = await post(port, { token, body: call(1, "hannah_set_mode", { mode: "drive" }) });
    assert.equal(refused.json.result.isError, true);
    assert.match(refused.json.result.content[0].text, /idle/);
    assert.equal(page.calls.some((item) => item.tool === "hannah_set_mode"), false);
    current = run({ state: "done" });
    assert.equal(parsed(await post(port, { token, body: call(2, "hannah_set_mode", { mode: "guide" }) })).mode, "guide");
  } finally {
    await mcp.close();
  }
});

test("the page not answering, not ready or erroring gives a clear tool error", async () => {
  const { mcp, port, token, page } = await startServer({ handlers: { hannah_tasks: "never", hannah_stop: async () => { throw new Error("HANNAH Pilot isn't available in this app right now."); } } });
  try {
    const failed = await post(port, { token, body: call(1, "hannah_stop", {}) });
    assert.match(failed.json.result.content[0].text, /isn't available/);
    page.bridge.setReady(false);
    const notReady = await post(port, { token, body: call(2, "hannah_tasks", {}) });
    assert.match(notReady.json.result.content[0].text, /open the HANNAH app window/);
  } finally {
    await mcp.close();
  }
});

test("a request that runs too long is answered with a timeout", async () => {
  const { mcp, port, token } = await startServer({ handlers: { hannah_tasks: "never" }, limits: { requestMs: 50 } });
  try {
    const slow = await post(port, { token, body: call(1, "hannah_tasks", {}) });
    assert.equal(slow.status, 200);
    assert.equal(slow.json.result.isError, true);
    assert.match(slow.json.result.content[0].text, /didn't finish/);
  } finally {
    await mcp.close();
  }
});

test("the page bridge times out and ignores unknown answers", async () => {
  const bridge = createPageBridge({ send: () => true });
  await assert.rejects(bridge.request("hannah_tasks", {}), /open the HANNAH app window/);
  bridge.setReady(true);
  await assert.rejects(bridge.request("hannah_tasks", {}, 20), /didn't answer within/);
  assert.deepEqual(bridge.respond({ id: "nope", ok: true }), { accepted: false });
  const closed = createPageBridge({ send: () => false });
  closed.setReady(true);
  await assert.rejects(closed.request("hannah_tasks", {}), /open the HANNAH app window/);
});

/** Run the stdio launcher against a config file, send lines, collect replies. */
function runLauncher(configPath, messages, { expect = messages.filter((message) => "id" in message).length } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [launcher], { env: { ...process.env, HANNAH_PILOT_MCP_CONFIG: configPath }, stdio: ["pipe", "pipe", "pipe"] });
    const replies = [];
    let buffer = "";
    let stderr = "";
    const timer = setTimeout(() => { child.kill(); reject(new Error(`launcher timed out: ${stderr}`)); }, 10_000);
    child.stderr.on("data", (chunk) => { stderr += chunk; });
    child.stdout.on("data", (chunk) => {
      buffer += chunk;
      let index;
      while ((index = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, index);
        buffer = buffer.slice(index + 1);
        if (line.trim()) replies.push(JSON.parse(line));
        if (replies.length >= expect) { clearTimeout(timer); child.stdin.end(); child.kill(); resolve({ replies, stderr }); }
      }
    });
    child.on("error", reject);
    for (const message of messages) child.stdin.write(`${JSON.stringify(message)}\n`);
  });
}

test("the stdio launcher relays to the app with the stored token", async () => {
  const seen = [];
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (chunk) => { body += chunk; });
    req.on("end", () => {
      seen.push({ auth: req.headers.authorization, host: req.headers.host, body: JSON.parse(body) });
      const message = JSON.parse(body);
      if (!("id" in message)) { res.writeHead(202).end(); return; }
      res.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify({ jsonrpc: "2.0", id: message.id, result: { echoed: message.method } }));
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;
  const dir = mkdtempSync(path.join(tmpdir(), "pilot-launch-"));
  const configPath = path.join(dir, "pilot-mcp.json");
  writeFileSync(configPath, JSON.stringify({ enabled: true, token: "a".repeat(64), listeningPort: port, port }));
  try {
    const { replies } = await runLauncher(configPath, [rpc(1, "initialize", { protocolVersion: "2025-06-18" }), { jsonrpc: "2.0", method: "notifications/initialized" }, rpc(2, "tools/list")]);
    assert.deepEqual(replies.map((reply) => reply.result.echoed), ["initialize", "tools/list"]);
    assert.equal(seen.length, 3);
    assert.equal(seen[0].auth, `Bearer ${"a".repeat(64)}`);
    assert.equal(seen[0].host, `127.0.0.1:${port}`);
  } finally {
    server.close();
  }
});

test("the stdio launcher says clearly when HANNAH isn't running or MCP is off", async () => {
  const dir = mkdtempSync(path.join(tmpdir(), "pilot-launch-"));
  const off = path.join(dir, "off.json");
  writeFileSync(off, JSON.stringify({ enabled: false, token: "a".repeat(64), port: 8766 }));
  const { replies } = await runLauncher(off, [rpc(1, "initialize", {})]);
  assert.equal(replies[0].error.code, -32000);
  assert.match(replies[0].error.message, /turned off/);
  const missing = path.join(dir, "missing.json");
  const gone = await runLauncher(missing, [rpc(1, "tools/list")]);
  assert.match(gone.replies[0].error.message, /Settings → Pilot → MCP/);
  // On but nothing listening: the app isn't running.
  const closed = http.createServer();
  await new Promise((resolve) => closed.listen(0, "127.0.0.1", resolve));
  const port = closed.address().port;
  await new Promise((resolve) => closed.close(resolve));
  const notRunning = path.join(dir, "down.json");
  writeFileSync(notRunning, JSON.stringify({ enabled: true, token: "a".repeat(64), listeningPort: port, port }));
  const down = await runLauncher(notRunning, [rpc(1, "ping")]);
  assert.match(down.replies[0].error.message, /isn't running/);
});

test("the stdio launcher drives the real server end to end", async () => {
  const { mcp, storePath } = await startServer({ handlers: { hannah_tasks: async () => ({ runs: [], current: null }) } });
  try {
    const { replies } = await runLauncher(storePath, [rpc(1, "initialize", { protocolVersion: "2025-06-18" }), call(2, "hannah_tasks", {})]);
    assert.equal(replies[0].result.serverInfo.name, "hannah-pilot");
    assert.deepEqual(JSON.parse(replies[1].result.content[0].text), { runs: [], current: null });
  } finally {
    await mcp.close();
  }
});
