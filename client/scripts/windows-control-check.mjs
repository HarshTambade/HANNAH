#!/usr/bin/env node
/**
 * Computer control on a real Windows desktop, end to end: the real helpers
 * (native/windows-control, or the packaged copies with --helper and --native),
 * the real rules (plugins/desktop-tools/electron/dist/control.mjs), a real app.
 * Nothing is simulated; approvals are answered "yes" by this script (in the app
 * they're system dialogs).
 *
 *   node scripts/windows-control-check.mjs
 *   node scripts/windows-control-check.mjs --helper <hannah_uia_control.ps1> --native <hannah-control.exe>
 *
 * CI runs it on the windows-latest Electron job against the packaged helpers.
 * It takes the focus for about half a minute: don't type meanwhile.
 *
 * The native helper (hannah-control.exe, client/native/windows-control-go; next
 * to the script unless --native says where; --native makes it required): run
 * once per request (status, running) and as `serve` (status, running, timed),
 * its answers' shape compared with the PowerShell helper's (status, running,
 * Notepad's frontmost and observation), and the refusals compared message for
 * message. The Notepad run below goes through the app's adapter, which prefers
 * the native helper, as the app does. Without it, everything runs through
 * PowerShell as before.
 *
 * Notepad: opens a temporary file, reads its window (UI Automation tree),
 * tries set-value, clicks into the text, types with real key events (read back
 * through UI Automation), saves with Ctrl+S and checks the file on disk; scrolls;
 * minimizes and restores the window; checks that the Windows-only rules hold
 * (Win+L refused, Command refused by the helper, typing refused by the helper when
 * the app it was told about isn't in front, a stale observation refused);
 * quits Notepad (verified) and checks the emergency stop.
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { createControlTools, createServeClient, createWindowsAdapter, WINDOWS_NATIVE_HELPER } from "../plugins/desktop-tools/electron/dist/control.mjs";
import { ASK_BEFORE_PRESS, NEVER_PRESS } from "../plugins/desktop-tools/electron/dist/core.mjs";

if (process.platform !== "win32") { console.log("This check runs on Windows."); process.exit(0); }
const clientRoot = resolve(import.meta.dirname, "..");
const option = (name) => { const at = process.argv.indexOf(name); return at > 0 && process.argv[at + 1] ? process.argv[at + 1] : null; };
const helperPath = resolve(option("--helper") ?? join(clientRoot, "native", "windows-control", "hannah_uia_control.ps1"));
const nativePath = resolve(option("--native") ?? join(dirname(helperPath), WINDOWS_NATIVE_HELPER));
const haveNative = existsSync(nativePath);
if (option("--native") && !haveNative) { console.error(`FAIL  the native helper isn't at ${nativePath}`); process.exit(1); }
const work = mkdtempSync(join(tmpdir(), "hannah-control-check-"));

const results = [];
const check = (name, ok, evidence) => { results.push({ name, ok: Boolean(ok) }); console.log(`${ok ? "PASS" : "FAIL"}  ${name}\n      ${evidence}`); };
const dialogs = [];
// The app's adapter (the native helper first, when it's there) and the PowerShell helper alone, for comparisons.
const adapter = createWindowsAdapter({ helperPath, nativeHelperPath: haveNative ? nativePath : undefined });
const powershell = createWindowsAdapter({ helperPath });
const native = haveNative ? createServeClient({ file: nativePath }) : null;
/** A value's shape: its keys (sorted, recursively; an array by its first item) and value types. Which helper and how it loaded aren't shape. */
const shape = (value) => (Array.isArray(value) ? (value.length ? [shape(value[0])] : [])
  : value && typeof value === "object" ? Object.fromEntries(Object.keys(value).filter((key) => !["helper", "helperCache"].includes(key)).sort().map((key) => [key, shape(value[key])]))
    : value === null ? "null" : typeof value);
const sameShape = (a, b) => JSON.stringify(shape(a)) === JSON.stringify(shape(b));
const shapeDiff = (a, b) => `PowerShell ${JSON.stringify(shape(a))}\n      native     ${JSON.stringify(shape(b))}`;
/** hannah-control.exe <command> once, the way the PowerShell helper runs: options on stdin, or as an argument. */
const runOnce = (command, { stdin, arg } = {}) => {
  const started = Date.now();
  const result = spawnSync(nativePath, arg === undefined ? [command] : [command, arg], { input: stdin ?? "", encoding: "utf8", windowsHide: true, timeout: 20_000 });
  let body = null;
  try { body = JSON.parse(String(result.stdout || "").trim()); } catch { body = null; }
  return { body, status: result.status, ms: Date.now() - started, raw: result.stdout, error: result.error };
};
const refusal = (promise) => promise.then(() => null, (error) => ({ code: error.code, message: error.message }));
const tools = createControlTools({ adapter, confirm: async (request) => { dialogs.push(request.title); return 0; }, record: async () => {}, ownPid: process.pid, neverPress: NEVER_PRESS, askBeforePress: ASK_BEFORE_PRESS, storePath: join(work, "control-tasks.json") });
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
/** Notepad saves UTF-8, or UTF-16 with a byte order mark on older Windows. */
const readSaved = (file) => {
  const bytes = readFileSync(file);
  return bytes[0] === 0xff && bytes[1] === 0xfe ? bytes.subarray(2).toString("utf16le") : bytes.toString("utf8");
};
/** Notepad's process id (observations given to HANNAH don't carry one). */
const notepadPid = async () => (await powershell.running()).apps.find((item) => /^notepad$/i.test(item.bundleId))?.pid ?? 0;
/** The text area: Notepad's Edit (classic) or Document (Windows 11), the biggest one. */
const editorOf = (seen) => (seen?.elements || []).filter((element) => ["Edit", "Document"].includes(element.role) && element.frame).sort((a, b) => b.frame.width * b.frame.height - a.frame.width * a.frame.height)[0];

let notepad = null;
let exitCode = 0;
try {
  console.log(`Helper: ${helperPath}`);
  const started = Date.now();
  const first = await powershell.status().catch((error) => ({ error }));
  check("status: the PowerShell helper starts (Windows PowerShell, UI Automation, its C# compiled) and answers", first.accessibility === true, first.error ? `${first.error.code}: ${first.error.message}` : `accessibility ${first.accessibility}; in front: ${first.frontmost?.name || "nothing"}; ${Date.now() - started} ms; ${first.reason || ""}`);
  // A second request, in a fresh PowerShell, loads the C# the first one compiled and kept (%LOCALAPPDATA%\HANNAH\uia-helper).
  const againStarted = Date.now();
  const again = await createWindowsAdapter({ helperPath }).status();
  check("status again: the PowerShell helper loads its kept DLL instead of compiling its C# again", again.helperCache === "hit", `helperCache ${again.helperCache}; ${Date.now() - againStarted} ms`);

  if (haveNative) {
    console.log(`Native helper: ${nativePath}`);
    check("the app's adapter uses the native helper", adapter.helper === "native", adapter.helper);
    // One request per process, like the PowerShell helper: options on stdin, or as an argument.
    const once = runOnce("status", { stdin: "{}" });
    check("native, one request per run: status answers (UI Automation, nothing compiled)", once.status === 0 && once.body?.ok === true && once.body.accessibility === true && once.body.helper === "go",
      once.error ? once.error.message : `exit ${once.status}; ${once.ms} ms; ${String(once.raw).trim().slice(0, 300)}`);
    check("native, one request per run: the answer is plain ASCII", /^[\x20-\x7e\r\n]*$/.test(String(once.raw)), `${String(once.raw).length} characters`);
    const runningOnce = runOnce("running", { arg: "{}" });
    check("native, one request per run: running (options as an argument)", runningOnce.status === 0 && Array.isArray(runningOnce.body?.apps) && runningOnce.body.apps.length > 0, `${runningOnce.body?.apps?.length} apps; ${runningOnce.ms} ms`);
    const usage = runOnce("fly", { stdin: "{}" });
    check("native, one request per run: an unknown command is refused (exit 1)", usage.status === 1 && usage.body?.code === "USAGE", JSON.stringify(usage.body));
    // Kept running: the first request starts it, the next ones take milliseconds.
    let served = Date.now();
    const servedStatus = await native.request("status");
    const firstMs = Date.now() - served;
    served = Date.now();
    const servedAgain = await native.request("status");
    const againMs = Date.now() - served;
    served = Date.now();
    const servedRunning = await native.request("running");
    const runningMs = Date.now() - served;
    check("native serve: status and running from one helper process, fast after the first", servedStatus.accessibility === true && servedAgain.accessibility === true && servedRunning.apps.length > 0 && native.running && againMs < 2000,
      `first status ${firstMs} ms (starts the helper), second ${againMs} ms, running ${runningMs} ms`);
    // The same answers as the PowerShell helper, shape for shape.
    const psStatus = await powershell.status();
    check("parity: status has the PowerShell helper's shape", sameShape(psStatus, servedStatus), shapeDiff(psStatus, servedStatus));
    const psRunning = await powershell.running();
    check("parity: running lists apps in the PowerShell helper's shape", sameShape(psRunning, servedRunning), shapeDiff(psRunning, servedRunning));
    const psNames = new Set(psRunning.apps.map((item) => `${item.pid}|${item.bundleId}`));
    const missing = servedRunning.apps.filter((item) => !psNames.has(`${item.pid}|${item.bundleId}`));
    check("parity: running finds the same apps", missing.length === 0, missing.length ? `only native: ${missing.map((item) => item.bundleId).join(", ")}` : `${servedRunning.apps.length} apps`);
  } else {
    console.log(`No native helper at ${nativePath}: everything runs through PowerShell.`);
  }
  // The app's adapter: the native helper when it's there.
  const status = await tools.controlStatus();
  check(`status through the app's adapter (${adapter.helper} helper)`, status.available && status.accessibility === true, `accessibility ${status.accessibility}; in front: ${status.frontmost?.name || "nothing"}; ${status.reason || ""}`);
  if (!status.accessibility) throw new Error(`UI Automation isn't available: ${status.reason}`);

  await tools.startControl({ reason: "run HANNAH's Windows control check" });
  const task = await tools.startControlTask({ request: "Windows control check in Notepad", plan: ["open a temporary file", "set text", "click", "type", "save", "check the file", "window", "quit"] });
  const file = join(work, "hannah-check.txt");
  writeFileSync(file, "");
  notepad = spawn("notepad.exe", [file], { detached: false, stdio: "ignore" });
  let seen = null;
  for (let attempt = 0; attempt < 40; attempt += 1) {
    await sleep(500);
    seen = await tools.observeScreen({ taskId: task.id, app: "notepad" }).catch((error) => ({ error }));
    if (seen?.window?.title?.includes("hannah-check")) break;
  }
  const roles = [...new Set((seen?.elements || []).map((element) => element.role))];
  check("observe: Notepad's window and its text area are read from the UI Automation tree", seen?.window?.title?.includes("hannah-check") && editorOf(seen),
    seen?.error ? seen.error.message : `${seen?.app?.name} (${seen?.app?.pid}) — "${seen?.window?.title}", ${seen?.elements?.length} elements, roles: ${roles.slice(0, 15).join(", ")}`);

  const notepadProcess = await notepadPid();
  if (haveNative) {
    // Notepad through both helpers: the same app, window and tree, in the same shape.
    check("parity: Notepad is running for the comparison", notepadProcess > 0, `pid ${notepadProcess}`);
    const [psFront, nativeFront] = [await powershell.frontmost({ pid: notepadProcess }), await native.request("frontmost", { pid: notepadProcess })];
    check("parity: frontmost (Notepad) has the PowerShell helper's shape, app and window titles", sameShape(psFront, nativeFront) && JSON.stringify(psFront.app) === JSON.stringify(nativeFront.app) && JSON.stringify(psFront.windows.map((item) => item.title)) === JSON.stringify(nativeFront.windows.map((item) => item.title)),
      `${shapeDiff(psFront, nativeFront)}\n      apps ${JSON.stringify(psFront.app)} / ${JSON.stringify(nativeFront.app)}`);
    const [psSeen, nativeSeen] = [await powershell.observe({ pid: notepadProcess }), await native.request("observe", { pid: notepadProcess })];
    const elementShape = (list) => [...new Set(list.map((item) => Object.keys(item).sort().join(",")))].sort();
    const psEditor = editorOf(psSeen);
    const nativeEditor = editorOf(nativeSeen);
    check("parity: observe (Notepad) has the same keys, and the text area at the same path with the same role",
      sameShape({ ...psSeen, elements: [] }, { ...nativeSeen, elements: [] }) && psEditor && nativeEditor && psEditor.path === nativeEditor.path && psEditor.role === nativeEditor.role,
      `${shapeDiff({ ...psSeen, elements: [] }, { ...nativeSeen, elements: [] })}\n      editor ${psEditor?.path} ${psEditor?.role} / ${nativeEditor?.path} ${nativeEditor?.role}`);
    const key = (item) => `${item.path}|${item.role}|${item.label ?? ""}`;
    const psKeys = new Set(psSeen.elements.map(key));
    const nativeKeys = new Set(nativeSeen.elements.map(key));
    const onlyPs = [...psKeys].filter((item) => !nativeKeys.has(item));
    const onlyNative = [...nativeKeys].filter((item) => !psKeys.has(item));
    // Reported, not required: a caret or a status bar can change between the two reads.
    console.log(`INFO  observe: PowerShell ${psSeen.elements.length} elements, native ${nativeSeen.elements.length}; only PowerShell: ${onlyPs.slice(0, 8).join("; ") || "none"}; only native: ${onlyNative.slice(0, 8).join("; ") || "none"}; element key sets ${JSON.stringify(elementShape(psSeen.elements)) === JSON.stringify(elementShape(nativeSeen.elements)) ? "match" : "differ"}`);
  }

  const front = await tools.focusApp({ app: "notepad", taskId: task.id });
  check("activate: Notepad comes to the front", front.frontmost, JSON.stringify(front));

  seen = await tools.observeScreen({ taskId: task.id });
  let editor = editorOf(seen);
  const set = await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "set-value", path: editor.path, text: "Hello from HANNAH." }).catch((error) => ({ error }));
  // Some editors don't offer UI Automation's Value pattern; then HANNAH types instead. Either way it must be honest.
  check("set-value: the text is put in the field and read back, or refused as not settable", set.status === "action-confirmed" || set.error?.code === "NOT_SETTABLE",
    set.error ? `${set.error.code}: ${set.error.message}` : `${set.status}: ${set.verification?.evidence}`);
  const usedSetValue = set.status === "action-confirmed";

  seen = set.observationId ? set : await tools.observeScreen({ taskId: task.id });
  editor = editorOf(seen);
  const click = await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "click", x: editor.frame.x + Math.round(editor.frame.width / 2), y: editor.frame.y + Math.round(editor.frame.height / 2) });
  check("click: a real mouse click in the text area (focus lands in the editor)", ["action-confirmed", "action-attempted"].includes(click.status) && ["Edit", "Document"].includes(click.focused?.role), `${click.status}: focus ${click.focused?.role}; ${click.verification?.evidence}`);

  const end = await tools.controlAct({ taskId: task.id, observationId: click.observationId, action: "key", key: "end", modifiers: ["ctrl"] });
  const typedText = " Typed with real key events: café, “quotes”.";
  const typed = await tools.controlAct({ taskId: task.id, observationId: end.observationId, action: "type", text: typedText });
  const readBack = editorOf(typed)?.value || "";
  check("type: real key events (Unicode), read back from the editor through UI Automation", readBack.includes("Typed with real key events") && readBack.includes("café"), `${typed.status}: ${typed.verification?.evidence}; editor shows ${JSON.stringify(readBack.slice(0, 120))}`);

  const saved = await tools.controlAct({ taskId: task.id, observationId: typed.observationId, action: "key", key: "s", modifiers: ["ctrl"] });
  await sleep(1000);
  const onDisk = readSaved(file);
  check("keyboard shortcut: Ctrl+S saved the document; the file on disk has the typed text", onDisk.includes(typedText.trim()) && (!usedSetValue || onDisk.includes("Hello from HANNAH.")), `${saved.status}; file: ${JSON.stringify(onDisk.slice(0, 120))}`);

  const scrolled = await tools.controlAct({ taskId: task.id, observationId: saved.observationId, action: "scroll", dy: -3, x: editor.frame.x + 50, y: editor.frame.y + 50 });
  check("scroll: a real wheel event inside the window", ["action-confirmed", "action-attempted"].includes(scrolled.status), `${scrolled.status}: ${scrolled.verification?.evidence} (a short document may not move)`);

  // Rules that only exist on Windows, against the real helper.
  const lock = await tools.controlAct({ taskId: task.id, observationId: scrolled.observationId, action: "key", key: "l", modifiers: ["win"] }).then(() => null, (error) => error);
  check("Win+L (lock) is refused before anything is sent", lock?.code === "REFUSED", lock?.message);
  // The helpers refuse these themselves: both of them, with the same code and message.
  const command = await refusal(powershell.act("key", { key: "s", modifiers: ["cmd"] }));
  check("the PowerShell helper refuses a Command key on Windows instead of guessing", command?.code === "BAD_INPUT", command?.message);
  // The helper checks again right before sending input: keys meant for another app (this script's, which has no window) aren't sent.
  const elsewhere = await refusal(powershell.act("type", { pid: process.pid, text: "x" }));
  check("the PowerShell helper doesn't type when the app it was told about isn't in front", elsewhere?.code === "CHANGED", elsewhere?.message);
  if (haveNative) {
    const nativeCommand = await refusal(native.request("key", { key: "s", modifiers: ["cmd"] }));
    check("the native helper refuses a Command key with the same answer", JSON.stringify(nativeCommand) === JSON.stringify(command), JSON.stringify(nativeCommand));
    const nativeElsewhere = await refusal(native.request("type", { pid: process.pid, text: "x" }));
    check("the native helper doesn't type when the app isn't in front, with the same answer", JSON.stringify(nativeElsewhere) === JSON.stringify(elsewhere), JSON.stringify(nativeElsewhere));
    const nativeWindow = await refusal(native.request("press", { pid: notepadProcess, path: "0.0", expect: { role: "Edit", label: "" }, expectWindow: "Not this window" }));
    const psWindow = await refusal(powershell.act("press", { pid: notepadProcess, path: "0.0", expect: { role: "Edit", label: "" }, expectWindow: "Not this window" }));
    check("both helpers refuse an element in a window that isn't the one observed, with the same answer", nativeWindow?.code === "CHANGED" && /isn't the one there now/.test(nativeWindow.message) && JSON.stringify(nativeWindow) === JSON.stringify(psWindow), `${JSON.stringify(psWindow)} / ${JSON.stringify(nativeWindow)}`);
  }

  const minimized = await tools.controlWindow({ app: "notepad", action: "minimize", taskId: task.id });
  const restored = await tools.controlWindow({ app: "notepad", action: "restore", taskId: task.id });
  check("windows: minimize and restore, each confirmed by the window's state", minimized.confirmed && restored.confirmed, `minimize ${minimized.confirmed}, restore ${restored.confirmed}`);

  const stale = await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: editor.path }).then(() => null, (error) => error);
  check("an old observation can't be acted on", stale?.code === "STALE", stale?.message);

  const quit = await tools.quitApp({ app: "notepad", taskId: task.id });
  check("quit: Notepad closes (it was saved, so it doesn't ask), confirmed by the process list", quit.quit === true, JSON.stringify(quit));
  if (quit.quit) notepad = null;

  const finished = await tools.finishControlTask({ taskId: task.id, status: "completed", summary: "Notepad check finished; the file on disk has the text." });
  check("the task record has every action with its verification", finished.status === "completed" && finished.actions.filter((step) => step.kind === "action").length >= 8, `${finished.actions.length} steps; ${finished.actions.filter((step) => step.status === "action-confirmed").length} confirmed`);
  await tools.stopControl({ emergency: true });
  const after = await tools.observeScreen({}).then(() => null, (error) => error);
  check("after the emergency stop nothing more can be done", after?.code === "NO_SESSION", after?.message);
} catch (error) {
  check("the check ran to the end", false, error.stack || error.message);
  exitCode = 1;
} finally {
  adapter.close();
  native?.close();
  if (notepad && notepad.exitCode === null) notepad.kill();
  await sleep(300);
  rmSync(work, { recursive: true, force: true });
}
const failed = results.filter((result) => !result.ok);
console.log(`\n${results.length - failed.length} of ${results.length} checks passed.`);
process.exit(failed.length ? 1 : exitCode);
