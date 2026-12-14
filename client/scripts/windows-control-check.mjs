#!/usr/bin/env node
/**
 * Computer control on a real Windows desktop, end to end: the real helper
 * (native/windows-control, or the packaged copy with --helper), the real rules
 * (plugins/desktop-tools/electron/dist/control.mjs), a real app. Nothing is
 * simulated; approvals are answered "yes" by this script (in the app they're
 * system dialogs).
 *
 *   node scripts/windows-control-check.mjs
 *   node scripts/windows-control-check.mjs --helper <path to hannah_uia_control.ps1>
 *
 * CI runs it on the windows-latest Electron job against the packaged helper.
 * It takes the focus for about half a minute: don't type meanwhile.
 *
 * Notepad: opens a temporary file, reads its window (UI Automation tree),
 * tries set-value, clicks into the text, types with real key events (read back
 * through UI Automation), saves with Ctrl+S and checks the file on disk; scrolls;
 * minimizes and restores the window; checks that the Windows-only rules hold
 * (Win+L refused, Command refused by the helper, typing refused by the helper when
 * the app it was told about isn't in front, a stale observation refused);
 * quits Notepad (verified) and checks the emergency stop.
 */
import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createControlTools, createWindowsAdapter } from "../plugins/desktop-tools/electron/dist/control.mjs";
import { ASK_BEFORE_PRESS, NEVER_PRESS } from "../plugins/desktop-tools/electron/dist/core.mjs";

if (process.platform !== "win32") { console.log("This check runs on Windows."); process.exit(0); }
const clientRoot = resolve(import.meta.dirname, "..");
const flag = process.argv.indexOf("--helper");
const helperPath = resolve(flag > 0 && process.argv[flag + 1] ? process.argv[flag + 1] : join(clientRoot, "native", "windows-control", "hannah_uia_control.ps1"));
const work = mkdtempSync(join(tmpdir(), "hannah-control-check-"));

const results = [];
const check = (name, ok, evidence) => { results.push({ name, ok: Boolean(ok) }); console.log(`${ok ? "PASS" : "FAIL"}  ${name}\n      ${evidence}`); };
const dialogs = [];
const adapter = createWindowsAdapter({ helperPath });
const tools = createControlTools({ adapter, confirm: async (request) => { dialogs.push(request.title); return 0; }, record: async () => {}, ownPid: process.pid, neverPress: NEVER_PRESS, askBeforePress: ASK_BEFORE_PRESS, storePath: join(work, "control-tasks.json") });
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
/** Notepad saves UTF-8, or UTF-16 with a byte order mark on older Windows. */
const readSaved = (file) => {
  const bytes = readFileSync(file);
  return bytes[0] === 0xff && bytes[1] === 0xfe ? bytes.subarray(2).toString("utf16le") : bytes.toString("utf8");
};
/** The text area: Notepad's Edit (classic) or Document (Windows 11), the biggest one. */
const editorOf = (seen) => (seen?.elements || []).filter((element) => ["Edit", "Document"].includes(element.role) && element.frame).sort((a, b) => b.frame.width * b.frame.height - a.frame.width * a.frame.height)[0];

let notepad = null;
let exitCode = 0;
try {
  console.log(`Helper: ${helperPath}`);
  const started = Date.now();
  const status = await tools.controlStatus();
  check("status: the helper starts (Windows PowerShell, UI Automation, its C# compiled) and answers", status.available && status.accessibility === true, `accessibility ${status.accessibility}; in front: ${status.frontmost?.name || "nothing"}; ${Date.now() - started} ms; ${status.reason || ""}`);
  if (!status.accessibility) throw new Error(`UI Automation isn't available: ${status.reason}`);
  // A second request, in a fresh PowerShell, loads the C# the first one compiled and kept (%LOCALAPPDATA%\HANNAH\uia-helper).
  const againStarted = Date.now();
  const again = await createWindowsAdapter({ helperPath }).status();
  check("status again: the helper loads its kept DLL instead of compiling its C# again", again.helperCache === "hit", `helperCache ${again.helperCache}; ${Date.now() - againStarted} ms`);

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
  const command = await adapter.act("key", { key: "s", modifiers: ["cmd"] }).then(() => null, (error) => error);
  check("the helper refuses a Command key on Windows instead of guessing", command?.code === "BAD_INPUT", command?.message);
  // The helper checks again right before sending input: keys meant for another app (this script's, which has no window) aren't sent.
  const elsewhere = await adapter.act("type", { pid: process.pid, text: "x" }).then(() => null, (error) => error);
  check("the helper doesn't type when the app it was told about isn't in front", elsewhere?.code === "CHANGED", elsewhere?.message);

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
  if (notepad && notepad.exitCode === null) notepad.kill();
  await sleep(300);
  rmSync(work, { recursive: true, force: true });
}
const failed = results.filter((result) => !result.ok);
console.log(`\n${results.length - failed.length} of ${results.length} checks passed.`);
process.exit(failed.length ? 1 : exitCode);
