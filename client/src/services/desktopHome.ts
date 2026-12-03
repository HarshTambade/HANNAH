/**
 * The desktop home: what each of its cards shows, loaded and checked here.
 *
 * Every card loads on its own, with its own time limit, and ends in one of
 * three states: "ok" (data to show), "empty" (the source answered and there's
 * nothing to show) or "unavailable" (the source can't be reached here, with
 * the reason in words). One card failing never touches another.
 *
 * Nothing here talks to a server directly: the sources come in as `HomeDeps`
 * (the real ones are in components/home/homeDeps.ts), so the loaders are pure
 * and testable. Signed out, no loader that needs an account makes a call.
 *
 * Sources reused, never duplicated:
 *   - agents and tasks:        Workforce.ts (GET /api/workforce/tasks, /bots)
 *   - approvals, notifications: Workforce.ts (/approvals, /notifications)
 *   - projects, recent work:   Projects.ts (this device's storage)
 *   - resources:               HannahOS.ts system.summary (HANNAH OS desktop app only)
 *   - devices:                 Devices.ts inventory (GET /api/inventory)
 */
import type { Approval, Bot, NotificationItem, Task } from "./Workforce";
import type { Project, ProjectChat } from "./Projects";
import type { HardwareInventory } from "./Devices";
import type { AppScreen } from "../routes";

// ---------- results ----------

export type CardState = "ok" | "empty" | "unavailable";
export type CardResult<T> =
  | { state: "ok"; data: T; reason?: string }
  | { state: "empty"; reason?: string }
  | { state: "unavailable"; reason: string };

export const ok = <T>(data: T, reason?: string): CardResult<T> => (reason ? { state: "ok", data, reason } : { state: "ok", data });
export const empty = <T>(reason?: string): CardResult<T> => (reason ? { state: "empty", reason } : { state: "empty" });
export const unavailable = <T>(reason: string): CardResult<T> => ({ state: "unavailable", reason });

export class HomeTimeoutError extends Error {
  constructor(readonly source: string, readonly ms: number) {
    super(`${source} didn't answer within ${Math.round(ms / 100) / 10} s.`);
    this.name = "HomeTimeoutError";
  }
}

/** Resolves like `work`, or rejects with HomeTimeoutError after `ms`. The timer never outlives the race. */
export function withTimeout<T>(work: Promise<T>, ms: number, source: string): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const limit = new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new HomeTimeoutError(source, ms)), ms); });
  return Promise.race([work, limit]).finally(() => clearTimeout(timer));
}

/** A failure in words for the card. */
export function failureReason(source: string, error: unknown): string {
  if (error instanceof HomeTimeoutError) return error.message;
  const status = typeof (error as { status?: unknown })?.status === "number" ? (error as { status: number }).status : null;
  if (status === 401) return "Your session ended. Sign in again to see this.";
  if (status === 403) return `Your account can't read ${source}.`;
  const message = error instanceof Error && error.message ? error.message : "";
  return message ? `${source} couldn't be reached: ${message}` : `${source} couldn't be reached.`;
}

/** Time limits per card, in milliseconds. */
export const HOME_TIMEOUTS = { workforce: 8_000, notifications: 8_000, devices: 8_000, resources: 5_000 } as const;

// ---------- sources ----------

export type HomeDeps = {
  signedIn: () => boolean;
  workforce: {
    tasks: () => Promise<{ tasks: Task[] }>;
    bots: () => Promise<{ bots: Bot[] }>;
    approvals: (status?: string) => Promise<{ approvals: Approval[] }>;
    notifications: () => Promise<{ notifications: NotificationItem[] }>;
  };
  projects: { list: () => Project[]; chats: () => ProjectChat[] };
  hannahOS: { hasBridge: () => boolean; available: () => Promise<boolean>; summary: () => Promise<Record<string, unknown>> };
  devices: { inventory: () => Promise<HardwareInventory> };
};

export type LoadOptions = { timeoutMs?: number };

const SIGNED_OUT = {
  workforce: "Sign in to see your AI teammates and their tasks.",
  notifications: "Sign in to see approvals and notifications from your teammates.",
  devices: "Sign in to see the devices and robots on your account.",
} as const;

const asRecord = (value: unknown): Record<string, unknown> => (value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {});
const num = (value: unknown): number | null => (typeof value === "number" && Number.isFinite(value) ? value : null);
const str = (value: unknown, fallback = ""): string => (typeof value === "string" ? value : fallback);

// ---------- agents and tasks ----------

export const TASK_STATUS_LABEL: Record<string, string> = {
  queued: "Queued",
  running: "Running",
  "waiting-approval": "Waiting for your approval",
  paused: "Paused",
  blocked: "Blocked",
  failed: "Failed",
  completed: "Completed",
  cancelled: "Cancelled",
};
const OPEN = new Set(["queued", "running", "waiting-approval", "paused", "blocked"]);
const STUCK = new Set(["waiting-approval", "blocked", "paused"]);

export type TaskLine = {
  id: string; title: string; status: string; statusLabel: string; botId: string | null; botName: string | null;
  project: string; detail: string; updatedAt: number;
};
export type WorkforceSnapshot = {
  /** Every open task (queued, running, waiting, paused, blocked), newest first. */
  open: TaskLine[];
  /** Open tasks an agent is running now. */
  running: TaskLine[];
  /** Open tasks that can't move until something changes (approval, a block, a pause). */
  stuck: TaskLine[];
  /** Teammates with at least one running task. */
  agentsWorking: number;
  /** Bot names couldn't be read; tasks show without them. */
  namesMissing: boolean;
};

export function normalizeTasks(tasks: unknown, bots: Bot[] | null): WorkforceSnapshot {
  if (!Array.isArray(tasks)) throw new Error("the task list wasn't a list");
  const names = new Map((bots ?? []).map((bot) => [bot.id, bot.name] as const));
  const lines: TaskLine[] = tasks.map(asRecord).filter((task) => typeof task.id === "string" && OPEN.has(str(task.status))).map((task) => {
    const status = str(task.status);
    const botId = typeof task.botId === "string" ? task.botId : null;
    return {
      id: task.id as string,
      title: str(task.title).trim() || str(task.objective).trim().slice(0, 80) || "Untitled task",
      status,
      statusLabel: TASK_STATUS_LABEL[status] ?? status,
      botId,
      botName: botId ? names.get(botId) ?? null : null,
      project: str(task.project),
      detail: str(task.error),
      updatedAt: num(task.updatedAt) ?? 0,
    };
  }).sort((a, b) => b.updatedAt - a.updatedAt);
  const running = lines.filter((line) => line.status === "running");
  return {
    open: lines,
    running,
    stuck: lines.filter((line) => STUCK.has(line.status)),
    agentsWorking: new Set(running.map((line) => line.botId).filter(Boolean)).size,
    namesMissing: bots === null,
  };
}

/** One workforce read serves two cards (running agents, open tasks); see agentsCard and tasksCard. */
export async function loadWorkforce(deps: HomeDeps, options: LoadOptions = {}): Promise<CardResult<WorkforceSnapshot>> {
  if (!deps.signedIn()) return unavailable(SIGNED_OUT.workforce);
  const ms = options.timeoutMs ?? HOME_TIMEOUTS.workforce;
  const [tasks, bots] = await Promise.allSettled([
    withTimeout(deps.workforce.tasks(), ms, "The task list"),
    withTimeout(deps.workforce.bots(), ms, "The teammate list"),
  ]);
  if (tasks.status === "rejected") return unavailable(failureReason("The task list", tasks.reason));
  try {
    const snapshot = normalizeTasks(asRecord(tasks.value).tasks, bots.status === "fulfilled" && Array.isArray(bots.value?.bots) ? bots.value.bots : null);
    return snapshot.open.length ? ok(snapshot) : empty("No open tasks.");
  } catch (error) {
    return unavailable(`The task list came back in a shape this card doesn't know (${error instanceof Error ? error.message : String(error)}).`);
  }
}

/** Running and stuck agent work. Tasks nobody is assigned to belong on the tasks card only. */
export function agentsCard(result: CardResult<WorkforceSnapshot>): CardResult<{ running: TaskLine[]; stuck: TaskLine[]; agentsWorking: number; namesMissing: boolean }> {
  if (result.state !== "ok") return result.state === "empty" ? empty("No teammate is working on anything right now.") : result;
  const running = result.data.running.filter((line) => line.botId);
  const stuck = result.data.stuck.filter((line) => line.botId);
  if (!running.length && !stuck.length) return empty("No teammate is working on anything right now.");
  return ok({ running, stuck, agentsWorking: result.data.agentsWorking, namesMissing: result.data.namesMissing });
}

export function tasksCard(result: CardResult<WorkforceSnapshot>): CardResult<{ open: TaskLine[]; counts: Record<string, number> }> {
  if (result.state !== "ok") return result;
  const counts: Record<string, number> = {};
  for (const line of result.data.open) counts[line.status] = (counts[line.status] ?? 0) + 1;
  return ok({ open: result.data.open, counts });
}

// ---------- projects and recent work ----------

export type ProjectsSnapshot = {
  projects: Array<{ id: string; name: string; chats: number; updatedAt: number }>;
  recent: Array<{ id: string; title: string; projectId: string; projectName: string; updatedAt: number }>;
};

/** Projects on this device and their latest chats. Local: works signed out and offline. */
export function loadProjects(deps: HomeDeps, limit = 5): CardResult<ProjectsSnapshot> {
  let projects: Project[];
  let chats: ProjectChat[];
  try {
    projects = deps.projects.list();
    chats = deps.projects.chats();
  } catch (error) {
    return unavailable(`This device's saved projects can't be read${error instanceof Error && error.message ? ` (${error.message})` : ""}.`);
  }
  if (!Array.isArray(projects) || !Array.isArray(chats)) return unavailable("This device's saved projects can't be read.");
  if (!projects.length) return empty("No projects yet. Group chats into a project from the chat screen.");
  const names = new Map(projects.map((project) => [project.id, project.name] as const));
  const counts = new Map<string, number>();
  const latest = new Map<string, number>();
  for (const chat of chats) {
    counts.set(chat.projectId, (counts.get(chat.projectId) ?? 0) + 1);
    latest.set(chat.projectId, Math.max(latest.get(chat.projectId) ?? 0, chat.updatedAt));
  }
  return ok({
    projects: projects
      .map((project) => ({ id: project.id, name: project.name, chats: counts.get(project.id) ?? 0, updatedAt: Math.max(project.updatedAt, latest.get(project.id) ?? 0) }))
      .sort((a, b) => b.updatedAt - a.updatedAt)
      .slice(0, limit),
    recent: chats
      .filter((chat) => names.has(chat.projectId))
      .sort((a, b) => b.updatedAt - a.updatedAt)
      .slice(0, limit)
      .map((chat) => ({ id: chat.id, title: chat.title, projectId: chat.projectId, projectName: names.get(chat.projectId) ?? "", updatedAt: chat.updatedAt })),
  });
}

// ---------- resources ----------

export type ResourcesSnapshot = {
  measuredAt: number | null;
  hostname: string | null;
  cpu: { count: number | null; load1: number | null; loadPercent: number | null } | null;
  memory: { usedPercent: number | null; usedBytes: number | null; totalBytes: number | null } | null;
  disk: { path: string; usedPercent: number | null; usedBytes: number | null; totalBytes: number | null } | null;
  battery: { percent: number | null; status: string | null; onExternalPower: boolean | null } | null;
  hottest: { label: string; celsius: number } | null;
  /** What wasn't measurable, and why, as HANNAH OS said it. */
  notMeasured: string[];
};

/**
 * hannah_os/state/system.py summary() → what the card shows. Missing sections stay null, never zero.
 * Sensor names: hwmon entries carry `label`; thermal zones (sysfs.py) carry `type` such as x86_pkg_temp.
 */
export function normalizeSummary(value: unknown): ResourcesSnapshot {
  const raw = asRecord(value);
  const cpuRaw = raw.cpu ? asRecord(raw.cpu) : null;
  const count = num(cpuRaw?.count);
  const load1 = num(cpuRaw?.load1);
  const memRaw = raw.memory ? asRecord(raw.memory) : null;
  const disks = Array.isArray(raw.disks) ? raw.disks.map(asRecord) : [];
  const root = disks.find((item) => item.path === "/") ?? disks[0] ?? null;
  const batteryRaw = raw.battery ? asRecord(raw.battery) : null;
  const firstBattery = batteryRaw && Array.isArray(batteryRaw.batteries) ? asRecord(batteryRaw.batteries[0]) : batteryRaw;
  const temps = Array.isArray(raw.temperatures) ? raw.temperatures.map(asRecord).filter((item) => num(item.celsius) !== null) : [];
  const hot = temps.sort((a, b) => (num(b.celsius) ?? 0) - (num(a.celsius) ?? 0))[0];
  const measuredAt = num(raw.measuredAt);
  return {
    measuredAt: measuredAt === null ? null : measuredAt * 1000,
    hostname: typeof raw.hostname === "string" ? raw.hostname : null,
    cpu: cpuRaw ? { count, load1, loadPercent: count && load1 !== null ? Math.round((load1 / count) * 100) : null } : null,
    memory: memRaw ? { usedPercent: num(memRaw.usedPercent), usedBytes: num(memRaw.usedBytes), totalBytes: num(memRaw.totalBytes) } : null,
    disk: root ? { path: str(root.path, "/"), usedPercent: num(root.usedPercent), usedBytes: num(root.usedBytes), totalBytes: num(root.totalBytes) } : null,
    battery: firstBattery ? { percent: num(firstBattery.capacityPercent), status: typeof firstBattery.status === "string" ? firstBattery.status : null, onExternalPower: typeof batteryRaw?.onExternalPower === "boolean" ? batteryRaw.onExternalPower : null } : null,
    hottest: hot ? { label: str(hot.label) || str(hot.type) || str(hot.id) || "Sensor", celsius: num(hot.celsius) as number } : null,
    notMeasured: Object.entries(asRecord(raw.reasons)).filter(([, reason]) => typeof reason === "string").map(([key, reason]) => `${key}: ${reason as string}`),
  };
}

export const RESOURCES_OFF_HANNAH_OS = "Live resources come from HANNAH OS, through the HANNAH desktop app running on it. This app isn't running there, so nothing is measured here.";

export async function loadResources(deps: HomeDeps, options: LoadOptions = {}): Promise<CardResult<ResourcesSnapshot>> {
  if (!deps.hannahOS.hasBridge()) return unavailable(RESOURCES_OFF_HANNAH_OS);
  const ms = options.timeoutMs ?? HOME_TIMEOUTS.resources;
  try {
    if (!(await withTimeout(deps.hannahOS.available(), ms, "HANNAH OS"))) return unavailable("HANNAH OS's Intelligence Service isn't running on this computer, so resources can't be measured.");
    const snapshot = normalizeSummary(await withTimeout(deps.hannahOS.summary(), ms, "HANNAH OS"));
    const anything = snapshot.cpu || snapshot.memory || snapshot.disk || snapshot.battery || snapshot.hottest;
    return anything ? ok(snapshot) : empty(snapshot.notMeasured.length ? `Nothing was measurable: ${snapshot.notMeasured[0]}` : "Nothing was measurable.");
  } catch (error) {
    return unavailable(failureReason("HANNAH OS", error));
  }
}

// ---------- devices ----------

export type DevicesSnapshot = {
  counts: HardwareInventory["counts"];
  items: Array<{ id: string; kind: string; name: string; status: string; connection: string; simulated: boolean }>;
};

export async function loadDevices(deps: HomeDeps, options: LoadOptions & { limit?: number } = {}): Promise<CardResult<DevicesSnapshot>> {
  if (!deps.signedIn()) return unavailable(SIGNED_OUT.devices);
  let answer: HardwareInventory;
  try {
    answer = await withTimeout(deps.devices.inventory(), options.timeoutMs ?? HOME_TIMEOUTS.devices, "The device list");
  } catch (error) {
    return unavailable(failureReason("The device list", error));
  }
  const raw = asRecord(answer);
  if (!Array.isArray(raw.items)) return unavailable("The device list came back in a shape this card doesn't know.");
  const items = raw.items.map(asRecord).filter((item) => typeof item.id === "string");
  const countsRaw = asRecord(raw.counts);
  const online = (item: Record<string, unknown>) => item.connection === "online";
  const counts = {
    total: num(countsRaw.total) ?? items.length,
    online: num(countsRaw.online) ?? items.filter(online).length,
    robots: num(countsRaw.robots) ?? items.filter((item) => item.kind === "robot").length,
    robotsOnline: num(countsRaw.robotsOnline) ?? items.filter((item) => item.kind === "robot" && online(item)).length,
    hubs: num(countsRaw.hubs) ?? items.filter((item) => item.kind === "hub").length,
    hubsOnline: num(countsRaw.hubsOnline) ?? items.filter((item) => item.kind === "hub" && online(item)).length,
    devices: num(countsRaw.devices) ?? items.filter((item) => item.kind === "device").length,
    devicesOnline: num(countsRaw.devicesOnline) ?? items.filter((item) => item.kind === "device" && online(item)).length,
  };
  if (!items.length) return empty("No devices, hubs or robots on your account yet.");
  return ok({
    counts,
    items: items
      .sort((a, b) => Number(online(b)) - Number(online(a)))
      .slice(0, options.limit ?? 6)
      .map((item) => ({ id: item.id as string, kind: str(item.kind, "device"), name: str(item.name) || "Unnamed", status: str(item.status), connection: str(item.connection, "unknown"), simulated: item.simulated === true })),
  });
}

// ---------- approvals and notifications ----------

export type NotificationsSnapshot = {
  approvals: Array<{ id: string; title: string; risk: string; agent: string | null; requestedAt: number; expiresAt: number | null }>;
  notifications: Array<{ id: string; category: string; text: string; createdAt: number }>;
};

export async function loadNotifications(deps: HomeDeps, options: LoadOptions & { limit?: number } = {}): Promise<CardResult<NotificationsSnapshot>> {
  if (!deps.signedIn()) return unavailable(SIGNED_OUT.notifications);
  const ms = options.timeoutMs ?? HOME_TIMEOUTS.notifications;
  const limit = options.limit ?? 5;
  const [approvals, notes] = await Promise.allSettled([
    withTimeout(deps.workforce.approvals("pending"), ms, "Approvals"),
    withTimeout(deps.workforce.notifications(), ms, "Notifications"),
  ]);
  if (approvals.status === "rejected" && notes.status === "rejected") return unavailable(failureReason("Approvals and notifications", approvals.reason));
  const approvalList = approvals.status === "fulfilled" && Array.isArray(approvals.value?.approvals) ? approvals.value.approvals : [];
  const noteList = notes.status === "fulfilled" && Array.isArray(notes.value?.notifications) ? notes.value.notifications : [];
  const data: NotificationsSnapshot = {
    approvals: approvalList.map(asRecord).filter((item) => typeof item.id === "string" && (item.status === undefined || item.status === "pending")).map((item) => ({
      id: item.id as string,
      title: str(item.title) || str(item.action) || "An action",
      risk: str(item.risk, "medium"),
      agent: str(asRecord(asRecord(item.payload).agent).name) || null,
      requestedAt: num(item.requestedAt) ?? 0,
      expiresAt: num(item.expiresAt),
    })).sort((a, b) => b.requestedAt - a.requestedAt),
    notifications: noteList.map(asRecord).filter((item) => typeof item.id === "string").map((item) => ({
      id: item.id as string, category: str(item.category, "other"), text: str(item.text).split("\n")[0].slice(0, 240), createdAt: num(item.createdAt) ?? 0,
    })).sort((a, b) => b.createdAt - a.createdAt).slice(0, limit),
  };
  const partial = approvals.status === "rejected" ? failureReason("Approvals", approvals.reason) : notes.status === "rejected" ? failureReason("Notifications", notes.reason) : undefined;
  if (!data.approvals.length && !data.notifications.length) return partial ? unavailable(partial) : empty("Nothing waiting for you.");
  return ok(data, partial);
}

// ---------- quick actions ----------

export type QuickTarget =
  | { kind: "chat"; draft?: string }
  | { kind: "screen"; screen: AppScreen; search?: string; hash?: string };
export type QuickAction = { id: string; label: string; detail: string; target: QuickTarget; available: boolean; reason?: string };

export const CHECK_COMPUTER_PROMPT = "How is this computer doing?";

/**
 * Shortcuts. Each one only navigates, or opens the Ask (HANNAH OS) or chat
 * flow with the request filled in: nothing runs from here, and approvals
 * are decided on their own screen.
 */
export function quickActions(context: { signedIn: boolean; onHannahOS: boolean; pendingApprovals?: number | null }): QuickAction[] {
  const pending = context.pendingApprovals ?? null;
  const needAccount = "Sign in to use this.";
  return [
    { id: "ask", label: "Ask HANNAH", detail: "Open the chat", target: { kind: "chat" }, available: true },
    {
      id: "check-computer", label: "Check this computer", detail: "Ask HANNAH OS how this computer is doing",
      target: { kind: "screen", screen: "system", search: `?ask=1&q=${encodeURIComponent(CHECK_COMPUTER_PROMPT)}` },
      available: context.onHannahOS, reason: context.onHannahOS ? undefined : "Only in the HANNAH desktop app on HANNAH OS.",
    },
    {
      id: "approvals", label: "Review approvals", detail: pending ? `${pending} waiting for you` : "Decide what your teammates asked to do",
      target: { kind: "screen", screen: "activity", hash: "#approvals" }, available: context.signedIn, reason: context.signedIn ? undefined : needAccount,
    },
    { id: "teammates", label: "AI teammates", detail: "Give a teammate a task", target: { kind: "screen", screen: "workforce" }, available: context.signedIn, reason: context.signedIn ? undefined : needAccount },
    { id: "devices", label: "Devices", detail: "Hubs, sensors and robots", target: { kind: "screen", screen: "devices" }, available: context.signedIn, reason: context.signedIn ? undefined : needAccount },
    { id: "settings", label: "Settings", detail: "Models, voice, privacy", target: { kind: "screen", screen: "settings" }, available: true },
  ];
}

/** The address a screen target opens, under the app's base path. */
export function targetHref(target: Extract<QuickTarget, { kind: "screen" }>, pathFor: (screen: AppScreen) => string): string {
  return `${pathFor(target.screen)}${target.search ?? ""}${target.hash ?? ""}`;
}
