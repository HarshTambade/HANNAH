import { beforeEach, describe, expect, it, vi } from "vitest";
import type { DecisionAnswer, PilotEngine, PilotRun } from "../services/pilot/protocol";

const apiFetch = vi.fn();
vi.mock("../services/api", () => ({ apiFetch: (...args: unknown[]) => apiFetch(...args), apiUrl: (path: string) => `https://hannah.test${path}` }));

const voice = await import("../services/pilot/voice");
const { validateLoopbackUrl, validateSttLanguage, whisperEndpoint, transcribe, readPilotVoiceSettings, savePilotVoiceSettings, voiceStaysOnDevice, createPushToTalk, isForMe, runReplyText, PILOT_VOICE_KEYS } = voice;

function memoryStorage() {
  const store = new Map<string, string>();
  return { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); }, removeItem: (key: string) => { store.delete(key); }, clear: () => store.clear() };
}

function fakeRun(partial: Partial<PilotRun> = {}): PilotRun {
  return { id: "r1", request: "", mode: "background", state: "done", startedAt: 0, finishedAt: 1, steps: [], summary: null, error: null, sharing: null, ...partial };
}

function fakeEngine(overrides: Partial<PilotEngine> = {}): PilotEngine {
  return {
    run: vi.fn(async (text: string) => fakeRun({ request: text, summary: "Done." })),
    act: vi.fn(async () => fakeRun()),
    decide: vi.fn(async () => [] as DecisionAnswer[]),
    stop: vi.fn(), mode: () => "background", setMode: vi.fn(), current: () => null, runs: () => [], timings: () => [], subscribe: () => () => undefined,
    ...overrides,
  };
}

beforeEach(() => {
  vi.stubGlobal("localStorage", memoryStorage());
});

describe("local Whisper loopback URL", () => {
  it.each(["http://127.0.0.1:8178/v1", "http://127.0.0.1/v1/", "http://[::1]:9000", "https://127.0.0.1:8443/v1"])("accepts %s", (url) => {
    expect(validateLoopbackUrl(url).ok).toBe(true);
  });

  it.each([
    "http://localhost:8178/v1",
    "http://127.0.0.2:8178/v1", // only the two literal loopback addresses, not all of 127/8
    "http://127.1:8178/v1", // the URL parser would turn this into 127.0.0.1
    "http://2130706433/v1",
    "http://[0:0:0:0:0:0:0:1]/v1",
    "https://api.example.com/v1",
    "http://user:pass@127.0.0.1:8178/v1",
    "http://127.0.0.1@evil.example/v1",
    "http://127.0.0.1:8178/v1?x=1",
    "ftp://127.0.0.1/v1",
    "http://127.0.0.1:99999/v1",
    "",
  ])("rejects %s", (url) => {
    expect(validateLoopbackUrl(url).ok).toBe(false);
  });

  it("normalizes and builds the OpenAI-compatible endpoint", () => {
    expect(validateLoopbackUrl("http://127.0.0.1:8178/v1/")).toEqual({ ok: true, url: "http://127.0.0.1:8178/v1" });
    expect(whisperEndpoint("http://127.0.0.1:8178/v1")).toBe("http://127.0.0.1:8178/v1/audio/transcriptions");
    expect(whisperEndpoint("http://127.0.0.1:8178")).toBe("http://127.0.0.1:8178/v1/audio/transcriptions");
    expect(whisperEndpoint("http://[::1]:8178/v1/audio/transcriptions")).toBe("http://[::1]:8178/v1/audio/transcriptions");
  });
});

describe("stt_language", () => {
  it("accepts ISO 639-1 codes and empty/auto", () => {
    expect(validateSttLanguage("en")).toBe("en");
    expect(validateSttLanguage(" HI ")).toBe("hi");
    expect(validateSttLanguage("")).toBe("");
    expect(validateSttLanguage("auto")).toBe("");
    expect(validateSttLanguage(undefined)).toBe("");
  });
  it("rejects anything else", () => {
    for (const value of ["eng", "en-US", "xx", "e", "../", 12]) expect(validateSttLanguage(value)).toBeNull();
  });
  it("refuses to save an invalid language or URL", () => {
    expect(() => savePilotVoiceSettings({ language: "english" })).toThrow(/two-letter/);
    expect(() => savePilotVoiceSettings({ whisperUrl: "http://localhost:8178/v1" })).toThrow();
    expect(savePilotVoiceSettings({ language: "mr", whisperUrl: "http://[::1]:8178/v1" })).toMatchObject({ language: "mr", whisperUrl: "http://[::1]:8178/v1" });
  });
});

describe("settings", () => {
  it("defaults: HANNAH server STT, spoken replies off, OpenAI Live", () => {
    expect(readPilotVoiceSettings()).toEqual({ stt: "hannah", whisperUrl: "http://127.0.0.1:8178/v1", language: "", speakReplies: false, liveProvider: "openai" });
    expect(voiceStaysOnDevice()).toBe(false);
  });
  it("speak replies only when the key is exactly \"true\"; a tampered Whisper URL falls back to the default", () => {
    localStorage.setItem(PILOT_VOICE_KEYS.speakReplies, "yes");
    localStorage.setItem(PILOT_VOICE_KEYS.whisperUrl, "https://evil.example/v1");
    expect(readPilotVoiceSettings().speakReplies).toBe(false);
    expect(readPilotVoiceSettings().whisperUrl).toBe("http://127.0.0.1:8178/v1");
    localStorage.setItem(PILOT_VOICE_KEYS.speakReplies, "true");
    localStorage.setItem(PILOT_VOICE_KEYS.stt, "local-whisper");
    expect(readPilotVoiceSettings().speakReplies).toBe(true);
    expect(voiceStaysOnDevice()).toBe(true);
  });
});

describe("transcribe", () => {
  const blob = new Blob([new Uint8Array(2000)], { type: "audio/webm" });

  it("local Whisper: loopback only, redirect: error, no credentials, no Authorization", async () => {
    const fetchImpl = vi.fn(async (..._args: Parameters<typeof fetch>) => new Response(JSON.stringify({ text: " open notepad " }), { status: 200 }));
    const text = await transcribe(blob, { settings: { stt: "local-whisper", whisperUrl: "http://127.0.0.1:8178/v1", language: "en", speakReplies: false, liveProvider: "openai" }, fetchImpl });
    expect(text).toBe("open notepad");
    const [url, init] = fetchImpl.mock.calls[0];
    expect(url).toBe("http://127.0.0.1:8178/v1/audio/transcriptions");
    expect(init?.redirect).toBe("error");
    expect(init?.credentials).toBe("omit");
    expect(init?.headers).toBeUndefined();
    const form = init?.body as FormData;
    expect(form.get("language")).toBe("en");
    expect(form.get("file")).toBeInstanceOf(Blob);
    expect(apiFetch).not.toHaveBeenCalled();
  });

  it("local Whisper refuses a non-loopback URL before any request", async () => {
    const fetchImpl = vi.fn();
    await expect(transcribe(blob, { settings: { stt: "local-whisper", whisperUrl: "http://localhost:8178/v1", language: "", speakReplies: false, liveProvider: "openai" }, fetchImpl })).rejects.toThrow(/127\.0\.0\.1/);
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("HANNAH server: the existing /api/voice/transcribe route with the language", async () => {
    apiFetch.mockResolvedValueOnce(new Response(JSON.stringify({ text: "scroll down" }), { status: 200 }));
    const text = await transcribe(blob, { settings: { stt: "hannah", whisperUrl: "", language: "hi", speakReplies: false, liveProvider: "openai" } });
    expect(text).toBe("scroll down");
    expect(apiFetch.mock.calls[0][0]).toBe("https://hannah.test/api/voice/transcribe?language=hi");
    expect((apiFetch.mock.calls[0][1] as RequestInit).headers).toEqual({ "Content-Type": "audio/webm" });
  });

  it("refuses an invalid language", async () => {
    await expect(transcribe(blob, { settings: { stt: "hannah", whisperUrl: "", language: "english", speakReplies: false, liveProvider: "openai" } })).rejects.toThrow(/language/);
  });
});

describe("push to talk", () => {
  it("records while held, transcribes on release and runs with the pointer", async () => {
    const engine = fakeEngine();
    const stop = vi.fn(async () => new Blob([new Uint8Array(5000)], { type: "audio/webm" }));
    const talk = createPushToTalk({ engine: () => engine, record: async () => ({ stop }), transcribe: async () => "click send" });
    talk.start();
    expect(talk.recording()).toBe(true);
    const run = await talk.stop({ x: 10, y: 20 });
    expect(stop).toHaveBeenCalled();
    expect(engine.run).toHaveBeenCalledWith("click send", { pointer: { x: 10, y: 20 } });
    expect(run?.summary).toBe("Done.");
  });

  it("does nothing for an empty clip or silence", async () => {
    const engine = fakeEngine();
    const talk = createPushToTalk({ engine: () => engine, record: async () => ({ stop: async () => new Blob([new Uint8Array(10)]) }), transcribe: async () => "x" });
    talk.start();
    expect(await talk.stop()).toBeNull();
    expect(engine.run).not.toHaveBeenCalled();
  });

  it("reply text: say lines, then the summary", () => {
    expect(runReplyText(fakeRun({ steps: [{ line: "say \"hi\"", outcome: "said", detail: "Hi there.", at: 0 }], summary: "Opened it." }))).toBe("Hi there. Opened it.");
  });
});

describe("is this for me", () => {
  it("asks the decision lane with kind for-me and needs a confident yes", async () => {
    const decide = vi.fn(async () => [{ kind: "for-me", answer: true, confidence: 0.9, via: "model" }] as DecisionAnswer[]);
    const engine = fakeEngine({ decide });
    expect(await isForMe("hannah open mail", engine)).toBe(true);
    expect(decide).toHaveBeenCalledWith([{ kind: "for-me", transcript: "hannah open mail" }]);
    decide.mockResolvedValueOnce([{ kind: "for-me", answer: true, confidence: 0.2, via: "heuristic" }]);
    expect(await isForMe("and then she said", engine)).toBe(false);
    expect(await isForMe("  ", engine)).toBe(false);
  });
});
