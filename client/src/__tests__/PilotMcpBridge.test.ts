import { describe, expect, it, vi } from "vitest";
import type { PilotEngine, PilotMode, PilotRun } from "../services/pilot/protocol";
import { createPilotMcpHandler, installPilotMcpBridge, NO_ENGINE, PILOT_MCP_REQUEST_EVENT, runSnapshot, type PilotMcpPlugin, type PilotMcpReply } from "../services/pilot/mcpBridge";

const baseRun = (overrides: Partial<PilotRun> = {}): PilotRun => ({ id: "run-1", request: "open notes", mode: "background", state: "planning", startedAt: 1, finishedAt: null, steps: [], summary: null, error: null, sharing: null, ...overrides });

/** A fake engine: runs appear through subscribe, finish when `finish` is called. */
function fakeEngine({ instant = false } = {}) {
  let mode: PilotMode = "background";
  let current: PilotRun | null = null;
  const runs: PilotRun[] = [];
  const listeners = new Set<(run: PilotRun | null) => void>();
  const finishers: Array<(run: PilotRun) => void> = [];
  const calls: Array<[string, unknown]> = [];
  let seq = 0;
  const publish = () => { for (const listener of listeners) listener(current); };
  const start = (request: string, runMode?: PilotMode) => {
    const run = baseRun({ id: `run-${++seq}`, request, mode: runMode ?? mode, state: instant ? "done" : "planning" });
    current = run;
    runs.push(run);
    publish();
    if (instant) return Promise.resolve(run);
    return new Promise<PilotRun>((resolve) => finishers.push((done) => resolve(done)));
  };
  const engine: PilotEngine = {
    run: vi.fn(async (text: string, options?: { mode?: PilotMode }) => { calls.push(["run", { text, options }]); return start(text, options?.mode); }),
    act: vi.fn(async (lines: string[], options?: { mode?: PilotMode }) => { calls.push(["act", { lines, options }]); return start(lines.join("; "), options?.mode); }),
    decide: vi.fn(async (questions) => questions.map((question) => ({ kind: question.kind, answer: true, confidence: 0.8, via: "heuristic" as const }))),
    stop: vi.fn(() => { if (current) { current = { ...current, state: "stopped" }; runs[runs.length - 1] = current; publish(); } }),
    mode: () => mode,
    setMode: vi.fn((next: PilotMode) => { mode = next; }),
    current: () => current,
    runs: () => [...runs],
    timings: () => [],
    subscribe: (listener) => { listeners.add(listener); return () => listeners.delete(listener); },
  };
  const finish = (state: PilotRun["state"] = "done") => {
    if (!current) return;
    current = { ...current, state, finishedAt: 5, summary: "Done." };
    runs[runs.length - 1] = current;
    publish();
    finishers.shift()?.(current);
  };
  return { engine, finish, calls };
}

const request = (tool: string, args: Record<string, unknown> = {}) => ({ id: "r1", tool, args });
const ok = (reply: PilotMcpReply) => {
  if (!reply.ok) throw new Error(reply.error);
  return reply.result as Record<string, any>;
};

describe("Pilot MCP bridge (page side)", () => {
  it("answers a clear error when there is no engine", async () => {
    const handle = createPilotMcpHandler({ engine: () => null });
    const reply = await handle(request("hannah_tasks"));
    expect(reply).toEqual({ id: "r1", ok: false, error: NO_ENGINE });
  });

  it("starts a task and answers with its id at once, through the engine's own run()", async () => {
    const { engine, finish } = fakeEngine();
    const handle = createPilotMcpHandler({ engine: () => engine, runIdWaitMs: 200 });
    const started = ok(await handle(request("hannah_run_task", { text: "open notes", mode: "dry-run" })));
    expect(engine.run).toHaveBeenCalledWith("open notes", { mode: "dry-run" });
    expect(started.run).toMatchObject({ id: "run-1", state: "planning", mode: "dry-run" });
    // A second task while one runs is refused, not queued behind the person's back.
    const second = await handle(request("hannah_run_task", { text: "again" }));
    expect(second.ok).toBe(false);
    finish();
    const status = ok(await handle(request("hannah_task_status", { id: "run-1" })));
    expect(status.run).toMatchObject({ state: "done", summary: "Done." });
    expect((await handle(request("hannah_task_status", { id: "nope" }))).ok).toBe(false);
  });

  it("act waits for its lines to finish, up to a limit", async () => {
    const { engine, finish } = fakeEngine();
    const handle = createPilotMcpHandler({ engine: () => engine, runIdWaitMs: 200, actWaitMs: 30 });
    const pending = ok(await handle(request("hannah_act", { lines: ["press cmd+t"] })));
    expect(engine.act).toHaveBeenCalledWith(["press cmd+t"], undefined);
    expect(pending.run.state).toBe("planning");
    finish();
    const instant = fakeEngine({ instant: true });
    const quick = createPilotMcpHandler({ engine: () => instant.engine, runIdWaitMs: 200, actWaitMs: 1000 });
    expect(ok(await quick(request("hannah_act", { lines: ["scroll 1 1 0 3"], mode: "guide" }))).run).toMatchObject({ state: "done", mode: "guide" });
  });

  it("changes the mode only while idle", async () => {
    const { engine, finish } = fakeEngine();
    const handle = createPilotMcpHandler({ engine: () => engine, runIdWaitMs: 200 });
    await handle(request("hannah_run_task", { text: "open notes" }));
    const refused = await handle(request("hannah_set_mode", { mode: "drive" }));
    expect(refused.ok).toBe(false);
    expect(engine.setMode).not.toHaveBeenCalled();
    finish();
    expect(ok(await handle(request("hannah_set_mode", { mode: "guide" }))).mode).toBe("guide");
    expect((await handle(request("hannah_set_mode", { mode: "god" }))).ok).toBe(false);
  });

  it("observes, lists, decides and stops", async () => {
    const { engine } = fakeEngine();
    const observe = vi.fn(async () => ({ frame: { base64: "QUJD", mediaType: "image/jpeg" as const, width: 2, height: 1, capturedAt: 3 }, app: "Notes" }));
    const handle = createPilotMcpHandler({ engine: () => engine, observe, runIdWaitMs: 200 });
    expect(ok(await handle(request("hannah_observe")))).toMatchObject({ app: "Notes", mode: "background", current: null, frame: { base64: "QUJD" } });
    await handle(request("hannah_run_task", { text: "open notes" }));
    expect(ok(await handle(request("hannah_tasks"))).runs).toHaveLength(1);
    expect(ok(await handle(request("hannah_decide", { questions: [{ kind: "done", goal: "x" }] }))).answers[0].answer).toBe(true);
    expect(ok(await handle(request("hannah_stop", { reason: "enough" }))).current.state).toBe("stopped");
    expect(engine.stop).toHaveBeenCalledWith("enough");
    expect(ok(await handle(request("state"))).current.state).toBe("stopped");
    expect((await handle(request("hannah_format_disk"))).ok).toBe(false);
  });

  it("keeps snapshots bounded", () => {
    const steps = Array.from({ length: 100 }, (_, index) => ({ line: `wait ${index}`, outcome: "ran" as const, at: index }));
    const snapshot = runSnapshot(baseRun({ steps, request: "x".repeat(5000) }))!;
    expect(snapshot.steps).toHaveLength(60);
    expect(snapshot.request).toHaveLength(2000);
    expect(runSnapshot(null)).toBeNull();
  });

  it("listens for requests from the main process and answers through the plugin", async () => {
    const { engine } = fakeEngine();
    const replies: PilotMcpReply[] = [];
    const plugin = {
      pilotMcpReady: vi.fn(async ({ ready }: { ready: boolean }) => ({ ready })),
      pilotMcpRespond: vi.fn(async (reply: PilotMcpReply) => { replies.push(reply); return { accepted: true }; }),
    } as unknown as PilotMcpPlugin;
    const target = new EventTarget();
    const uninstall = installPilotMcpBridge({ plugin, target: target as unknown as Window, engine: () => engine });
    expect(plugin.pilotMcpReady).toHaveBeenCalledWith({ ready: true });
    expect(installPilotMcpBridge({ plugin, target: target as unknown as Window })).toBe(uninstall);
    target.dispatchEvent(new CustomEvent(PILOT_MCP_REQUEST_EVENT, { detail: { id: "m1", tool: "hannah_tasks", args: {} } }));
    target.dispatchEvent(new CustomEvent(PILOT_MCP_REQUEST_EVENT, { detail: { tool: "hannah_tasks" } }));
    await vi.waitFor(() => expect(replies).toHaveLength(1));
    expect(replies[0]).toMatchObject({ id: "m1", ok: true });
    uninstall();
    expect(plugin.pilotMcpReady).toHaveBeenLastCalledWith({ ready: false });
  });
});
