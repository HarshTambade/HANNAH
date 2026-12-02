/**
 * Voice language and speaking style, as pure functions the engines share.
 *
 * Languages
 *   en-US, hi-IN, mr-IN  as before.
 *   hi-Latn              Hinglish: Hindi and English mixed, written in Latin
 *                        script ("kal meeting hai, remind me at 5"). The value
 *                        is the BCP 47 tag for Hindi in Latin script. No
 *                        recognizer or voice ships for it, so each engine gets
 *                        the closest thing that works:
 *                        - browser/device recognition: en-IN (Indian English
 *                          recognizers keep Hindi words in Latin script);
 *                        - Whisper: no fixed language (auto-detect) plus a
 *                          short Hinglish prompt, so it keeps Latin script
 *                          instead of switching to Devanagari or translating;
 *                        - device voices: en-IN first, then hi-IN, then any
 *                          English voice, preferring warm female voices;
 *                        - the Mithi server voice: its English voice (the
 *                          text is Latin script).
 *
 * Style
 *   speed    0.75–1.5 (1 = normal)
 *   emotion  calm, warm, cheerful, concerned, serious
 * Device voices have no emotion setting, so emotion is approximated with
 * pitch and pace. OpenAI's gpt-4o voices take a spoken instruction. Server
 * audio (OpenAI, Mithi) gets speed from the player's playback rate. Where an
 * engine can't do one of these, styleSupport says so and the UI shows it.
 */
import type { SpeechLanguage } from "../types";

export const SPEECH_LANGUAGES: ReadonlyArray<{ value: SpeechLanguage; label: string }> = [
  { value: "en-US", label: "English" },
  { value: "hi-IN", label: "हिन्दी" },
  { value: "hi-Latn", label: "Hinglish" },
  { value: "mr-IN", label: "मराठी" },
];

/** A stored value (localStorage, a synced account, an old backup) as a language; anything unknown is English. */
export function parseSpeechLanguage(value: unknown): SpeechLanguage {
  return SPEECH_LANGUAGES.some((option) => option.value === value) ? value as SpeechLanguage : "en-US";
}

export const SPEECH_LANGUAGE_KEY = "hannah.speechLanguage";
/** Sent when a setting changes; AccountSync and Backup use it for this key too. */
export const SETTINGS_EVENT = "hannah:settings";

/** The chosen speech language from this browser's storage (English when unset or unreadable). */
export function readSpeechLanguage(): SpeechLanguage {
  try {
    return parseSpeechLanguage(window.localStorage.getItem(SPEECH_LANGUAGE_KEY));
  } catch {
    return "en-US";
  }
}

/**
 * Stores the speech language and, when it changed, tells every open screen
 * (chat, Settings) so they all listen and speak in it. An unchanged value
 * sends nothing, so a screen that re-saves what it just read can't loop.
 */
export function saveSpeechLanguage(language: SpeechLanguage): void {
  try {
    if (window.localStorage.getItem(SPEECH_LANGUAGE_KEY) === language) return;
    window.localStorage.setItem(SPEECH_LANGUAGE_KEY, language);
  } catch {
    return; // kept for this page only
  }
  window.dispatchEvent(new Event(SETTINGS_EVENT));
}

/** The locale handed to the browser's or device's speech recognizer. */
export function recognitionLocale(language: SpeechLanguage): string {
  return language === "hi-Latn" ? "en-IN" : language;
}

/** The locale an utterance is spoken in on the device. */
export function synthesisLocale(language: SpeechLanguage): string {
  return language === "hi-Latn" ? "en-IN" : language;
}

/** What /api/voice/transcribe gets as ?language=: a 2-letter code, or "hinglish" (auto-detect with a Hinglish prompt). */
export function whisperLanguage(language: SpeechLanguage): string {
  return language === "hi-Latn" ? "hinglish" : language.split("-")[0];
}

/** The language the Mithi server voice (/api/tts) accepts for this choice. */
export function mithiLanguage(language: SpeechLanguage): "en-US" | "hi-IN" | "mr-IN" {
  return language === "hi-Latn" ? "en-US" : language;
}

/**
 * Locale prefixes to look for installed voices in, best first. Each group is
 * ranked on its own before the next is tried.
 */
export function voiceLocaleGroups(language: SpeechLanguage): string[][] {
  if (language === "hi-Latn") return [["en-in"], ["hi-in", "hi"], ["en"]];
  return [[language.split("-")[0].toLowerCase()]];
}

const VOICE_NAMES: Record<SpeechLanguage, string[]> = {
  "en-US": ["charvi", "zoe", "ava", "aria", "allison", "samantha", "victoria", "serena", "female", "woman"],
  "hi-IN": ["charvi", "lekha", "aditi", "neelam", "swara", "kalpana", "female", "woman"],
  "mr-IN": ["charvi", "aditi", "swara", "lekha", "female", "woman"],
  // Warm Indian female voices: Apple (Veena, Isha, Lekha), Microsoft (Neerja, Heera, Swara, Kalpana), Amazon (Aditi, Raveena).
  "hi-Latn": ["charvi", "neerja", "veena", "isha", "heera", "raveena", "aditi", "lekha", "swara", "kalpana", "female", "woman"],
};
const MALE_NAMES = /\b(male|david|fred|daniel|james|tom|alex|rishi|hemant|prabhat|madhur|ravi|aaron|arthur)\b/i;

export type VoiceLike = { name: string; lang?: string; language?: string; gender?: string };
const voiceLang = (voice: VoiceLike) => String(voice.lang ?? voice.language ?? "").toLowerCase().replace(/_/g, "-");
const female = (voice: VoiceLike) => voice.gender === "female" || /\b(female|woman)\b/i.test(voice.name);

function byNames<T extends VoiceLike>(voices: T[], language: SpeechLanguage) {
  for (const term of VOICE_NAMES[language]) {
    const match = voices.find((voice) => voice.name.toLowerCase().includes(term));
    if (match) return match;
  }
  return undefined;
}

/** Voices installed for this language (every locale group), for the voice picker. */
export function voicesForLanguage<T extends VoiceLike>(voices: T[], language: SpeechLanguage): T[] {
  const seen = new Set<T>();
  for (const group of voiceLocaleGroups(language)) {
    for (const voice of voices) if (group.some((prefix) => voiceLang(voice).startsWith(prefix))) seen.add(voice);
  }
  return [...seen];
}

/**
 * HANNAH's pick of an installed voice: the one the person chose by name, or
 * a warm female voice for the language by the name heuristics, group by group.
 */
export function pickVoice<T extends VoiceLike>(voices: T[], language: SpeechLanguage, chosenName = ""): T | undefined {
  const chosen = chosenName ? voices.find((voice) => voice.name === chosenName) : undefined;
  if (chosen) return chosen;
  for (const group of voiceLocaleGroups(language)) {
    const matching = voices.filter((voice) => group.some((prefix) => voiceLang(voice).startsWith(prefix)));
    if (!matching.length) continue;
    const soft = matching.filter((voice) => voice.gender !== "male" && !MALE_NAMES.test(voice.name));
    const pick = byNames(soft, language) ?? soft.find(female) ?? soft[0] ?? byNames(matching, language) ?? matching[0];
    if (pick) return pick;
  }
  return undefined;
}

// ---------------------------------------------------------------------------
// Style

export const VOICE_EMOTIONS = ["calm", "warm", "cheerful", "concerned", "serious"] as const;
export type VoiceEmotion = typeof VOICE_EMOTIONS[number];
export type VoiceStyle = { speed: number; emotion: VoiceEmotion };
export const DEFAULT_STYLE: VoiceStyle = { speed: 1, emotion: "warm" };
export const MIN_SPEED = 0.75;
export const MAX_SPEED = 1.5;

/** Speed within 0.75–1.5, in steps of 0.05; anything that isn't a number is 1. */
export function clampSpeed(value: unknown): number {
  const number = typeof value === "number" ? value : typeof value === "string" && value.trim() ? Number(value) : NaN;
  if (!Number.isFinite(number)) return 1;
  return Math.round(Math.min(MAX_SPEED, Math.max(MIN_SPEED, number)) * 20) / 20;
}

export function parseEmotion(value: unknown): VoiceEmotion {
  return VOICE_EMOTIONS.includes(value as VoiceEmotion) ? value as VoiceEmotion : DEFAULT_STYLE.emotion;
}

export function parseStyle(value: Partial<Record<keyof VoiceStyle, unknown>> | null | undefined): VoiceStyle {
  return { speed: clampSpeed(value?.speed), emotion: parseEmotion(value?.emotion) };
}

/** Pitch, pace and volume per emotion for device voices. "warm" is HANNAH's soft voice as it always was. */
const PROSODY: Record<VoiceEmotion, { pitch: number; rate: number; volume: number }> = {
  calm: { pitch: 1.1, rate: 0.8, volume: 0.82 },
  warm: { pitch: 1.18, rate: 0.84, volume: 0.86 },
  cheerful: { pitch: 1.28, rate: 0.92, volume: 0.92 },
  concerned: { pitch: 1.06, rate: 0.8, volume: 0.84 },
  serious: { pitch: 0.98, rate: 0.86, volume: 0.9 },
};

/** SpeechSynthesisUtterance / native plugin values: pitch 0–2, rate 0.1–2, volume 0–1. */
export function systemProsody(style: Partial<VoiceStyle> = {}) {
  const { speed, emotion } = parseStyle(style);
  const base = PROSODY[emotion];
  const round = (value: number) => Math.round(value * 1000) / 1000;
  return { pitch: round(Math.min(2, Math.max(0, base.pitch))), rate: round(Math.min(2, Math.max(0.1, base.rate * speed))), volume: base.volume };
}

/** Playback rate for server audio (OpenAI, Mithi). Mithi was always played a touch slow (0.96). */
export function playbackRate(engine: "openai" | "mithi", style: Partial<VoiceStyle> = {}) {
  const speed = clampSpeed(style.speed);
  return Math.round((engine === "mithi" ? 0.96 : 1) * speed * 1000) / 1000;
}

export type StyleEngine = "system" | "mithi" | "openai";
export type StyleSupport = { speed: boolean; emotion: boolean; note: string };

/**
 * What each engine can do with speed and emotion, for the Settings screen.
 * `openaiModel` is the server's TTS model: only gpt-4o voices take instructions.
 */
export function styleSupport(engine: StyleEngine, openaiModel = ""): StyleSupport {
  if (engine === "system") return { speed: true, emotion: true, note: "Device voices have no emotion setting; HANNAH approximates it with pitch and pace." };
  if (engine === "mithi") return { speed: true, emotion: false, note: "The Mithi voice has no emotion setting; speed is applied when the audio plays." };
  return openaiModel.startsWith("gpt-4o")
    ? { speed: true, emotion: true, note: `Emotion is sent to OpenAI (${openaiModel}) as a speaking instruction; speed is applied when the audio plays.` }
    : { speed: true, emotion: false, note: `${openaiModel || "This OpenAI model"} doesn't take speaking instructions, so emotion is unavailable; speed is applied when the audio plays.` };
}

/**
 * The line the AI gets about which language to answer in, for a speech language that implies one.
 * Only Hinglish does: someone who speaks Hinglish to HANNAH expects to hear it back. Everything else
 * leaves the reply language to what the person writes or says.
 */
export function replyLanguageHint(language: SpeechLanguage): string {
  return language === "hi-Latn"
    ? "Reply in Hinglish (Hindi and English mixed, written in Latin script) unless the user writes in another language."
    : "";
}

/** Personalization with the reply-language line added to its summary (the summary reaches the system prompt on every path). */
export function withReplyLanguage<T extends { summary: string; examples: Array<{ prompt: string; response: string }> }>(
  personalization: T | undefined, language: SpeechLanguage,
): T | { summary: string; examples: Array<{ prompt: string; response: string }> } | undefined {
  const hint = replyLanguageHint(language);
  if (!hint) return personalization;
  if (!personalization) return { summary: hint, examples: [] };
  return { ...personalization, summary: `${hint} ${personalization.summary}` };
}
