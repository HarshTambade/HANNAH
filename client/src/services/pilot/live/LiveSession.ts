/**
 * HANNAH Pilot Live mode (docs/PILOT.md, "Live mode"): one realtime model
 * hears the person continuously, sees about one frame a second while they
 * talk (one every few seconds when quiet) and acts only through five tools:
 *
 *   act(lines)          → engine.act(lines), after dropping raw coordinates
 *                         not within 48 px of a box `find` returned
 *   find(description)   → an accessibility observation, matched to elements (#N)
 *   check(question)     → engine.decide([{ kind: "done" }])
 *   say(text)           → onSay listeners (+ the device voice if spoken replies are on)
 *   task(text)          → engine.run(text) in the background; the model is told when it ends
 *
 * Everything that acts still passes the engine's gate and mode. Stop (or Esc
 * twice) disconnects at once and closes the microphone. A dropped socket
 * reconnects with backoff, with a fresh token each time. Live refuses to start
 * while "Voice stays on this device" is on, since it streams the microphone to
 * the provider.
 */
import type { PilotEngine, PilotFrame, PilotObservation } from "../protocol";
import { pilotEngine } from "../registry";
import { LIVE_PROVIDER_LABELS, readPilotVoiceSettings, speakReply, stopSpeaking, voiceStaysOnDevice, type PilotLiveProvider, type PilotVoiceSettings } from "../voice";
import { apiFetch, apiUrl } from "../../api";
import { browserMicrophone, pcm16ToBase64, type Microphone } from "./audio";
import { filterActLines, matchElements, type Box } from "./tools";
import { codecFor, type LiveCodec, type LiveEvent, type LiveGrant } from "./transports";

export type LiveSocket = {
  readyState: number;
  binaryType?: string;
  send(data: string): void;
  close(code?: number, reason?: string): void;
  onopen: ((event: unknown) => void) | null;
  onmessage: ((event: { data: unknown }) => void) | null;
  onclose: ((event: { code?: number; reason?: string }) => void) | null;
  onerror: ((event: unknown) => void) | null;
};

export type LiveState = "off" | "connecting" | "listening" | "reconnecting" | "error";
export type LiveStatus = { state: LiveState; provider: PilotLiveProvider | null; message: string; speaking: boolean };

export type LiveSessionDeps = {
  engine?: () => PilotEngine | null;
  fetchSession?: (provider: PilotLiveProvider) => Promise<LiveGrant>;
  createSocket?: (url: string, protocols: string[]) => LiveSocket;
  microphone?: Microphone;
  frameSource?: () => Promise<PilotFrame | null>;
  observe?: () => Promise<PilotObservation>;
  settings?: () => PilotVoiceSettings;
  /** Esc twice anywhere (e.g. PilotHost.onStop). */
  onStopSignal?: (listener: () => void) => () => void;
  setTimer?: (fn: () => void, ms: number) => unknown;
  clearTimer?: (handle: unknown) => void;
  now?: () => number;
  /** Frame cadence: while the person speaks, and when quiet. */
  frameIntervalMs?: { speaking: number; idle: number };
  maxReconnects?: number;
};

const SPEECH_LEVEL = 0.02;
const SPEECH_HOLD_MS = 1500;

export async function fetchLiveSession(provider: PilotLiveProvider): Promise<LiveGrant> {
  const response = await apiFetch(apiUrl("/api/pilot/live/session"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ provider }),
    signal: AbortSignal.timeout(20_000),
  });
  const body = await response.json().catch(() => ({})) as Partial<LiveGrant> & { error?: string };
  if (!response.ok) throw new Error(body.error || "Live couldn't start.");
  return body as LiveGrant;
}

/** Production frames: the desktop app's screen capture, when this is the desktop app. */
export async function desktopFrame(): Promise<PilotFrame | null> {
  const { desktopFilesAvailable, hannahDesktop } = await import("../../DesktopFiles");
  if (!desktopFilesAvailable()) return null;
  const shot = await hannahDesktop().captureScreen({ reason: "HANNAH Live" });
  return { base64: shot.image, mediaType: shot.mediaType, width: shot.width, height: shot.height, capturedAt: shot.capturedAt, changed: true };
}

/** Production observations: the desktop app's accessibility reading of the frontmost app. */
export async function desktopObserve(): Promise<PilotObservation> {
  const { desktopFilesAvailable, hannahDesktop } = await import("../../DesktopFiles");
  if (!desktopFilesAvailable()) throw new Error("find needs the HANNAH desktop app.");
  return hannahDesktop().observeScreen({});
}

function message(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

export class LiveSession {
  private readonly deps: Required<Omit<LiveSessionDeps, "onStopSignal">> & Pick<LiveSessionDeps, "onStopSignal">;
  private socket: LiveSocket | null = null;
  private codec: LiveCodec | null = null;
  private stopMic: (() => void) | null = null;
  private frameTimer: unknown = null;
  private reconnectTimer: unknown = null;
  private unsubscribeStop: (() => void) | null = null;
  private provider: PilotLiveProvider | null = null;
  private wanted = false;
  private attempts = 0;
  private generation = 0;
  private boxes: Box[] = [];
  private lastFrameAt = 0;
  private speakingUntil = 0;
  private disclosed = false;
  private status: LiveStatus = { state: "off", provider: null, message: "", speaking: false };
  private readonly statusListeners = new Set<(status: LiveStatus) => void>();
  private readonly sayListeners = new Set<(text: string) => void>();
  private readonly transcriptListeners = new Set<(text: string, from: "you" | "model") => void>();

  constructor(deps: LiveSessionDeps = {}) {
    this.deps = {
      engine: deps.engine ?? pilotEngine,
      fetchSession: deps.fetchSession ?? fetchLiveSession,
      createSocket: deps.createSocket ?? ((url, protocols) => new WebSocket(url, protocols.length ? protocols : undefined) as unknown as LiveSocket),
      microphone: deps.microphone ?? browserMicrophone,
      frameSource: deps.frameSource ?? desktopFrame,
      observe: deps.observe ?? desktopObserve,
      settings: deps.settings ?? readPilotVoiceSettings,
      onStopSignal: deps.onStopSignal,
      setTimer: deps.setTimer ?? ((fn, ms) => setTimeout(fn, ms)),
      clearTimer: deps.clearTimer ?? ((handle) => clearTimeout(handle as ReturnType<typeof setTimeout>)),
      now: deps.now ?? (() => Date.now()),
      frameIntervalMs: deps.frameIntervalMs ?? { speaking: 1000, idle: 5000 },
      maxReconnects: deps.maxReconnects ?? 5,
    };
  }

  current(): LiveStatus {
    return this.status;
  }

  onStatus(listener: (status: LiveStatus) => void) {
    this.statusListeners.add(listener);
    return () => { this.statusListeners.delete(listener); };
  }
  onSay(listener: (text: string) => void) {
    this.sayListeners.add(listener);
    return () => { this.sayListeners.delete(listener); };
  }
  onTranscript(listener: (text: string, from: "you" | "model") => void) {
    this.transcriptListeners.add(listener);
    return () => { this.transcriptListeners.delete(listener); };
  }

  private setStatus(change: Partial<LiveStatus>) {
    this.status = { ...this.status, ...change };
    for (const listener of this.statusListeners) listener(this.status);
  }

  /** Start Live with a provider. Throws (and stays off) when it can't. */
  async connect(provider: PilotLiveProvider = this.deps.settings().liveProvider): Promise<void> {
    if (voiceStaysOnDevice(this.deps.settings())) {
      const text = "Live is off while \"Voice stays on this device\" is on: Live streams your microphone to the model. Turn local speech-to-text off in Pilot voice settings to use Live.";
      this.setStatus({ state: "error", provider: null, message: text });
      throw new Error(text);
    }
    if (!this.deps.engine()) {
      const text = "Pilot isn't available on this device.";
      this.setStatus({ state: "error", provider: null, message: text });
      throw new Error(text);
    }
    this.stop();
    this.wanted = true;
    this.provider = provider;
    this.attempts = 0;
    this.boxes = [];
    this.disclosed = false;
    this.unsubscribeStop = this.deps.onStopSignal?.(() => this.stop({ engine: true, reason: "Esc twice" })) ?? null;
    await this.open();
  }

  private async open() {
    const generation = ++this.generation;
    const provider = this.provider;
    if (!provider) return;
    this.setStatus({ state: this.attempts ? "reconnecting" : "connecting", provider, message: this.attempts ? "Reconnecting…" : `Connecting to ${LIVE_PROVIDER_LABELS[provider]}…` });
    let grant: LiveGrant;
    try {
      grant = await this.deps.fetchSession(provider);
    } catch (error) {
      if (generation !== this.generation) return;
      if (this.attempts === 0) {
        this.wanted = false;
        this.teardown();
        this.setStatus({ state: "error", provider: null, message: message(error) });
        throw error;
      }
      this.scheduleReconnect();
      return;
    }
    if (generation !== this.generation || !this.wanted) return;
    const codec = codecFor(grant);
    this.grantRate = grant.audioRate || (grant.provider === "gemini" ? 16000 : 24000);
    const socket = this.deps.createSocket(codec.url(), codec.protocols());
    this.codec = codec;
    this.socket = socket;
    try { socket.binaryType = "arraybuffer"; } catch { /* fake sockets */ }

    socket.onopen = () => {
      if (generation !== this.generation) return;
      for (const payload of codec.open()) socket.send(payload);
      if (codec.ready()) void this.onReady(generation);
    };
    socket.onmessage = (event) => {
      if (generation !== this.generation) return;
      const data = typeof event.data === "string" ? event.data : event.data instanceof ArrayBuffer ? new TextDecoder().decode(event.data) : "";
      for (const item of codec.decode(data)) void this.handle(item, generation);
    };
    socket.onerror = () => undefined;
    socket.onclose = () => {
      if (generation !== this.generation) return;
      this.socket = null;
      this.closeMedia();
      if (this.wanted) this.scheduleReconnect();
    };
  }

  private async onReady(generation: number) {
    if (generation !== this.generation || this.readyFor === generation || !this.provider) return;
    this.readyFor = generation;
    this.attempts = 0;
    const label = LIVE_PROVIDER_LABELS[this.provider];
    this.setStatus({ state: "listening", message: `Live streams your voice and screen to ${label} while it's on.` });
    if (!this.disclosed) {
      this.disclosed = true;
      this.emitSay(`HANNAH sends your screen and your voice to ${label} while Live is on.`, false);
    }
    try {
      const stop = await this.deps.microphone(this.grantRate, (chunk) => {
        if (generation !== this.generation || !this.socket || !this.codec) return;
        if (chunk.level >= SPEECH_LEVEL) this.speakingUntil = this.deps.now() + SPEECH_HOLD_MS;
        for (const payload of this.codec.audio(pcm16ToBase64(chunk.pcm16))) this.socket.send(payload);
      });
      if (generation !== this.generation) { stop(); return; }
      this.stopMic = stop;
    } catch (error) {
      this.stop();
      this.setStatus({ state: "error", message: message(error) });
      return;
    }
    this.scheduleFrame(0);
  }

  private grantRate = 24000;
  private readyFor = -1;

  private scheduleFrame(delay: number) {
    if (this.frameTimer !== null) this.deps.clearTimer(this.frameTimer);
    this.frameTimer = this.deps.setTimer(() => { this.frameTimer = null; void this.tickFrame(); }, delay);
  }

  /** Sends a frame when one is due: every second while the person speaks, every few seconds otherwise. */
  private async tickFrame() {
    if (!this.socket || !this.codec || !this.wanted) return;
    const now = this.deps.now();
    const speaking = now < this.speakingUntil;
    if (speaking !== this.status.speaking) this.setStatus({ speaking });
    const interval = speaking ? this.deps.frameIntervalMs.speaking : this.deps.frameIntervalMs.idle;
    if (now - this.lastFrameAt >= interval) {
      try {
        const frame = await this.deps.frameSource();
        if (frame && this.socket && this.codec && (frame.changed || now - this.lastFrameAt >= this.deps.frameIntervalMs.idle)) {
          for (const payload of this.codec.frame({ base64: frame.base64, mediaType: frame.mediaType })) this.socket.send(payload);
          this.lastFrameAt = now;
        }
      } catch {
        // No frame this time (capture paused or refused).
      }
    }
    if (this.socket) this.scheduleFrame(this.deps.frameIntervalMs.speaking);
  }

  private async handle(event: LiveEvent, generation: number) {
    switch (event.type) {
      case "ready":
        if (this.codec?.ready()) await this.onReady(generation);
        return;
      case "activity":
        if (event.speaking) this.speakingUntil = this.deps.now() + SPEECH_HOLD_MS;
        return;
      case "transcript-in":
        if (event.final && event.text.trim()) for (const listener of this.transcriptListeners) listener(event.text.trim(), "you");
        return;
      case "transcript-out":
        if (event.text) for (const listener of this.transcriptListeners) listener(event.text, "model");
        return;
      case "error":
        this.setStatus({ message: event.message });
        return;
      case "go-away":
        // The provider will close soon; reconnect now with a fresh session.
        this.socket?.close();
        return;
      case "tool-call": {
        const result = await this.runTool(event.name, event.args);
        if (generation !== this.generation || !this.socket || !this.codec) return;
        for (const payload of this.codec.toolResult(event.callId, event.name, result)) this.socket.send(payload);
        return;
      }
      default:
    }
  }

  /** One tool call from the model. Exported behavior for tests through the socket. */
  async runTool(name: string, args: Record<string, unknown>): Promise<Record<string, unknown>> {
    const engine = this.deps.engine();
    if (!engine) return { ok: false, error: "Pilot isn't available." };
    try {
      switch (name) {
        case "act": {
          const lines = Array.isArray(args.lines) ? args.lines.map(String) : typeof args.lines === "string" ? args.lines.split("\n") : [];
          const { allowed, refused } = filterActLines(lines, this.boxes);
          if (!allowed.length) return { ok: false, ran: [], refused };
          const run = await engine.act(allowed);
          return { ok: run.state !== "failed", state: run.state, steps: run.steps.map((step) => ({ line: step.line, outcome: step.outcome, detail: step.detail })), refused, error: run.error };
        }
        case "find": {
          const description = String(args.description ?? "").trim();
          if (!description) return { ok: false, error: "Say what to find." };
          const observation = await this.deps.observe();
          const found = matchElements(observation, description);
          for (const item of found) if (item.box) this.boxes.push(item.box);
          if (this.boxes.length > 200) this.boxes = this.boxes.slice(-200);
          return { ok: true, app: observation.app?.name ?? null, elements: found.map((item) => ({ ref: `#${item.element}`, role: item.role, label: item.label, box: item.box })) };
        }
        case "check": {
          const question = String(args.question ?? "").trim();
          if (!question) return { ok: false, error: "Ask a question." };
          const [answer] = await engine.decide([{ kind: "done", goal: question }]);
          return { ok: true, answer: answer?.answer ?? null, confidence: answer?.confidence ?? 0, via: answer?.via ?? null };
        }
        case "say": {
          const text = String(args.text ?? "").trim().slice(0, 500);
          if (text) this.emitSay(text, true);
          return { ok: true };
        }
        case "task": {
          const text = String(args.text ?? "").trim();
          if (!text) return { ok: false, error: "Say what the task is." };
          const generation = this.generation;
          void engine.run(text).then((run) => {
            if (generation !== this.generation || !this.socket || !this.codec) return;
            const note = `Task ${run.state}: ${run.summary ?? run.error ?? ""}`.trim();
            for (const payload of this.codec.text(note)) this.socket.send(payload);
          }, () => undefined);
          return { ok: true, started: true };
        }
        default:
          return { ok: false, error: `Unknown tool ${name}.` };
      }
    } catch (error) {
      return { ok: false, error: message(error) };
    }
  }

  private emitSay(text: string, speak: boolean) {
    for (const listener of this.sayListeners) listener(text);
    if (speak) speakReply(text);
  }

  private scheduleReconnect() {
    if (!this.wanted) return;
    if (this.attempts >= this.deps.maxReconnects) {
      const text = "Live lost its connection and couldn't reconnect.";
      this.stop();
      this.setStatus({ state: "error", message: text });
      return;
    }
    const delay = Math.min(8000, 500 * 2 ** this.attempts);
    this.attempts += 1;
    this.setStatus({ state: "reconnecting", message: "Reconnecting…" });
    this.reconnectTimer = this.deps.setTimer(() => {
      this.reconnectTimer = null;
      if (this.wanted) void this.open().catch(() => undefined);
    }, delay);
  }

  private closeMedia() {
    if (this.frameTimer !== null) { this.deps.clearTimer(this.frameTimer); this.frameTimer = null; }
    const stopMic = this.stopMic;
    this.stopMic = null;
    stopMic?.();
  }

  private teardown() {
    this.generation += 1;
    this.closeMedia();
    if (this.reconnectTimer !== null) { this.deps.clearTimer(this.reconnectTimer); this.reconnectTimer = null; }
    const socket = this.socket;
    this.socket = null;
    this.codec = null;
    if (socket) {
      socket.onopen = null;
      socket.onmessage = null;
      socket.onclose = null;
      try { socket.close(1000, "stopped"); } catch { /* already closed */ }
    }
  }

  /** Disconnect now and close the microphone. With `engine`, also stops whatever Pilot is doing (Esc twice). */
  stop({ engine = false, reason = "Live stopped" }: { engine?: boolean; reason?: string } = {}) {
    const wasOn = this.wanted || this.socket !== null;
    this.wanted = false;
    this.teardown();
    this.unsubscribeStop?.();
    this.unsubscribeStop = null;
    stopSpeaking();
    if (engine) this.deps.engine()?.stop(reason);
    if (wasOn || this.status.state !== "off") this.setStatus({ state: "off", provider: null, message: "", speaking: false });
  }
}
