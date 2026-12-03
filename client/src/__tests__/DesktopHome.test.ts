import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

// The desktop home's loaders against scripted sources: each card's ok, empty,
// unavailable and timeout paths, and no call at all when signed out. No
// server, HANNAH OS service or device runs here.
const storage = new Map<string, string>();
vi.stubGlobal("localStorage", { getItem: (key: string) => storage.get(key) ?? null, setItem: (key: string, value: string) => { storage.set(key, value); }, removeItem: (key: string) => { storage.delete(key); } });
vi.stubGlobal("window", Object.assign(new EventTarget(), { localStorage: globalThis.localStorage, confirm: vi.fn(() => true) }));
vi.mock("@capacitor/core", () => ({ Capacitor: { isNativePlatform: () => false, getPlatform: () => "web" }, registerPlugin: () => ({}) }));
vi.mock("@capacitor/dialog", () => ({ Dialog: { confirm: vi.fn() } }));
vi.mock("../services/DesktopBridge", () => ({ getDesktopBridge: () => null }));
vi.mock("../services/DeviceTasks", () => ({ DeviceTasks: { requestApproval: async () => null } }));

import {
  agentsCard, CHECK_COMPUTER_PROMPT, failureReason, HomeTimeoutError, loadDevices, loadNotifications, loadProjects, loadResources, loadWorkforce,
  normalizeSummary, quickActions, RESOURCES_OFF_HANNAH_OS, targetHref, tasksCard, withTimeout, type HomeDeps,
} from "../services/desktopHome";
import { HomeCard } from "../components/home/HomeCard";
import { QuickActionsCard } from "../components/home/QuickActionsCard";
import { ResourcesCard } from "../components/home/ResourcesCard";
import { CardBoundary, CARD_FAILED_DEFAULT, COMPANION_SCENE_FAILED } from "../components/home/CardBoundary";
import { CompanionCard } from "../components/home/CompanionCard";
import { HOME_HIDDEN_KEY, HomeView, readHomeHidden } from "../components/home/DesktopHome";
import { pathForScreen } from "../routes";

const never = <T,>() => new Promise<T>(() => undefined);

function task(over: Record<string, unknown> = {}) {
  return {
    id: "t1", parentId: null, botId: "b1", teamId: null, title: "Draft the launch notes", objective: "", status: "running", depth: 0, dependsOn: [], inputs: null,
    deliverable: "", acceptance: "", deadline: null, priority: "normal", project: "", result: null, error: null, createdAt: 1, updatedAt: 1_000, startedAt: 1, finishedAt: null,
    ...over,
  };
}

/** Every source answers well and empty unless a test says otherwise; every call is a spy. */
function deps(over: { signedIn?: boolean; workforce?: Partial<HomeDeps["workforce"]>; projects?: Partial<HomeDeps["projects"]>; hannahOS?: Partial<HomeDeps["hannahOS"]>; devices?: Partial<HomeDeps["devices"]> } = {}): HomeDeps {
  return {
    signedIn: () => over.signedIn ?? true,
    workforce: {
      tasks: vi.fn(async () => ({ tasks: [] })),
      bots: vi.fn(async () => ({ bots: [{ id: "b1", name: "Researcher" }] as never })),
      approvals: vi.fn(async () => ({ approvals: [] })),
      notifications: vi.fn(async () => ({ notifications: [] })),
      ...over.workforce,
    },
    projects: { list: vi.fn(() => []), chats: vi.fn(() => []), ...over.projects },
    hannahOS: { hasBridge: vi.fn(() => true), available: vi.fn(async () => true), summary: vi.fn(async () => ({})), ...over.hannahOS },
    devices: { inventory: vi.fn(async () => ({ items: [], counts: { total: 0, online: 0, robots: 0, robotsOnline: 0, hubs: 0, hubsOnline: 0, devices: 0, devicesOnline: 0 } })), ...over.devices },
  };
}

afterEach(() => { vi.useRealTimers(); });

describe("withTimeout", () => {
  it("passes the answer through and stops its timer", async () => {
    vi.useFakeTimers();
    await expect(withTimeout(Promise.resolve(3), 50, "X")).resolves.toBe(3);
    expect(vi.getTimerCount()).toBe(0);
  });
  it("rejects with a timeout that names the source", async () => {
    vi.useFakeTimers();
    const pending = withTimeout(never<number>(), 2_000, "The task list");
    vi.advanceTimersByTime(2_000);
    await expect(pending).rejects.toBeInstanceOf(HomeTimeoutError);
    await expect(pending).rejects.toThrow("The task list didn't answer within 2 s.");
  });
  it("words failures for a person", () => {
    expect(failureReason("Devices", Object.assign(new Error("x"), { status: 401 }))).toMatch(/session ended/);
    expect(failureReason("Devices", Object.assign(new Error("x"), { status: 403 }))).toMatch(/can't read Devices/);
    expect(failureReason("Devices", new Error("offline"))).toBe("Devices couldn't be reached: offline");
    expect(failureReason("Devices", "??")).toBe("Devices couldn't be reached.");
  });
});

describe("running agents and open tasks", () => {
  it("signed out: unavailable, and nothing is called", async () => {
    const d = deps({ signedIn: false });
    const result = await loadWorkforce(d);
    expect(result).toEqual({ state: "unavailable", reason: expect.stringMatching(/Sign in/) });
    expect(d.workforce.tasks).not.toHaveBeenCalled();
    expect(d.workforce.bots).not.toHaveBeenCalled();
  });

  it("ok: running and stuck agent work, with teammate names, newest first; finished tasks are left out", async () => {
    const d = deps({ workforce: { tasks: async () => ({ tasks: [
      task({ id: "a", status: "running", updatedAt: 10 }),
      task({ id: "b", status: "waiting-approval", updatedAt: 30, title: "" , objective: "Send the invoice" }),
      task({ id: "c", status: "queued", botId: null, updatedAt: 20 }),
      task({ id: "d", status: "completed", updatedAt: 40 }),
      task({ id: "e", status: "blocked", error: "Needs a login", updatedAt: 5 }),
    ] as never }) } });
    const result = await loadWorkforce(d);
    expect(result.state).toBe("ok");
    if (result.state !== "ok") return;
    expect(result.data.open.map((line) => line.id)).toEqual(["b", "c", "a", "e"]);
    expect(result.data.open[0]).toMatchObject({ title: "Send the invoice", statusLabel: "Waiting for your approval", botName: "Researcher" });
    expect(result.data.agentsWorking).toBe(1);

    const agents = agentsCard(result);
    expect(agents.state).toBe("ok");
    if (agents.state === "ok") {
      expect(agents.data.running.map((line) => line.id)).toEqual(["a"]);
      expect(agents.data.stuck.map((line) => line.id)).toEqual(["b", "e"]);
      expect(agents.data.stuck[1].detail).toBe("Needs a login");
    }
    const tasks = tasksCard(result);
    expect(tasks.state === "ok" && tasks.data.counts).toEqual({ "waiting-approval": 1, queued: 1, running: 1, blocked: 1 });
  });

  it("ok without teammate names when the bot list fails", async () => {
    const result = await loadWorkforce(deps({ workforce: { tasks: async () => ({ tasks: [task()] as never }), bots: async () => { throw new Error("down"); } } }));
    expect(result.state === "ok" && result.data.namesMissing).toBe(true);
    expect(result.state === "ok" && result.data.open[0].botName).toBeNull();
  });

  it("empty: no open tasks; the agents card is empty when only unassigned tasks are open", async () => {
    const none = await loadWorkforce(deps({ workforce: { tasks: async () => ({ tasks: [task({ status: "completed" })] as never }) } }));
    expect(none.state).toBe("empty");
    expect(agentsCard(none).state).toBe("empty");
    expect(tasksCard(none).state).toBe("empty");
    const unassigned = await loadWorkforce(deps({ workforce: { tasks: async () => ({ tasks: [task({ botId: null, status: "queued" })] as never }) } }));
    expect(agentsCard(unassigned)).toEqual({ state: "empty", reason: "No teammate is working on anything right now." });
    expect(tasksCard(unassigned).state).toBe("ok");
  });

  it("unavailable: the server refuses, or answers in an unknown shape", async () => {
    const refused = await loadWorkforce(deps({ workforce: { tasks: async () => { throw Object.assign(new Error("Too many"), { status: 429 }); } } }));
    expect(refused).toEqual({ state: "unavailable", reason: "The task list couldn't be reached: Too many" });
    const odd = await loadWorkforce(deps({ workforce: { tasks: async () => ({ tasks: "nope" as never }) } }));
    expect(odd.state).toBe("unavailable");
    expect(agentsCard(odd)).toBe(odd);
  });

  it("timeout: a task list that never answers becomes unavailable after the card's limit", async () => {
    vi.useFakeTimers();
    const pending = loadWorkforce(deps({ workforce: { tasks: never, bots: never } }), { timeoutMs: 1_000 });
    await vi.advanceTimersByTimeAsync(1_000);
    expect(await pending).toEqual({ state: "unavailable", reason: "The task list didn't answer within 1 s." });
  });
});

describe("approvals and notifications", () => {
  const approval = { id: "ap1", title: "Send email to Sam", action: "email.send", risk: "high", status: "pending", requestedAt: 50, expiresAt: null, payload: { agent: { id: "b1", name: "Assistant" } } };
  const note = (id: string, createdAt: number, category = "completions") => ({ id, kind: "task.completed", category, text: `Done ${id}\nmore`, botId: null, taskId: null, createdAt, detail: null, deliveries: [] });

  it("signed out: unavailable, and nothing is called", async () => {
    const d = deps({ signedIn: false });
    expect((await loadNotifications(d)).state).toBe("unavailable");
    expect(d.workforce.approvals).not.toHaveBeenCalled();
    expect(d.workforce.notifications).not.toHaveBeenCalled();
  });

  it("ok: pending approvals with their agent, and the latest notifications, first lines only", async () => {
    const d = deps({ workforce: { approvals: async () => ({ approvals: [approval] as never }), notifications: async () => ({ notifications: [note("n1", 1), note("n2", 9, "failures")] as never }) } });
    const result = await loadNotifications(d);
    expect(result).toEqual({ state: "ok", data: {
      approvals: [{ id: "ap1", title: "Send email to Sam", risk: "high", agent: "Assistant", requestedAt: 50, expiresAt: null }],
      notifications: [{ id: "n2", category: "failures", text: "Done n2", createdAt: 9 }, { id: "n1", category: "completions", text: "Done n1", createdAt: 1 }],
    } });
  });

  it("ok with a note when one of the two sources fails", async () => {
    const result = await loadNotifications(deps({ workforce: { approvals: async () => ({ approvals: [approval] as never }), notifications: async () => { throw new Error("busy"); } } }));
    expect(result.state).toBe("ok");
    expect(result.reason).toBe("Notifications couldn't be reached: busy");
  });

  it("empty when nothing is waiting", async () => {
    expect(await loadNotifications(deps())).toEqual({ state: "empty", reason: "Nothing waiting for you." });
  });

  it("unavailable when both fail, or one fails and the other is empty", async () => {
    const down = async () => { throw new Error("down"); };
    expect((await loadNotifications(deps({ workforce: { approvals: down, notifications: down } }))).state).toBe("unavailable");
    expect(await loadNotifications(deps({ workforce: { approvals: down } }))).toEqual({ state: "unavailable", reason: "Approvals couldn't be reached: down" });
  });

  it("timeout", async () => {
    vi.useFakeTimers();
    const pending = loadNotifications(deps({ workforce: { approvals: never, notifications: never } }), { timeoutMs: 500 });
    await vi.advanceTimersByTimeAsync(500);
    expect(await pending).toEqual({ state: "unavailable", reason: "Approvals didn't answer within 0.5 s." });
  });
});

describe("projects and recent work", () => {
  const project = (id: string, name: string, updatedAt = 1) => ({ id, name, instructions: "", createdAt: 1, updatedAt });
  const chat = (id: string, projectId: string, updatedAt: number) => ({ id, projectId, title: `Chat ${id}`, messages: [], createdAt: 1, updatedAt });

  it("ok: projects by last activity and the newest chats with their project", () => {
    const result = loadProjects(deps({ projects: { list: () => [project("p1", "Thesis"), project("p2", "Garden")], chats: () => [chat("c1", "p1", 5), chat("c2", "p2", 9), chat("c3", "p1", 7)] } }));
    expect(result.state).toBe("ok");
    if (result.state !== "ok") return;
    expect(result.data.projects).toEqual([{ id: "p2", name: "Garden", chats: 1, updatedAt: 9 }, { id: "p1", name: "Thesis", chats: 2, updatedAt: 7 }]);
    expect(result.data.recent.map((item) => [item.id, item.projectName])).toEqual([["c2", "Garden"], ["c3", "Thesis"], ["c1", "Thesis"]]);
  });
  it("works signed out (projects live on this device)", () => {
    expect(loadProjects(deps({ signedIn: false, projects: { list: () => [project("p1", "Thesis")] } })).state).toBe("ok");
  });
  it("empty without projects", () => {
    expect(loadProjects(deps()).state).toBe("empty");
  });
  it("unavailable when storage can't be read", () => {
    const result = loadProjects(deps({ projects: { list: () => { throw new Error("blocked"); } } }));
    expect(result).toEqual({ state: "unavailable", reason: "This device's saved projects can't be read (blocked)." });
  });
});

describe("resources (HANNAH OS system.summary)", () => {
  const summary = {
    measuredAt: 1_700_000_000.5, platform: "linux", hostname: "hannah-box",
    cpu: { count: 8, load1: 2, load5: 1, load15: 1, runnable: 1, tasks: 300 },
    memory: { totalBytes: 16e9, availableBytes: 4e9, usedBytes: 12e9, usedPercent: 75 }, swap: null,
    disks: [{ path: "/boot", totalBytes: 1e9, usedBytes: 1e8, availableBytes: 9e8, usedPercent: 10 }, { path: "/", totalBytes: 5e11, usedBytes: 1e11, availableBytes: 4e11, usedPercent: 20 }],
    temperatures: [{ source: "thermal", id: "thermal_zone0", type: "x86_pkg_temp", celsius: 61.5, trips: [] }, { source: "hwmon", id: "nvme", label: "Composite", celsius: 44 }],
    battery: { name: "BAT0", type: "Battery", present: true, status: "Discharging", capacityPercent: 83, onExternalPower: false },
    uptimeSeconds: 100, network: [], reasons: { swap: "/proc/meminfo has no swap lines." },
  };

  it("off HANNAH OS: unavailable with the reason, and the service is never asked", async () => {
    const d = deps({ hannahOS: { hasBridge: () => false } });
    expect(await loadResources(d)).toEqual({ state: "unavailable", reason: RESOURCES_OFF_HANNAH_OS });
    expect(d.hannahOS.available).not.toHaveBeenCalled();
    expect(d.hannahOS.summary).not.toHaveBeenCalled();
  });
  it("unavailable when the Intelligence Service isn't running", async () => {
    const d = deps({ hannahOS: { available: async () => false } });
    expect((await loadResources(d)).state).toBe("unavailable");
    expect(d.hannahOS.summary).not.toHaveBeenCalled();
  });
  it("ok: measured values, root filesystem, hottest sensor, what wasn't measurable", async () => {
    const result = await loadResources(deps({ hannahOS: { summary: async () => summary } }));
    expect(result).toEqual({ state: "ok", data: {
      measuredAt: 1_700_000_000_500, hostname: "hannah-box",
      cpu: { count: 8, load1: 2, loadPercent: 25 },
      memory: { usedPercent: 75, usedBytes: 12e9, totalBytes: 16e9 },
      disk: { path: "/", usedPercent: 20, usedBytes: 1e11, totalBytes: 5e11 },
      battery: { percent: 83, status: "Discharging", onExternalPower: false },
      hottest: { label: "x86_pkg_temp", celsius: 61.5 },
      notMeasured: ["swap: /proc/meminfo has no swap lines."],
    } });
  });
  it("names a thermal zone by its type, an hwmon sensor by its label, else its id", () => {
    const hottest = (entry: Record<string, unknown>) => normalizeSummary({ temperatures: [entry] }).hottest;
    expect(hottest({ source: "thermal", id: "thermal_zone3", type: "acpitz", celsius: 50, trips: [] })).toEqual({ label: "acpitz", celsius: 50 });
    expect(hottest({ source: "hwmon", id: "coretemp/temp1", chip: "coretemp", label: "Package id 0", celsius: 55 })).toEqual({ label: "Package id 0", celsius: 55 });
    expect(hottest({ source: "thermal", id: "thermal_zone1", celsius: 40 })).toEqual({ label: "thermal_zone1", celsius: 40 });
  });
  it("keeps unmeasured sections null, never zero", () => {
    const snapshot = normalizeSummary({ cpu: { count: null }, memory: null, disks: null, battery: null, temperatures: null });
    expect(snapshot.cpu).toEqual({ count: null, load1: null, loadPercent: null });
    expect(snapshot.memory).toBeNull();
    expect(snapshot.disk).toBeNull();
  });
  it("empty when nothing was measurable", async () => {
    const result = await loadResources(deps({ hannahOS: { summary: async () => ({ cpu: null, memory: null, disks: null, reasons: { memory: "not Linux" } }) } }));
    expect(result).toEqual({ state: "empty", reason: "Nothing was measurable: memory: not Linux" });
  });
  it("unavailable when the service errors", async () => {
    const result = await loadResources(deps({ hannahOS: { summary: async () => { throw new Error("socket closed"); } } }));
    expect(result).toEqual({ state: "unavailable", reason: "HANNAH OS couldn't be reached: socket closed" });
  });
  it("timeout", async () => {
    vi.useFakeTimers();
    const pending = loadResources(deps({ hannahOS: { summary: never } }), { timeoutMs: 300 });
    await vi.advanceTimersByTimeAsync(300);
    expect(await pending).toEqual({ state: "unavailable", reason: "HANNAH OS didn't answer within 0.3 s." });
  });
});

describe("devices", () => {
  const item = (id: string, connection: string, kind = "device") => ({ id, kind, name: `Item ${id}`, status: "active", connection, category: "x", manufacturer: null, model: null, simulated: id === "sim", lastSeenAt: null });

  it("signed out: unavailable, and nothing is called", async () => {
    const d = deps({ signedIn: false });
    expect((await loadDevices(d)).state).toBe("unavailable");
    expect(d.devices.inventory).not.toHaveBeenCalled();
  });
  it("ok: online first, simulated marked, counts computed when the server leaves them out", async () => {
    const result = await loadDevices(deps({ devices: { inventory: async () => ({ items: [item("a", "offline"), item("sim", "online", "robot")] } as never) } }));
    expect(result.state).toBe("ok");
    if (result.state !== "ok") return;
    expect(result.data.items.map((entry) => [entry.id, entry.simulated])).toEqual([["sim", true], ["a", false]]);
    expect(result.data.counts).toMatchObject({ total: 2, online: 1, robots: 1, robotsOnline: 1, devices: 1, devicesOnline: 0 });
  });
  it("empty", async () => {
    expect((await loadDevices(deps())).state).toBe("empty");
  });
  it("unavailable on an error or an unknown shape", async () => {
    expect(await loadDevices(deps({ devices: { inventory: async () => { throw new Error("HTTP 500"); } } }))).toEqual({ state: "unavailable", reason: "The device list couldn't be reached: HTTP 500" });
    expect((await loadDevices(deps({ devices: { inventory: async () => ({}) as never } }))).state).toBe("unavailable");
  });
  it("timeout", async () => {
    vi.useFakeTimers();
    const pending = loadDevices(deps({ devices: { inventory: never } }), { timeoutMs: 1_500 });
    await vi.advanceTimersByTimeAsync(1_500);
    expect(await pending).toEqual({ state: "unavailable", reason: "The device list didn't answer within 1.5 s." });
  });
});

describe("quick actions", () => {
  it("only navigate or open a prefilled Ask; unavailable ones say why", () => {
    const out = quickActions({ signedIn: false, onHannahOS: false });
    expect(out.every((action) => action.target.kind === "chat" || action.target.kind === "screen")).toBe(true);
    const byId = Object.fromEntries(out.map((action) => [action.id, action]));
    expect(byId.ask.available).toBe(true);
    expect(byId["check-computer"]).toMatchObject({ available: false, reason: expect.stringMatching(/HANNAH OS/) });
    expect(byId.approvals).toMatchObject({ available: false, reason: "Sign in to use this." });
  });
  it("on HANNAH OS, 'Check this computer' opens the Ask flow with the question filled in", () => {
    const check = quickActions({ signedIn: true, onHannahOS: true, pendingApprovals: 2 });
    const action = check.find((item) => item.id === "check-computer")!;
    expect(action.available).toBe(true);
    if (action.target.kind !== "screen") throw new Error("expected a screen");
    const href = targetHref(action.target, (screen) => pathForScreen(screen, "/"));
    expect(href).toBe(`/system?ask=1&q=${encodeURIComponent(CHECK_COMPUTER_PROMPT)}`);
    expect(new URLSearchParams(href.split("?")[1]).get("q")).toBe(CHECK_COMPUTER_PROMPT);
    expect(check.find((item) => item.id === "approvals")).toMatchObject({ available: true, detail: "2 waiting for you", target: { screen: "activity", hash: "#approvals" } });
  });
});

describe("home cards render each state", () => {
  const render = (result: Parameters<typeof HomeCard>[0]["result"]) => renderToStaticMarkup(createElement(HomeCard<string>, { id: "x", title: "Example", result, children: (data: string) => createElement("p", null, `data:${data}`) }));
  it("loading, unavailable (with reason), empty and ok, under a labelled heading", () => {
    expect(render(null)).toContain("Loading");
    expect(render({ state: "unavailable", reason: "No bridge." })).toMatch(/Unavailable\..*No bridge\./);
    expect(render({ state: "empty", reason: "Nothing yet." })).toContain("Nothing yet.");
    const ok = render({ state: "ok", data: "hi", reason: "Partly loaded." });
    expect(ok).toContain("data:hi");
    expect(ok).toContain("Partly loaded.");
    expect(ok).toContain('aria-labelledby="home-x-title"');
    expect(ok).toContain('<h2 id="home-x-title"');
  });
  it("resources off HANNAH OS render the reason, not numbers", () => {
    const html = renderToStaticMarkup(createElement(ResourcesCard, { result: { state: "unavailable", reason: RESOURCES_OFF_HANNAH_OS }, busy: false, onRefresh: () => undefined }));
    expect(html).toContain("HANNAH desktop app");
    expect(html).not.toContain("%");
  });
  it("unavailable quick actions are disabled buttons that say why", () => {
    const html = renderToStaticMarkup(createElement(QuickActionsCard, { actions: quickActions({ signedIn: false, onHannahOS: false }), onRun: () => undefined }));
    expect(html).toContain("Unavailable: Sign in to use this.");
    expect((html.match(/disabled=""/g) ?? []).length).toBe(4);
  });
});

describe("hiding and crashing", () => {
  it("the companion toggle names its action and is not a pressed-state toggle", () => {
    storage.delete("hannah.home.companionHidden.v1");
    const html = renderToStaticMarkup(createElement(CompanionCard, { status: "Online", statusTone: "green", hasHistory: false, onOpenChat: () => undefined }));
    expect(html).toContain("Hide companion");
    expect(html).not.toContain("aria-pressed");
  });
  it("the home cards can be hidden; hidden is remembered and renders no card", () => {
    // setup.ts unstubs globals after each test, so this test stubs its own window.
    vi.stubGlobal("window", { localStorage: { getItem: (key: string) => storage.get(key) ?? null } });
    storage.set(HOME_HIDDEN_KEY, "1");
    expect(readHomeHidden()).toBe(true);
    storage.delete(HOME_HIDDEN_KEY);
    expect(readHomeHidden()).toBe(false);
    const hidden = renderToStaticMarkup(createElement(HomeView, { hidden: true, onToggle: () => undefined, children: null }));
    expect(hidden).toContain("Show home cards");
    expect(hidden).toContain("none of them load");
    expect(hidden).not.toContain("data-card");
    const shown = renderToStaticMarkup(createElement(HomeView, { hidden: false, onToggle: () => undefined, children: createElement("div", { "data-card": "x" }) }));
    expect(shown).toContain("Hide home cards");
    expect(shown).toContain('data-card="x"');
  });
  it("a crashed companion scene says the 3D scene couldn't load, not that a server answered oddly", () => {
    const boundary = new CardBoundary({ name: "The 3D companion", message: COMPANION_SCENE_FAILED, children: null });
    boundary.state = CardBoundary.getDerivedStateFromError(new Error("WebGL context lost"));
    const html = renderToStaticMarkup(boundary.render() as ReturnType<typeof createElement>);
    expect(html).toContain("3D companion couldn&#x27;t load on this device");
    expect(html).toContain("WebGL context lost");
    expect(html).not.toContain("server");
    const generic = new CardBoundary({ name: "Devices", children: null });
    generic.state = CardBoundary.getDerivedStateFromError("bad shape");
    expect(renderToStaticMarkup(generic.render() as ReturnType<typeof createElement>)).toContain(CARD_FAILED_DEFAULT.replace("'", "&#x27;"));
  });
});

describe("the real sources, signed out", () => {
  it("make no network call", async () => {
    const fetchSpy = vi.fn(async () => new Response("{}"));
    vi.stubGlobal("fetch", fetchSpy);
    const { homeDeps } = await import("../components/home/homeDeps");
    expect(homeDeps.signedIn()).toBe(false);
    const results = await Promise.all([loadWorkforce(homeDeps), loadNotifications(homeDeps), loadDevices(homeDeps), loadResources(homeDeps)]);
    expect(results.map((result) => result.state)).toEqual(["unavailable", "unavailable", "unavailable", "unavailable"]);
    expect(loadProjects(homeDeps).state).toBe("empty");
    expect(fetchSpy).not.toHaveBeenCalled();
  });
});
