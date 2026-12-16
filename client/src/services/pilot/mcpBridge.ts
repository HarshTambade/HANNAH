/**
 * HANNAH Pilot over MCP, page side. The desktop app's main process
 * (plugins/desktop-tools/electron/dist/pilot-mcp.mjs) serves MCP on 127.0.0.1
 * and forwards each tool call here as the window event
 * "hannah:pilot-mcp-request"; this answers it through pilotEngine(), so an MCP
 * client gets exactly what talking to Pilot gets: the same engine, safety gate
 * and mode. Nothing here acts on its own or skips a confirmation.
 */
import type { DecisionQuestion, PilotEngine, PilotFrame, PilotMode, PilotRun } from "./protocol";
import { PILOT_MODES } from "./protocol";
import { pilotEngine } from "./registry";
import { desktopFilesAvailable, hannahDesktop } from "../DesktopFiles";

export const PILOT_MCP_REQUEST_EVENT = "hannah:pilot-mcp-request";

export type PilotMcpRequest = { id: string; tool: string; args: Record<string, unknown> };
export type PilotMcpReply = { id: string; ok: true; result: unknown } | { id: string; ok: false; error: string };

/** What the main process reports (pilot-mcp.mjs status()). */
export type PilotMcpStatus = {
  enabled: boolean;
  state: "listening" | "off" | "error";
  port: number;
  listeningPort: number | null;
  url: string | null;
  error: string | null;
  tokenSet: boolean;
  pageReady: boolean | null;
  configPath: string;
  tools: string[];
};

/** The plugin methods pilot-mcp.mjs adds to HannahDesktop (plugin.mjs). */
export interface PilotMcpPlugin {
  pilotMcpStatus(): Promise<PilotMcpStatus>;
  pilotMcpConfigure(options: { enabled?: boolean; port?: number }): Promise<PilotMcpStatus>;
  pilotMcpToken(): Promise<{ token: string }>;
  pilotMcpRotateToken(): Promise<PilotMcpStatus>;
  pilotMcpReady(options: { ready: boolean }): Promise<{ ready: boolean }>;
  pilotMcpRespond(options: PilotMcpReply): Promise<{ accepted: boolean }>;
}

/** The MCP side of the desktop plugin, or null outside the desktop app. */
export function pilotMcpPlugin(): PilotMcpPlugin | null {
  return desktopFilesAvailable() ? (hannahDesktop() as unknown as PilotMcpPlugin) : null;
}

/** A fresh look at the screen for hannah_observe. */
export type PilotMcpObservation = { frame: Pick<PilotFrame, "base64" | "mediaType" | "width" | "height" | "capturedAt"> | null; app: string | null };
export type PilotMcpObserver = () => Promise<PilotMcpObservation>;

export const NO_ENGINE = "HANNAH Pilot isn't available in this app right now. It runs in the HANNAH desktop app once Pilot is set up; open Settings → Pilot.";
const ACTIVE = new Set<PilotRun["state"]>(["listening", "planning", "acting", "waiting-confirmation"]);
const MAX_STEPS = 60;
const MAX_RUNS = 20;

const clip = (value: unknown, max: number) => (typeof value === "string" ? value.slice(0, max) : value ?? null);

/** A run as sent to an MCP client: bounded, no frames, no timings. */
export function runSnapshot(run: PilotRun | null | undefined) {
  if (!run) return null;
  return {
    id: run.id,
    request: clip(run.request, 2000),
    mode: run.mode,
    state: run.state,
    startedAt: run.startedAt,
    finishedAt: run.finishedAt,
    steps: run.steps.slice(-MAX_STEPS).map((step) => ({ line: clip(step.line, 500), outcome: step.outcome, ...(step.detail ? { detail: clip(step.detail, 500) } : {}), at: step.at })),
    summary: clip(run.summary, 2000),
    error: clip(run.error, 1000),
    sharing: run.sharing,
  };
}

/**
 * Screen for hannah_observe without the desktop host: one screenshot through
 * the desktop plugin (it asks the person in a system dialog the way any
 * screenshot request does) and the app in front.
 */
export const desktopObserver: PilotMcpObserver = async () => {
  const desktop = hannahDesktop();
  const [capture, status] = await Promise.all([
    desktop.captureScreen({ reason: "An agent connected over MCP asked to see your screen (HANNAH Pilot)." }),
    desktop.controlStatus().catch(() => null),
  ]);
  return {
    frame: capture?.image ? { base64: capture.image, mediaType: capture.mediaType, width: capture.width, height: capture.height, capturedAt: capture.capturedAt } : null,
    app: status?.frontmost?.name ?? null,
  };
};

let observer: PilotMcpObserver = desktopObserver;
/** The desktop host can supply a better observer (its own frames, Private mode aware). */
export function setPilotMcpObserver(next: PilotMcpObserver | null) {
  observer = next ?? desktopObserver;
}

type HandlerOptions = {
  engine?: () => PilotEngine | null;
  observe?: () => Promise<PilotMcpObservation>;
  /** How long run_task waits for the run to get its id. */
  runIdWaitMs?: number;
  /** How long act waits for its lines to finish before answering with the run in progress. */
  actWaitMs?: number;
};

const asMode = (value: unknown): PilotMode | undefined => (PILOT_MODES.includes(value as PilotMode) ? (value as PilotMode) : undefined);
const delay = (ms: number) => new Promise<"timeout">((resolve) => setTimeout(() => resolve("timeout"), ms));

/** Start a run (engine.run / engine.act) and answer with it as soon as it has an id, or when it ends. */
async function startRun(engine: PilotEngine, start: () => Promise<PilotRun>, waitMs: number): Promise<PilotRun> {
  const known = new Set(engine.runs().map((run) => run.id));
  const before = engine.current()?.id;
  let seen: PilotRun | null = null;
  let resolveSeen: (run: PilotRun) => void = () => undefined;
  const appeared = new Promise<PilotRun>((resolve) => { resolveSeen = resolve; });
  const unsubscribe = engine.subscribe((run) => {
    if (run && !known.has(run.id) && run.id !== before && !seen) {
      seen = run;
      resolveSeen(run);
    }
  });
  try {
    const finished = start();
    // A run that fails later is reported through hannah_task_status, not as an unhandled rejection here.
    finished.catch(() => undefined);
    const first = await Promise.race([finished, appeared, delay(waitMs)]);
    if (first !== "timeout") return first;
    const current = engine.current();
    if (current && !known.has(current.id)) return current;
    throw new Error("Pilot didn't start the run in time. Check hannah_tasks.");
  } finally {
    unsubscribe();
  }
}

/** Wait for a started run to finish, up to waitMs; the latest state of it either way. */
async function settle(engine: PilotEngine, run: PilotRun, finished: Promise<PilotRun> | null, waitMs: number): Promise<PilotRun> {
  if (!ACTIVE.has(run.state)) return run;
  const outcome = finished ? await Promise.race([finished.catch(() => null), delay(waitMs)]) : "timeout";
  if (outcome && outcome !== "timeout") return outcome;
  return engine.runs().find((item) => item.id === run.id) ?? (engine.current()?.id === run.id ? engine.current() : null) ?? run;
}

/** Answers one MCP request from the main process. Pure apart from the engine and observer it's given. */
export function createPilotMcpHandler(options: HandlerOptions = {}) {
  const engineOf = options.engine ?? pilotEngine;
  const observe = options.observe ?? (() => observer());
  const runIdWaitMs = options.runIdWaitMs ?? 5_000;
  const actWaitMs = options.actWaitMs ?? 60_000;

  async function answer(tool: string, args: Record<string, unknown>): Promise<unknown> {
    const engine = engineOf();
    if (!engine) throw new Error(NO_ENGINE);
    const current = engine.current();
    switch (tool) {
      case "state":
        return { current: runSnapshot(current), mode: engine.mode() };
      case "hannah_observe": {
        const seen = await observe();
        return { frame: seen.frame, app: seen.app, mode: engine.mode(), current: runSnapshot(current) };
      }
      case "hannah_run_task": {
        if (current && ACTIVE.has(current.state)) throw new Error(`Pilot is already running a task (${current.id}). Wait for it or stop it first (hannah_stop).`);
        const text = String(args.text ?? "").trim();
        if (!text) throw new Error("Say what Pilot should do.");
        const mode = asMode(args.mode);
        const run = await startRun(engine, () => engine.run(text, mode ? { mode } : undefined), runIdWaitMs);
        return { run: runSnapshot(run) };
      }
      case "hannah_act": {
        if (current && ACTIVE.has(current.state)) throw new Error(`Pilot is running a task (${current.id}). Wait for it or stop it first (hannah_stop).`);
        const lines = Array.isArray(args.lines) ? args.lines.filter((line): line is string => typeof line === "string") : [];
        if (!lines.length) throw new Error("Send at least one command line.");
        const mode = asMode(args.mode);
        let finished: Promise<PilotRun> | null = null;
        const run = await startRun(engine, () => (finished = engine.act(lines, mode ? { mode } : undefined)), runIdWaitMs);
        return { run: runSnapshot(await settle(engine, run, finished, actWaitMs)) };
      }
      case "hannah_task_status": {
        const id = String(args.id ?? "");
        const run = engine.runs().find((item) => item.id === id) ?? (current?.id === id ? current : null);
        if (!run) throw new Error(`No Pilot run has the id "${id.slice(0, 80)}". hannah_tasks lists them.`);
        return { run: runSnapshot(run) };
      }
      case "hannah_tasks":
        return { runs: engine.runs().slice(-MAX_RUNS).map(runSnapshot), current: runSnapshot(current), mode: engine.mode() };
      case "hannah_decide": {
        const questions = Array.isArray(args.questions) ? (args.questions as DecisionQuestion[]) : [];
        return { answers: await engine.decide(questions) };
      }
      case "hannah_stop":
        engine.stop(typeof args.reason === "string" && args.reason ? args.reason : "Stopped by an MCP client");
        return { stopped: true, current: runSnapshot(engine.current()) };
      case "hannah_set_mode": {
        const mode = asMode(args.mode);
        if (!mode) throw new Error(`mode must be one of ${PILOT_MODES.join(", ")}.`);
        if (current && ACTIVE.has(current.state)) throw new Error(`Pilot is running a task (${current.id}); the mode can change only while it's idle.`);
        engine.setMode(mode);
        return { mode: engine.mode() };
      }
      default:
        throw new Error(`Unknown request "${tool.slice(0, 60)}".`);
    }
  }

  return async function handle(request: PilotMcpRequest): Promise<PilotMcpReply> {
    try {
      return { id: request.id, ok: true, result: await answer(request.tool, request.args ?? {}) };
    } catch (error) {
      return { id: request.id, ok: false, error: error instanceof Error ? error.message : String(error) };
    }
  };
}

function isRequest(value: unknown): value is PilotMcpRequest {
  const item = value as PilotMcpRequest | null;
  return Boolean(item) && typeof item!.id === "string" && typeof item!.tool === "string" && (item!.args === undefined || (typeof item!.args === "object" && item!.args !== null));
}

let installed: (() => void) | null = null;

/**
 * Listen for MCP requests from the main process and tell it the page is ready.
 * Idempotent; returns the uninstaller. Does nothing outside the desktop app.
 */
export function installPilotMcpBridge(options: HandlerOptions & { plugin?: PilotMcpPlugin | null; target?: Pick<Window, "addEventListener" | "removeEventListener"> } = {}): () => void {
  if (installed) return installed;
  const plugin = options.plugin === undefined ? pilotMcpPlugin() : options.plugin;
  const target = options.target ?? (typeof window === "undefined" ? null : window);
  if (!plugin || !target) return () => undefined;
  const handle = createPilotMcpHandler(options);
  const listener = (event: Event) => {
    const detail = (event as CustomEvent<unknown>).detail;
    if (!isRequest(detail)) return;
    void handle(detail).then((reply) => plugin.pilotMcpRespond(reply)).catch(() => undefined);
  };
  target.addEventListener(PILOT_MCP_REQUEST_EVENT, listener);
  void plugin.pilotMcpReady({ ready: true }).catch(() => undefined);
  installed = () => {
    target.removeEventListener(PILOT_MCP_REQUEST_EVENT, listener);
    void plugin.pilotMcpReady({ ready: false }).catch(() => undefined);
    installed = null;
  };
  return installed;
}

export const PILOT_MCP_LAUNCHER = "client/scripts/hannah-pilot-mcp.mjs";

/** Copy-paste setup for other agents. `token` may be a mask for display; copy with the real one. */
export function pilotMcpSnippets({ url, token, launcher = `/path/to/HANNAH/${PILOT_MCP_LAUNCHER}` }: { url: string; token: string; launcher?: string }) {
  return [
    { id: "claude-http", label: "Claude Code", text: `claude mcp add --transport http hannah ${url} --header "Authorization: Bearer ${token}"` },
    { id: "claude-stdio", label: "Claude Code (stdio launcher)", text: `claude mcp add hannah -- node ${launcher}` },
    { id: "codex", label: "Codex (~/.codex/config.toml)", text: `[mcp_servers.hannah]\ncommand = "node"\nargs = ["${launcher}"]` },
    { id: "codex-http", label: "Codex over HTTP (~/.codex/config.toml; export HANNAH_PILOT_MCP_TOKEN first)", text: `[mcp_servers.hannah]\nurl = "${url}"\nbearer_token_env_var = "HANNAH_PILOT_MCP_TOKEN"` },
    { id: "cursor", label: "Cursor (.cursor/mcp.json)", text: JSON.stringify({ mcpServers: { hannah: { url, headers: { Authorization: `Bearer ${token}` } } } }, null, 2) },
  ];
}
