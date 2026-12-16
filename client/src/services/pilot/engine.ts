/**
 * The HANNAH Pilot engine: instant commands, the streaming planner, the
 * executor, the safety gate and the clocks, behind the PilotEngine interface.
 *
 *   run(text)  instant command (no model) → else the planner loop:
 *              observe → POST /api/pilot/plan (streamed) → each complete line:
 *              parse → gate → confirm? → perform / ink / bubble → … → observe again
 *   act(lines) the same parse → gate → perform path for lines from Live or MCP
 *   decide()   POST /api/pilot/decide, or the offline heuristic
 *
 * Every line is acted on the moment its newline arrives, while the model is
 * still writing the next. Esc twice (host.onStop) aborts the request, releases
 * held keys and buttons and ends the run. See docs/PILOT.md.
 */
import type { ControlElement } from "../DesktopFiles";
import { createTimingStore, timingFromMarks, type ClockMarks } from "./clocks";
import { checkAnswers, heuristicAnswer, MAX_QUESTIONS, validQuestion } from "./decide";
import { gateCommand } from "./gate";
import { matchInstant, NEEDS_FRAME, type LastScroll } from "./instant";
import { createNotesStore } from "./notes";
import { createLineSplitter, formatCommand, looksLikeCommand, parseLine } from "./parser";
import { detectPlatform, type PilotPlatform } from "./platform";
import {
  ACTING_COMMANDS, PILOT_MODES,
  type DecisionAnswer, type DecisionQuestion, type PilotCommand, type PilotEngine, type PilotFrame, type PilotHost,
  type PilotMode, type PilotObservation, type PilotRun, type PilotTiming, type Point, type Sharing,
} from "./protocol";
import { defaultStorage, type StorageLike } from "./storage";

export const PLAN_PATH = "/api/pilot/plan";
export const DECIDE_PATH = "/api/pilot/decide";
export const MAX_PLANNER_ELEMENTS = 300;

export type PilotEngineOptions = {
  /** Fetch used for /api/pilot/*; defaults to the app's apiFetch (adds HANNAH's credentials). */
  fetchImpl?: typeof fetch;
  /** Server address for a path; defaults to the app's apiUrl. */
  apiUrl?: (path: string) => string;
  now?: () => number;
  /** The computer's platform (shortcut modifiers, risky keys); detected from the user agent when omitted. */
  platform?: PilotPlatform;
  /** Whether "Allow Drive mode" is on in Settings. Drive is refused without it. */
  allowDrive?: () => boolean;
  /** Private mode: the one app Pilot may see and act in, or null for the whole screen. */
  privateApp?: () => string | null;
  /** The provider frames go to, for the status line ("Screen → Anthropic"). */
  providerName?: () => string | null;
  /** The app's model routing policy, sent with plans (Private routing keeps the screen on self-hosted models). */
  routing?: () => unknown;
  /** Where timings and per-app notes live; defaults to localStorage. */
  storage?: StorageLike | null;
  /** Planner turns before Pilot gives up (default 12). */
  maxTurns?: number;
  /** The confirmation pill's countdown (default 4 s). */
  confirmCountdownMs?: number;
  /** Plan request timeout (default 90 s) and decision timeout (default 8 s). */
  planTimeoutMs?: number;
  decideTimeoutMs?: number;
  /** Runs kept for runs() (default 20). */
  keepRuns?: number;
  newId?: () => string;
};

type Held = { keys: Set<string>; buttons: Set<"left" | "right" | "middle"> };
type Active = {
  run: PilotRun;
  controller: AbortController;
  /** The command in flight (a wait or a confirmation), which user input can cut short in Dry-run. */
  command: AbortController | null;
  held: Held;
  observation: PilotObservation | null;
  app?: string;
};
type LineContext = { active: Active; observation: PilotObservation | null; marks: ClockMarks };
type Outcome = "continue" | "done" | "stop";

class Stopped extends Error {
  constructor() { super("stopped"); this.name = "AbortError"; }
}

function sleep(ms: number, signals: AbortSignal[]) {
  return new Promise<void>((resolve, reject) => {
    if (signals.some((signal) => signal.aborted)) return reject(new Stopped());
    const timer = setTimeout(done, ms);
    function done() { cleanup(); resolve(); }
    function abort() { clearTimeout(timer); cleanup(); reject(new Stopped()); }
    function cleanup() { for (const signal of signals) signal.removeEventListener("abort", abort); }
    for (const signal of signals) signal.addEventListener("abort", abort, { once: true });
  });
}

function race<T>(promise: Promise<T>, signals: AbortSignal[]): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    if (signals.some((signal) => signal.aborted)) return reject(new Stopped());
    const abort = () => { cleanup(); reject(new Stopped()); };
    const cleanup = () => { for (const signal of signals) signal.removeEventListener("abort", abort); };
    for (const signal of signals) signal.addEventListener("abort", abort, { once: true });
    promise.then((value) => { cleanup(); resolve(value); }, (error) => { cleanup(); reject(error); });
  });
}

const isAbort = (error: unknown) => error instanceof Stopped || (error instanceof Error && error.name === "AbortError");
const short = (text: unknown, max = 300) => {
  const value = String(text ?? "");
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
};

function elementCommand(command: PilotCommand): number | null {
  return "element" in command ? command.element : null;
}

/** Where a command lands, in screenshot pixels, for the target marker. */
function pointOf(command: PilotCommand): Point | null {
  switch (command.kind) {
    case "move": case "click": case "double": case "scroll": return { x: command.x, y: command.y };
    case "drag": return { x: command.fromX, y: command.fromY };
    default: return null;
  }
}

/** The centre of an element's frame (the host reports it in screenshot pixels), or null. */
function centreOf(element: ControlElement | null | undefined): Point | null {
  const f = element?.frame;
  if (!f || ![f.x, f.y, f.width, f.height].every(Number.isFinite)) return null;
  return { x: Math.round(f.x + f.width / 2), y: Math.round(f.y + f.height / 2) };
}

/** The observation's elements as the planner sees them: numbered #1…, roles and labels, never a secure field's value. */
export function elementsForPlanner(observation: PilotObservation | null) {
  return (observation?.elements || []).slice(0, MAX_PLANNER_ELEMENTS).map((element, index) => {
    const secure = Boolean(element.secure) || /secure|password/i.test(element.role || "");
    const value = !secure && element.value !== undefined && element.value !== null && String(element.value) ? short(element.value, 120) : undefined;
    return {
      n: index + 1,
      role: short(String(element.role || "element").replace(/^AX/, ""), 60),
      ...(element.label ? { label: short(element.label, 200) } : {}),
      ...(value ? { value } : {}),
      ...(secure ? { secure: true } : {}),
      ...(element.focused ? { focused: true } : {}),
      ...(element.enabled === false ? { enabled: false } : {}),
      ...(element.frame ? { frame: element.frame } : {}),
    };
  });
}

function sameElement(a: ControlElement | undefined, b: ControlElement | undefined) {
  if (!a || !b) return false;
  return String(a.role || "") === String(b.role || "") && String(a.label || "").trim() === String(b.label || "").trim();
}

function copyRun(run: PilotRun): PilotRun {
  return { ...run, steps: run.steps.map((step) => ({ ...step })), sharing: run.sharing ? { ...run.sharing } : null };
}

export function createPilotEngine(host: PilotHost, options: PilotEngineOptions = {}): PilotEngine {
  const now = options.now || Date.now;
  const platform = options.platform || detectPlatform();
  const storage = options.storage === undefined ? defaultStorage() : options.storage;
  const timingStore = createTimingStore(storage);
  const notes = createNotesStore(storage);
  const maxTurns = Math.max(1, Math.min(50, options.maxTurns ?? 12));
  const confirmMs = options.confirmCountdownMs ?? 4_000;
  const keepRuns = options.keepRuns ?? 20;
  let counter = 0;
  const newId = options.newId || (() => {
    counter += 1;
    const random = typeof crypto !== "undefined" && typeof crypto.randomUUID === "function" ? crypto.randomUUID().slice(0, 8) : Math.random().toString(36).slice(2, 10);
    return `pilot-${now().toString(36)}-${counter}-${random}`;
  });
  const fetchImpl: typeof fetch = options.fetchImpl || (async (input, init) => (await import("../api")).apiFetch(input, init));
  const urlFor = async (path: string) => (options.apiUrl ? options.apiUrl(path) : (await import("../api")).apiUrl(path));
  const routing = async () => {
    try {
      if (options.routing) return options.routing() ?? undefined;
      return (await import("../ModelRouting")).routingRequest() ?? undefined;
    } catch {
      return undefined;
    }
  };

  let currentMode: PilotMode = "background";
  let active: Active | null = null;
  const history: PilotRun[] = [];
  const listeners = new Set<(run: PilotRun | null) => void>();
  let lastScroll: LastScroll | null = null;
  let lastFrame: { width: number; height: number } | null = null;

  const publish = (run: PilotRun | null) => {
    const snapshot = run ? copyRun(run) : null;
    for (const listener of [...listeners]) {
      try { listener(snapshot); } catch { /* a listener's failure isn't the run's */ }
    }
  };
  const overlay = (message: Parameters<PilotHost["overlay"]>[0]) => {
    try { host.overlay(message); } catch { /* the overlay is best effort */ }
  };
  const step = (run: PilotRun, line: string, outcome: PilotRun["steps"][number]["outcome"], detail?: string) => {
    run.steps.push({ line: short(line, 600), outcome, ...(detail ? { detail: short(detail) } : {}), at: now() });
    publish(run);
  };
  const setState = (run: PilotRun, state: PilotRun["state"]) => {
    if (run.finishedAt !== null || run.state === state) return;
    run.state = state;
    publish(run);
  };

  function finish(a: Active, state: "done" | "failed" | "stopped", { summary = null as string | null, error = null as string | null } = {}) {
    const run = a.run;
    if (run.finishedAt !== null) return;
    run.state = state;
    run.finishedAt = now();
    if (summary !== null) run.summary = summary;
    if (error !== null) run.error = error;
    if (active === a) active = null;
    a.controller.abort();
    overlay({ kind: "status", text: state === "done" ? "Done" : state === "stopped" ? "Stopped" : "Couldn't finish" });
    publish(run);
  }

  function releaseHeld(a: Active) {
    const context = { mode: a.run.mode, observationId: a.observation?.observationId || "" };
    for (const key of a.held.keys) void host.perform({ kind: "release-key", key }, context).catch(() => undefined);
    for (const button of a.held.buttons) void host.perform({ kind: "release-mouse", button }, context).catch(() => undefined);
    a.held.keys.clear();
    a.held.buttons.clear();
  }

  function stopActive(reason: string) {
    const a = active;
    if (!a) return;
    a.controller.abort();
    a.command?.abort();
    releaseHeld(a);
    overlay({ kind: "clear" });
    finish(a, "stopped", { summary: reason });
  }

  host.onStop(() => stopActive("Stopped: Esc twice."));
  host.onUserInput(() => {
    const a = active;
    if (!a) return;
    if (a.run.mode === "drive") stopActive("You took over the mouse or keyboard.");
    else if (a.run.mode === "dry-run") a.command?.abort();
  });

  function begin(request: string, mode: PilotMode, sharing: Sharing | null, app?: string): Active {
    if (active) stopActive("A new request replaced this one.");
    const run: PilotRun = { id: newId(), request: short(request, 4_000), mode, state: "planning", startedAt: now(), finishedAt: null, steps: [], summary: null, error: null, sharing };
    const a: Active = { run, controller: new AbortController(), command: null, held: { keys: new Set(), buttons: new Set() }, observation: null, app };
    active = a;
    history.push(run);
    while (history.length > keepRuns) history.shift();
    publish(run);
    return a;
  }

  function resolveMode(requested?: PilotMode): { mode: PilotMode } | { error: string } {
    const mode = requested ?? currentMode;
    if (!PILOT_MODES.includes(mode)) return { error: `“${String(mode)}” isn't a Pilot mode.` };
    if (mode === "drive" && !options.allowDrive?.()) return { error: "Drive mode moves your real mouse and keyboard: turn on “Allow Drive mode” in Settings → Pilot first." };
    return { mode };
  }

  function failedRun(request: string, mode: PilotMode, error: string): PilotRun {
    const a = begin(request, mode, null);
    finish(a, "failed", { error });
    return copyRun(a.run);
  }

  async function observe(a: Active, frame: boolean): Promise<PilotObservation> {
    const app = options.privateApp?.() || a.app;
    return race(host.observe({ ...(app ? { app } : {}), frame }), [a.controller.signal]);
  }

  function recordTiming(a: Active, command: PilotCommand, marks: ClockMarks, kind?: PilotTiming["command"]) {
    timingStore.record(timingFromMarks(marks, { id: newId(), runId: a.run.id, at: now(), command: kind || command.kind }));
  }

  /** Run one parsed command through the gate and the host. */
  async function execute(command: PilotCommand, line: string, ctx: LineContext, kind?: PilotTiming["command"]): Promise<Outcome> {
    const a = ctx.active;
    const run = a.run;
    const signal = a.controller.signal;
    if (signal.aborted) return "stop";
    const n = elementCommand(command);
    const element = n === null ? null : ctx.observation?.elements?.[n - 1] ?? null;
    if (n !== null && !element) {
      step(run, line, "refused", `Element #${n} isn't on screen.`);
      return "continue";
    }
    const { decision, dryRun } = gateCommand(command, { mode: run.mode, platform, observation: ctx.observation, element });
    if (decision.verdict === "refuse") {
      step(run, line, "refused", decision.reason);
      return "continue";
    }

    if (!ACTING_COMMANDS.has(command.kind)) {
      switch (command.kind) {
        case "point": overlay({ kind: "ink", shape: "point", x: command.x, y: command.y, ...(command.label ? { label: command.label } : {}) }); break;
        case "point-element": {
          const centre = centreOf(element);
          if (!centre) { step(run, line, "refused", `Element #${n} has no position on screen.`); return "continue"; }
          overlay({ kind: "ink", shape: "point", ...centre, ...(command.label ? { label: command.label } : {}) });
          break;
        }
        case "circle": overlay({ kind: "ink", shape: "circle", x: command.x, y: command.y, r: command.r }); break;
        case "arrow": overlay({ kind: "ink", shape: "arrow", fromX: command.fromX, fromY: command.fromY, toX: command.toX, toY: command.toY }); break;
        case "highlight": overlay({ kind: "ink", shape: "highlight", x: command.x, y: command.y, width: command.width, height: command.height }); break;
        case "clear": overlay({ kind: "clear" }); break;
        case "say":
          overlay({ kind: "bubble", text: command.text });
          step(run, line, "said");
          return "continue";
        case "done":
          if (command.summary) overlay({ kind: "bubble", text: command.summary });
          run.summary = command.summary || run.summary;
          step(run, line, "ran");
          return "done";
        case "wait": {
          a.command = new AbortController();
          try {
            await sleep(command.ms, [signal, a.command.signal]);
          } catch {
            if (signal.aborted) return "stop";
          } finally {
            a.command = null;
          }
          step(run, line, "ran");
          return "continue";
        }
        default:
          // inspect, note and task lines: recorded for the planner's history.
          step(run, line, "ran");
          return "continue";
      }
      step(run, line, "ink");
      return "continue";
    }

    const target = pointOf(command) || centreOf(element);
    if (dryRun) {
      if (target) overlay({ kind: "target", ...target, state: "planning" });
      step(run, line, "dry-run", decision.verdict === "confirm" ? `Would ask first: ${decision.reason}` : undefined);
      return "continue";
    }
    if (decision.verdict === "confirm") {
      setState(run, "waiting-confirmation");
      if (target) overlay({ kind: "target", ...target, state: "waiting" });
      a.command = new AbortController();
      let yes = false;
      try {
        yes = await race(host.confirm(decision.summary, confirmMs), [signal, a.command.signal]);
      } catch (error) {
        if (signal.aborted || isAbort(error)) return signal.aborted ? "stop" : "continue";
        yes = false;
      } finally {
        a.command = null;
      }
      if (signal.aborted) return "stop";
      setState(run, "acting");
      if (!yes) {
        step(run, line, "declined", decision.reason);
        return "stop";
      }
    }
    setState(run, "acting");

    let observationId = ctx.observation?.observationId || "";
    let elementPath: string | undefined;
    if (n !== null) {
      // The screen may have moved on since the planner looked: act only on the same element.
      let fresh: PilotObservation;
      try {
        fresh = await observe(a, false);
      } catch (error) {
        if (signal.aborted) return "stop";
        step(run, line, "failed", `Couldn't look again before acting: ${short(error instanceof Error ? error.message : error, 200)}`);
        return "continue";
      }
      const current = fresh.elements?.[n - 1];
      if (!sameElement(element || undefined, current)) {
        step(run, line, "refused", `Element #${n} changed or is gone since Pilot looked, so it didn't act.`);
        return "continue";
      }
      const again = gateCommand(command, { mode: run.mode, platform, observation: fresh, element: current });
      if (again.decision.verdict === "refuse") {
        step(run, line, "refused", again.decision.reason);
        return "continue";
      }
      observationId = fresh.observationId;
      elementPath = current!.path;
      a.observation = fresh;
    }

    if (target) overlay({ kind: "target", ...target, state: "acting" });
    const marks: ClockMarks = { ...ctx.marks, posted: now() };
    let result: { ok: boolean; message: string; changed?: boolean };
    try {
      result = await host.perform(command, { mode: run.mode, observationId, ...(elementPath ? { elementPath } : {}) });
    } catch (error) {
      result = { ok: false, message: error instanceof Error ? error.message : String(error) };
    }
    marks.changed = now();
    if (result.ok) {
      if (command.kind === "hold-key") a.held.keys.add(command.key);
      if (command.kind === "release-key") a.held.keys.delete(command.key);
      if (command.kind === "hold-mouse") a.held.buttons.add(command.button);
      if (command.kind === "release-mouse") a.held.buttons.delete(command.button);
      if (command.kind === "scroll") lastScroll = { at: now(), dx: command.dx, dy: command.dy };
    }
    step(run, line, result.ok ? "ran" : "failed", result.message);
    marks.feedback = now();
    recordTiming(a, command, marks, kind);
    if (signal.aborted) return "stop";
    return "continue";
  }

  async function handleLine(line: string, ctx: LineContext): Promise<{ outcome: Outcome; counted: boolean }> {
    const parsed = parseLine(line);
    if (!parsed.ok) {
      // Prose the model wrote around its commands is ignored; a malformed command is reported back.
      if (looksLikeCommand(line)) step(ctx.active.run, line, "failed", `Not run: ${parsed.error}.`);
      return { outcome: "continue", counted: false };
    }
    const before = ctx.active.run.steps.length;
    const outcome = await execute(parsed.command, parsed.line, ctx);
    const last = ctx.active.run.steps[ctx.active.run.steps.length - 1];
    const counted = ctx.active.run.steps.length > before && Boolean(last) && ["ran", "dry-run", "ink", "said"].includes(last.outcome);
    return { outcome, counted };
  }

  function frameFor(observation: PilotObservation | null): PilotFrame | null {
    const frame = observation?.frame;
    return frame && typeof frame.base64 === "string" && frame.base64 ? frame : null;
  }

  async function postJson(path: string, body: unknown, signal: AbortSignal) {
    return fetchImpl(await urlFor(path), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal });
  }

  async function askDecisions(questions: DecisionQuestion[], frame: PilotFrame | null, signal?: AbortSignal): Promise<DecisionAnswer[]> {
    if (!Array.isArray(questions) || !questions.length) return [];
    if (questions.length > MAX_QUESTIONS || !questions.every(validQuestion)) throw new Error(`Ask 1 to ${MAX_QUESTIONS} well-formed questions.`);
    const timeout = AbortSignal.timeout(options.decideTimeoutMs ?? 8_000);
    try {
      const response = await postJson(DECIDE_PATH, {
        questions,
        ...(frame ? { frame: { base64: frame.base64, mediaType: frame.mediaType, width: frame.width, height: frame.height } } : {}),
      }, signal ? AbortSignal.any([signal, timeout]) : timeout);
      if (response.ok) {
        const body = await response.json().catch(() => null) as { answers?: unknown } | null;
        const answers = checkAnswers(questions, body?.answers);
        if (answers) return answers;
      }
    } catch (error) {
      if (signal?.aborted) throw error;
    }
    return questions.map((question) => heuristicAnswer(question, platform));
  }

  async function planLoop(a: Active, request: string) {
    const run = a.run;
    const signal = a.controller.signal;
    const decoder = new TextDecoder();
    for (let turn = 0; turn < maxTurns; turn += 1) {
      if (signal.aborted) return;
      setState(run, "planning");
      overlay({ kind: "status", text: "Pilot is looking…", ...(run.sharing ? { sharingWith: run.sharing.provider } : {}) });
      const captured = now();
      const observation = await observe(a, true);
      const frameReady = now();
      a.observation = observation;
      const frame = frameFor(observation);
      if (frame) lastFrame = { width: frame.width, height: frame.height };
      if (!frame) {
        finish(a, "failed", { error: "Pilot couldn't see the screen. Check the screen recording permission for HANNAH." });
        return;
      }
      if (turn > 0) {
        // The decision lane: is the goal already met on this fresh frame?
        const [done] = await askDecisions([{ kind: "done", goal: request }], frame, signal).catch(() => [null]);
        if (done && done.answer === true && done.confidence >= 0.75) {
          finish(a, "done", { summary: run.summary || "Done." });
          return;
        }
      }
      const appName = observation.app?.name || null;
      const body = {
        request,
        mode: run.mode,
        platform,
        app: appName,
        window: observation.window?.title ? short(observation.window.title, 200) : null,
        frame: { base64: frame.base64, mediaType: frame.mediaType, width: frame.width, height: frame.height },
        elements: elementsForPlanner(observation),
        notes: notes.notesFor(appName),
        history: run.steps.slice(-30).map((item) => ({ line: item.line, outcome: item.outcome, ...(item.detail ? { detail: item.detail } : {}) })),
        turn,
        routing: await routing(),
      };
      const requestSent = now();
      let response: Response;
      try {
        response = await postJson(PLAN_PATH, body, AbortSignal.any([signal, AbortSignal.timeout(options.planTimeoutMs ?? 90_000)]));
      } catch (error) {
        if (signal.aborted) return;
        finish(a, "failed", { error: isAbort(error) ? "The planner took too long to answer." : "Pilot couldn't reach HANNAH's server for a plan." });
        return;
      }
      if (!response.ok || !response.body) {
        const detail = await response.json().catch(() => null) as { error?: string } | null;
        finish(a, "failed", { error: short(detail?.error || `The planner answered ${response.status}.`, 300) });
        return;
      }
      const marksBase: ClockMarks = { captured: frame.capturedAt || captured, frameReady, requestSent };
      const reader = response.body.getReader();
      const queue: Array<{ line: string; at: number }> = [];
      const splitter = createLineSplitter((line) => queue.push({ line, at: now() }));
      let counted = 0;
      let finished = false;
      const drain = async () => {
        while (queue.length && !finished) {
          const item = queue.shift()!;
          const { outcome, counted: ran } = await handleLine(item.line, { active: a, observation, marks: { ...marksBase, lineComplete: item.at } });
          if (ran) counted += 1;
          if (outcome !== "continue") {
            finished = true;
            if (outcome === "done") finish(a, "done", { summary: run.summary || "Done." });
            else if (!signal.aborted) {
              const last = run.steps[run.steps.length - 1];
              finish(a, "stopped", { summary: last?.outcome === "declined" ? `You said no to “${short(last.line, 120)}”, so Pilot stopped.` : "Stopped." });
            }
          }
        }
      };
      try {
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          if (marksBase.firstByte === undefined) marksBase.firstByte = now();
          splitter.push(typeof value === "string" ? value : decoder.decode(value, { stream: true }));
          await drain();
          if (finished) break;
        }
        if (!finished) {
          splitter.end();
          await drain();
        }
      } catch (error) {
        if (signal.aborted) return;
        if (!finished) {
          finish(a, "failed", { error: isAbort(error) ? "The planner took too long to answer." : "The plan stopped arriving partway." });
          return;
        }
      } finally {
        if (finished || signal.aborted) void reader.cancel().catch(() => undefined);
      }
      if (finished || signal.aborted) return;
      if (!counted) {
        finish(a, "failed", { error: "The planner had no next step that Pilot could run." });
        return;
      }
    }
    finish(a, "failed", { error: `Pilot stopped after ${maxTurns} rounds without finishing.` });
  }

  async function runInstant(a: Active, commands: PilotCommand[]) {
    let observation: PilotObservation | null = null;
    try {
      observation = await observe(a, false);
    } catch (error) {
      if (a.controller.signal.aborted) return;
      observation = null;
    }
    a.observation = observation;
    setState(a.run, "acting");
    const started = now();
    for (const command of commands) {
      const outcome = await execute(command, formatCommand(command), { active: a, observation, marks: { lineComplete: started } }, "instant");
      if (outcome === "stop") {
        const last = a.run.steps[a.run.steps.length - 1];
        finish(a, "stopped", { summary: last?.outcome === "declined" ? "You said no, so Pilot didn't do it." : "Stopped." });
        return;
      }
    }
    const last = a.run.steps[a.run.steps.length - 1];
    if (last && (last.outcome === "refused" || last.outcome === "failed")) finish(a, "failed", { error: last.detail || "Pilot couldn't do that." });
    else finish(a, "done", { summary: last?.outcome === "dry-run" ? "Dry run: nothing was posted." : "Done." });
  }

  async function guarded(a: Active, work: () => Promise<void>) {
    try {
      await work();
    } catch (error) {
      if (!a.controller.signal.aborted) finish(a, "failed", { error: short(error instanceof Error ? error.message : String(error), 300) });
    } finally {
      if (a.run.finishedAt === null) finish(a, a.controller.signal.aborted ? "stopped" : "done");
    }
    return copyRun(a.run);
  }

  async function checkStatus(): Promise<string | null> {
    try {
      const status = await host.status();
      return status.available ? null : status.reason || "Pilot can't act on this computer.";
    } catch (error) {
      return error instanceof Error ? error.message : "Pilot can't act on this computer.";
    }
  }

  const engine: PilotEngine = {
    async run(text, runOptions = {}) {
      const request = String(text ?? "").trim();
      const resolved = resolveMode(runOptions.mode);
      if ("error" in resolved) return failedRun(request, runOptions.mode ?? currentMode, resolved.error);
      const mode = resolved.mode;
      if (!request) return failedRun(request, mode, "Say what Pilot should do.");
      if (request.length > 4_000) return failedRun(request, mode, "That request is too long for Pilot (4,000 characters at most).");
      const unavailable = await checkStatus();
      if (unavailable) return failedRun(request, mode, unavailable);

      const instantContext = () => ({ platform, now: now(), pointer: runOptions.pointer, frame: lastFrame || undefined, lastScroll });
      let instant = matchInstant(request, instantContext());
      if (instant && !instant.ok && instant.reason === NEEDS_FRAME) {
        try {
          const seen = await host.observe({ ...(runOptions.app ? { app: runOptions.app } : {}), frame: true });
          if (seen.frame) lastFrame = { width: seen.frame.width, height: seen.frame.height };
        } catch { /* reported below */ }
        instant = matchInstant(request, instantContext());
      }
      if (instant) {
        const a = begin(request, mode, null, runOptions.app);
        if (!instant.ok) {
          step(a.run, request, "refused", instant.reason);
          finish(a, "failed", { error: instant.reason });
          return copyRun(a.run);
        }
        const commands = instant.commands;
        return guarded(a, () => runInstant(a, commands));
      }

      const privateApp = options.privateApp?.() || null;
      const sharing: Sharing = { provider: options.providerName?.() || "HANNAH's server", scope: privateApp ? "one-app" : "whole-screen", ...(privateApp ? { app: privateApp } : {}) };
      const a = begin(request, mode, sharing, runOptions.app);
      return guarded(a, () => planLoop(a, request));
    },

    async act(lines, actOptions = {}) {
      const list = Array.isArray(lines) ? lines.map((line) => String(line ?? "")) : [];
      const request = `act: ${list.length} line${list.length === 1 ? "" : "s"}`;
      const resolved = resolveMode(actOptions.mode);
      if ("error" in resolved) return failedRun(request, actOptions.mode ?? currentMode, resolved.error);
      if (!list.length || list.length > 50) return failedRun(request, resolved.mode, "Send 1 to 50 command lines.");
      const unavailable = await checkStatus();
      if (unavailable) return failedRun(request, resolved.mode, unavailable);
      const a = begin(request, resolved.mode, null);
      return guarded(a, async () => {
        let observation: PilotObservation | null = null;
        try {
          observation = await observe(a, false);
        } catch {
          if (a.controller.signal.aborted) return;
        }
        a.observation = observation;
        setState(a.run, "acting");
        const items: string[] = [];
        const splitter = createLineSplitter((line) => items.push(line));
        for (const line of list) splitter.push(`${line}\n`);
        splitter.end();
        for (const line of items) {
          const { outcome } = await handleLine(line, { active: a, observation, marks: { lineComplete: now() } });
          if (outcome === "done") break;
          if (outcome === "stop") {
            const last = a.run.steps[a.run.steps.length - 1];
            finish(a, "stopped", { summary: last?.outcome === "declined" ? `You said no to “${short(last.line, 120)}”.` : "Stopped." });
            return;
          }
        }
        finish(a, "done", { summary: a.run.summary || "Done." });
      });
    },

    decide(questions) {
      return askDecisions(questions, null);
    },

    stop(reason) {
      stopActive(reason ? short(reason, 200) : "Stopped.");
    },

    mode() {
      return currentMode;
    },

    setMode(mode) {
      const resolved = resolveMode(mode);
      if ("error" in resolved) throw new Error(resolved.error);
      currentMode = resolved.mode;
    },

    current() {
      return active ? copyRun(active.run) : null;
    },

    runs() {
      return history.map(copyRun);
    },

    timings(runId) {
      return timingStore.list(runId);
    },

    subscribe(listener) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
  };
  return engine;
}
