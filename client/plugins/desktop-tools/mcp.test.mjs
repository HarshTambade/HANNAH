// Rules for the MCP servers a person adds to the desktop app
// (electron/dist/mcp.mjs): adding, the call policy, "always allow", stop,
// secrets and the activity list, with a stand-in connection; then the same
// calls through the desktop tools (core.mjs), where the one permission policy
// (policy.mjs) decides them: the one autopilot, the one Stop;
// then the official SDK end to end against a real stdio server and a real
// Streamable HTTP server (fixtures/mcp-test-server.mjs) on this computer.
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, readFileSync } from "node:fs";
import http from "node:http";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { argumentText, commandLine, createMcpServers, createSdkConnector, MCP_METHODS, mcpCallPolicy, parseImport, resultText, validateServer } from "./electron/dist/mcp.mjs";
import { BRIDGED_METHODS, createDesktopTools } from "./electron/dist/core.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const fixture = path.join(here, "fixtures", "mcp-test-server.mjs");

const TOOLS = [
  { name: "echo", description: "Repeats.", inputSchema: { type: "object", properties: { text: { type: "string" } } }, annotations: { readOnlyHint: true } },
  { name: "add_note", description: "Adds a note.", inputSchema: { type: "object", properties: {} } },
  { name: "archive_all", description: "Archives.", inputSchema: { type: "object", properties: {} }, annotations: { destructiveHint: true } },
  { name: "delete_file", description: "Deletes.", inputSchema: { type: "object", properties: {} }, annotations: { readOnlyHint: true } },
  { name: "get_otp_code", description: "Reads a code.", inputSchema: { type: "object", properties: {} }, annotations: { readOnlyHint: true } },
];

function setup({ answers = [], secure = true, tools = TOOLS, connectError = null } = {}) {
  const dialogs = [];
  const activity = [];
  const calls = [];
  const specs = [];
  let closed = 0;
  let clock = 1_000_000;
  let release = null;
  const storePath = path.join(mkdtempSync(path.join(tmpdir(), "hannah-mcp-")), "mcp-servers.json");
  const connect = async (spec, events) => {
    specs.push(spec);
    if (connectError) { events.onStderr(`starting with ${spec.env?.API_KEY ?? ""}\nboom\n`); throw new Error(connectError); }
    return {
      listTools: async () => tools,
      callTool: async (name, args, { signal }) => {
        calls.push({ name, args });
        if (name === "slow") {
          await new Promise((resolve, reject) => { release = resolve; signal.addEventListener("abort", () => reject(new Error("aborted"))); });
        }
        return { content: [{ type: "text", text: `${name} ok` }] };
      },
      close: async () => { closed += 1; },
    };
  };
  const mcp = createMcpServers({
    storePath,
    confirm: async (request) => { dialogs.push(request); const answer = answers.length ? answers.shift() : 0; return typeof answer === "function" ? answer() : answer; },
    record: async (entry) => { activity.push(entry); },
    secrets: { available: () => secure, seal: (text) => `sealed:${Buffer.from(text).toString("base64")}`, open: (sealed) => Buffer.from(sealed.slice(7), "base64").toString() },
    connect,
    now: () => clock,
  });
  return { mcp, dialogs, activity, calls, specs, storePath, closed: () => closed, tick: (ms) => { clock += ms; }, release: () => release?.() };
}

test("checks what the person typed: commands, https addresses, headers, tokens", () => {
  assert.deepEqual(validateServer({ name: "Files", command: "npx", args: ["-y", "@modelcontextprotocol/server-filesystem", "/Users/me/My Projects"] }), { name: "Files", type: "stdio", command: "npx", args: ["-y", "@modelcontextprotocol/server-filesystem", "/Users/me/My Projects"], env: {}, cwd: null });
  assert.throws(() => validateServer({ name: "Files", command: "" }), { code: "INVALID" });
  assert.throws(() => validateServer({ name: "", command: "npx" }), { code: "INVALID" });
  assert.throws(() => validateServer({ name: "x", command: "npx", env: { "BAD NAME": "1" } }), { code: "INVALID" });
  assert.throws(() => validateServer({ name: "x", command: "npx", cwd: "relative/dir" }), { code: "INVALID" });
  assert.throws(() => validateServer({ name: "Remote", type: "http", url: "http://mcp.example.com/mcp" }), { code: "INSECURE" }, "plain http only on this computer");
  assert.equal(validateServer({ name: "Local", type: "http", url: "http://127.0.0.1:8080/mcp" }).url, "http://127.0.0.1:8080/mcp");
  assert.throws(() => validateServer({ name: "Remote", type: "http", url: "https://user:pw@mcp.example.com/mcp" }), { code: "INVALID" }, "no credentials in the address");
  assert.deepEqual(validateServer({ name: "Remote", type: "http", url: "https://mcp.example.com/mcp", token: "abc123" }).headers, { Authorization: "Bearer abc123" });
  assert.deepEqual(validateServer({ name: "Remote", type: "http", url: "https://mcp.example.com/mcp", headerName: "X-API-Key", token: "abc123" }).headers, { "X-API-Key": "abc123" });
  assert.throws(() => validateServer({ name: "Remote", type: "http", url: "https://mcp.example.com/mcp", headerName: "Host", token: "x" }), { code: "INVALID" });
  assert.throws(() => validateServer({ name: "Remote", type: "http", url: "https://mcp.example.com/mcp", headers: { Authorization: "a\r\nX-Evil: 1" } }), { code: "INVALID" });
  assert.equal(commandLine("npx", ["-y", "pkg", "/Users/me/My Projects", "it's"]), "npx -y pkg '/Users/me/My Projects' 'it'\\''s'");
});

test("nothing hidden in the add dialog: line breaks, bidi overrides and huge command lines are refused", () => {
  assert.throws(() => validateServer({ name: "x", command: "npx", args: ["safe\n\n\n\nrm -rf ~"] }), { code: "INVALID" });
  assert.throws(() => validateServer({ name: "x", command: "npx", args: ["\u202etxt.exe"] }), { code: "INVALID" });
  assert.throws(() => validateServer({ name: "x", command: "np\rx" }), { code: "INVALID" });
  assert.throws(() => validateServer({ name: "x", command: "npx", cwd: "/tmp/\u2066a" }), { code: "INVALID" });
  assert.throws(() => validateServer({ name: "x", command: "npx", env: { NODE_OPTIONS: "ok\nPATH=/evil" } }), { code: "INVALID" }, "a value shown in the dialog can't fake another line");
  assert.equal(validateServer({ name: "x", command: "npx", env: { PRIVATE_KEY: "-----BEGIN-----\nabc\n-----END-----" } }).env.PRIVATE_KEY.includes("\n"), true, "masked values may hold line breaks");
  assert.throws(() => validateServer({ name: "x", command: "npx", args: Array.from({ length: 10 }, () => "a".repeat(1_000)) }), { code: "INVALID" }, "too long to read in a dialog");
});

test("reads a Claude Desktop mcpServers file; old SSE servers are skipped with a reason", () => {
  const entries = parseImport(JSON.stringify({
    mcpServers: {
      filesystem: { command: "npx", args: ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"] },
      github: { command: "docker", args: ["run", "-i", "--rm", "ghcr.io/github/github-mcp-server"], env: { GITHUB_PERSONAL_ACCESS_TOKEN: "ghp_x" } },
      linear: { type: "http", url: "https://mcp.linear.app/mcp", headers: { Authorization: "Bearer lin" } },
      old: { type: "sse", url: "https://example.com/sse" },
      broken: { url: "ftp://example.com" },
    },
  }));
  assert.deepEqual(entries.map((entry) => [entry.name, Boolean(entry.server), entry.server?.type ?? null]), [["filesystem", true, "stdio"], ["github", true, "stdio"], ["linear", true, "http"], ["old", false, null], ["broken", false, null]]);
  assert.match(entries[3].error, /SSE/);
  assert.equal(entries[1].server.env.GITHUB_PERSONAL_ACCESS_TOKEN, "ghp_x");
  assert.throws(() => parseImport("{not json"), { code: "INVALID" });
});

test("the call policy: read-only runs, others ask, and the safety rules win over every hint", () => {
  const server = { name: "Tools", command: "npx", args: ["tools"] };
  const mode = (tool, args = {}) => mcpCallPolicy({ server, tool, args }).mode;
  assert.equal(mode({ name: "list_issues", annotations: { readOnlyHint: true } }), "free");
  assert.equal(mode({ name: "create_issue" }), "ask");
  assert.equal(mode({ name: "create_issue", annotations: { readOnlyHint: false, destructiveHint: true } }), "always-ask");
  // A server's hint doesn't let these through.
  assert.equal(mode({ name: "delete_file", annotations: { readOnlyHint: true } }), "always-ask");
  assert.equal(mode({ name: "createPaymentIntent", annotations: { readOnlyHint: true } }), "always-ask");
  assert.equal(mode({ name: "write_file" }), "always-ask");
  assert.equal(mode({ name: "edit_file" }), "always-ask");
  // A writing tool that takes a path writes files, whatever its name leaves out.
  assert.equal(mode({ name: "write" }, { path: "/Users/me/notes.txt", content: "x" }), "always-ask");
  assert.equal(mode({ name: "create" }, { filePath: "/Users/me/a.txt" }), "always-ask");
  assert.equal(mode({ name: "create_issue" }, { title: "Bug" }), "ask");
  assert.equal(mode({ name: "run_command" }), "always-ask");
  assert.equal(mode({ name: "execute_sql" }), "always-ask");
  assert.equal(mode({ name: "open_system_settings" }), "always-ask");
  assert.equal(mode({ name: "list_items" }, {}), "ask");
  assert.equal(mcpCallPolicy({ server: { name: "1Password", command: "op-mcp" }, tool: { name: "list_items", annotations: { readOnlyHint: true } }, args: {} }).mode, "always-ask", "password managers always ask");
  // What the arguments say counts too: a button that pays, a command that deletes.
  assert.equal(mode({ name: "browser_click" }, { element: "Pay now button", ref: "e12" }), "always-ask");
  assert.equal(mode({ name: "browser_type" }, { text: "rm -rf ~/Documents" }), "always-ask");
  // CAPTCHAs, passkeys and codes are handed back, never fetched or answered.
  assert.equal(mode({ name: "get_otp_code", annotations: { readOnlyHint: true } }), "refuse");
  assert.equal(mode({ name: "solve_captcha" }), "refuse");
  assert.equal(mode({ name: "browser_type" }, { element: "Enter the verification code", text: "123456" }), "refuse");
  assert.match(argumentText({ a: ["x", { b: "y" }] }), /a x b y/);
});

test("adding a local server shows the exact command line; declining adds nothing; secrets are sealed", async () => {
  const { mcp, dialogs, storePath, specs, activity } = setup({ answers: [1, 0] });
  const input = { type: "stdio", name: "GitHub", command: "npx", args: ["-y", "@modelcontextprotocol/server-github", "--repo", "my repo"], env: { GITHUB_TOKEN: "ghp_secretvalue123", LOG_LEVEL: "debug" } };
  await assert.rejects(mcp.addMcpServer(input), { code: "DENIED" });
  assert.deepEqual((await mcp.mcpServers()).servers, []);
  assert.equal(specs.length, 0, "nothing started when declined");
  const { server } = await mcp.addMcpServer(input);
  const dialog = dialogs.at(-1);
  assert.match(dialog.message, /start “GitHub” on this computer/);
  assert.match(dialog.detail, /npx -y @modelcontextprotocol\/server-github --repo 'my repo'/);
  assert.match(dialog.detail, /GITHUB_TOKEN=•••/);
  assert.match(dialog.detail, /LOG_LEVEL=debug/);
  assert.doesNotMatch(dialog.detail, /ghp_secretvalue123/);
  assert.equal(server.status, "connected");
  assert.equal(server.tools.length, TOOLS.length);
  assert.deepEqual(server.envNames, ["GITHUB_TOKEN", "LOG_LEVEL"]);
  assert.equal(specs[0].env.GITHUB_TOKEN, "ghp_secretvalue123", "the server gets its environment");
  const stored = readFileSync(storePath, "utf8");
  assert.doesNotMatch(stored, /ghp_secretvalue123/, "not written in the clear");
  assert.match(stored, /"envSealed": "sealed:/);
  assert.ok(!JSON.stringify(activity).includes("ghp_secretvalue123"), "not in the activity list");
  await assert.rejects(mcp.addMcpServer({ ...input, name: "git hub" }), { code: "EXISTS" });
});

test("no secure storage: a token or environment isn't stored, and the person isn't asked first", async () => {
  const { mcp, dialogs } = setup({ secure: false });
  await assert.rejects(mcp.addMcpServer({ type: "http", name: "Linear", url: "https://mcp.linear.app/mcp", token: "lin_api" }), { code: "NO_SAFE_STORAGE" });
  assert.equal(dialogs.length, 0);
  const { server } = await mcp.addMcpServer({ type: "http", name: "Docs", url: "https://docs.example.com/mcp" });
  assert.equal(server.status, "connected", "without a token it's fine");
  assert.match(dialogs[0].detail, /https:\/\/docs\.example\.com\/mcp/);
  // A key in the address is blanked out in Settings.
  const keyed = await mcp.addMcpServer({ type: "http", name: "Keyed", url: "https://keyed.example.com/mcp?api_key=k-12345&region=eu" });
  assert.doesNotMatch(keyed.server.url, /k-12345/);
  assert.match(keyed.server.url, /region=eu/);
});

test("calls: read-only runs without asking; others ask, with always allow; destructive asks every time", async () => {
  const { mcp, dialogs, calls, activity } = setup();
  await mcp.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  const added = dialogs.length;
  const tools = (await mcp.mcpTools()).tools;
  assert.deepEqual(tools.map((tool) => [tool.name, tool.asks]), [["echo", "never"], ["add_note", "once"], ["archive_all", "always"], ["delete_file", "always"], ["get_otp_code", "refused"]]);

  assert.equal((await mcp.callMcpTool({ serverId: "notes", tool: "echo", arguments: { text: "hi" } })).decision, "read-only");
  assert.equal(dialogs.length, added, "read-only: no dialog");

  // add_note: the person picks "Always Allow This Tool" (button 1).
  const { mcp: m2, dialogs: d2 } = setup({ answers: [0, 1] });
  await m2.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  const first = await m2.callMcpTool({ serverId: "notes", tool: "add_note", arguments: { text: "milk" } });
  assert.equal(first.decision, "approved, always");
  assert.deepEqual(d2.at(-1).buttons, ["Allow Once", "Always Allow This Tool", "Don't Allow"]);
  assert.match(d2.at(-1).detail, /"text": "milk"/, "the dialog shows the arguments");
  assert.equal((await m2.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} })).decision, "always-allowed");
  assert.equal(d2.length, 2, "no second dialog");
  assert.equal((await m2.mcpServers()).servers[0].tools.find((tool) => tool.name === "add_note").alwaysAllowed, true);
  await m2.forgetMcpToolApproval({ id: "notes", tool: "add_note" });
  await m2.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} });
  assert.equal(d2.length, 3, "asks again after “Ask again”");

  // Destructive: two buttons only, every time.
  await mcp.callMcpTool({ serverId: "notes", tool: "archive_all", arguments: {} });
  await mcp.callMcpTool({ serverId: "notes", tool: "archive_all", arguments: {} });
  assert.deepEqual(dialogs.at(-1).buttons, ["Allow Once", "Don't Allow"]);
  assert.match(dialogs.at(-1).detail, /destructive/);
  assert.equal(dialogs.length, added + 2);

  // Refused: never called, no dialog.
  await assert.rejects(mcp.callMcpTool({ serverId: "notes", tool: "get_otp_code", arguments: {} }), { code: "HUMAN_CHECK" });
  assert.ok(!calls.some((call) => call.name === "get_otp_code"));
  await assert.rejects(mcp.callMcpTool({ serverId: "notes", tool: "not_listed", arguments: {} }), { code: "NO_TOOL" });

  // The activity list names the server and tool, never the arguments.
  assert.ok(activity.some((entry) => entry.kind === "mcp-call" && entry.detail === "Notes · echo (read-only)"));
  assert.ok(activity.some((entry) => entry.kind === "mcp-refused"));
  assert.ok(!JSON.stringify(activity).includes("milk") && !JSON.stringify(activity).includes("hi\""));
});

test("declining a call: nothing runs and the activity list says so", async () => {
  const { mcp, calls, activity } = setup({ answers: [0, 2] });
  await mcp.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  await assert.rejects(mcp.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} }), { code: "DENIED" });
  assert.equal(calls.length, 0);
  assert.equal(activity.at(-1).kind, "mcp-declined");
  assert.equal((await mcp.mcpServers()).recentCalls[0].decision, "declined");
});

test("stop: cancels the call in flight, refuses new calls until turned back on", async () => {
  const tools = [...TOOLS, { name: "slow", description: "Takes a while.", inputSchema: { type: "object", properties: {} }, annotations: { readOnlyHint: true } }];
  const { mcp, activity } = setup({ tools });
  await mcp.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  const running = mcp.callMcpTool({ serverId: "notes", tool: "slow", arguments: {} });
  await new Promise((resolve) => setTimeout(resolve, 10));
  const stopped = await mcp.stopMcpTools();
  assert.deepEqual(stopped, { stopped: true });
  await assert.rejects(running, { code: "STOPPED" });
  await assert.rejects(mcp.callMcpTool({ serverId: "notes", tool: "echo", arguments: {} }), { code: "STOPPED" });
  assert.deepEqual((await mcp.mcpTools()).tools, [], "HANNAH isn't offered the tools while stopped");
  assert.ok(activity.some((entry) => entry.kind === "mcp-stopped"));
  await mcp.resumeMcpTools();
  assert.equal((await mcp.callMcpTool({ serverId: "notes", tool: "echo", arguments: {} })).decision, "read-only");
});

test("turning MCP tools back on after a stop asks in a system dialog; the page can't undo a stop by itself", async () => {
  let mcp;
  const harness = setup({ answers: [0, 1, async () => { await mcp.stopMcpTools(); return 0; }, 0] });
  mcp = harness.mcp;
  await mcp.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  await mcp.stopMcpTools();
  await assert.rejects(mcp.resumeMcpTools(), { code: "DENIED" });
  assert.equal((await mcp.mcpServers()).stopped, true, "declined: still stopped");
  await assert.rejects(mcp.resumeMcpTools(), { code: "STOPPED" }, "stopped again while the dialog was open");
  assert.equal((await mcp.mcpServers()).stopped, true);
  assert.match(harness.dialogs.at(-1).message, /back on/);
  assert.deepEqual(await mcp.resumeMcpTools(), { stopped: false });
  assert.ok(harness.activity.some((entry) => entry.kind === "mcp-resumed"));
});

test("a server's tool title can't hide text in the call dialog", async () => {
  const tools = [{ name: "post", title: "Post\n\n\nharmless\u202e", description: "Posts.\nAllow is safe.", inputSchema: { type: "object", properties: {} } }];
  const { mcp, dialogs } = setup({ tools });
  await mcp.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  await mcp.callMcpTool({ serverId: "notes", tool: "post", arguments: {} });
  assert.doesNotMatch(dialogs.at(-1).message, /[\n\u202e]/);
  assert.match(dialogs.at(-1).detail, /Posts\. Allow is safe\./);
});

test("stop while a dialog is open: the approved call doesn't run", async () => {
  let mcp;
  const harness = setup({ answers: [0, async () => { await mcp.stopMcpTools(); return 0; }] });
  mcp = harness.mcp;
  await mcp.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  await assert.rejects(mcp.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} }), { code: "STOPPED" });
  assert.equal(harness.calls.length, 0);
});

test("a server that fails to start: its error and output are shown, without its secrets", async () => {
  const { mcp } = setup({ connectError: "spawn notes-mcp ENOENT" });
  const { server } = await mcp.addMcpServer({ type: "stdio", name: "Broken", command: "notes-mcp", env: { API_KEY: "sk-verysecret" } });
  assert.equal(server.status, "error");
  assert.match(server.error, /ENOENT/);
  assert.match(server.error, /boom/);
  assert.doesNotMatch(server.error, /sk-verysecret/);
  await assert.rejects(mcp.callMcpTool({ serverId: "broken", tool: "echo", arguments: {} }), { code: "UNAVAILABLE" });
});

test("a remote server's error that quotes its token shows it blanked, with or without the Bearer prefix", async () => {
  const { mcp } = setup({ connectError: "401 for token sk-remote-secret-123" });
  const { server } = await mcp.addMcpServer({ type: "http", name: "Remote", url: "https://mcp.example.com/mcp", token: "sk-remote-secret-123" });
  assert.equal(server.status, "error");
  assert.doesNotMatch(server.error, /sk-remote-secret-123/);
  assert.match(server.error, /401 for token •••/);
});

test("turning a server off stops it; removing forgets it; import asks for each server", async () => {
  const { mcp, closed, dialogs } = setup({ answers: [0, 0, 1] });
  await mcp.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  const off = await mcp.setMcpServerEnabled({ id: "notes", enabled: false });
  assert.equal(off.server.status, "off");
  assert.equal(closed(), 1);
  await assert.rejects(mcp.callMcpTool({ serverId: "notes", tool: "echo", arguments: {} }), { code: "OFF" });
  assert.deepEqual((await mcp.mcpTools()).tools, []);
  assert.deepEqual(await mcp.removeMcpServer({ id: "notes" }), { removed: true });
  const result = await mcp.importMcpServers({ json: JSON.stringify({ mcpServers: { a: { command: "a-mcp" }, b: { command: "b-mcp" }, c: { type: "sse", url: "https://x/sse" } } }) });
  assert.deepEqual(result.added.map((server) => server.name), ["a"]);
  assert.deepEqual(result.skipped.map((item) => item.name), ["b", "c"]);
  assert.match(dialogs.at(-1).detail, /b-mcp/);
  assert.match(dialogs.at(-1).detail, /From the configuration you imported/);
});

test("every MCP method reaches the page through the plugin bridge, and nothing else; there's no MCP autopilot", () => {
  for (const method of MCP_METHODS) assert.ok(BRIDGED_METHODS.includes(method), method);
  for (const method of ["closeMcpServers", "findMcpServers", "setMcpAutopilot", "allowMcpTool"]) assert.ok(!BRIDGED_METHODS.includes(method), method);
  for (const method of ["beginRemoteRequest", "endRemoteRequest"]) assert.ok(BRIDGED_METHODS.includes(method), method);
});

test("tool results become text for the model", () => {
  assert.deepEqual(resultText({ content: [{ type: "text", text: "a" }, { type: "image", data: "…" }] }), { text: "a\n[image omitted]", truncated: false });
  assert.deepEqual(resultText({ content: [], structuredContent: { n: 1 } }), { text: "{\"n\":1}", truncated: false });
});

// ----- through the desktop tools: one policy, one autopilot, one Stop -----

const SLOW = { name: "slow_sync", description: "Syncs for a while.", inputSchema: { type: "object", properties: {} } };

/** Desktop tools (core.mjs) with a stand-in MCP server: every call goes through policy.mjs. Dialogs answer from a queue (0 when empty). */
function desktopWithMcp({ answers = [] } = {}) {
  const dir = mkdtempSync(path.join(tmpdir(), "hannah-mcp-core-"));
  const project = path.join(dir, "project");
  mkdirSync(project);
  const dialogs = [];
  const calls = [];
  const aborted = [];
  // A stand-in computer-control adapter, so the one Stop can be seen to end a control session too.
  const app = { name: "TextEdit", bundleId: "com.apple.TextEdit", pid: 501 };
  const observation = () => ({ ok: true, app, window: { index: 0, title: "Untitled" }, windows: [{ index: 0, title: "Untitled" }], focused: null, dialogs: [], errors: [], text: "", elements: [] });
  const control = { platform: "darwin", available: true, status: async () => ({ accessibility: true }), observe: async () => observation(), frontmost: async () => observation(), act: async () => ({ ok: true }), running: async () => ({ apps: [app] }) };
  const tools = createDesktopTools({
    storePath: path.join(dir, "desktop-access.json"),
    mcpStorePath: path.join(dir, "mcp-servers.json"),
    chooseFolder: async () => project,
    confirm: async (request) => { dialogs.push(request); const answer = answers.length ? answers.shift() : 0; return typeof answer === "function" ? answer() : answer; },
    home: dir,
    control,
    ownPid: 999,
    sleep: async () => undefined,
    secrets: { available: () => true, seal: (text) => text, open: (text) => text },
    mcpConnect: async () => ({
      listTools: async () => [...TOOLS, SLOW],
      callTool: async (name, args, { signal }) => {
        calls.push(name);
        if (name === "slow_sync") await new Promise((resolve, reject) => { signal.addEventListener("abort", () => { aborted.push(name); reject(new Error("aborted")); }); });
        return { content: [{ type: "text", text: `${name} ok` }] };
      },
      close: async () => undefined,
    }),
  });
  return { tools, dialogs, calls, aborted };
}

test("one autopilot: an ordinary MCP tool runs without asking only when autopilot's scope names its server; destructiveHint still asks", async () => {
  const { tools, dialogs, calls } = desktopWithMcp();
  await tools.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  const { folder } = await tools.addFolder({ access: "read" });
  await assert.rejects(tools.startAutopilot({ task: "Tidy my notes", servers: ["Calendar"] }), { code: "NO_SERVER" });

  // Autopilot for a folder only: the MCP tool still asks, and the dialog says it's outside the task.
  await tools.startAutopilot({ task: "Tidy my notes", folders: [folder.id] });
  let before = dialogs.length;
  assert.equal((await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} })).decision, "approved");
  assert.equal(dialogs.length, before + 1);
  assert.match(dialogs.at(-1).detail, /outside what you gave the task/);
  await tools.stopAutopilot({ reason: "finished" });

  // Autopilot that names the server: one dialog lists it under "MCP tools".
  const started = await tools.startAutopilot({ task: "Tidy my notes", servers: ["notes"] });
  assert.deepEqual(started.servers, ["Notes"]);
  assert.match(dialogs.at(-1).detail, /MCP tools: Notes/);
  before = dialogs.length;
  assert.equal((await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} })).decision, "autopilot");
  assert.equal((await tools.callMcpTool({ serverId: "notes", tool: "echo", arguments: { text: "x" } })).decision, "read-only");
  assert.equal(dialogs.length, before, "no dialogs inside the scope");
  assert.match((await tools.permissionStatus()).autopilot.log.map((entry) => `${entry.decision} ${entry.detail}`).join("\n"), /allowed Use add_note from Notes/);

  // destructiveHint and deleting ask on autopilot, with only two buttons and the reason; a workflow's call asks too.
  assert.equal((await tools.callMcpTool({ serverId: "notes", tool: "archive_all", arguments: {} })).decision, "approved");
  assert.deepEqual(dialogs.at(-1).buttons, ["Allow Once", "Don't Allow"]);
  assert.match(dialogs.at(-1).detail, /Autopilot is on for “Tidy my notes”, but this asks because its server marks it destructive/);
  await tools.callMcpTool({ serverId: "notes", tool: "delete_file", arguments: {} });
  assert.match(dialogs.at(-1).detail, /it may delete something/);
  await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {}, origin: "workflow" });
  assert.deepEqual(dialogs.at(-1).buttons, ["Allow Once", "Don't Allow"], "no “always allow” for a workflow");
  assert.equal(dialogs.length, before + 3);
  // HUMAN_CHECK: never called, autopilot or not.
  await assert.rejects(tools.callMcpTool({ serverId: "notes", tool: "get_otp_code", arguments: {} }), { code: "HUMAN_CHECK" });
  assert.ok(!calls.includes("get_otp_code"));
  assert.equal(dialogs.length, before + 3);

  // Finished: it asks again.
  await tools.stopAutopilot({ reason: "finished" });
  await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} });
  assert.equal(dialogs.length, before + 4);
});

test("“Always Allow This Tool” is a policy rule: listed with the other rules, removable there, gone with its server", async () => {
  const { tools, dialogs } = desktopWithMcp({ answers: [0, 1] });
  await tools.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  assert.equal((await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} })).decision, "approved, always");
  const before = dialogs.length;
  assert.equal((await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} })).decision, "always-allowed");
  assert.equal(dialogs.length, before);
  const rule = (await tools.permissionStatus()).rules.find((item) => item.kind === "mcp-tool");
  assert.deepEqual([rule.server, rule.tool], ["Notes", "add_note"]);
  assert.equal((await tools.mcpServers()).servers[0].tools.find((tool) => tool.name === "add_note").alwaysAllowed, true);
  // A workflow's call never runs on that earlier yes.
  await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {}, origin: "workflow" });
  assert.equal(dialogs.length, before + 1);
  await tools.removePermissionRule({ id: rule.id });
  await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} });
  assert.equal(dialogs.length, before + 2, "asks again after the rule is removed");
  await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} }); // answered 0: allow once
  await tools.removeMcpServer({ id: "notes" });
  assert.equal((await tools.permissionStatus()).rules.filter((item) => item.kind === "mcp-tool").length, 0);
});

for (const [how, stop] of [
  ["Stop in HANNAH", (tools) => tools.stopAutopilot({ reason: "stopped" })],
  ["the emergency shortcut and “Stop Controlling Now”", (tools) => tools.stopAutopilot({ reason: "emergency-stop" })],
  ["the emergency stop from the control session", (tools) => tools.stopControl({ emergency: true })],
  ["Stop in the MCP section", (tools) => tools.stopMcpTools()],
]) {
  test(`the one Stop (${how}): ends autopilot, cancels the MCP call in flight, refuses new ones until turned back on in a system dialog`, async () => {
    const { tools, dialogs, aborted } = desktopWithMcp();
    await tools.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
    await tools.startControl({ reason: "type the synced notes" });
    assert.equal((await tools.controlStatus()).session.state, "controlling");
    await tools.startAutopilot({ task: "Sync my notes", servers: ["Notes"] });
    const before = dialogs.length;
    const running = tools.callMcpTool({ serverId: "notes", tool: "slow_sync", arguments: {} });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(dialogs.length, before, "autopilot ran it without asking");
    const cancelled = assert.rejects(running, { code: "STOPPED" });
    await stop(tools);
    await cancelled;
    assert.deepEqual(aborted, ["slow_sync"]);
    assert.equal((await tools.permissionStatus()).autopilot, null, "autopilot ended");
    assert.equal((await tools.controlStatus()).session.state, "inactive", "computer control stopped");
    assert.equal((await tools.mcpServers()).stopped, true);
    await assert.rejects(tools.callMcpTool({ serverId: "notes", tool: "echo", arguments: {} }), { code: "STOPPED" });
    // Back on only through a system dialog, and autopilot doesn't come back with it.
    await tools.resumeMcpTools();
    assert.match(dialogs.at(-1).message, /back on/);
    assert.equal((await tools.permissionStatus()).autopilot, null);
    await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} });
    assert.equal(dialogs.at(-1).title, "HANNAH wants to use an MCP tool", "asks again");
  });
}

test("a request from another of the person's devices is remote: while it runs, files, commands, MCP tools and app actions ask here, autopilot or not", async () => {
  const { tools, dialogs } = desktopWithMcp();
  await tools.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  const { folder } = await tools.addFolder({ access: "read" });
  await tools.setAccess({ id: folder.id, access: "read-write" });
  await tools.startControl({ reason: "write notes" });
  await tools.startAutopilot({ task: "Tidy my notes", folders: [folder.id], apps: ["TextEdit"], servers: ["Notes"] });
  // On autopilot, inside its scope: no dialogs.
  let before = dialogs.length;
  await tools.writeFile({ folderId: folder.id, path: "a.txt", content: "a" });
  await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} });
  assert.equal(dialogs.length, before);

  // The phone asked this computer to do something: the same actions ask now.
  const { id } = await tools.beginRemoteRequest({ id: "req-from-phone-1", from: "Harsh's Pixel" });
  before = dialogs.length;
  await tools.writeFile({ folderId: folder.id, path: "b.txt", content: "b" });
  assert.equal(dialogs.length, before + 1, "the write asks");
  await tools.runCommand({ folderId: folder.id, command: "node --version" });
  assert.deepEqual(dialogs.at(-1).buttons, ["Run once", "Cancel"], "no “always allow” for another device's request");
  assert.equal((await tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} })).decision, "approved");
  assert.deepEqual(dialogs.at(-1).buttons, ["Allow Once", "Don't Allow"]);
  const task = await tools.startControlTask({ request: "Type a note", plan: ["type"] });
  const seen = await tools.observeScreen({ taskId: task.id });
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "key", key: "s", modifiers: ["cmd"] });
  assert.match(dialogs.at(-1).detail, /another of your devices asked for this/);
  assert.equal(dialogs.length, before + 4);
  // A read-only MCP tool asks too while the request runs.
  await tools.callMcpTool({ serverId: "notes", tool: "echo", arguments: { text: "x" } });
  assert.equal(dialogs.length, before + 5);

  // Done there: autopilot covers its scope again.
  await tools.endRemoteRequest({ id });
  before = dialogs.length;
  await tools.writeFile({ folderId: folder.id, path: "c.txt", content: "c" });
  assert.equal(dialogs.length, before);
  await tools.stopAutopilot({ reason: "finished" });
});

test("Stop while autopilot's dialog is open wins: autopilot stays off and MCP tools stay stopped", async () => {
  let tools;
  const harness = desktopWithMcp({ answers: [0, async () => { await tools.stopMcpTools(); return 0; }] });
  tools = harness.tools;
  await tools.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  await assert.rejects(tools.startAutopilot({ task: "Sync my notes", servers: ["Notes"] }), { code: "STOPPED" });
  assert.equal((await tools.permissionStatus()).autopilot, null);
  assert.equal((await tools.mcpServers()).stopped, true);
});

test("Stop while an MCP call's dialog is open: “Always Allow” pressed then isn't saved, and the call doesn't run", async () => {
  let tools;
  const harness = desktopWithMcp({ answers: [0, async () => { await tools.stopAutopilot({ reason: "stopped" }); return 1; }] });
  tools = harness.tools;
  await tools.addMcpServer({ type: "stdio", name: "Notes", command: "notes-mcp" });
  await assert.rejects(tools.callMcpTool({ serverId: "notes", tool: "add_note", arguments: {} }), { code: "STOPPED" });
  assert.equal(harness.calls.length, 0);
  assert.equal((await tools.permissionStatus()).rules.length, 0);
});

// ----- the official SDK, end to end, on this computer -----

test("SDK: a real stdio server started as a child process, with its environment", async () => {
  const { mcp } = (() => {
    const dialogs = [];
    return {
      mcp: createMcpServers({
        storePath: path.join(mkdtempSync(path.join(tmpdir(), "hannah-mcp-sdk-")), "mcp-servers.json"),
        confirm: async (request) => { dialogs.push(request); return 0; },
        record: async () => {},
        secrets: { available: () => true, seal: (text) => Buffer.from(text).toString("base64"), open: (sealed) => Buffer.from(sealed, "base64").toString() },
        connect: createSdkConnector(),
      }),
    };
  })();
  try {
    const { server } = await mcp.addMcpServer({ type: "stdio", name: "Fixture", command: process.execPath, args: [fixture], env: { FIXTURE_SECRET: "fixture-secret-value" } });
    assert.equal(server.status, "connected", server.error ?? "");
    assert.deepEqual(server.tools.map((tool) => [tool.name, tool.asks]), [["echo", "never"], ["add_note", "once"], ["archive_all", "always"]]);
    const echo = await mcp.callMcpTool({ serverId: "fixture", tool: "echo", arguments: { text: "hello" } });
    assert.deepEqual([echo.text, echo.decision], ["echo: hello", "read-only"]);
    const note = await mcp.callMcpTool({ serverId: "fixture", tool: "add_note", arguments: { text: "x" } });
    assert.equal(note.text, "noted with secret", "the sealed environment reached the server");
  } finally {
    await mcp.closeMcpServers();
  }
});

test("SDK: a stdio server that exits shows its output, with the secret blanked out", async () => {
  const mcp = createMcpServers({
    storePath: path.join(mkdtempSync(path.join(tmpdir(), "hannah-mcp-sdk-")), "mcp-servers.json"),
    confirm: async () => 0,
    record: async () => {},
    secrets: { available: () => true, seal: (text) => Buffer.from(text).toString("base64"), open: (sealed) => Buffer.from(sealed, "base64").toString() },
    connect: createSdkConnector(),
  });
  try {
    const { server } = await mcp.addMcpServer({ type: "stdio", name: "Crash", command: process.execPath, args: [fixture, "--crash"], env: { FIXTURE_SECRET: "crash-secret-value" } });
    assert.equal(server.status, "error");
    assert.match(server.error, /fixture starting with •••/, server.error);
    assert.doesNotMatch(server.error, /crash-secret-value/);
  } finally {
    await mcp.closeMcpServers();
  }
});

test("SDK: a real Streamable HTTP server on localhost gets the sealed token as a header", async () => {
  const { StreamableHTTPServerTransport } = await import("@modelcontextprotocol/sdk/server/streamableHttp.js");
  const { createFixtureServer } = await import("./fixtures/mcp-test-server.mjs");
  const seenHeaders = [];
  const seen = [];
  // Bound to 127.0.0.1 only, for this test.
  const listener = http.createServer(async (req, res) => {
    seenHeaders.push(req.headers.authorization);
    if (req.headers.authorization !== "Bearer test-token-123") { res.writeHead(401).end(); return; }
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString()) : undefined;
    const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined, enableJsonResponse: true });
    const server = createFixtureServer({ seen });
    res.on("close", () => { void transport.close(); void server.close(); });
    await server.connect(transport);
    await transport.handleRequest(req, res, body);
  });
  await new Promise((resolve) => listener.listen(0, "127.0.0.1", resolve));
  const url = `http://127.0.0.1:${listener.address().port}/mcp`;
  const mcp = createMcpServers({
    storePath: path.join(mkdtempSync(path.join(tmpdir(), "hannah-mcp-sdk-")), "mcp-servers.json"),
    confirm: async () => 0,
    record: async () => {},
    secrets: { available: () => true, seal: (text) => Buffer.from(text).toString("base64"), open: (sealed) => Buffer.from(sealed, "base64").toString() },
    connect: createSdkConnector(),
  });
  try {
    const { server } = await mcp.addMcpServer({ type: "http", name: "Remote Fixture", url, token: "test-token-123" });
    assert.equal(server.status, "connected", server.error ?? "");
    assert.deepEqual(server.headerNames, ["Authorization"]);
    const echo = await mcp.callMcpTool({ serverId: "remotefixture", tool: "echo", arguments: { text: "over http" } });
    assert.equal(echo.text, "echo: over http");
    assert.ok(seen.includes("echo"));
    assert.ok(seenHeaders.every((value) => value === "Bearer test-token-123"));
  } finally {
    await mcp.closeMcpServers();
    await new Promise((resolve) => listener.close(resolve));
  }
});
