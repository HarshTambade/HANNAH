/**
 * The two Live providers, as message codecs over one WebSocket each. Both use
 * a WebSocket (not WebRTC) so LiveSession is the same for both and tests can
 * drive it with a fake socket; the server already fixed the session (model,
 * instructions, tools) when it minted the token.
 *
 *   OpenAI Realtime  wss://api.openai.com/v1/realtime?model=…, the ephemeral
 *                    key as the `openai-insecure-api-key.<ek>` subprotocol
 *                    (browsers can't set headers on a WebSocket); PCM16 at
 *                    24 kHz; frames as input_image items (the oldest deleted
 *                    so the context doesn't fill up).
 *   Gemini Live      BidiGenerateContentConstrained?access_token=<token>, then
 *                    the locked `setup`; PCM16 at 16 kHz; frames as realtime
 *                    video (at most 1 fps).
 */

export type LiveGrant = {
  provider: "openai" | "gemini";
  model: string;
  url: string;
  expiresAt: number;
  audioRate: number;
  clientSecret?: string;
  token?: string;
  setup?: Record<string, unknown>;
};

export type LiveEvent =
  | { type: "ready" }
  | { type: "tool-call"; callId: string; name: string; args: Record<string, unknown> }
  | { type: "transcript-in"; text: string; final: boolean }
  | { type: "transcript-out"; text: string }
  | { type: "activity"; speaking: boolean }
  | { type: "turn-complete" }
  | { type: "error"; message: string }
  | { type: "go-away" };

export type FrameImage = { base64: string; mediaType: string };

export interface LiveCodec {
  url(): string;
  protocols(): string[];
  /** Messages to send when the socket opens. */
  open(): string[];
  /** True once audio and frames may flow. */
  ready(): boolean;
  audio(pcm16Base64: string): string[];
  frame(image: FrameImage): string[];
  toolResult(callId: string, name: string, result: unknown): string[];
  text(text: string): string[];
  decode(data: string): LiveEvent[];
}

function parse(data: string): Record<string, unknown> | null {
  try {
    const value = JSON.parse(data) as unknown;
    return value && typeof value === "object" ? value as Record<string, unknown> : null;
  } catch {
    return null;
  }
}

const record = (value: unknown) => (value && typeof value === "object" ? value as Record<string, unknown> : {});

function parseArgs(raw: unknown): Record<string, unknown> {
  if (raw && typeof raw === "object") return raw as Record<string, unknown>;
  if (typeof raw !== "string" || !raw.trim()) return {};
  try {
    return record(JSON.parse(raw));
  } catch {
    return { _raw: raw };
  }
}

export function openaiCodec(grant: LiveGrant, keepImages = 2): LiveCodec {
  const images: string[] = [];
  let sequence = 0;
  const send = (payload: unknown) => JSON.stringify(payload);
  return {
    url: () => grant.url,
    protocols: () => ["realtime", `openai-insecure-api-key.${grant.clientSecret ?? ""}`],
    open: () => [],
    ready: () => true,
    audio: (data) => [send({ type: "input_audio_buffer.append", audio: data })],
    frame: (image) => {
      sequence += 1;
      const id = `img_${String(sequence).padStart(6, "0")}`;
      const out = [send({ type: "conversation.item.create", item: { id, type: "message", role: "user", content: [{ type: "input_image", image_url: `data:${image.mediaType};base64,${image.base64}` }] } })];
      images.push(id);
      while (images.length > keepImages) out.push(send({ type: "conversation.item.delete", item_id: images.shift() }));
      return out;
    },
    toolResult: (callId, _name, result) => [
      send({ type: "conversation.item.create", item: { type: "function_call_output", call_id: callId, output: JSON.stringify(result) } }),
      send({ type: "response.create" }),
    ],
    text: (text) => [
      send({ type: "conversation.item.create", item: { type: "message", role: "user", content: [{ type: "input_text", text }] } }),
      send({ type: "response.create" }),
    ],
    decode: (data) => {
      const event = parse(data);
      if (!event) return [];
      const type = String(event.type ?? "");
      switch (type) {
        case "session.created":
          return [{ type: "ready" }];
        case "response.output_item.done": {
          const item = record(event.item);
          if (item.type !== "function_call" || item.status !== "completed") return [];
          return [{ type: "tool-call", callId: String(item.call_id ?? ""), name: String(item.name ?? ""), args: parseArgs(item.arguments) }];
        }
        case "response.output_text.delta":
        case "response.output_audio_transcript.delta":
          return [{ type: "transcript-out", text: String(event.delta ?? "") }];
        case "conversation.item.input_audio_transcription.completed":
          return [{ type: "transcript-in", text: String(event.transcript ?? ""), final: true }];
        case "input_audio_buffer.speech_started":
          return [{ type: "activity", speaking: true }];
        case "input_audio_buffer.speech_stopped":
          return [{ type: "activity", speaking: false }];
        case "response.done":
          return [{ type: "turn-complete" }];
        case "error": {
          const error = record(event.error);
          return [{ type: "error", message: String(error.message ?? error.code ?? "OpenAI reported an error.") }];
        }
        default:
          return [];
      }
    },
  };
}

export function geminiCodec(grant: LiveGrant): LiveCodec {
  let setupDone = false;
  const send = (payload: unknown) => JSON.stringify(payload);
  return {
    url: () => `${grant.url}?access_token=${encodeURIComponent(grant.token ?? "")}`,
    protocols: () => [],
    open: () => [send({ setup: grant.setup ?? { model: `models/${grant.model}` } })],
    ready: () => setupDone,
    audio: (data) => [send({ realtimeInput: { audio: { mimeType: `audio/pcm;rate=${grant.audioRate}`, data } } })],
    frame: (image) => [send({ realtimeInput: { video: { mimeType: image.mediaType, data: image.base64 } } })],
    toolResult: (callId, name, result) => [send({ toolResponse: { functionResponses: [{ id: callId, name, response: record(result) }] } })],
    text: (text) => [send({ realtimeInput: { text } })],
    decode: (data) => {
      const message = parse(data);
      if (!message) return [];
      const out: LiveEvent[] = [];
      if ("setupComplete" in message) {
        setupDone = true;
        out.push({ type: "ready" });
      }
      if (message.error) {
        const error = record(message.error);
        out.push({ type: "error", message: String(error.message ?? error.status ?? "Gemini reported an error.") });
      }
      if (message.goAway) out.push({ type: "go-away" });
      for (const call of (record(message.toolCall).functionCalls as unknown[] | undefined) ?? []) {
        const fc = record(call);
        out.push({ type: "tool-call", callId: String(fc.id ?? ""), name: String(fc.name ?? ""), args: parseArgs(fc.args) });
      }
      const activity = record(message.voiceActivity);
      if (activity.type) out.push({ type: "activity", speaking: activity.type === "ACTIVITY_START" });
      const content = record(message.serverContent);
      const heard = record(content.inputTranscription);
      if (typeof heard.text === "string" && heard.text) out.push({ type: "transcript-in", text: heard.text, final: Boolean(heard.finished) });
      for (const part of (record(content.modelTurn).parts as unknown[] | undefined) ?? []) {
        const p = record(part);
        if (typeof p.text === "string" && p.text && !p.thought) out.push({ type: "transcript-out", text: p.text });
      }
      if (content.turnComplete) out.push({ type: "turn-complete" });
      return out;
    },
  };
}

export function codecFor(grant: LiveGrant): LiveCodec {
  return grant.provider === "gemini" ? geminiCodec(grant) : openaiCodec(grant);
}
