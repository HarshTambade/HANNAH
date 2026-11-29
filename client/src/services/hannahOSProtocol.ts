/**
 * The HANNAH OS Intelligence Service protocol, as the desktop app speaks it.
 *
 * JSON lines over the per-user Unix socket ($XDG_RUNTIME_DIR/hannah/intelligence.sock,
 * hannah-os/platform/hannah_os/rpc.py): one request per line, {"id", "method", "params"},
 * answered by {"id", "result"} or {"id", "error": {"code", "message", "data"?}}. A line
 * is at most 1 MiB.
 *
 * Pure: no Node, Electron or DOM APIs, so the Electron main process
 * (electron-hannah-os-client.ts, which copies this file next to it when the app is
 * packaged), the web app (services/HannahOS.ts) and the tests share one copy of the
 * method allowlist and the parameter checks.
 */

/** hannah_os/api.py INTELLIGENCE_METHODS: the only methods the app may call. */
export const INTELLIGENCE_METHOD_NAMES = [
  "intelligence.hello",
  "intelligence.ask",
  "intelligence.approve",
  "intelligence.cancel",
  "intelligence.plans",
  "system.summary",
  "devices.list",
  "apps.list",
  "memory.list",
  "memory.remember",
  "memory.forget",
  "memory.export",
  "models.recommend",
] as const;

export type IntelligenceMethod = (typeof INTELLIGENCE_METHOD_NAMES)[number];

/** hannah_os/rpc.py MAX_LINE. */
export const MAX_LINE_BYTES = 1 << 20;

/** hannah_os/api.py ERROR_CODES, plus the app's own for a missing or silent service. */
export const ERROR_CODES = [
  "bad-request", "unknown-method", "unknown-action", "invalid-params", "unavailable", "not-authorized",
  "needs-confirmation", "refused", "failed", "not-verified", "internal",
  // Raised on this side, never by the service.
  "not-connected", "timeout", "too-large",
] as const;

export type RpcErrorBody = { code: string; message: string; data?: unknown };
export type RpcAnswer = { id: number; result: unknown } | { id: number | null; error: RpcErrorBody };

/**
 * How long one call may take. Approving waits for the person at the system's
 * password dialog (polkit gives them five minutes) and then for the steps to
 * run and be checked; asking may wait for a local model.
 */
export const METHOD_TIMEOUT_MS: Record<IntelligenceMethod, number> = {
  "intelligence.hello": 10_000,
  "intelligence.ask": 180_000,
  "intelligence.approve": 330_000,
  "intelligence.cancel": 15_000,
  "intelligence.plans": 15_000,
  "system.summary": 20_000,
  "devices.list": 30_000,
  "apps.list": 30_000,
  "memory.list": 15_000,
  "memory.remember": 15_000,
  "memory.forget": 15_000,
  "memory.export": 30_000,
  "models.recommend": 30_000,
};

/** Methods that hold the service for minutes; they get a connection of their own so other calls aren't queued behind them. */
export const LONG_METHODS: ReadonlySet<IntelligenceMethod> = new Set(["intelligence.approve", "intelligence.ask"]);

export function isIntelligenceMethod(value: unknown): value is IntelligenceMethod {
  return typeof value === "string" && (INTELLIGENCE_METHOD_NAMES as readonly string[]).includes(value);
}

type Field =
  | { type: "string"; max: number; min?: number; pattern?: RegExp; optional?: boolean }
  | { type: "steps"; optional?: boolean }
  | { type: "id"; optional?: boolean }
  | { type: "count"; max: number; optional?: boolean };

const WORKSPACE: Field = { type: "string", max: 64, min: 1, pattern: /^[A-Za-z0-9][A-Za-z0-9._-]*$/, optional: true };
const PLAN_ID: Field = { type: "string", max: 64, min: 1, pattern: /^[A-Za-z0-9_-]+$/ };
const MAX_TEXT = 4000;
const MAX_STEPS = 200;

/** The parameters each method takes. Nothing else is passed through. */
const PARAMS: Record<IntelligenceMethod, Record<string, Field>> = {
  "intelligence.hello": {},
  "intelligence.ask": { text: { type: "string", max: MAX_TEXT, min: 1 }, workspace: WORKSPACE },
  "intelligence.approve": { plan_id: PLAN_ID, plan_hash: { type: "string", max: 64, min: 64, pattern: /^[0-9a-f]{64}$/ }, steps: { type: "steps", optional: true } },
  "intelligence.cancel": { plan_id: PLAN_ID },
  "intelligence.plans": { limit: { type: "count", max: 100, optional: true } },
  "system.summary": {},
  "devices.list": {},
  "apps.list": {},
  "memory.list": { workspace: WORKSPACE },
  "memory.remember": { text: { type: "string", max: MAX_TEXT, min: 1 }, kind: { type: "string", max: 32, min: 1, pattern: /^[a-z][a-z-]*$/ }, workspace: WORKSPACE },
  "memory.forget": { id: { type: "id" } },
  "memory.export": {},
  "models.recommend": {},
};

export type Validation = { ok: true; params: Record<string, unknown> } | { ok: false; message: string };

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

/** Check a call before it leaves the app: a known method, known parameter names, the right types and sizes. */
export function validateCall(method: unknown, params: unknown): Validation {
  if (!isIntelligenceMethod(method)) return { ok: false, message: `${typeof method === "string" ? JSON.stringify(method.slice(0, 64)) : "That"} isn't a HANNAH OS method the app may call.` };
  const given = params === undefined || params === null ? {} : params;
  if (!isPlainObject(given)) return { ok: false, message: "The parameters must be an object." };
  const schema = PARAMS[method];
  const out: Record<string, unknown> = {};
  for (const key of Object.keys(given)) {
    if (!(key in schema)) return { ok: false, message: `${method} doesn't take "${key.slice(0, 40)}".` };
  }
  for (const [key, field] of Object.entries(schema)) {
    const value = given[key];
    if (value === undefined || value === null) {
      if (field.optional) continue;
      return { ok: false, message: `${method} needs "${key}".` };
    }
    if (field.type === "string") {
      if (typeof value !== "string") return { ok: false, message: `"${key}" must be text.` };
      const trimmed = value.trim();
      if (trimmed.length < (field.min ?? 0)) return { ok: false, message: `"${key}" is empty.` };
      if (trimmed.length > field.max) return { ok: false, message: `"${key}" is longer than ${field.max} characters.` };
      if (field.pattern && !field.pattern.test(trimmed)) return { ok: false, message: `"${key}" isn't in the expected form.` };
      out[key] = trimmed;
    } else if (field.type === "steps") {
      if (!Array.isArray(value) || value.length > MAX_STEPS || !value.every((item) => Number.isInteger(item) && item >= 0 && item < MAX_STEPS)) {
        return { ok: false, message: `"${key}" must be a list of step numbers.` };
      }
      out[key] = [...new Set(value as number[])];
    } else if (field.type === "count") {
      if (!Number.isInteger(value) || (value as number) < 1 || (value as number) > field.max) return { ok: false, message: `"${key}" must be a whole number from 1 to ${field.max}.` };
      out[key] = value;
    } else {
      const ok = (typeof value === "string" && value.length > 0 && value.length <= 128) || (Number.isSafeInteger(value) && (value as number) >= 0);
      if (!ok) return { ok: false, message: `"${key}" must be a memory id.` };
      out[key] = value;
    }
  }
  return { ok: true, params: out };
}

/** UTF-8 byte length of a string, without TextEncoder (not every runtime this file runs in has it typed). */
export function utf8Length(text: string) {
  let bytes = 0;
  for (let index = 0; index < text.length; index += 1) {
    const code = text.charCodeAt(index);
    if (code < 0x80) bytes += 1;
    else if (code < 0x800) bytes += 2;
    else if (code >= 0xd800 && code <= 0xdbff && index + 1 < text.length) {
      const next = text.charCodeAt(index + 1);
      if (next >= 0xdc00 && next <= 0xdfff) { bytes += 4; index += 1; } else bytes += 3;
    } else bytes += 3;
  }
  return bytes;
}

/** One request line, newline included. Throws if it would be longer than the service accepts. */
export function encodeRequest(id: number, method: IntelligenceMethod, params: Record<string, unknown>) {
  const line = `${JSON.stringify({ id, method, params })}\n`;
  if (utf8Length(line) > MAX_LINE_BYTES) throw new ProtocolError("too-large", "The request is larger than HANNAH OS accepts (1 MiB).");
  return line;
}

export class ProtocolError extends Error {
  constructor(readonly code: string, message: string, readonly data?: unknown) {
    super(message);
    this.name = "ProtocolError";
  }
}

/** Check one answer line's shape. Throws ProtocolError("bad-request") if it isn't an answer. */
export function parseAnswer(line: string): RpcAnswer {
  let value: unknown;
  try {
    value = JSON.parse(line);
  } catch {
    throw new ProtocolError("bad-request", "HANNAH OS sent something that isn't JSON.");
  }
  if (!isPlainObject(value)) throw new ProtocolError("bad-request", "HANNAH OS sent an answer that isn't an object.");
  const id = value.id;
  if ("error" in value && value.error !== undefined) {
    const error = value.error;
    if (!isPlainObject(error)) throw new ProtocolError("bad-request", "HANNAH OS sent an error without a code.");
    const body: RpcErrorBody = {
      code: typeof error.code === "string" ? error.code.slice(0, 64) : "internal",
      message: typeof error.message === "string" ? error.message.slice(0, 2000) : "HANNAH OS reported an error.",
    };
    if (error.data !== undefined) body.data = error.data;
    return { id: typeof id === "number" ? id : null, error: body };
  }
  if (typeof id !== "number" || !("result" in value)) throw new ProtocolError("bad-request", "HANNAH OS sent an answer without an id or a result.");
  return { id, result: value.result };
}

/**
 * Splits a stream of text into lines, refusing any line longer than
 * MAX_LINE_BYTES. Feed it decoded text (a socket with setEncoding("utf8"), which
 * keeps multi-byte characters whole across chunks).
 */
export class LineDecoder {
  private buffer = "";
  private bytes = 0;

  constructor(private readonly maxBytes = MAX_LINE_BYTES) {}

  /** The complete lines in this chunk (without their newlines). Throws ProtocolError("too-large") on an oversized line; the stream should then be closed. */
  push(chunk: string): string[] {
    const lines: string[] = [];
    let start = 0;
    for (;;) {
      const newline = chunk.indexOf("\n", start);
      const piece = newline === -1 ? chunk.slice(start) : chunk.slice(start, newline);
      this.bytes += utf8Length(piece);
      if (this.bytes > this.maxBytes) {
        this.buffer = "";
        this.bytes = 0;
        throw new ProtocolError("too-large", "HANNAH OS sent a message larger than 1 MiB.");
      }
      this.buffer += piece;
      if (newline === -1) break;
      const line = this.buffer.replace(/\r$/, "");
      this.buffer = "";
      this.bytes = 0;
      if (line.trim()) lines.push(line);
      start = newline + 1;
    }
    return lines;
  }

  reset() {
    this.buffer = "";
    this.bytes = 0;
  }
}

/** What crosses the Electron bridge for one call: the service's result, or its error. */
export type BridgeAnswer = { ok: true; result: unknown } | { ok: false; error: RpcErrorBody };
