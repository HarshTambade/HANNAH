/**
 * One HANNAH across your devices: handoff, "Send to device", and asking
 * another of your devices to do what this one can't.
 *
 * Every request is a row in your account (server/device-tasks.js, kind
 * "request") aimed at one device or at any device with a capability
 * (MyDevices.ts). The device it's for shows it as a card (ContinuityInbox);
 * nothing happens there until you tap it.
 *
 * - Continue on another device: this chat is synced first (AccountSync), so
 *   the other device opens the same conversation with the newest messages,
 *   at the same point.
 * - Send to device: a link, a note or a file reference.
 * - Actions ("call Mum" from the laptop goes to the phone): the receiving
 *   device runs the request as a chat turn there, so its own tools,
 *   permission levels and approvals apply exactly as if you had typed it on
 *   that device. Nothing is run here or on the server. The outcome comes back
 *   to the asking device's chat.
 *
 * Requests expire if nobody takes them. Signed out, nothing is sent or shown.
 *
 * New requests and outcomes arrive through the account's change feed
 * (AccountSync's live loop, GET /api/account/changes reporting
 * "deviceRequests"): this device fetches its requests only then, when it comes
 * back or signs in, and once a minute while the feed isn't connected (an older
 * server without it, or a connection being retried).
 *
 * On the desktop app, a request run here is remote for the permission policy
 * (plugins/desktop-tools/electron/dist/policy.mjs): while its chat turn runs,
 * every file write, command, MCP tool and app action asks the person on this
 * device, whatever the mode, rules or autopilot.
 */
import { accountRequest, AccountError } from "./Account";
import { isAccountSession } from "./api";
import { ChatHistory } from "./ChatHistory";
import { DeviceTasks } from "./DeviceTasks";
import type { HANNAHTool } from "./DeviceTools";
import { CAPABILITY_LABELS, MyDevices, needsRegistration, type AccountDevice, type Capability } from "./MyDevices";
import { LIVE_SYNC_EVENT, liveSyncState, syncNow } from "./AccountSync";
import { desktopFilesAvailable, hannahDesktop } from "./DesktopFiles";
import { ACCOUNT_CHANGES_EVENT } from "./syncEvents";
import type { ChatMessage } from "../types";

export type RequestType = "handoff" | "send" | "action";
export type RequestStatus = "pending" | "running" | "done" | "failed" | "declined" | "cancelled" | "expired";
export type HandoffPayload = { type: "handoff"; view: "chat" | "project" | "research"; chatId: string | null; projectId: string | null; researchId: string | null; lastMessageId: string | null; title: string };
export type SendPayload = { type: "send"; kind: "link" | "text" | "file"; url?: string; text?: string; name?: string; documentId?: string | null; fileId?: string | null; path?: string };
export type ActionPayload = { type: "action"; instruction: string };
export type DeviceRequest = {
  id: string; type: RequestType; title: string; detail: string; status: RequestStatus;
  from: { id: string; name: string }; target: { deviceId: string | null; capability: Capability | null };
  payload: HandoffPayload | SendPayload | ActionPayload; result: { detail: string } | null;
  claimedBy: { id: string; name: string } | null; createdAt: number; updatedAt: number; expiresAt: number;
};
export type Candidate = { id: string; name: string; kind: string; online: boolean };

export const CONTINUITY_EVENT = "hannah:continuity";
/** ChatUI opens a handed-off chat or runs a request when this fires (or on mount, when one is waiting). */
export const CONTINUITY_CHAT_EVENT = "hannah:continuity-chat";
const FINAL: RequestStatus[] = ["done", "failed", "declined", "cancelled", "expired"];
const WATCH_KEY = "hannah.continuity.watch.v1";
/** How often this device looks for requests while it's visible and the change feed isn't connected. */
export const FALLBACK_POLL_MS = 60_000;
/** The feed namespace for requests between devices (server/device-tasks.js). */
const REQUESTS_NAMESPACE = "deviceRequests";

const feedLive = () => liveSyncState().state === "live";

export type RequestWatch = { next: (timeoutMs: number) => Promise<boolean>; stop: () => void };

/**
 * Listen to the change feed for requests: next(ms) resolves true as soon as a
 * change to requests is reported (including one reported since the last
 * next()), or false after `ms`. Exported for tests.
 */
export function watchRequestChanges(): RequestWatch {
  let seen = false;
  let wake: ((changed: boolean) => void) | null = null;
  const canListen = typeof window !== "undefined" && typeof window.addEventListener === "function";
  const onChanges = (event: Event) => {
    if (!(event as CustomEvent<{ namespaces?: string[] }>).detail?.namespaces?.includes(REQUESTS_NAMESPACE)) return;
    if (wake) wake(true);
    else seen = true;
  };
  if (canListen) window.addEventListener(ACCOUNT_CHANGES_EVENT, onChanges);
  return {
    next(timeoutMs) {
      if (seen) {
        seen = false;
        return Promise.resolve(true);
      }
      return new Promise((resolve) => {
        const timer = setTimeout(() => { wake = null; resolve(false); }, Math.max(0, timeoutMs));
        wake = (changed) => { clearTimeout(timer); wake = null; resolve(changed); };
      });
    },
    stop() {
      if (canListen) window.removeEventListener(ACCOUNT_CHANGES_EVENT, onChanges);
      wake?.(false);
    },
  };
}

const newId = () => `req-${(typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}`).replace(/[^A-Za-z0-9_-]/g, "")}`;

let incoming: DeviceRequest[] = [];
let running: DeviceRequest[] = [];
let sent: DeviceRequest[] = [];
let lastError = "";

function publish(name = CONTINUITY_EVENT) {
  try {
    window.dispatchEvent(new Event(name));
  } catch {
    // No window (tests).
  }
}

function storage() {
  try {
    return typeof window !== "undefined" ? window.localStorage : null;
  } catch {
    return null;
  }
}

/**
 * Requests this device asked for whose outcome should land in its chat, by id.
 * `heldUntil`: the tool is still waiting for it and reports it itself, so the
 * chat doesn't get the same outcome twice; after that time it's delivered here.
 */
type Watch = { title: string; at: number; heldUntil?: number };
function watched(): Record<string, Watch> {
  try {
    const value = JSON.parse(storage()?.getItem(WATCH_KEY) || "{}");
    return value && typeof value === "object" ? value : {};
  } catch {
    return {};
  }
}

function setWatched(value: Record<string, Watch>) {
  // Keep a day's worth; a request can't outlive that.
  const fresh = Object.fromEntries(Object.entries(value).filter(([, item]) => Date.now() - item.at < 24 * 60 * 60_000).slice(-50));
  try {
    storage()?.setItem(WATCH_KEY, JSON.stringify(fresh));
  } catch {
    // Storage full: the outcome still shows in the list of sent requests.
  }
}

const deviceBody = () => ({ deviceId: DeviceTasks.device().id });

/** Calls the requests API, registering this device first when the server doesn't know it with this session. */
async function call<T>(path: string | (() => string), init: RequestInit | (() => RequestInit) = {}): Promise<T> {
  // Built again for the retry: registering can give this install a new id (MyDevices.register).
  const send = () => accountRequest<T>(typeof path === "function" ? path() : path, typeof init === "function" ? init() : init);
  // Register first rather than letting the server refuse an unknown device: a refused
  // request shows up as an error in the browser console even when the retry succeeds.
  if (!MyDevices.isRegistered()) await MyDevices.register();
  try {
    return await send();
  } catch (error) {
    if (!needsRegistration(error)) throw error;
    if (!await MyDevices.register()) throw error;
    return send();
  }
}

/** What a finished request says, in words for the asking device's chat. Exported for tests. */
export function describeResult(request: DeviceRequest): string {
  const where = request.claimedBy?.name || "your other device";
  const what = request.type === "action" ? `“${(request.payload as ActionPayload).instruction}”` : `“${request.title}”`;
  const detail = request.result?.detail?.trim();
  switch (request.status) {
    case "done": return detail ? `From ${where}, about ${what}:\n\n${detail}` : `${where} finished ${what}.`;
    case "failed": return `${where} couldn't do ${what}${detail ? `: ${detail}` : "."}`;
    case "declined": return `You declined ${what} on ${where}${detail && !/^Declined on /.test(detail) ? `: ${detail}` : "."}`;
    case "cancelled": return `${what} was withdrawn before it ran.`;
    case "expired": return request.claimedBy ? `${where} took ${what} but never reported back.` : `Nobody picked up ${what} in time, so it expired.`;
    default: return `${what} is waiting on ${where}.`;
  }
}

// ——— The asking device's chat ———

type ChatSink = (message: ChatMessage) => void;
let chatSink: ChatSink | null = null;

/** Put an outcome into this device's chat: the open ChatUI if there is one, else the saved history it loads from. */
function postToChat(content: string) {
  const message: ChatMessage = { id: `continuity-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`, role: "assistant", content };
  if (chatSink) chatSink(message);
  else ChatHistory.save([...ChatHistory.load(), message]);
}

function deliverFinished(requests: DeviceRequest[]) {
  const watching = watched();
  let changed = false;
  for (const request of requests) {
    const watch = watching[request.id];
    if (!watch || !FINAL.includes(request.status) || (watch.heldUntil ?? 0) > Date.now()) continue;
    delete watching[request.id];
    changed = true;
    postToChat(describeResult(request));
  }
  if (changed) setWatched(watching);
}

// ——— Waiting for the chat on the receiving device ———

export type PendingChatWork =
  | { kind: "open"; request: DeviceRequest; payload: HandoffPayload }
  | { kind: "run"; request: DeviceRequest; instruction: string };
let pendingChat: PendingChatWork | null = null;

export const Continuity = {
  snapshot() {
    return { incoming, running, sent, error: lastError };
  },
  enabled: () => isAccountSession(),

  /** Fetch what's waiting for this device and what it sent. */
  async refresh() {
    if (!isAccountSession()) {
      incoming = [];
      running = [];
      sent = [];
      publish();
      return;
    }
    try {
      const result = await call<{ incoming: DeviceRequest[]; running: DeviceRequest[]; sent: DeviceRequest[] }>(() => `/api/account/requests?deviceId=${encodeURIComponent(DeviceTasks.device().id)}`);
      incoming = Array.isArray(result.incoming) ? result.incoming : [];
      running = Array.isArray(result.running) ? result.running : [];
      sent = Array.isArray(result.sent) ? result.sent : [];
      lastError = "";
      deliverFinished(sent);
    } catch (error) {
      lastError = error instanceof Error ? error.message : String(error);
    }
    publish();
  },

  /** Send a request. Throws with the server's reason (no device can do it, the device is signed out…). */
  async send(input: { type: RequestType; target: { deviceId?: string; capability?: Capability }; title?: string; payload: Record<string, unknown>; expiresInMs?: number; watch?: boolean; holdMs?: number }) {
    const id = newId();
    const result = await call<{ request: DeviceRequest; candidates: Candidate[] }>("/api/account/requests", () => ({
      method: "POST",
      body: JSON.stringify({ ...deviceBody(), id, type: input.type, target: input.target, title: input.title, payload: input.payload, expiresInMs: input.expiresInMs }),
    }));
    if (input.watch) setWatched({ ...watched(), [result.request.id]: { title: result.request.title, at: Date.now(), ...(input.holdMs ? { heldUntil: Date.now() + input.holdMs } : {}) } });
    sent = [result.request, ...sent.filter((item) => item.id !== result.request.id)];
    publish();
    return result;
  },

  /**
   * Continue this chat on another device. The chat syncs first, so the other
   * device has every message; it then opens at the last one.
   */
  async handoffChat(deviceId: string, chat: { chatId: string; projectId: string | null; messages: ChatMessage[]; title: string; researchId?: string | null }) {
    // A run already going may have started before the newest message was saved:
    // syncNow then queues a run right after it, which reads this device's data again.
    const sync = await syncNow();
    if (!sync.ok) throw new Error(`This chat couldn't sync first (${sync.message}). Try again in a moment.`);
    const last = [...chat.messages].reverse().find((message) => message.id && message.role !== "system");
    const view = chat.researchId ? "research" : "chat";
    return Continuity.send({
      type: "handoff",
      target: { deviceId },
      title: chat.title,
      payload: { view, chatId: chat.chatId, projectId: chat.projectId, researchId: chat.researchId ?? null, lastMessageId: last?.id ?? null, title: chat.title },
    });
  },

  sendToDevice(deviceId: string, item: { kind: "link"; url: string; text?: string } | { kind: "text"; text: string } | { kind: "file"; name: string; documentId?: string; fileId?: string; path?: string }) {
    const title = item.kind === "link" ? (item.text || item.url).slice(0, 140) : item.kind === "text" ? item.text.replace(/\s+/g, " ").slice(0, 80) : item.name;
    return Continuity.send({ type: "send", target: { deviceId }, title, payload: item });
  },

  /** Take a request here. For a handoff or something sent, that's opening it; for an action, starting it. */
  async claim(id: string) {
    try {
      const { request } = await call<{ request: DeviceRequest }>(`/api/account/requests/${encodeURIComponent(id)}/claim`, () => ({ method: "POST", body: JSON.stringify(deviceBody()) }));
      return request;
    } finally {
      void Continuity.refresh();
    }
  },

  async decline(id: string, reason = "") {
    Continuity.endRemoteTurn(id);
    try {
      await call(`/api/account/requests/${encodeURIComponent(id)}/decline`, () => ({ method: "POST", body: JSON.stringify({ ...deviceBody(), reason }) }));
    } finally {
      void Continuity.refresh();
    }
  },

  async cancel(id: string) {
    try {
      await call(`/api/account/requests/${encodeURIComponent(id)}/cancel`, () => ({ method: "POST", body: JSON.stringify(deviceBody()) }));
    } finally {
      void Continuity.refresh();
    }
  },

  /** The receiving device says how an action went. Best effort: the request expires on its own otherwise. */
  async report(id: string, status: "done" | "failed", detail: string) {
    Continuity.endRemoteTurn(id);
    await call(`/api/account/requests/${encodeURIComponent(id)}/result`, () => ({ method: "POST", body: JSON.stringify({ ...deviceBody(), status, detail: detail.slice(0, 4000) }) })).catch(() => undefined);
    void Continuity.refresh();
  },

  async get(id: string): Promise<DeviceRequest | null> {
    try {
      return (await call<{ request: DeviceRequest }>(`/api/account/requests/${encodeURIComponent(id)}`)).request;
    } catch {
      return null;
    }
  },

  /**
   * Wait for a request to finish, up to `timeoutMs`. Resolves to its last
   * known state. It waits on the change feed and reads the request only when
   * the feed reports a change to requests; without a connected feed it reads
   * it once at the end (or every `fallbackMs`).
   */
  async waitFor(id: string, { timeoutMs = 20_000, fallbackMs = FALLBACK_POLL_MS, watch = watchRequestChanges, live = feedLive } = {}) {
    const deadline = Date.now() + timeoutMs;
    // Listening before the first read, so an answer between the two isn't missed.
    const changes = watch();
    try {
      let last = await Continuity.get(id);
      while (!(last && FINAL.includes(last.status)) && Date.now() < deadline) {
        const remaining = deadline - Date.now();
        const changed = await changes.next(live() ? remaining : Math.min(remaining, fallbackMs));
        // Time's up with the feed connected and nothing reported: the request is as it was.
        if (!changed && live()) break;
        last = (await Continuity.get(id)) ?? last;
      }
      return last;
    } finally {
      changes.stop();
    }
  },

  /** The tool stopped waiting without an outcome: post it to the chat when it comes. */
  release(id: string) {
    const watching = watched();
    if (!watching[id]) return;
    watching[id] = { title: watching[id].title, at: watching[id].at };
    setWatched(watching);
  },
  /** Stop posting a request's outcome to the chat (the tool already reported it). */
  unwatch(id: string) {
    const watching = watched();
    delete watching[id];
    setWatched(watching);
  },

  // ——— The chat on this device ———

  /** ChatUI registers here while it's open, so outcomes from other devices appear in the conversation. */
  attachChat(sink: ChatSink) {
    chatSink = sink;
    return () => {
      if (chatSink === sink) chatSink = null;
    };
  },
  /** Ask the chat to open a handed-off conversation or run a request; it picks it up when it's on screen. */
  queueForChat(work: PendingChatWork) {
    pendingChat = work;
    publish(CONTINUITY_CHAT_EVENT);
  },
  /**
   * The chat turn for another device's request starts here. On the desktop
   * app, the permission policy then treats every action as remote: each one
   * asks the person on this device, rules and autopilot don't cover it.
   */
  async beginRemoteTurn(request: { id: string; from: { name: string } }) {
    if (!desktopFilesAvailable()) return;
    await hannahDesktop().beginRemoteRequest({ id: request.id, from: request.from.name }).catch(() => undefined);
  },
  /** That turn is over (reported, declined or abandoned). */
  endRemoteTurn(id: string) {
    if (!desktopFilesAvailable()) return;
    void hannahDesktop().endRemoteRequest({ id }).catch(() => undefined);
  },

  takeChatWork(): PendingChatWork | null {
    const work = pendingChat;
    pendingChat = null;
    return work;
  },
  peekChatWork: () => pendingChat,

  /** For tests. */
  reset() {
    incoming = [];
    running = [];
    sent = [];
    lastError = "";
    pendingChat = null;
    chatSink = null;
  },
};

/**
 * After a handoff: sync until the chat has the message the other device was
 * at (its sync can still be finishing), then load it. Resolves to whether that
 * message is here.
 */
export async function syncUntil(lastMessageId: string | null, has: () => boolean, { tries = 3, wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms)) } = {}) {
  for (let attempt = 0; attempt < tries; attempt += 1) {
    await syncNow();
    if (!lastMessageId || has()) return true;
    await wait(1_500);
  }
  return has();
}

let timer: number | undefined;

/**
 * Keep requests current while HANNAH is open: when the change feed reports
 * "deviceRequests", when the feed (re)connects, when HANNAH comes back or
 * signs in, and once a minute while visible only if the feed isn't
 * connected (an older server that answers 404, or while it retries).
 */
export function startContinuity() {
  if (timer !== undefined || typeof window === "undefined") return () => undefined;
  const tick = () => {
    if (document.visibilityState === "visible" && isAccountSession()) void Continuity.refresh();
  };
  const fallback = () => {
    if (!feedLive()) tick();
  };
  const onChanges = (event: Event) => {
    if ((event as CustomEvent<{ namespaces?: string[] }>).detail?.namespaces?.includes(REQUESTS_NAMESPACE) && isAccountSession()) void Continuity.refresh();
  };
  let wasLive = feedLive();
  const onLive = () => {
    const now = feedLive();
    // Reconnected: anything sent while the feed was down is fetched now.
    if (now && !wasLive) tick();
    wasLive = now;
  };
  tick();
  timer = window.setInterval(fallback, FALLBACK_POLL_MS);
  document.addEventListener("visibilitychange", tick);
  window.addEventListener("hannah:account", tick);
  window.addEventListener(ACCOUNT_CHANGES_EVENT, onChanges);
  window.addEventListener(LIVE_SYNC_EVENT, onLive);
  return () => {
    window.clearInterval(timer);
    timer = undefined;
    document.removeEventListener("visibilitychange", tick);
    window.removeEventListener("hannah:account", tick);
    window.removeEventListener(ACCOUNT_CHANGES_EVENT, onChanges);
    window.removeEventListener(LIVE_SYNC_EVENT, onLive);
  };
}

// ——— The model's tool ———

const CAPABILITIES = Object.keys(CAPABILITY_LABELS) as Capability[];
/** How long the tool waits for a quick outcome before telling the model it's still waiting. */
const TOOL_WAIT_MS = 25_000;

function describeDevice(device: AccountDevice) {
  const can = device.capabilities.length ? device.capabilities.join(", ") : "chat only";
  return `${device.name} (${device.kind}, ${device.online ? "online" : "offline"}; can: ${can})`;
}

/** Find one of the person's other devices by name, loosely. Exported for tests. */
export function findDevice(devices: AccountDevice[], name: string): AccountDevice | null {
  const wanted = name.trim().toLowerCase();
  if (!wanted) return null;
  return devices.find((device) => device.name.toLowerCase() === wanted)
    ?? devices.find((device) => device.name.toLowerCase().includes(wanted) || wanted.includes(device.name.toLowerCase()))
    ?? devices.find((device) => device.kind === wanted || (wanted.includes("phone") && (device.kind === "android" || device.kind === "ios")) || ((wanted.includes("laptop") || wanted.includes("computer")) && (device.kind === "desktop" || device.kind === "os")))
    ?? null;
}

function deviceRequestTool(others: AccountDevice[]): HANNAHTool {
  const list = others.map(describeDevice).join("; ");
  return {
    name: "device_request",
    description: `Ask another of the user's own signed-in devices to do something this device can't, for example placing a call or sending a text from their phone, or organising files on their computer. The request appears on that device, the user taps to run it there, and that device's HANNAH does it with its own tools and approvals; its outcome comes back to this chat. Choose by capability (any device that has it) or by device name. Only for things this device can't do itself. Report exactly the outcome returned; if it's still waiting, say it was sent and is waiting there, never that it's done. The user's other devices: ${list}.`,
    inputSchema: {
      type: "object",
      properties: {
        instruction: { type: "string", description: "What the other device should do, in the user's words, complete on its own (for example \"Call Mum\" or \"Organise my Downloads folder by file type\")." },
        capability: { type: "string", enum: CAPABILITIES, description: "What the device must be able to do." },
        device: { type: "string", description: "A device's name from the list, when the user named one." },
      },
      required: ["instruction"],
    },
    execute: async (args) => {
      const instruction = String(args.instruction ?? "").replace(/\s+/g, " ").trim().slice(0, 2000);
      if (!instruction) throw new Error("Say what the other device should do.");
      const capability = CAPABILITIES.includes(args.capability as Capability) ? args.capability as Capability : undefined;
      await MyDevices.refresh();
      const device = typeof args.device === "string" && args.device.trim() ? findDevice(MyDevices.others(), args.device) : null;
      if (typeof args.device === "string" && args.device.trim() && !device) return { ok: false, message: `None of the user's other signed-in devices is called "${args.device}". Their devices: ${MyDevices.others().map((item) => item.name).join(", ") || "none"}.` };
      if (!device && !capability) return { ok: false, message: "Say which device, or what it must be able to do." };
      let sentRequest: { request: DeviceRequest; candidates: Candidate[] };
      try {
        sentRequest = await Continuity.send({ type: "action", target: { ...(device ? { deviceId: device.id } : {}), ...(capability ? { capability } : {}) }, payload: { instruction }, expiresInMs: 15 * 60_000, watch: true, holdMs: TOOL_WAIT_MS + 10_000 });
      } catch (error) {
        return { ok: false, message: error instanceof AccountError ? error.message : "The request couldn't be sent." };
      }
      const { request, candidates } = sentRequest;
      const where = candidates.map((item) => `${item.name}${item.online ? "" : " (not open right now)"}`).join(" or ");
      // A quick answer comes straight back; a slower one is posted to this chat when it arrives.
      const done = await Continuity.waitFor(request.id, { timeoutMs: TOOL_WAIT_MS });
      if (done && FINAL.includes(done.status)) {
        Continuity.unwatch(request.id);
        return { ok: done.status === "done", status: done.status, device: done.claimedBy?.name ?? where, message: describeResult(done) };
      }
      // Not finished yet: the outcome goes to this chat when it arrives.
      Continuity.release(request.id);
      return {
        ok: true,
        status: done?.status ?? "pending",
        sentTo: where,
        message: done?.status === "running"
          ? `${done.claimedBy?.name ?? where} is doing it now. Its outcome will be posted in this chat when it reports back. Don't say it's done.`
          : `Sent to ${where}. It's waiting there for the user to tap it; the outcome will be posted in this chat. Don't say it's done.`,
      };
    },
  };
}

/** Offered when signed in and at least one other device is signed in to the account. */
export function getContinuityTools(): HANNAHTool[] {
  if (!isAccountSession()) return [];
  const others = MyDevices.others();
  return others.length ? [deviceRequestTool(others)] : [];
}
