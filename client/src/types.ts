export type Emotion = "happy" | "sad" | "angry" | "neutral" | "surprised" | "thinking";

export type InferenceMode = "cloud" | "webllm" | "ollama" | "native" | "mobileclaw" | "desktop";

/** Voice language. "hi-Latn" is Hinglish (Hindi and English in Latin script); see services/voiceStyle.ts for how each engine handles it. */
export type SpeechLanguage = "en-US" | "hi-IN" | "mr-IN" | "hi-Latn";

export type ChatMessage = {
  role: "user" | "assistant" | "system";
  content: string;
  /** Stable id for content reporting and list keys. */
  id?: string;
  /** What the Studio produced for this reply: research (by id, in this device's history), files and generated pictures or clips (by id, in this device's files). */
  studio?: { researchId?: string; fileIds?: string[]; mediaIds?: string[] };
  /** Code HANNAH ran with run_code for this reply (services/CodeRunner.ts). The output is kept in memory for this session only. */
  codeRuns?: Array<{ id: string; language: "python" | "javascript"; code: string }>;
};
