/**
 * HANNAH OS from the app: the Intelligence Service on this computer, reached
 * through `window.hannahOS`, which only the HANNAH desktop app on HANNAH OS
 * (Linux) provides (electron-hannah-os.ts). Everywhere else — the website,
 * macOS, Windows, Android — it's absent and `available()` is false; nothing
 * here invents data to fill the gap.
 *
 * Plan shapes follow hannah-os/platform/hannah_os/plan.py, risks and their
 * meanings actions.py, decisions policy.py.
 */
import { validateCall, type BridgeAnswer, type IntelligenceMethod } from "./hannahOSProtocol";

/** What the desktop app's preload exposes. */
export type HannahOSBridge = {
  available: () => Promise<boolean>;
  call: (method: string, params?: Record<string, unknown>) => Promise<BridgeAnswer>;
};

declare global {
  interface Window {
    hannahOS?: HannahOSBridge;
  }
}

export const RISKS = ["read", "user", "privileged", "destructive", "hardware", "safety-critical"] as const;
export type Risk = (typeof RISKS)[number];

/** hannah_os/actions.py RISK_MEANING. */
export const RISK_MEANING: Record<Risk, string> = {
  read: "Only reads the system's state.",
  user: "Changes only your own files or session.",
  privileged: "Changes the system for everyone; needs an administrator's password.",
  destructive: "Can lose data or can't be undone; needs an administrator's password every time.",
  hardware: "Drives a connected device; needs an administrator's password.",
  "safety-critical": "Moves a robot or machine; only the robot's own safety chain may do this.",
};

export const RISK_LABEL: Record<Risk, string> = {
  read: "Reads only",
  user: "Your files",
  privileged: "System change",
  destructive: "Can't be undone",
  hardware: "Drives a device",
  "safety-critical": "Robot motion",
};

/** Chip colours per risk, light to severe. */
export const RISK_TONE: Record<Risk, string> = {
  read: "border-slate-200 bg-slate-50 text-slate-700",
  user: "border-sky-200 bg-sky-50 text-sky-800",
  privileged: "border-amber-200 bg-amber-50 text-amber-900",
  destructive: "border-rose-200 bg-rose-50 text-rose-800",
  hardware: "border-violet-200 bg-violet-50 text-violet-800",
  "safety-critical": "border-rose-300 bg-rose-100 text-rose-900",
};

export type Decision = { allowed: boolean; needsConfirmation: boolean; polkitAction: string | null; reason: string };
export type Verification = { verified: boolean; detail: string; observed?: unknown };
export type StepStatus = "proposed" | "skipped" | "running" | "done" | "failed" | "not-verified" | "refused";
export type PlanStatus = "proposed" | "approved" | "running" | "done" | "failed" | "cancelled";

export type PlanStep = {
  action: string;
  params: Record<string, unknown>;
  why: string;
  risk: Risk | string;
  decision: Decision | null;
  status: StepStatus | string;
  result: unknown;
  verification: Verification | null;
  error: { code?: string; message?: string; data?: unknown } | null;
};

export type Plan = {
  id: string;
  hash: string;
  request: string;
  understood: string;
  capabilities: string[];
  inspected: Array<{ action: string; result: unknown }>;
  steps: PlanStep[];
  source: string;
  workspace: string;
  created: number | null;
  status: PlanStatus | string;
  notes: string[];
  report: string | null;
  needsApproval: boolean;
};

export type Hello = {
  protocolVersion: number | null;
  /** local, private, cloud or hybrid. */
  privacy: string | null;
  model: string | null;
  modelReachable: boolean | null;
  raw: Record<string, unknown>;
};

export class HannahOSError extends Error {
  constructor(readonly code: string, message: string, readonly data?: unknown) {
    super(message);
    this.name = "HannahOSError";
  }
}

const asRecord = (value: unknown): Record<string, unknown> => (value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {});
const asString = (value: unknown, fallback = "") => (typeof value === "string" ? value : fallback);
const asStrings = (value: unknown) => (Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : []);

export function isRisk(value: unknown): value is Risk {
  return typeof value === "string" && (RISKS as readonly string[]).includes(value);
}

function normalizeDecision(value: unknown): Decision | null {
  if (!value || typeof value !== "object") return null;
  const raw = asRecord(value);
  return { allowed: raw.allowed === true, needsConfirmation: raw.needsConfirmation === true, polkitAction: typeof raw.polkitAction === "string" ? raw.polkitAction : null, reason: asString(raw.reason) };
}

function normalizeStep(value: unknown): PlanStep {
  const raw = asRecord(value);
  const verification = raw.verification && typeof raw.verification === "object" ? asRecord(raw.verification) : null;
  const error = raw.error && typeof raw.error === "object" ? asRecord(raw.error) : null;
  return {
    action: asString(raw.action, "unknown"),
    params: asRecord(raw.params),
    why: asString(raw.why),
    risk: asString(raw.risk, "read"),
    decision: normalizeDecision(raw.decision),
    status: asString(raw.status, "proposed"),
    result: raw.result ?? null,
    verification: verification ? { verified: verification.verified === true, detail: asString(verification.detail), observed: verification.observed } : null,
    error: error ? { code: typeof error.code === "string" ? error.code : undefined, message: typeof error.message === "string" ? error.message : undefined, data: error.data } : null,
  };
}

/** A plan as the service sent it, checked: an id, a hash and a list of steps are required. */
export function normalizePlan(value: unknown): Plan {
  const raw = asRecord(value);
  if (typeof raw.id !== "string" || !raw.id) throw new HannahOSError("bad-request", "HANNAH OS sent a plan without an id.");
  if (typeof raw.hash !== "string" || !/^[0-9a-f]{64}$/.test(raw.hash)) throw new HannahOSError("bad-request", "HANNAH OS sent a plan without a valid hash.");
  if (!Array.isArray(raw.steps)) throw new HannahOSError("bad-request", "HANNAH OS sent a plan without steps.");
  const steps = raw.steps.map(normalizeStep);
  return {
    id: raw.id,
    hash: raw.hash,
    request: asString(raw.request),
    understood: asString(raw.understood),
    capabilities: asStrings(raw.capabilities),
    inspected: Array.isArray(raw.inspected) ? raw.inspected.map((item) => ({ action: asString(asRecord(item).action, "inspect"), result: asRecord(item).result ?? null })) : [],
    steps,
    source: asString(raw.source, "rules"),
    workspace: asString(raw.workspace, "default"),
    created: typeof raw.created === "number" ? raw.created : null,
    status: asString(raw.status, "proposed"),
    notes: asStrings(raw.notes),
    report: typeof raw.report === "string" ? raw.report : null,
    needsApproval: typeof raw.needsApproval === "boolean" ? raw.needsApproval : steps.some((step) => step.decision?.needsConfirmation),
  };
}

export function normalizeHello(value: unknown): Hello {
  const raw = asRecord(value);
  const model = raw.model;
  const modelName = typeof model === "string" ? model : asString(asRecord(model).name) || asString(asRecord(model).id) || null;
  const privacy = [raw.privacy, raw.privacyMode, raw.mode, asRecord(model).mode].find((item) => typeof item === "string") as string | undefined;
  return {
    protocolVersion: typeof raw.protocolVersion === "number" ? raw.protocolVersion : null,
    privacy: privacy ?? null,
    model: modelName,
    modelReachable: typeof raw.modelReachable === "boolean" ? raw.modelReachable : null,
    raw,
  };
}

// ---------- plan descriptions ----------

/** Robot or machine motion: never run by HANNAH OS, handed to the Robots screen. */
export const isHandedToRobots = (step: PlanStep) => step.risk === "safety-critical";
/** polkit asks for an administrator's password when this step runs. */
export const needsPassword = (step: PlanStep) => Boolean(step.decision?.polkitAction) && !isHandedToRobots(step);

export const riskLabel = (risk: string) => (isRisk(risk) ? RISK_LABEL[risk] : risk || "Unknown risk");
export const riskMeaning = (risk: string) => (isRisk(risk) ? RISK_MEANING[risk] : "HANNAH OS didn't say what this step can change.");
export const riskTone = (risk: string) => (isRisk(risk) ? RISK_TONE[risk] : "border-slate-200 bg-white text-slate-700");

export type StepOutcome = { kind: "pending" | "running" | "verified" | "unverified" | "failed" | "skipped" | "handed-off"; label: string; detail: string };

/** What happened to one step, in words, after (or before) approval. */
export function stepOutcome(step: PlanStep): StepOutcome {
  if (isHandedToRobots(step)) return { kind: "handed-off", label: "Handed to Robots", detail: step.decision?.reason || RISK_MEANING["safety-critical"] };
  const detail = step.verification?.detail || step.error?.message || "";
  switch (step.status) {
    case "done":
      if (step.verification && !step.verification.verified) return { kind: "unverified", label: "Ran, not confirmed", detail };
      return { kind: "verified", label: step.verification ? "Done and checked" : "Done", detail };
    case "not-verified":
      return { kind: "unverified", label: "Ran, not confirmed", detail };
    case "failed":
      return { kind: "failed", label: "Failed", detail };
    case "refused":
      return { kind: "failed", label: "Refused", detail: detail || step.decision?.reason || "" };
    case "skipped":
      return { kind: "skipped", label: "Skipped", detail };
    case "running":
      return { kind: "running", label: "Running", detail };
    default:
      return { kind: "pending", label: "Waiting for approval", detail: "" };
  }
}

export type PlanDescription = {
  /** One sentence for the plan's heading. */
  summary: string;
  stepCount: number;
  /** Steps that run when the plan is approved (everything but robot motion). */
  runnable: number;
  passwordSteps: number;
  handedOff: number;
  highestRisk: Risk | null;
  finished: boolean;
};

export function describePlan(plan: Plan): PlanDescription {
  const handedOff = plan.steps.filter(isHandedToRobots).length;
  const runnable = plan.steps.length - handedOff;
  const passwordSteps = plan.steps.filter(needsPassword).length;
  const ranks = plan.steps.map((step) => (isRisk(step.risk) ? RISKS.indexOf(step.risk) : -1));
  const top = ranks.length ? Math.max(...ranks) : -1;
  const finished = ["done", "failed", "cancelled"].includes(plan.status);
  const parts = [`${plan.steps.length} step${plan.steps.length === 1 ? "" : "s"}`];
  if (passwordSteps) parts.push(`${passwordSteps} need${passwordSteps === 1 ? "s" : ""} your administrator password`);
  if (handedOff) parts.push(`${handedOff} handed to Robots`);
  return {
    summary: plan.steps.length ? parts.join(", ") + "." : "Nothing to change: HANNAH only looked.",
    stepCount: plan.steps.length,
    runnable,
    passwordSteps,
    handedOff,
    highestRisk: top >= 0 ? RISKS[top] : null,
    finished,
  };
}

// ---------- the bridge ----------

function bridge(): HannahOSBridge | null {
  if (typeof window === "undefined") return null;
  const candidate = window.hannahOS;
  return candidate && typeof candidate.available === "function" && typeof candidate.call === "function" ? candidate : null;
}

/** Whether this app has the bridge at all (the desktop app on Linux). Synchronous; `available()` also checks the service is running. */
export const hasHannahOSBridge = () => bridge() !== null;

async function call<T = unknown>(method: IntelligenceMethod, params: Record<string, unknown> = {}): Promise<T> {
  const api = bridge();
  if (!api) throw new HannahOSError("not-connected", "HANNAH OS is reached only from the HANNAH desktop app on HANNAH OS.");
  const checked = validateCall(method, params);
  if (!checked.ok) throw new HannahOSError("invalid-params", checked.message);
  let answer: BridgeAnswer;
  try {
    answer = await api.call(method, checked.params);
  } catch (error) {
    throw new HannahOSError("not-connected", error instanceof Error ? error.message : "HANNAH OS didn't answer.");
  }
  if (!answer || typeof answer !== "object") throw new HannahOSError("bad-request", "HANNAH OS answered unexpectedly.");
  if (answer.ok) return answer.result as T;
  const error = asRecord(answer.error);
  throw new HannahOSError(asString(error.code, "internal"), asString(error.message, "HANNAH OS reported an error."), error.data);
}

export const HannahOS = {
  async available(): Promise<boolean> {
    const api = bridge();
    if (!api) return false;
    try {
      return (await api.available()) === true;
    } catch {
      return false;
    }
  },
  call,
  hello: async () => normalizeHello(await call("intelligence.hello")),
  ask: async (text: string, workspace?: string) => normalizePlan(await call("intelligence.ask", workspace ? { text, workspace } : { text })),
  /** Approve a plan as it was shown: the hash binds the approval to exactly these steps. */
  approve: async (plan: Pick<Plan, "id" | "hash">, steps?: number[]) => normalizePlan(await call("intelligence.approve", { plan_id: plan.id, plan_hash: plan.hash, ...(steps ? { steps } : {}) })),
  cancel: (plan: Pick<Plan, "id">) => call("intelligence.cancel", { plan_id: plan.id }),
  plans: async () => {
    const raw = await call("intelligence.plans");
    const list = Array.isArray(raw) ? raw : asRecord(raw).plans;
    return Array.isArray(list) ? list.flatMap((item) => { try { return [normalizePlan(item)]; } catch { return []; } }) : [];
  },
  summary: () => call<Record<string, unknown>>("system.summary"),
  devices: () => call("devices.list"),
  apps: () => call("apps.list"),
  recommend: () => call("models.recommend"),
  memories: (workspace?: string) => call("memory.list", workspace ? { workspace } : {}),
  remember: (text: string, kind = "note", workspace?: string) => call("memory.remember", workspace ? { text, kind, workspace } : { text, kind }),
  forget: (id: string | number) => call("memory.forget", { id }),
  exportMemory: () => call("memory.export"),
};

// ---------- readable shapes for the screen ----------

/** A list under one of several keys, or the value itself when it's a list. */
export function listFrom(value: unknown, ...keys: string[]): Array<Record<string, unknown>> {
  const found = Array.isArray(value) ? value : keys.map((key) => asRecord(value)[key]).find(Array.isArray);
  return Array.isArray(found) ? found.map(asRecord) : [];
}

/** Items grouped by a field, groups in first-seen order. */
export function groupBy(items: Array<Record<string, unknown>>, ...keys: string[]) {
  const groups = new Map<string, Array<Record<string, unknown>>>();
  for (const item of items) {
    const key = keys.map((name) => item[name]).find((value) => typeof value === "string" && value) as string | undefined;
    const name = key ?? "other";
    groups.set(name, [...(groups.get(name) ?? []), item]);
  }
  return [...groups.entries()];
}

/** "usedBytes" → "Used bytes", "cpu_percent" → "Cpu percent". */
export function humanize(key: string) {
  const words = key.replace(/([a-z0-9])([A-Z])/g, "$1 $2").replace(/[_-]+/g, " ").trim().toLowerCase();
  return words ? words[0].toUpperCase() + words.slice(1) : key;
}

/** A measured value for display; null and undefined are "not measurable", never zero. */
export function formatValue(key: string, value: unknown): string {
  if (value === null || value === undefined) return "not measurable";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "not measurable";
    const name = key.toLowerCase();
    if (name.endsWith("bytes")) {
      const units = ["B", "KB", "MB", "GB", "TB"];
      let amount = value;
      let unit = 0;
      while (amount >= 1024 && unit < units.length - 1) { amount /= 1024; unit += 1; }
      return `${amount >= 10 || unit === 0 ? Math.round(amount) : amount.toFixed(1)} ${units[unit]}`;
    }
    if (name.includes("percent") || name.endsWith("pct")) return `${Math.round(value * 10) / 10}%`;
    if (name.includes("celsius") || name === "temp" || name.endsWith("temperature")) return `${Math.round(value * 10) / 10} °C`;
    return String(Math.round(value * 100) / 100);
  }
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.length ? value.map((item) => (typeof item === "object" ? JSON.stringify(item) : String(item))).join(", ") : "none";
  return JSON.stringify(value);
}
