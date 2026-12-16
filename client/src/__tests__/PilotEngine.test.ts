import { describe, expect, it, vi } from "vitest";
import type { ControlElement } from "../services/DesktopFiles";
import { createPilotEngine, elementsForPlanner, type PilotEngineOptions } from "../services/pilot/engine";
import type { OverlayMessage, PilotCommand, PilotHost, PilotObservation, PilotRun } from "../services/pilot/protocol";
import { memoryStorage } from "../services/pilot/storage";

const PNG = "iVBORw0KGgoAAAANSUhEUg==";

function observation(over: Partial<PilotObservation> = {}, elements: ControlElement[] = [{ path: "w/b1", role: "AXButton", label: "Sort" }, { path: "w/f1", role: "AXTextField", label: "Name", value: "x" }]): PilotObservation {
  return {
    observationId: `obs-${Math.random().toString(36).slice(2, 6)}`, observedAt: 1, app: { name: "Finder", bundleId: "com.apple.finder" }, window: { title: "Downloads", index: 0 }, windows: [],
    focused: null, dialogs: [], errors: [], text: "", elements, truncated: false,
    frame: { base64: PNG, mediaType: "image/png", width: 1000, height: 800, capturedAt: 1, changed: true }, ...over,
  };
}

type FakeHost = PilotHost & {
  performed: Array<{ command: PilotCommand; context: { mode: string; observationId: string; elementPath?: string } }>;
  overlays: OverlayMessage[];
  confirms: string[];
  fireStop(): void;
  fireInput(): void;
  observeCalls: number;
};

function fakeHost({ observe, confirm = async () => true, perform }: { observe?: () => PilotObservation; confirm?: (summary: string) => Promise<boolean>; perform?: (command: PilotCommand) => Promise<{ ok: boolean; message: string }> } = {}): FakeHost {
  const stop = new Set<() => void>();
  const input = new Set<() => void>();
  const host: FakeHost = {
    performed: [], overlays: [], confirms: [], observeCalls: 0,
    async observe() { host.observeCalls += 1; return observe ? observe() : observation(); },
    async perform(command, context) { host.performed.push({ command, context }); return perform ? perform(command) : { ok: true, message: "ok" }; },
    overlay(message) { host.overlays.push(message); },
    async confirm(summary) { host.confirms.push(summary); return confirm(summary); },
    onStop(listener) { stop.add(listener); return () => stop.delete(listener); },
    onUserInput(listener) { input.add(listener); return () => input.delete(listener); },
    onPushToTalk() { return () => undefined; },
    async status() { return { available: true, reason: null }; },
    fireStop() { for (const listener of stop) listener(); },
    fireInput() { for (const listener of input) listener(); },
  };
  return host;
}

/** A fetch whose plan responses stream the given chunks; `gate` lets a test hold the stream open. */
function planFetch(turns: Array<{ chunks: string[]; hold?: Promise<void>; holdAfter?: number }>, decide?: () => Response) {
  const calls: Array<{ url: string; body: any; signal?: AbortSignal | null }> = [];
  let turn = 0;
  const fetchImpl = vi.fn(async (url: string | URL | Request, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body || "{}"));
    calls.push({ url: String(url), body, signal: init?.signal });
    if (String(url).endsWith("/api/pilot/decide")) return decide ? decide() : new Response("{}", { status: 503 });
    const spec = turns[Math.min(turn, turns.length - 1)];
    turn += 1;
    const encoder = new TextEncoder();
    const signal = init?.signal;
    const stream = new ReadableStream<Uint8Array>({
      async start(controller) {
        for (let i = 0; i < spec.chunks.length; i += 1) {
          if (spec.hold && spec.holdAfter === i) {
            await Promise.race([spec.hold, new Promise<void>((resolve) => signal?.addEventListener("abort", () => resolve()))]);
            if (signal?.aborted) { controller.error(new DOMException("aborted", "AbortError")); return; }
          }
          controller.enqueue(encoder.encode(spec.chunks[i]));
          await new Promise((resolve) => setTimeout(resolve, 1));
        }
        controller.close();
      },
    });
    return new Response(stream, { status: 200, headers: { "Content-Type": "text/plain" } });
  });
  return { fetchImpl: fetchImpl as unknown as typeof fetch, calls };
}

const options = (over: Partial<PilotEngineOptions> = {}): PilotEngineOptions => ({
  apiUrl: (path) => `http://hannah.test${path}`, platform: "macos", storage: memoryStorage(), confirmCountdownMs: 10, routing: () => null, providerName: () => "Anthropic", ...over,
});

describe("Pilot engine: instant commands", () => {
  it("runs an instant command with no model call, through the gate", async () => {
    const host = fakeHost();
    const { fetchImpl, calls } = planFetch([]);
    const engine = createPilotEngine(host, options({ fetchImpl }));
    const run = await engine.run("zoom in");
    expect(run.state).toBe("done");
    expect(calls).toHaveLength(0);
    expect(host.performed.map((p) => p.command)).toEqual([{ kind: "press", keys: ["cmd", "="] }]);
    expect(engine.timings(run.id)).toHaveLength(1);
    expect(engine.timings(run.id)[0].command).toBe("instant");
  });

  it("scrolls at the pointer, then 'again' repeats and 'a little more' halves it", async () => {
    let clock = 1_000;
    const host = fakeHost();
    const engine = createPilotEngine(host, options({ now: () => clock }));
    await engine.run("scroll down", { pointer: { x: 10, y: 20 } });
    clock += 2_000;
    await engine.run("again", { pointer: { x: 10, y: 20 } });
    clock += 2_000;
    await engine.run("a little more", { pointer: { x: 10, y: 20 } });
    expect(host.performed.map((p) => p.command)).toEqual([
      { kind: "scroll", x: 10, y: 20, dx: 0, dy: 360 },
      { kind: "scroll", x: 10, y: 20, dx: 0, dy: 360 },
      { kind: "scroll", x: 10, y: 20, dx: 0, dy: 180 },
    ]);
  });

  it("looks once to find the frame size when there's no pointer", async () => {
    const host = fakeHost();
    const engine = createPilotEngine(host, options());
    const run = await engine.run("scroll up");
    expect(run.state).toBe("done");
    expect(host.performed[0].command).toEqual({ kind: "scroll", x: 500, y: 400, dx: 0, dy: -360 });
  });

  it("refuses 'click' without a pointer, plainly", async () => {
    const host = fakeHost();
    const run = await createPilotEngine(host, options()).run("click");
    expect(run.state).toBe("failed");
    expect(run.error).toMatch(/Point at what to click/);
    expect(host.performed).toHaveLength(0);
  });

  it("uses Ctrl on Windows", async () => {
    const host = fakeHost();
    await createPilotEngine(host, options({ platform: "windows" })).run("zoom out");
    expect(host.performed[0].command).toEqual({ kind: "press", keys: ["ctrl", "-"] });
  });
});

describe("Pilot engine: planner", () => {
  it("performs the first line before the stream ends", async () => {
    let release!: () => void;
    const hold = new Promise<void>((resolve) => { release = resolve; });
    const { fetchImpl, calls } = planFetch([{ chunks: ["press #", "1\n", 'done "sorted"\n'], hold, holdAfter: 2 }]);
    const host = fakeHost();
    const engine = createPilotEngine(host, options({ fetchImpl }));
    const pending = engine.run("sort my downloads by date");
    await vi.waitFor(() => expect(host.performed).toHaveLength(1));
    expect(engine.current()?.state).toBe("acting");
    expect(host.performed[0]).toMatchObject({ command: { kind: "press-element", element: 1 }, context: { mode: "background", elementPath: "w/b1" } });
    release();
    const run = await pending;
    expect(run.state).toBe("done");
    expect(run.summary).toBe("sorted");
    expect(run.sharing).toEqual({ provider: "Anthropic", scope: "whole-screen" });
    expect(calls[0].url).toBe("http://hannah.test/api/pilot/plan");
    expect(calls[0].body).toMatchObject({ request: "sort my downloads by date", mode: "background", platform: "macos", app: "Finder", frame: { base64: PNG, mediaType: "image/png", width: 1000, height: 800 } });
    expect(calls[0].body.elements[0]).toEqual({ n: 1, role: "Button", label: "Sort" });
    const timing = engine.timings(run.id)[0];
    expect(timing.command).toBe("press-element");
  });

  it("never sends a secure field's value to the planner, and sends this app's notes only", async () => {
    const storage = memoryStorage();
    storage.setItem("hannah.pilot.appNotes", JSON.stringify({ Finder: ["Sort by date added"], Mail: ["Sign as Sam"] }));
    const { fetchImpl, calls } = planFetch([{ chunks: ["done\n"] }]);
    const host = fakeHost({ observe: () => observation({}, [{ path: "p", role: "AXSecureTextField", label: "Password", value: "hunter2" }, { path: "q", role: "AXTextField", label: "Code", value: "abc", secure: true }]) });
    await createPilotEngine(host, options({ fetchImpl, storage })).run("log me in");
    const body = calls[0].body;
    expect(JSON.stringify(body)).not.toMatch(/hunter2|"abc"/);
    expect(body.elements[0]).toMatchObject({ n: 1, secure: true });
    expect(body.notes).toEqual(["Sort by date added"]);
    expect(elementsForPlanner(null)).toEqual([]);
  });

  it("Esc twice aborts the request, releases held keys and stops", async () => {
    const hold = new Promise<void>(() => undefined);
    const { fetchImpl, calls } = planFetch([{ chunks: ["hold shift\n", "click 5 5\n"], hold, holdAfter: 1 }]);
    const host = fakeHost();
    const engine = createPilotEngine(host, options({ fetchImpl }));
    const pending = engine.run("select some files");
    await vi.waitFor(() => expect(host.performed).toHaveLength(1));
    host.fireStop();
    const run = await pending;
    expect(run.state).toBe("stopped");
    expect(calls[0].signal?.aborted).toBe(true);
    expect(host.performed.map((p) => p.command.kind)).toEqual(["hold-key", "release-key"]);
    expect(engine.current()).toBeNull();
  });

  it("refuses an element that changed before acting", async () => {
    let looks = 0;
    const host = fakeHost({ observe: () => {
      looks += 1;
      return looks === 1 ? observation() : observation({}, [{ path: "w/b1", role: "AXButton", label: "Delete all" }]);
    } });
    const { fetchImpl } = planFetch([{ chunks: ["press #1\n", "done\n"] }]);
    const run = await createPilotEngine(host, options({ fetchImpl })).run("sort");
    expect(host.performed).toHaveLength(0);
    expect(run.steps[0]).toMatchObject({ line: "press #1", outcome: "refused" });
    expect(run.steps[0].detail).toMatch(/changed or is gone/);
  });

  it("refuses an element number that isn't on screen", async () => {
    const { fetchImpl } = planFetch([{ chunks: ["press #9\ndone\n"] }]);
    const host = fakeHost();
    const run = await createPilotEngine(host, options({ fetchImpl })).run("sort");
    expect(run.steps[0]).toMatchObject({ outcome: "refused", detail: "Element #9 isn't on screen." });
    expect(host.performed).toHaveLength(0);
  });

  it("asks before sending; a no means nothing is performed and the run stops", async () => {
    const host = fakeHost({ observe: () => observation({}, [{ path: "send", role: "AXButton", label: "Send" }]), confirm: async () => false });
    const { fetchImpl } = planFetch([{ chunks: ["press #1\n", "click 1 1\n"] }]);
    const run = await createPilotEngine(host, options({ fetchImpl })).run("send it");
    expect(host.confirms).toHaveLength(1);
    expect(host.confirms[0]).toMatch(/Send/);
    expect(host.performed).toHaveLength(0);
    expect(run.state).toBe("stopped");
    expect(run.steps[0].outcome).toBe("declined");
  });

  it("a yes performs it", async () => {
    const host = fakeHost({ observe: () => observation({}, [{ path: "send", role: "AXButton", label: "Send" }]) });
    const { fetchImpl } = planFetch([{ chunks: ["press #1\ndone\n"] }]);
    const states: string[] = [];
    const engine = createPilotEngine(host, options({ fetchImpl }));
    engine.subscribe((run) => { if (run) states.push(run.state); });
    const run = await engine.run("send it");
    expect(host.performed).toHaveLength(1);
    expect(run.state).toBe("done");
    expect(states).toContain("waiting-confirmation");
  });

  it("Dry-run performs nothing and says what would ask", async () => {
    const host = fakeHost({ observe: () => observation({}, [{ path: "send", role: "AXButton", label: "Send" }]) });
    const { fetchImpl } = planFetch([{ chunks: ['click 10 10\npress #1\ntype "x"\ndone "planned"\n'] }]);
    const run = await createPilotEngine(host, options({ fetchImpl })).run("send it", { mode: "dry-run" });
    expect(host.performed).toHaveLength(0);
    expect(host.confirms).toHaveLength(0);
    expect(run.steps.map((s) => s.outcome)).toEqual(["dry-run", "dry-run", "dry-run", "ran"]);
    expect(run.steps[1].detail).toMatch(/Would ask first/);
    expect(host.overlays).toContainEqual({ kind: "target", x: 10, y: 10, state: "planning" });
  });

  it("Guide refuses acting lines and draws ink", async () => {
    const host = fakeHost({ observe: () => observation({}, [{ path: "b", role: "AXButton", label: "Apply", frame: { x: 10, y: 20, width: 40, height: 20 } }]) });
    const { fetchImpl, calls } = planFetch([{ chunks: ['click 1 1\npoint #1 "Apply"\nsay "Click Apply"\ndone\n'] }]);
    const engine = createPilotEngine(host, options({ fetchImpl }));
    engine.setMode("guide");
    const run = await engine.run("how do I apply the filter?");
    expect(calls[0].body.mode).toBe("guide");
    expect(host.performed).toHaveLength(0);
    expect(run.steps.map((s) => s.outcome)).toEqual(["refused", "ink", "said", "ran"]);
    expect(host.overlays).toContainEqual({ kind: "ink", shape: "point", x: 30, y: 30, label: "Apply" });
    expect(host.overlays).toContainEqual({ kind: "bubble", text: "Click Apply" });
  });

  it("reports malformed lines, ignores prose, and continues after the stream with a fresh look", async () => {
    const { fetchImpl, calls } = planFetch([{ chunks: ["Sure, here's the plan:\nclick 1\nclick 5 5\n"] }, { chunks: ['done "ok"\n'] }]);
    const host = fakeHost();
    const run = await createPilotEngine(host, options({ fetchImpl })).run("do it");
    expect(run.state).toBe("done");
    expect(run.steps.map((s) => [s.line, s.outcome])).toEqual([["click 1", "failed"], ["click 5 5", "ran"], ['done "ok"', "ran"]]);
    const plans = calls.filter((c) => c.url.endsWith("/plan"));
    expect(plans).toHaveLength(2);
    expect(plans[1].body.history.map((h: { line: string }) => h.line)).toEqual(["click 1", "click 5 5"]);
    expect(calls.some((c) => c.url.endsWith("/decide"))).toBe(true);
  });

  it("stops when the decision lane says the goal is met", async () => {
    const { fetchImpl } = planFetch([{ chunks: ["click 5 5\n"] }], () => new Response(JSON.stringify({ answers: [{ kind: "done", answer: true, confidence: 0.9 }] }), { status: 200 }));
    const run = await createPilotEngine(fakeHost(), options({ fetchImpl })).run("do it");
    expect(run.state).toBe("done");
  });

  it("gives up after the turn limit, and when a turn has nothing runnable", async () => {
    const { fetchImpl } = planFetch([{ chunks: ["click 5 5\n"] }]);
    const run = await createPilotEngine(fakeHost(), options({ fetchImpl, maxTurns: 3 })).run("do it");
    expect(run.state).toBe("failed");
    expect(run.error).toMatch(/3 rounds/);
    const empty = planFetch([{ chunks: ["I can't see anything useful.\n"] }]);
    const stale = await createPilotEngine(fakeHost(), options({ fetchImpl: empty.fetchImpl })).run("do it");
    expect(stale.state).toBe("failed");
    expect(stale.error).toMatch(/no next step/);
  });

  it("fails plainly when the server refuses the plan", async () => {
    const fetchImpl = (async () => new Response(JSON.stringify({ error: "No vision model." }), { status: 503 })) as unknown as typeof fetch;
    const run = await createPilotEngine(fakeHost(), options({ fetchImpl })).run("do it");
    expect(run).toMatchObject({ state: "failed", error: "No vision model." });
  });

  it("in Drive, touching the mouse stops the run", async () => {
    const hold = new Promise<void>(() => undefined);
    const { fetchImpl } = planFetch([{ chunks: ["click 5 5\n", "click 6 6\n"], hold, holdAfter: 1 }]);
    const host = fakeHost();
    const engine = createPilotEngine(host, options({ fetchImpl, allowDrive: () => true }));
    const pending = engine.run("do it", { mode: "drive" });
    await vi.waitFor(() => expect(host.performed).toHaveLength(1));
    host.fireInput();
    const run = await pending;
    expect(run.state).toBe("stopped");
    expect(run.summary).toMatch(/took over/);
  });

  it("Drive needs the setting", async () => {
    const engine = createPilotEngine(fakeHost(), options());
    expect(() => engine.setMode("drive")).toThrow(/Allow Drive mode/);
    const run = await engine.run("zoom in", { mode: "drive" });
    expect(run.state).toBe("failed");
    expect(engine.mode()).toBe("background");
  });

  it("says why when the computer can't act", async () => {
    const host = fakeHost();
    host.status = async () => ({ available: false, reason: "Turn on Accessibility for HANNAH." });
    const run = await createPilotEngine(host, options()).run("zoom in");
    expect(run).toMatchObject({ state: "failed", error: "Turn on Accessibility for HANNAH." });
  });
});

describe("Pilot engine: act and decide", () => {
  it("act runs lines through the same parse, gate and perform path", async () => {
    const host = fakeHost({ observe: () => observation({}, [{ path: "del", role: "AXButton", label: "Delete" }]), confirm: async () => true });
    const engine = createPilotEngine(host, options());
    const run = await engine.act(["click 1 2", "nonsense here", "press cmd+shift+q", "press #1", 'done "ok"', "click 3 4"]);
    expect(run.state).toBe("done");
    expect(host.performed.map((p) => p.command.kind)).toEqual(["click", "press-element"]);
    expect(host.confirms).toHaveLength(1);
    expect(run.steps.map((s) => s.outcome)).toEqual(["ran", "refused", "ran", "ran"]);
    const guide = await engine.act(["click 1 2"], { mode: "guide" });
    expect(guide.steps[0].outcome).toBe("refused");
  });

  it("decide uses the model when it answers in shape, else the heuristic", async () => {
    const good = (async () => new Response(JSON.stringify({ answers: [{ kind: "for-me", answer: false, confidence: 0.9 }] }), { status: 200 })) as unknown as typeof fetch;
    expect(await createPilotEngine(fakeHost(), options({ fetchImpl: good })).decide([{ kind: "for-me", transcript: "mm-hm" }])).toEqual([{ kind: "for-me", answer: false, confidence: 0.9, via: "model" }]);
    const down = (async () => new Response("{}", { status: 503 })) as unknown as typeof fetch;
    const answers = await createPilotEngine(fakeHost(), options({ fetchImpl: down })).decide([
      { kind: "for-me", transcript: "Hannah, open Notes" },
      { kind: "risky", command: "press cmd+q" },
      { kind: "risky", command: "scroll 1 1 0 5" },
      { kind: "pick", question: "which?", options: ["A", "B"] },
    ]);
    expect(answers.map((a) => [a.answer, a.via])).toEqual([[true, "heuristic"], [true, "heuristic"], [false, "heuristic"], ["A", "heuristic"]]);
    const offline = (async () => { throw new TypeError("offline"); }) as unknown as typeof fetch;
    expect((await createPilotEngine(fakeHost(), options({ fetchImpl: offline })).decide([{ kind: "done", goal: "x" }]))[0].via).toBe("heuristic");
    await expect(createPilotEngine(fakeHost(), options()).decide([{ kind: "pick", question: "q", options: [] }])).rejects.toThrow(/well-formed/);
  });

  it("keeps recent runs and publishes copies", async () => {
    const engine = createPilotEngine(fakeHost(), options());
    const seen: Array<PilotRun | null> = [];
    const unsubscribe = engine.subscribe((run) => seen.push(run));
    await engine.run("zoom in");
    unsubscribe();
    await engine.run("zoom out");
    expect(engine.runs()).toHaveLength(2);
    expect(seen.length).toBeGreaterThan(0);
    expect(seen.every((run) => run?.request === "zoom in")).toBe(true);
    seen[0]!.steps.push({ line: "x", outcome: "ran", at: 0 });
    expect(engine.runs()[0].steps.some((s) => s.line === "x")).toBe(false);
  });
});
