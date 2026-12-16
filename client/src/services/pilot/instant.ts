/**
 * Instant commands: a small English grammar matched before any model call.
 *
 *   scroll up|down [N] | a bit | a lot | more   page up|down
 *   next tab | previous tab                     zoom in | zoom out
 *   press <keys>                                click | double click | right click   (at the pointer)
 *   type <text>                                 open <app | folder | url | domain | mailto draft>
 *   again | a little more                       (repeat the last scroll within 15 s; half for "a little more")
 *
 * A match becomes ordinary commands that go through the same gate and mode as
 * planner lines. Anything that only looks like one of these ("open the
 * settings and turn on dark mode", "type a reply to Anna") returns null and
 * goes to the planner. Adapted from Freefall's instant grammar (MIT, NOTICE.md).
 */
import { instantLink, linkError } from "./links";
import { hasControl, PARSE_LIMITS, parseKeys } from "./parser";
import { primaryModifier, type PilotPlatform } from "./platform";
import type { PilotCommand, Point } from "./protocol";

export const REPEAT_WINDOW_MS = 15_000;
/** One scroll notch, in screenshot pixels (three 40 px lines). */
export const NOTCH_PX = 120;
const DEFAULT_NOTCHES = 3;
const MAX_NOTCHES = 30;
const PAGE_FRACTION = 0.85;
const MAX_PLAIN_TYPE = 80;
const MAX_OPEN_NAME = 60;

/** The reason given when a scroll needs the frame's size first: the engine looks once and matches again. */
export const NEEDS_FRAME = "Pilot needs to see the screen first to know where to scroll.";

export type LastScroll = { at: number; dx: number; dy: number };

export type InstantContext = {
  platform: PilotPlatform;
  now: number;
  /** The pointer at push-to-talk release, in screenshot pixels. */
  pointer?: Point;
  /** The latest frame's size, for scroll positions and pages. */
  frame?: { width: number; height: number };
  lastScroll?: LastScroll | null;
};

export type InstantResult =
  | { ok: true; commands: PilotCommand[]; /** set when this is a scroll, for "again" */ scroll?: { dx: number; dy: number } }
  | { ok: false; reason: string };

const POLITE = /^(?:(?:please|hey hannah|hannah|ok hannah|can you|could you|would you)[,\s]+)+/i;
const PLEASE_SUFFIX = /[,\s]+please[.!]*$/i;
const ARTICLE = /^(a|an|the|my|some|this|that|new|his|her|their|our|your)\b/i;
const TASKY = /\b(and|then|into|onto|to|for|with|about|from|after|before|until|reply|email|message)\b|[,;:!?]/i;
const OPEN_NAME = /^[\p{L}\p{N} .'&+~/_-]+$/u;

const SCROLL = /^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines|clicks))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|lots|more))?$/;
const PAGE = /^page\s+(up|down)$|^scroll\s+(up|down)\s+(?:a|one)\s+page$/;
const TAB = /^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev|last)\s+tab$/;
const ZOOM = /^zoom\s+(in|out)$/;
const CLICK = /^(?:(double|right)[\s-]?)?click(?:\s+(?:here|there|it|that|this))?$/;
const REPEAT = /^(?:(again|once\s+more|one\s+more\s+time|more|keep\s+going|keep\s+scrolling|scroll\s+more)|((?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more))$/;

function quoted(text: string): string | null {
  const s = text.trim();
  if (s.length >= 2 && ((s[0] === '"' && s.at(-1) === '"') || (s[0] === "'" && s.at(-1) === "'") || (s[0] === "“" && s.at(-1) === "”") || (s[0] === "‘" && s.at(-1) === "’"))) {
    return s.slice(1, -1);
  }
  return null;
}

function scaled(value: number, factor: number) {
  if (!value) return 0;
  return Math.sign(value) * Math.max(40, Math.round(Math.abs(value) * factor));
}

function scrollAt(ctx: InstantContext, dx: number, dy: number): InstantResult {
  const pointer = inFrame(ctx);
  const x = pointer?.x ?? (ctx.frame ? Math.floor(ctx.frame.width / 2) : null);
  const y = pointer?.y ?? (ctx.frame ? Math.floor(ctx.frame.height / 2) : null);
  if (x === null || y === null) return { ok: false, reason: NEEDS_FRAME };
  return { ok: true, commands: [{ kind: "scroll", x, y, dx, dy }], scroll: { dx, dy } };
}

function inFrame(ctx: InstantContext): Point | null {
  const p = ctx.pointer;
  if (!p || !Number.isFinite(p.x) || !Number.isFinite(p.y) || p.x < 0 || p.y < 0) return null;
  if (ctx.frame && (p.x >= ctx.frame.width || p.y >= ctx.frame.height)) return null;
  return { x: Math.round(p.x), y: Math.round(p.y) };
}

/** The instant command `text` asks for, a refusal in plain words, or null (send it to the planner). */
export function matchInstant(text: string, ctx: InstantContext): InstantResult | null {
  if (typeof text !== "string" || text.length > PARSE_LIMITS.typeChars + 20) return null;
  let request = text.trim();
  if (!request || /[\r\n]/.test(request)) return null;
  request = request.replace(POLITE, "").replace(PLEASE_SUFFIX, "").trim();
  const verbMatch = /^(\S+)(?:\s+([\s\S]*))?$/.exec(request);
  if (!verbMatch) return null;
  const verb = verbMatch[1].toLowerCase();
  const rest = (verbMatch[2] || "").trim();

  // type and open read the original text: case and punctuation matter there.
  if (verb === "type" && rest) {
    const q = quoted(rest);
    let body: string;
    if (q !== null) body = q;
    else {
      body = rest.replace(/[.!]+$/, "");
      if (body.length > MAX_PLAIN_TYPE || ARTICLE.test(body) || TASKY.test(body) || /\bthen\b/i.test(body)) return null;
    }
    if (!body || body.length > PARSE_LIMITS.typeChars || hasControl(body)) return null;
    return { ok: true, commands: [{ kind: "type", text: body }] };
  }
  if (verb === "open" && rest) {
    const q = quoted(rest);
    const raw = q !== null ? q.trim() : rest.replace(/[.!]+$/, "").trim();
    const link = /\s/.test(raw) ? null : instantLink(raw);
    if (link) {
      const error = linkError(link);
      return error ? { ok: false, reason: error } : { ok: true, commands: [{ kind: "open", target: link }] };
    }
    let name = raw.replace(/^(the|my)\s+/i, "").replace(/\s+(app|application|folder)$/i, "").trim();
    if (q !== null) name = raw;
    if (!name || name.length > MAX_OPEN_NAME || name.split(/\s+/).length > 4 || !OPEN_NAME.test(name) || (q === null && (ARTICLE.test(name) || TASKY.test(name)))
      || ["tab", "window", "it", "this", "that", "up", "new tab", "a new tab"].includes(name.toLowerCase())) return null;
    return { ok: true, commands: [{ kind: "open", target: name }] };
  }

  const low = request.replace(/’/g, "'").toLowerCase().replace(/[.!?]+$/, "").replace(/\s+/g, " ").trim();

  let m = SCROLL.exec(low);
  if (m) {
    const sign = m[1] === "down" ? 1 : -1;
    let notches = DEFAULT_NOTCHES;
    if (m[2]) {
      notches = Number(m[2]);
      if (notches < 1 || notches > MAX_NOTCHES) return null;
    } else if (m[3]) {
      notches = /lot/.test(m[3]) ? 8 : m[3] === "more" ? DEFAULT_NOTCHES : 1;
    }
    return scrollAt(ctx, 0, sign * notches * NOTCH_PX);
  }
  m = PAGE.exec(low);
  if (m) {
    const sign = (m[1] || m[2]) === "down" ? 1 : -1;
    const height = ctx.frame?.height;
    return scrollAt(ctx, 0, sign * (height ? Math.max(NOTCH_PX, Math.round(height * PAGE_FRACTION)) : NOTCH_PX * 6));
  }
  m = TAB.exec(low);
  if (m) return { ok: true, commands: [{ kind: "press", keys: m[1] === "next" ? ["ctrl", "tab"] : ["ctrl", "shift", "tab"] }] };
  m = ZOOM.exec(low);
  if (m) return { ok: true, commands: [{ kind: "press", keys: [primaryModifier(ctx.platform), m[1] === "in" ? "=" : "-"] }] };

  if (verb === "press" && rest && !/["“”']/.test(rest)) {
    const chord = rest.toLowerCase().replace(/[.!]+$/, "").replace(/^the\s+/, "").replace(/\s+(key|keys)$/, "").trim();
    const words = chord.replace(/\s*\+\s*/g, " ").split(/\s+/).filter(Boolean);
    if (!words.length || words.length > PARSE_LIMITS.chordKeys) return null;
    const keys = parseKeys(chord.includes("+") && !/\s/.test(chord) ? chord : words.join("+"));
    return keys ? { ok: true, commands: [{ kind: "press", keys }] } : null;
  }

  m = CLICK.exec(low);
  if (m) {
    const pointer = inFrame(ctx);
    if (!pointer) return { ok: false, reason: "Point at what to click first, then hold the talk keys and say “click”." };
    if (m[1] === "double") return { ok: true, commands: [{ kind: "double", x: pointer.x, y: pointer.y }] };
    return { ok: true, commands: [{ kind: "click", x: pointer.x, y: pointer.y, button: m[1] === "right" ? "right" : "left", count: 1 }] };
  }

  m = REPEAT.exec(low);
  if (m) {
    const last = ctx.lastScroll;
    if (!last || ctx.now - last.at < 0 || ctx.now - last.at > REPEAT_WINDOW_MS || (!last.dx && !last.dy)) return null;
    const factor = m[2] ? 0.5 : 1;
    return scrollAt(ctx, scaled(last.dx, factor), scaled(last.dy, factor));
  }
  return null;
}
