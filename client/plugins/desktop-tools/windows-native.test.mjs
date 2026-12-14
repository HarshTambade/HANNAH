// The native Windows control helper (client/native/windows-control-go, hannah-control.exe) as the
// app runs it: `serve`, started on the first request and kept running (createServeClient in
// electron/dist/control.mjs), with the PowerShell helper as the fallback. A small Node script
// (fixtures/fake-windows-helper.mjs) speaks the helper's JSON-lines protocol, so this runs anywhere;
// the real helper's commands are tested in Go (client/native/windows-control-go/*_test.go) and
// against Notepad on CI's Windows runner (scripts/windows-control-check.mjs).
import assert from "node:assert/strict";
import { spawn as nodeSpawn } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createPlatformAdapter, createServeClient, createWindowsAdapter, WINDOWS_NATIVE_HELPER } from "./electron/dist/control.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const clientRoot = path.resolve(here, "..", "..");
const FAKE = path.join(here, "fixtures", "fake-windows-helper.mjs");
const PS1 = "C:\\Program Files\\HANNAH\\resources\\windows-control\\hannah_uia_control.ps1";
const EXE = "C:\\Program Files\\HANNAH\\resources\\windows-control\\hannah-control.exe";

/** Runs the fake helper in place of hannah-control.exe and remembers each start. */
function fakeSpawner({ missing = false, throws = false } = {}) {
  const spawned = [];
  const spawn = (file, args, options) => {
    if (throws) throw Object.assign(new Error("spawn EACCES"), { code: "EACCES" });
    const child = missing ? nodeSpawn(path.join(here, "fixtures", "no-such-helper.exe"), args, options) : nodeSpawn(process.execPath, [FAKE, ...args], options);
    spawned.push({ file, args, options, child });
    return child;
  };
  return { spawn, spawned };
}

/** The PowerShell helper, faked: one call per request. */
function fakePowerShell() {
  const calls = [];
  const execFile = (file, args, options, callback) => {
    calls.push({ file, args });
    return { stdin: { end() { setImmediate(() => callback(null, `${JSON.stringify({ ok: true, via: "powershell", command: args.at(-1) })}\n`, "")); } } };
  };
  return { execFile, calls };
}

const exited = (child) => (child.exitCode !== null || child.signalCode !== null ? Promise.resolve() : new Promise((resolve) => child.once("exit", resolve)));

async function until(check, ms = 3000) {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) throw new Error("timed out waiting");
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
}

test("the native helper starts on the first request, not before, and answers later ones without starting again", async (t) => {
  const { spawn, spawned } = fakeSpawner();
  const powershell = fakePowerShell();
  const adapter = createWindowsAdapter({ helperPath: PS1, nativeHelperPath: EXE, exists: (file) => file === EXE, spawn, execFile: powershell.execFile });
  t.after(() => adapter.close());
  assert.equal(adapter.helper, "native");
  assert.equal(spawned.length, 0, "nothing starts until HANNAH needs it");
  const status = await adapter.status();
  assert.equal(status.ok, true);
  assert.equal(status.helper, "go");
  assert.equal(status.id, undefined, "the request id stays inside the client");
  assert.equal(spawned.length, 1);
  assert.equal(spawned[0].file, EXE);
  assert.deepEqual(spawned[0].args, ["serve"]);
  assert.equal(spawned[0].options.windowsHide, true);
  // Text outside ASCII goes as \u escapes, whatever the console's code page.
  const echo = await adapter.act("echo", { text: "café “quotes” 😀" });
  assert.equal(echo.args.text, "café “quotes” 😀");
  assert.equal(echo.ascii, true);
  assert.equal(echo.pid, status.pid, "the same helper answered");
  await adapter.observe({ pid: 1 }).catch(() => undefined);
  assert.equal(spawned.length, 1);
  assert.equal(powershell.calls.length, 0, "PowerShell isn't started when the native helper works");
  // A successful status is still reused for a few seconds.
  await adapter.status();
  assert.equal(spawned.length, 1);
});

test("answers are matched to requests by id, whatever order they come in", async (t) => {
  const { spawn, spawned } = fakeSpawner();
  const client = createServeClient({ file: EXE, spawn });
  t.after(() => client.close());
  const order = [];
  const [slow, fast, failed] = await Promise.allSettled([
    client.request("delay", { ms: 150, tag: "slow" }).then((body) => { order.push("slow"); return body; }),
    client.request("delay", { ms: 10, tag: "fast" }).then((body) => { order.push("fast"); return body; }),
    client.request("press", { path: "0.1" }),
  ]);
  assert.equal(spawned.length, 1, "requests made together share one start");
  assert.equal(slow.value.args.tag, "slow");
  assert.equal(fast.value.args.tag, "fast");
  assert.deepEqual(order, ["fast", "slow"]);
  assert.equal(failed.reason.code, "CHANGED");
  assert.equal(failed.reason.message, "The interface changed.");
});

test("a request without an answer in time fails with TIMEOUT, and the stuck helper is replaced", async (t) => {
  const { spawn, spawned } = fakeSpawner();
  const client = createServeClient({ file: EXE, spawn, timeoutMs: 150, backoffMs: 1 });
  t.after(() => client.close());
  await assert.rejects(client.request("hang"), { code: "TIMEOUT", message: "The app didn't answer in time." });
  await exited(spawned[0].child);
  assert.equal(client.running, false);
  const next = await client.request("status");
  assert.equal(next.ok, true);
  assert.equal(spawned.length, 2);
  assert.notEqual(next.pid, spawned[0].child.pid);
});

test("a crashed helper fails what was in flight, restarts on the next request, and gives way to PowerShell when it keeps crashing", async (t) => {
  const { spawn, spawned } = fakeSpawner();
  let clock = 1_000_000;
  const client = createServeClient({ file: EXE, spawn, maxRestarts: 2, restartWindowMs: 60_000, backoffMs: 1, now: () => clock });
  t.after(() => client.close());
  await assert.rejects(client.request("crash"), { code: "FAILED", message: "HANNAH's control helper stopped unexpectedly." });
  assert.equal((await client.request("status")).ok, true, "started again");
  assert.equal(spawned.length, 2);
  await assert.rejects(client.request("crash"), { code: "FAILED" });
  // Two crashes in a minute: not started again for now; the adapter runs the request through PowerShell.
  await assert.rejects(client.request("status"), (error) => error.fallback === true && error.code === "UNAVAILABLE");
  assert.equal(spawned.length, 2);
  clock += 61_000;
  assert.equal((await client.request("status")).ok, true, "a minute later it may start again");
  assert.equal(spawned.length, 3);
});

test("the helper stops after it has been idle, and starts again when needed", async (t) => {
  const { spawn, spawned } = fakeSpawner();
  const client = createServeClient({ file: EXE, spawn, idleMs: 60 });
  t.after(() => client.close());
  await client.request("status");
  assert.equal(client.running, true);
  await until(() => !client.running);
  await exited(spawned[0].child);
  // A request in flight keeps it running past the idle time.
  const slow = await client.request("delay", { ms: 150 });
  assert.equal(slow.ok, true);
  assert.equal(spawned.length, 2);
  assert.equal(spawned[1].child.exitCode, null, "it was still running when the answer came");
  await until(() => !client.running);
});

test("without the native helper, or when it can't start, the PowerShell helper does everything", async (t) => {
  // Not in this build.
  const absent = fakeSpawner();
  const powershell = fakePowerShell();
  const adapter = createWindowsAdapter({ helperPath: PS1, nativeHelperPath: EXE, exists: () => false, spawn: absent.spawn, execFile: powershell.execFile, env: { SystemRoot: "C:\\Windows" } });
  assert.equal(adapter.helper, "powershell");
  assert.equal((await adapter.status()).via, "powershell");
  assert.equal(absent.spawned.length, 0);
  assert.equal(powershell.calls[0].file, "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe");
  assert.deepEqual(powershell.calls[0].args.slice(-2), [PS1, "status"]);
  // There but it won't start (missing at run time, blocked, not executable): PowerShell, and it isn't tried again.
  for (const options of [{ missing: true }, { throws: true }]) {
    const broken = fakeSpawner(options);
    const ps = fakePowerShell();
    const fallback = createWindowsAdapter({ helperPath: PS1, nativeHelperPath: EXE, exists: () => true, spawn: broken.spawn, execFile: ps.execFile });
    t.after(() => fallback.close());
    assert.equal((await fallback.observe({ pid: 4 })).via, "powershell");
    assert.equal((await fallback.act("type", { text: "x" })).command, "type");
    assert.equal(ps.calls.length, 2);
    assert.ok(broken.spawned.length <= 1, "one try to start it");
  }
});

test("a request the native helper can't do on this computer goes to PowerShell, and only that one", async (t) => {
  const { spawn, spawned } = fakeSpawner();
  const powershell = fakePowerShell();
  const adapter = createWindowsAdapter({ helperPath: PS1, nativeHelperPath: EXE, exists: () => true, spawn, execFile: powershell.execFile });
  t.after(() => adapter.close());
  const stepped = await adapter.act("fallback", { path: "0.3" });
  assert.equal(stepped.via, "powershell");
  assert.equal(powershell.calls.length, 1);
  assert.equal(powershell.calls[0].args.at(-1), "fallback");
  const next = await adapter.act("echo", {});
  assert.equal(next.ascii, true, "the native helper answers the next one");
  assert.equal(spawned.length, 1);
  // Other refusals are the answer: never retried through PowerShell.
  await assert.rejects(adapter.act("press", {}), { code: "CHANGED" });
  assert.equal(powershell.calls.length, 1);
});

test("close stops the helper at once (the app is quitting) and fails what was in flight", async () => {
  const { spawn, spawned } = fakeSpawner();
  const adapter = createWindowsAdapter({ helperPath: PS1, nativeHelperPath: EXE, exists: () => true, spawn, execFile: fakePowerShell().execFile });
  await adapter.status();
  const stuck = adapter.act("hang", {});
  await new Promise((resolve) => setTimeout(resolve, 20));
  adapter.close();
  await assert.rejects(stuck, { code: "STOPPED" });
  await exited(spawned[0].child);
  assert.equal(createWindowsAdapter({ helperPath: PS1, exists: () => false }).close(), undefined, "nothing to close without it");
});

test("the native helper is looked for next to the PowerShell helper, and shipped and built for Windows", () => {
  assert.equal(WINDOWS_NATIVE_HELPER, "hannah-control.exe");
  const looked = [];
  const adapter = createPlatformAdapter({ platform: "win32", helperPath: PS1, exists: (file) => { looked.push(file); return file === PS1; } });
  assert.equal(adapter.helper, "powershell");
  assert.ok(looked.includes(EXE), looked.join(", "));
  assert.equal(createPlatformAdapter({ platform: "win32", helperPath: PS1, nativeHelperPath: "D:\\h.exe", exists: () => true }).helper, "native");
  // Packaging: electron-builder ships it next to the PowerShell helper, for Windows only.
  const yml = readFileSync(path.join(clientRoot, "electron-builder.yml"), "utf8");
  const win = yml.slice(yml.indexOf("\nwin:"), yml.indexOf("\nnsis:"));
  assert.match(win, /- from: \.\.\/native\/windows-control\/hannah-control\.exe\n\s+to: windows-control\/hannah-control\.exe/);
  assert.doesNotMatch(yml.replace(win, ""), /hannah-control\.exe/, "only the Windows build ships it");
  // Development and packaged paths both resolve it next to hannah_uia_control.ps1.
  const plugin = readFileSync(path.join(here, "electron", "dist", "plugin.mjs"), "utf8");
  assert.match(plugin, /path\.join\(path\.dirname\(windowsControlHelper\(\)\), WINDOWS_NATIVE_HELPER\)/);
  assert.match(plugin, /nativeHelperPath: windowsNativeControlHelper\(\)/);
  assert.match(plugin, /app\.on\("will-quit", \(\) => \{[^\n]*controlAdapter\.close\?\.\(\)/);
  // Built from source by CI (never committed) into that folder.
  assert.ok(existsSync(path.join(clientRoot, "native", "windows-control-go", "go.mod")));
  const gitignore = readFileSync(path.join(clientRoot, "..", ".gitignore"), "utf8");
  assert.match(gitignore, /^client\/native\/windows-control\/hannah-control\.exe$/m);
  const workflow = readFileSync(path.join(clientRoot, "..", ".github", "workflows", "build.yml"), "utf8");
  assert.match(workflow, /GOOS: windows/);
  assert.match(workflow, /go build -trimpath -ldflags "-s -w" -o \.\.\/windows-control\/hannah-control\.exe/);
  assert.match(workflow, /win-unpacked\/resources\/windows-control\/hannah-control\.exe/);
});
