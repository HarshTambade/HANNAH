/**
 * HANNAH Pilot voice (docs/PILOT.md, "Voice"): push to talk, speech-to-text,
 * spoken replies and the "is this for me" filter. Live mode is separate
 * (./live/); it reads the settings kept here.
 *
 * Speech-to-text goes to one of:
 *   hannah         the HANNAH server's /api/voice/transcribe (Groq Whisper)
 *   local-whisper  an OpenAI-compatible Whisper server on this computer, at a
 *                  literal loopback address only: 127.0.0.1 or [::1]. Names
 *                  ("localhost") and other 127.x addresses are refused, so a
 *                  hosts file or DNS can't move the audio elsewhere. No key,
 *                  no cookies, no redirects. This is "Voice stays on this
 *                  device", and Live mode refuses to start while it's on.
 *
 * Spoken replies are off by default (localStorage `hannah.pilot.speakReplies`)
 * and use the device's own voice; the talk shortcut or Esc stops them at once.
 */
import type { DecisionAnswer, PilotEngine, PilotRun, Point } from "./protocol";
import { pilotEngine } from "./registry";
import { apiFetch, apiUrl } from "../api";

export type PilotSttProvider = "hannah" | "local-whisper";
export type PilotLiveProvider = "openai" | "gemini";
export type PilotVoiceSettings = {
  stt: PilotSttProvider;
  /** Base URL of the local Whisper server, e.g. http://127.0.0.1:8178/v1. */
  whisperUrl: string;
  /** ISO 639-1 code, or "" for automatic. */
  language: string;
  speakReplies: boolean;
  liveProvider: PilotLiveProvider;
};

export const PILOT_VOICE_KEYS = {
  stt: "hannah.pilot.voice.stt",
  whisperUrl: "hannah.pilot.voice.whisperUrl",
  language: "hannah.pilot.voice.language",
  liveProvider: "hannah.pilot.voice.liveProvider",
  speakReplies: "hannah.pilot.speakReplies",
} as const;
export const PILOT_VOICE_EVENT = "hannah:pilot-voice-settings";
export const DEFAULT_WHISPER_URL = "http://127.0.0.1:8178/v1";
export const LIVE_PROVIDER_LABELS: Record<PilotLiveProvider, string> = { openai: "OpenAI", gemini: "Google Gemini" };

// ISO 639-1 (two-letter) language codes.
const ISO_639_1 = new Set(("aa ab ae af ak am an ar as av ay az ba be bg bh bi bm bn bo br bs ca ce ch co cr cs cu cv cy da de dv dz ee el en eo es et eu fa ff fi fj fo fr fy ga gd gl gn gu gv ha he hi ho hr ht hu hy hz ia id ie ig ii ik io is it iu ja jv ka kg ki kj kk kl km kn ko kr ks ku kv kw ky la lb lg li ln lo lt lu lv mg mh mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv ny oc oj om or os pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr ss st su sv sw ta te tg th ti tk tl tn to tr ts tt tw ty ug uk ur uz ve vi vo wa wo xh yi yo za zh zu").split(" "));

/** An ISO 639-1 code ("en"), "" for automatic, or null when invalid. Case and surrounding space are ignored. */
export function validateSttLanguage(value: unknown): string | null {
  if (value === undefined || value === null) return "";
  if (typeof value !== "string") return null;
  const code = value.trim().toLowerCase();
  if (!code || code === "auto") return "";
  return ISO_639_1.has(code) ? code : null;
}

/**
 * A local Whisper base URL, or an error in plain words. Only http(s) to the
 * literal loopback addresses 127.0.0.1 and [::1] (any port), with no user name
 * or password, query or fragment. The raw text is checked as well as the
 * parsed URL, because the URL parser turns "127.1" or "2130706433" into
 * 127.0.0.1.
 */
export function validateLoopbackUrl(value: string): { ok: true; url: string } | { ok: false; error: string } {
  const raw = typeof value === "string" ? value.trim() : "";
  const refuse = (error: string) => ({ ok: false as const, error });
  if (!raw) return refuse("Enter the local Whisper address, e.g. http://127.0.0.1:8178/v1.");
  if (!/^https?:\/\/(127\.0\.0\.1|\[::1\])(:\d{1,5})?(\/[^?#]*)?$/i.test(raw)) {
    if (/^https?:\/\/[^/]*@/i.test(raw)) return refuse("Local Whisper addresses can't contain a user name or password.");
    return refuse("Local Whisper must be on this computer at 127.0.0.1 or [::1] (not a name such as localhost), with no query.");
  }
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return refuse("That isn't a valid address.");
  }
  if (url.username || url.password || url.search || url.hash) return refuse("Local Whisper addresses can't contain a user name, password or query.");
  if (url.hostname !== "127.0.0.1" && url.hostname !== "[::1]") return refuse("Local Whisper must be at 127.0.0.1 or [::1].");
  if (url.port && (Number(url.port) < 1 || Number(url.port) > 65535)) return refuse("That port isn't valid.");
  return { ok: true, url: `${url.origin}${url.pathname}`.replace(/\/+$/, "") };
}

/** The OpenAI-compatible transcription endpoint under a validated base URL. */
export function whisperEndpoint(base: string) {
  const trimmed = base.replace(/\/+$/, "");
  if (/\/audio\/transcriptions$/.test(trimmed)) return trimmed;
  if (/\/v1$/.test(trimmed)) return `${trimmed}/audio/transcriptions`;
  return `${trimmed}/v1/audio/transcriptions`;
}

function storage(): Storage | null {
  try {
    return typeof window !== "undefined" && window.localStorage ? window.localStorage : (globalThis as { localStorage?: Storage }).localStorage ?? null;
  } catch {
    return null;
  }
}

export function readPilotVoiceSettings(): PilotVoiceSettings {
  const store = storage();
  const get = (key: string) => {
    try {
      return store?.getItem(key) ?? null;
    } catch {
      return null;
    }
  };
  const whisper = validateLoopbackUrl(get(PILOT_VOICE_KEYS.whisperUrl) ?? DEFAULT_WHISPER_URL);
  return {
    stt: get(PILOT_VOICE_KEYS.stt) === "local-whisper" ? "local-whisper" : "hannah",
    whisperUrl: whisper.ok ? whisper.url : DEFAULT_WHISPER_URL,
    language: validateSttLanguage(get(PILOT_VOICE_KEYS.language)) ?? "",
    speakReplies: ["true", "1"].includes(get(PILOT_VOICE_KEYS.speakReplies) ?? ""),
    liveProvider: get(PILOT_VOICE_KEYS.liveProvider) === "gemini" ? "gemini" : "openai",
  };
}

/** Saves the valid parts of a change; throws with a plain message for an invalid URL or language. */
export function savePilotVoiceSettings(change: Partial<PilotVoiceSettings>): PilotVoiceSettings {
  const store = storage();
  const set = (key: string, value: string) => {
    try {
      store?.setItem(key, value);
    } catch {
      // Best effort.
    }
  };
  if (change.whisperUrl !== undefined) {
    const checked = validateLoopbackUrl(change.whisperUrl);
    if (!checked.ok) throw new Error(checked.error);
    set(PILOT_VOICE_KEYS.whisperUrl, checked.url);
  }
  if (change.language !== undefined) {
    const code = validateSttLanguage(change.language);
    if (code === null) throw new Error("Use a two-letter language code such as en, hi or mr, or leave it empty for automatic.");
    set(PILOT_VOICE_KEYS.language, code);
  }
  if (change.stt !== undefined) set(PILOT_VOICE_KEYS.stt, change.stt === "local-whisper" ? "local-whisper" : "hannah");
  if (change.speakReplies !== undefined) set(PILOT_VOICE_KEYS.speakReplies, change.speakReplies ? "true" : "false");
  if (change.liveProvider !== undefined) set(PILOT_VOICE_KEYS.liveProvider, change.liveProvider === "gemini" ? "gemini" : "openai");
  try {
    if (typeof window !== "undefined") window.dispatchEvent(new Event(PILOT_VOICE_EVENT));
  } catch {
    // No window in tests.
  }
  return readPilotVoiceSettings();
}

/** "Voice stays on this device": speech-to-text runs on this computer (local Whisper). */
export function voiceStaysOnDevice(settings = readPilotVoiceSettings()) {
  return settings.stt === "local-whisper";
}

// ---------------------------------------------------------------------------
// Speech-to-text

export type TranscribeOptions = { settings?: PilotVoiceSettings; fetchImpl?: typeof fetch; signal?: AbortSignal };

function extensionFor(type: string) {
  const base = type.split(";")[0].trim().toLowerCase();
  return base === "audio/mp4" ? "m4a" : base === "audio/mpeg" ? "mp3" : base === "audio/ogg" ? "ogg" : base === "audio/wav" ? "wav" : "webm";
}

/** One recording to text with the configured provider. */
export async function transcribe(blob: Blob, options: TranscribeOptions = {}): Promise<string> {
  const settings = options.settings ?? readPilotVoiceSettings();
  const language = validateSttLanguage(settings.language);
  if (language === null) throw new Error("The speech language isn't a valid two-letter code.");
  const signal = options.signal ?? AbortSignal.timeout(30_000);
  if (settings.stt === "local-whisper") {
    const checked = validateLoopbackUrl(settings.whisperUrl);
    if (!checked.ok) throw new Error(checked.error);
    const form = new FormData();
    form.append("file", blob, `speech.${extensionFor(blob.type || "audio/webm")}`);
    form.append("model", "whisper-1");
    form.append("response_format", "json");
    if (language) form.append("language", language);
    const doFetch = options.fetchImpl ?? fetch;
    // Loopback only, never followed elsewhere, no cookies, no key.
    const response = await doFetch(whisperEndpoint(checked.url), { method: "POST", body: form, redirect: "error", credentials: "omit", referrerPolicy: "no-referrer", cache: "no-store", signal });
    const body = await response.json().catch(() => ({})) as { text?: unknown; error?: { message?: string } | string };
    if (!response.ok) throw new Error(`Local Whisper couldn't transcribe that (${response.status}).`);
    return typeof body.text === "string" ? body.text.trim() : "";
  }
  const type = (blob.type || "audio/webm").split(";")[0];
  const doFetch = options.fetchImpl ?? apiFetch;
  const response = await doFetch(apiUrl(`/api/voice/transcribe?language=${encodeURIComponent(language || "auto")}`), { method: "POST", headers: { "Content-Type": type }, body: blob, signal });
  const body = await response.json().catch(() => ({})) as { text?: unknown; error?: string };
  if (!response.ok) throw new Error(body.error || "Transcription failed.");
  return typeof body.text === "string" ? body.text.trim() : "";
}

// ---------------------------------------------------------------------------
// Spoken replies (device voice only)

export function speakRepliesEnabled() {
  return readPilotVoiceSettings().speakReplies;
}

function synth(): SpeechSynthesis | null {
  return typeof window !== "undefined" && "speechSynthesis" in window ? window.speechSynthesis : null;
}

/** Speak a reply with the device's voice when spoken replies are on. Returns whether it spoke. */
export function speakReply(text: string, { language = "" }: { language?: string } = {}) {
  const clean = text.trim();
  const speech = synth();
  if (!clean || !speech || !speakRepliesEnabled() || typeof SpeechSynthesisUtterance === "undefined") return false;
  speech.cancel();
  const utterance = new SpeechSynthesisUtterance(clean.slice(0, 600));
  if (language) utterance.lang = language;
  speech.speak(utterance);
  return true;
}

/** Stop speaking now (talk shortcut, Esc). */
export function stopSpeaking() {
  try {
    synth()?.cancel();
  } catch {
    // Nothing to stop.
  }
}

/** What to say for a finished run: its `say` lines, then the summary. */
export function runReplyText(run: PilotRun | null | undefined) {
  if (!run) return "";
  const said = run.steps.filter((step) => step.outcome === "said" && step.detail).map((step) => step.detail as string);
  return [...said, run.summary ?? ""].filter(Boolean).join(" ").trim();
}

// ---------------------------------------------------------------------------
// Push to talk

export type Recorder = { stop(): Promise<Blob> };
export type PushToTalkDeps = {
  engine?: () => PilotEngine | null;
  record?: () => Promise<Recorder>;
  transcribe?: (blob: Blob) => Promise<string>;
  onState?: (state: "idle" | "recording" | "transcribing" | "running", detail?: string) => void;
  onError?: (message: string) => void;
};

async function recordMicrophone(): Promise<Recorder> {
  if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") throw new Error("This device can't record audio.");
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } }).catch(() => {
    throw new Error("Allow microphone access to talk to Pilot.");
  });
  const type = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"].find((candidate) => MediaRecorder.isTypeSupported(candidate)) ?? "";
  const recorder = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
  const chunks: Blob[] = [];
  recorder.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
  recorder.start(250);
  return {
    stop: () => new Promise<Blob>((resolve) => {
      const finish = () => {
        stream.getTracks().forEach((track) => track.stop());
        resolve(new Blob(chunks, { type: (type || "audio/webm").split(";")[0] }));
      };
      if (recorder.state === "inactive") return finish();
      recorder.onstop = finish;
      recorder.stop();
    }),
  };
}

/** Holds the one push-to-talk recording of this app. */
export function createPushToTalk(deps: PushToTalkDeps = {}) {
  const engine = deps.engine ?? pilotEngine;
  const record = deps.record ?? recordMicrophone;
  const toText = deps.transcribe ?? ((blob: Blob) => transcribe(blob));
  let active: Promise<Recorder> | null = null;

  const fail = (error: unknown) => {
    deps.onState?.("idle");
    deps.onError?.(error instanceof Error ? error.message : String(error));
  };

  return {
    recording: () => active !== null,
    /** Talk shortcut down: stop any spoken reply and start recording. */
    start() {
      stopSpeaking();
      if (active) return;
      active = record();
      active.then(() => deps.onState?.("recording"), (error) => { active = null; fail(error); });
    },
    /** Talk shortcut up: transcribe and hand the text to the engine. Resolves with the run, or null. */
    async stop(pointer?: Point): Promise<PilotRun | null> {
      const pending = active;
      active = null;
      if (!pending) return null;
      try {
        const blob = await (await pending).stop();
        if (blob.size < 1000) {
          deps.onState?.("idle");
          return null;
        }
        deps.onState?.("transcribing");
        const text = (await toText(blob)).trim();
        if (!text) {
          deps.onState?.("idle", "Didn't catch that.");
          return null;
        }
        const pilot = engine();
        if (!pilot) throw new Error("Pilot isn't available on this device.");
        deps.onState?.("running", text);
        const run = await pilot.run(text, pointer ? { pointer } : undefined);
        speakReply(runReplyText(run));
        deps.onState?.("idle");
        return run;
      } catch (error) {
        fail(error);
        return null;
      }
    },
  };
}

let shared: ReturnType<typeof createPushToTalk> | null = null;
function sharedPushToTalk() {
  shared ??= createPushToTalk();
  return shared;
}
export function startPushToTalk() {
  sharedPushToTalk().start();
}
export function stopPushToTalk(pointer?: Point) {
  return sharedPushToTalk().stop(pointer);
}

/**
 * Wire the desktop host's push-to-talk events (PilotHost.onPushToTalk) to a
 * recorder. Returns the unsubscribe function.
 */
export function bindPushToTalk(
  subscribe: (listener: (event: { phase: "down" | "up"; pointer?: Point }) => void) => () => void,
  talk: ReturnType<typeof createPushToTalk> = sharedPushToTalk(),
) {
  return subscribe((event) => {
    if (event.phase === "down") talk.start();
    else void talk.stop(event.pointer);
  });
}

/**
 * Continuous listening: is this transcript meant for HANNAH? Asks the decision
 * lane; anything but a confident yes counts as no.
 */
export async function isForMe(transcript: string, engine: PilotEngine | null = pilotEngine(), threshold = 0.5): Promise<boolean> {
  const text = transcript.trim();
  if (!text || !engine) return false;
  try {
    const [answer] = await engine.decide([{ kind: "for-me", transcript: text }]) as Array<DecisionAnswer | undefined>;
    return answer?.answer === true && answer.confidence >= threshold;
  } catch {
    return false;
  }
}

/** Continuous listening: run the transcript only when it's for HANNAH. */
export async function handleHeardSpeech(transcript: string, engine: PilotEngine | null = pilotEngine()) {
  if (!engine || !(await isForMe(transcript, engine))) return null;
  const run = await engine.run(transcript.trim());
  speakReply(runReplyText(run));
  return run;
}
