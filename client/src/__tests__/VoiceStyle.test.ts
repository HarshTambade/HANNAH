import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";

// Hinglish, voice choice and speaking style (services/voiceStyle.ts) and how the engines use them.
vi.mock("@capacitor/core", () => ({ Capacitor: { getPlatform: () => "web", isNativePlatform: () => false, isPluginAvailable: () => false }, registerPlugin: () => ({}) }));
vi.mock("@capgo/capacitor-speech-synthesis", () => ({ SpeechSynthesis: {} }));
vi.mock("@elizaos/capacitor-talkmode", () => ({ TalkMode: {} }));
vi.mock("../services/callPermissions", () => ({ requestCallMicrophonePermission: async () => true }));
vi.mock("../services/api", () => ({ apiFetch: vi.fn(async () => new Response("", { status: 503 })), apiUrl: (path: string) => path, getAccountHint: () => null, getApiAccessToken: () => "", getSessionGroqKey: () => "" }));
vi.mock("../services/AIService", () => ({ getNetworkStatus: async () => ({ connected: false }) }));

const style = await import("../services/voiceStyle");
const { speakInBrowser } = await import("../services/SpeechService");
const { VoiceService } = await import("../services/VoiceService");

afterEach(() => { vi.unstubAllGlobals(); });

// Voice lists like the ones browsers report.
const macVoices = [
  { name: "Rishi", lang: "en-IN" },
  { name: "Veena", lang: "en-IN" },
  { name: "Lekha", lang: "hi-IN" },
  { name: "Samantha", lang: "en-US" },
  { name: "Daniel", lang: "en-GB" },
];
const edgeVoices = [
  { name: "Microsoft Prabhat Online (Natural) - English (India)", lang: "en-IN" },
  { name: "Microsoft Neerja Online (Natural) - English (India)", lang: "en-IN" },
  { name: "Microsoft Swara Online (Natural) - Hindi (India)", lang: "hi-IN" },
  { name: "Microsoft Madhur Online (Natural) - Hindi (India)", lang: "hi-IN" },
];
const hindiOnly = [{ name: "Google हिन्दी", lang: "hi-IN" }, { name: "Google US English", lang: "en-US" }, { name: "Alex", lang: "en-US" }];

describe("languages", () => {
  it("Hinglish is its own choice, and every stored value still reads (old backups and synced settings included)", () => {
    expect(style.SPEECH_LANGUAGES.map((option) => option.value)).toEqual(["en-US", "hi-IN", "hi-Latn", "mr-IN"]);
    for (const value of ["en-US", "hi-IN", "mr-IN", "hi-Latn"]) expect(style.parseSpeechLanguage(value)).toBe(value);
    for (const value of [null, "", "fr-FR", "hinglish", 5, undefined]) expect(style.parseSpeechLanguage(value)).toBe("en-US");
  });

  it("maps each language to what each engine understands", () => {
    expect(style.recognitionLocale("hi-Latn")).toBe("en-IN");
    expect(style.recognitionLocale("hi-IN")).toBe("hi-IN");
    expect(style.synthesisLocale("hi-Latn")).toBe("en-IN");
    expect(style.whisperLanguage("hi-Latn")).toBe("hinglish");
    expect(style.whisperLanguage("en-US")).toBe("en");
    expect(style.whisperLanguage("mr-IN")).toBe("mr");
    expect(style.mithiLanguage("hi-Latn")).toBe("en-US");
    expect(style.mithiLanguage("hi-IN")).toBe("hi-IN");
  });

  it("browser recognition listens as Indian English for Hinglish", async () => {
    const started: string[] = [];
    class Recognition {
      lang = ""; continuous = false; interimResults = false;
      onresult = null; onerror = null; onend = null;
      start() { started.push(this.lang); }
      stop() { /* ended */ }
    }
    vi.stubGlobal("window", { webkitSpeechRecognition: Recognition, setTimeout, clearTimeout });
    const stop = await VoiceService.startSession("hi-Latn", () => undefined);
    await stop();
    expect(started).toEqual(["en-IN"]);
  });
});

describe("voice ranking", () => {
  it("Hinglish picks a warm Indian English voice, never a male one", () => {
    expect(style.pickVoice(macVoices, "hi-Latn")?.name).toBe("Veena");
    expect(style.pickVoice(edgeVoices, "hi-Latn")?.name).toContain("Neerja");
  });

  it("Hinglish falls back to a Hindi voice, then any English one", () => {
    expect(style.pickVoice(hindiOnly, "hi-Latn")?.name).toBe("Google हिन्दी");
    expect(style.pickVoice([{ name: "Alex", lang: "en-US" }, { name: "Samantha", lang: "en_US" }], "hi-Latn")?.name).toBe("Samantha");
    expect(style.pickVoice([{ name: "Thomas", lang: "fr-FR" }], "hi-Latn")).toBeUndefined();
  });

  it("other languages keep their own heuristics, and a chosen voice wins", () => {
    expect(style.pickVoice(macVoices, "en-US")?.name).toBe("Samantha");
    expect(style.pickVoice(macVoices, "hi-IN")?.name).toBe("Lekha");
    expect(style.pickVoice(edgeVoices, "hi-IN")?.name).toContain("Swara");
    expect(style.pickVoice(macVoices, "hi-Latn", "Rishi")?.name).toBe("Rishi");
    // Native voices report gender and `language` instead of `lang`.
    expect(style.pickVoice([{ name: "en-in-x-ene", language: "en-IN", gender: "male" }, { name: "en-in-x-ena", language: "en-IN", gender: "female" }], "hi-Latn")?.name).toBe("en-in-x-ena");
  });

  it("the picker lists Indian English, Hindi and other English voices for Hinglish", () => {
    expect(style.voicesForLanguage(macVoices, "hi-Latn").map((voice) => voice.name)).toEqual(["Rishi", "Veena", "Lekha", "Samantha", "Daniel"]);
    expect(style.voicesForLanguage(macVoices, "hi-IN").map((voice) => voice.name)).toEqual(["Lekha"]);
  });
});

describe("speaking style", () => {
  it("clamps speed to 0.75-1.5 in steps of 0.05 and falls back to normal", () => {
    expect(style.clampSpeed(0.2)).toBe(0.75);
    expect(style.clampSpeed(3)).toBe(1.5);
    expect(style.clampSpeed(1.234)).toBe(1.25);
    expect(style.clampSpeed("1.1")).toBe(1.1);
    for (const bad of [Number.NaN, Infinity, "fast", null, undefined, ""]) expect(style.clampSpeed(bad)).toBe(1);
    expect(style.parseStyle({ speed: 9, emotion: "furious" })).toEqual({ speed: 1.5, emotion: "warm" });
  });

  it("maps emotion and speed to device pitch and rate; warm at normal speed is HANNAH's usual voice", () => {
    expect(style.systemProsody()).toEqual({ pitch: 1.18, rate: 0.84, volume: 0.86 });
    const cheerful = style.systemProsody({ emotion: "cheerful" });
    const serious = style.systemProsody({ emotion: "serious" });
    expect(cheerful.pitch).toBeGreaterThan(serious.pitch);
    expect(style.systemProsody({ speed: 1.5 }).rate).toBeCloseTo(1.26);
    expect(style.systemProsody({ speed: 0.75, emotion: "calm" }).rate).toBeCloseTo(0.6);
    for (const emotion of style.VOICE_EMOTIONS) {
      for (const speed of [0, 0.75, 1, 1.5, 100]) {
        const prosody = style.systemProsody({ emotion, speed });
        expect(prosody.pitch).toBeGreaterThanOrEqual(0);
        expect(prosody.pitch).toBeLessThanOrEqual(2);
        expect(prosody.rate).toBeGreaterThanOrEqual(0.1);
        expect(prosody.rate).toBeLessThanOrEqual(2);
      }
    }
    expect(style.playbackRate("mithi")).toBe(0.96);
    expect(style.playbackRate("openai", { speed: 1.25 })).toBe(1.25);
  });

  it("says which engines can't do emotion instead of offering a dead control", () => {
    expect(style.styleSupport("system")).toMatchObject({ speed: true, emotion: true });
    expect(style.styleSupport("mithi")).toMatchObject({ speed: true, emotion: false });
    expect(style.styleSupport("openai", "gpt-4o-mini-tts")).toMatchObject({ speed: true, emotion: true });
    const tts1 = style.styleSupport("openai", "tts-1");
    expect(tts1.emotion).toBe(false);
    expect(tts1.note).toContain("unavailable");
  });

  it("a Hinglish utterance in the browser uses en-IN, the warm voice and the style's prosody", async () => {
    const utterances: Array<{ lang: string; voice?: { name: string }; pitch: number; rate: number; onend?: () => void }> = [];
    class Utterance {
      text: string; voice?: { name: string }; lang = ""; pitch = 1; rate = 1; volume = 1;
      onend?: () => void; onerror?: () => void;
      constructor(text: string) { this.text = text; }
    }
    vi.stubGlobal("SpeechSynthesisUtterance", Utterance);
    vi.stubGlobal("window", { speechSynthesis: { getVoices: () => macVoices, cancel: () => undefined, speak: (utterance: Utterance) => { utterances.push(utterance); setTimeout(() => utterance.onend?.(), 1); } } });
    await expect(speakInBrowser("Kal meeting hai, yaad rakhna.", "hi-Latn", "", { style: { speed: 1.25, emotion: "concerned" } })).resolves.toBe("Veena");
    expect(utterances[0]).toMatchObject({ lang: "en-IN", pitch: 1.06, rate: 1 });
  });
});

describe("voice goes through the same authorization as typed text", () => {
  // A structural check on the components (rendering ChatUI needs the whole app):
  // a final transcript is handed to the same submit function typed text uses,
  // which screens the prompt and runs the same agent turn with its tool gate.
  const read = (name: string) => readFileSync(fileURLToPath(new URL(`../components/${name}`, import.meta.url)), "utf8");

  it("ChatUI sends a voice transcript through submitMessage, the typed-text path", () => {
    const chat = read("ChatUI.tsx");
    const voiceStart = chat.indexOf("VoiceIn.startSession(");
    expect(voiceStart).toBeGreaterThan(0);
    const voiceHandler = chat.slice(voiceStart, chat.indexOf("setIsListening(true);", voiceStart));
    expect(voiceHandler).toContain("await submitMessage(undefined, transcript, shouldSpeakReply)");
    // No direct model, agent or tool call from the voice handler.
    expect(voiceHandler).not.toMatch(/runAgentTurn|runTeamTask|runDesktopAgentTurn|apiFetch|executeTool|runTool/);
    const submit = chat.slice(chat.indexOf("const submitMessage = async"), chat.indexOf("let spokenReply"));
    expect(submit).toContain("const content = (resend?.content ?? transcript ?? input).trim();");
    expect(submit).toContain("screenIncomingPrompt(content)");
  });

  it("a teammate call sends what was heard with the same conversationSend as typing", () => {
    const teammate = read("TeammateChat.tsx");
    const call = teammate.slice(teammate.indexOf("startTeammateCall("), teammate.indexOf("onState:"));
    expect(call).toContain("workforce.conversationSend(bot.id, { content })");
    expect(teammate).toMatch(/const send = async[\s\S]*?workforce\.conversationSend\(bot\.id,/);
  });
});

describe("the speech language is one setting across open screens", () => {
  it("saving a new language tells every screen once; saving the same value again sends nothing", () => {
    const store = new Map<string, string>();
    const target = new EventTarget();
    vi.stubGlobal("window", Object.assign(target, { localStorage: { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); } } }));
    const events: string[] = [];
    const listener = (event: Event) => events.push(event.type);
    target.addEventListener(style.SETTINGS_EVENT, listener);
    try {
      expect(style.readSpeechLanguage()).toBe("en-US");
      style.saveSpeechLanguage("hi-Latn");
      expect(store.get(style.SPEECH_LANGUAGE_KEY)).toBe("hi-Latn");
      expect(style.readSpeechLanguage()).toBe("hi-Latn");
      expect(events).toEqual(["hannah:settings"]);
      style.saveSpeechLanguage("hi-Latn");
      expect(events).toHaveLength(1);
    } finally {
      target.removeEventListener(style.SETTINGS_EVENT, listener);
    }
  });

  it("chat and Settings both re-read the language when a setting changes", () => {
    const read = (name: string) => readFileSync(fileURLToPath(new URL(`../components/${name}`, import.meta.url)), "utf8");
    for (const file of ["ChatUI.tsx", "VoiceSettingsPanel.tsx"]) {
      const source = read(file);
      expect(source, file).toContain("window.addEventListener(SETTINGS_EVENT, reread)");
      expect(source, file).toContain("saveSpeechLanguage(");
      expect(source, file).not.toContain('localStorage.setItem("hannah.speechLanguage"');
    }
  });
});

describe("the reply language", () => {
  it("asks for Hinglish answers only in Hinglish mode, on top of the observed style", async () => {
    const { replyLanguageHint, withReplyLanguage } = await import("../services/voiceStyle");
    expect(replyLanguageHint("hi-Latn")).toMatch(/^Reply in Hinglish/);
    for (const language of ["en-US", "hi-IN", "mr-IN"] as const) expect(replyLanguageHint(language)).toBe("");
    expect(withReplyLanguage(undefined, "en-US")).toBeUndefined();
    expect(withReplyLanguage(undefined, "hi-Latn")).toEqual({ summary: replyLanguageHint("hi-Latn"), examples: [] });
    const observed = { summary: "Observed preferences: prefers concise answers.", examples: [{ prompt: "hi", response: "hello" }] };
    const combined = withReplyLanguage(observed, "hi-Latn")!;
    expect(combined.summary).toBe(`${replyLanguageHint("hi-Latn")} ${observed.summary}`);
    expect(combined.examples).toBe(observed.examples);
    expect(combined.summary.length, "the server keeps the first 500 characters").toBeLessThan(500);
  });
});
