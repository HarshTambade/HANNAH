/**
 * HANNAH Pilot command lines: parse one line of the grammar (docs/PILOT.md)
 * into a PilotCommand, and split a streamed reply into lines as they complete.
 *
 * Strict on purpose: numbers must be finite and in range, strings are double
 * quoted with \" and \\ escapes, key names are normalized, and anything left
 * over on a line is an error. A malformed line runs nothing; the engine tells
 * the planner. Adapted from Freefall's line grammar (MIT, see NOTICE.md).
 */
import type { MouseButton, ParsedLine, PilotCommand } from "./protocol";

export const PARSE_LIMITS = Object.freeze({
  /** Screenshot pixels: no screen is wider or taller. */
  coordinate: 20_000,
  /** One scroll, in pixels either way. */
  scroll: 20_000,
  waitMs: 10_000,
  typeChars: 2_000,
  sayChars: 600,
  doneChars: 1_000,
  noteChars: 300,
  openChars: 500,
  labelChars: 120,
  element: 100_000,
  clickCount: 3,
  chordKeys: 5,
  lineChars: 4_000,
});

export const PILOT_VERBS: ReadonlySet<string> = new Set([
  "move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait", "inspect",
  "say", "done", "task", "note", "focus", "open", "point", "circle", "arrow", "highlight", "clear",
]);

const MODIFIER_ALIASES: Record<string, string> = {
  cmd: "cmd", command: "cmd", meta: "cmd", win: "cmd", windows: "cmd", super: "cmd", "⌘": "cmd",
  ctrl: "ctrl", control: "ctrl", ctl: "ctrl", "⌃": "ctrl",
  alt: "alt", option: "alt", opt: "alt", "⌥": "alt",
  shift: "shift", "⇧": "shift",
  fn: "fn",
};
export const MODIFIER_KEYS: ReadonlySet<string> = new Set(["cmd", "ctrl", "alt", "shift", "fn"]);

const KEY_ALIASES: Record<string, string> = {
  enter: "enter", return: "enter", "↵": "enter",
  esc: "escape", escape: "escape",
  tab: "tab", space: "space", spacebar: "space",
  backspace: "backspace", bksp: "backspace",
  delete: "delete", del: "delete", forwarddelete: "forwarddelete", fwddelete: "forwarddelete",
  up: "up", arrowup: "up", uparrow: "up", "↑": "up",
  down: "down", arrowdown: "down", downarrow: "down", "↓": "down",
  left: "left", arrowleft: "left", leftarrow: "left", "←": "left",
  right: "right", arrowright: "right", rightarrow: "right", "→": "right",
  home: "home", end: "end",
  pageup: "pageup", pgup: "pageup", pagedown: "pagedown", pgdn: "pagedown", pgdown: "pagedown",
  insert: "insert", ins: "insert",
  capslock: "capslock", printscreen: "printscreen", menu: "menu",
  plus: "+", minus: "-", equal: "=", equals: "=", comma: ",", period: ".", slash: "/", backslash: "\\",
  semicolon: ";", quote: "'", backquote: "`", backtick: "`",
};

/** One key name in its canonical form (cmd, ctrl, alt, shift, enter, escape, up, f5, a, =…), or null. */
export function normalizeKey(name: string): string | null {
  const raw = String(name ?? "").trim();
  if (!raw) return null;
  if ([...raw].length === 1) {
    const char = raw;
    if (MODIFIER_ALIASES[char]) return MODIFIER_ALIASES[char];
    if (KEY_ALIASES[char]) return KEY_ALIASES[char];
    return /^[\p{L}\p{N}\p{P}\p{S}]$/u.test(char) ? char.toLowerCase() : null;
  }
  const lower = raw.toLowerCase().replace(/[\s_-]/g, "");
  if (MODIFIER_ALIASES[lower]) return MODIFIER_ALIASES[lower];
  if (KEY_ALIASES[lower]) return KEY_ALIASES[lower];
  const fn = /^f([1-9]|1\d|2[0-4])$/.exec(lower);
  if (fn) return `f${fn[1]}`;
  return null;
}

/** A chord ("cmd+shift+t", "ctrl++") as canonical keys, modifiers first; null when any key is unknown. */
export function parseKeys(chord: string): string[] | null {
  const text = String(chord ?? "").trim();
  if (!text || text.length > 80) return null;
  let parts: string[];
  if (text === "+") parts = ["+"];
  else if (text.endsWith("++")) parts = [...text.slice(0, -2).split("+"), "+"];
  else parts = text.split("+");
  if (parts.length > PARSE_LIMITS.chordKeys || parts.some((part) => !part.trim())) return null;
  const keys: string[] = [];
  for (const part of parts) {
    const key = normalizeKey(part);
    if (!key || keys.includes(key)) return null;
    keys.push(key);
  }
  const modifiers = keys.filter((key) => MODIFIER_KEYS.has(key));
  const rest = keys.filter((key) => !MODIFIER_KEYS.has(key));
  if (rest.length > 1) return null;
  return [...modifiers, ...rest];
}

/** Whether text has control characters (line breaks and tabs allowed when `allowBreaks`). */
export function hasControl(text: string, allowBreaks = false): boolean {
  for (const char of String(text)) {
    const code = char.charCodeAt(0);
    if (allowBreaks && (char === "\n" || char === "\t")) continue;
    if (code < 0x20 || code === 0x7f) return true;
  }
  return false;
}

/** Double-quoted, with the escapes the parser reads. */
export function quote(text: string): string {
  return `"${String(text).replace(/\\/g, "\\\\").replace(/"/g, '\\"').replace(/\n/g, "\\n").replace(/\t/g, "\\t")}"`;
}

type Token = { kind: "word" | "string"; value: string };

class LineError extends Error {}
function fail(message: string): never {
  throw new LineError(message);
}

function tokenize(line: string): Token[] {
  const tokens: Token[] = [];
  let index = 0;
  while (index < line.length) {
    const char = line[index];
    if (/\s/.test(char)) { index += 1; continue; }
    if (char === '"') {
      let value = "";
      index += 1;
      let closed = false;
      while (index < line.length) {
        const c = line[index];
        if (c === "\\") {
          const next = line[index + 1];
          if (next === '"' || next === "\\") value += next;
          else if (next === "n") value += "\n";
          else if (next === "t") value += "\t";
          else fail(next === undefined ? "the string ends with a lone backslash" : `unknown escape \\${next}`);
          index += 2;
          continue;
        }
        if (c === '"') { closed = true; index += 1; break; }
        value += c;
        index += 1;
      }
      if (!closed) fail("a quoted string isn't closed");
      if (index < line.length && !/\s/.test(line[index])) fail("put a space after a quoted string");
      tokens.push({ kind: "string", value });
      continue;
    }
    let word = "";
    while (index < line.length && !/\s/.test(line[index])) {
      if (line[index] === '"') fail("a quote inside a word");
      word += line[index];
      index += 1;
    }
    tokens.push({ kind: "word", value: word });
  }
  return tokens;
}

class Args {
  private index = 0;
  constructor(private readonly tokens: Token[], private readonly verb: string) {}
  get left() { return this.tokens.length - this.index; }
  peek(): Token | undefined { return this.tokens[this.index]; }
  word(what: string): string {
    const token = this.tokens[this.index];
    if (!token || token.kind !== "word") fail(`${this.verb} needs ${what}`);
    this.index += 1;
    return token!.value;
  }
  string(what: string, max: number, { allowEmpty = false } = {}): string {
    const token = this.tokens[this.index];
    if (!token || token.kind !== "string") fail(`${this.verb} needs ${what} in double quotes`);
    this.index += 1;
    const value = token!.value;
    if (!allowEmpty && !value.trim()) fail(`${this.verb}: ${what} is empty`);
    if ([...value].length > max) fail(`${this.verb}: ${what} is longer than ${max} characters`);
    if (hasControl(value, true)) fail(`${this.verb}: ${what} has control characters`);
    return value;
  }
  number(what: string, min: number, max: number): number {
    const raw = this.word(what);
    if (!/^-?\d+(\.\d+)?$/.test(raw)) fail(`${this.verb}: ${what} must be a number, not “${raw.slice(0, 20)}”`);
    const value = Number(raw);
    if (!Number.isFinite(value) || value < min || value > max) fail(`${this.verb}: ${what} must be between ${min} and ${max}`);
    return value;
  }
  coordinate(what: string) { return this.number(what, 0, PARSE_LIMITS.coordinate); }
  element(): number | null {
    const token = this.tokens[this.index];
    if (!token || token.kind !== "word" || !token.value.startsWith("#")) return null;
    const match = /^#(\d{1,6})$/.exec(token.value);
    if (!match) fail(`${this.verb}: “${token.value.slice(0, 20)}” isn't an element reference like #12`);
    const element = Number(match![1]);
    if (element < 1 || element > PARSE_LIMITS.element) fail(`${this.verb}: element #${element} is out of range`);
    this.index += 1;
    return element;
  }
  optionalString(what: string, max: number): string | undefined {
    const token = this.tokens[this.index];
    if (!token) return undefined;
    return this.string(what, max);
  }
  end() {
    if (this.index < this.tokens.length) {
      const extra = this.tokens[this.index];
      fail(`${this.verb}: unexpected “${extra.value.slice(0, 30)}”`);
    }
  }
}

function button(word: string | undefined): MouseButton | null {
  const value = String(word || "").toLowerCase();
  return value === "left" || value === "right" || value === "middle" ? value : null;
}

function parseTokens(tokens: Token[]): PilotCommand {
  if (!tokens.length) fail("empty line");
  if (tokens[0].kind !== "word") fail("a line starts with a command, not a string");
  const verb = tokens[0].value.toLowerCase();
  if (!PILOT_VERBS.has(verb)) fail(`unknown command “${tokens[0].value.slice(0, 30)}”`);
  const args = new Args(tokens.slice(1), verb);
  let command: PilotCommand;
  switch (verb) {
    case "move":
      command = { kind: "move", x: args.coordinate("X"), y: args.coordinate("Y") };
      break;
    case "click": {
      const x = args.coordinate("X");
      const y = args.coordinate("Y");
      let which: MouseButton | null = null;
      let count: number | null = null;
      while (args.left) {
        const word = args.word("a button or a count").toLowerCase();
        const asButton = button(word);
        const asCount = /^x(\d{1,2})$/.exec(word);
        if (asButton && !which) which = asButton;
        else if (asCount && count === null) {
          count = Number(asCount[1]);
          if (count < 1 || count > PARSE_LIMITS.clickCount) fail(`click: the count must be x1 to x${PARSE_LIMITS.clickCount}`);
        } else fail(`click: unexpected “${word.slice(0, 20)}”`);
      }
      command = { kind: "click", x, y, button: which || "left", count: count ?? 1 };
      break;
    }
    case "double":
      command = { kind: "double", x: args.coordinate("X"), y: args.coordinate("Y") };
      break;
    case "drag":
      command = { kind: "drag", fromX: args.coordinate("X1"), fromY: args.coordinate("Y1"), toX: args.coordinate("X2"), toY: args.coordinate("Y2") };
      break;
    case "scroll": {
      const x = args.coordinate("X");
      const y = args.coordinate("Y");
      const dx = args.number("DX", -PARSE_LIMITS.scroll, PARSE_LIMITS.scroll);
      const dy = args.number("DY", -PARSE_LIMITS.scroll, PARSE_LIMITS.scroll);
      if (!dx && !dy) fail("scroll: DX and DY are both 0");
      command = { kind: "scroll", x, y, dx, dy };
      break;
    }
    case "type": {
      const element = args.element();
      const text = args.string("the text", PARSE_LIMITS.typeChars);
      command = element === null ? { kind: "type", text } : { kind: "type-element", element, text };
      break;
    }
    case "press": {
      const element = args.element();
      if (element !== null) { command = { kind: "press-element", element }; break; }
      const keys = parseKeys(args.word("keys, e.g. cmd+t"));
      if (!keys) fail("press: unknown key or chord");
      command = { kind: "press", keys: keys! };
      break;
    }
    case "hold":
    case "release": {
      const what = args.word(verb === "hold" ? "a key or “mouse”" : "a key or “mouse”");
      if (what.toLowerCase() === "mouse") {
        const which = args.left ? button(args.word("a button")) : "left";
        if (!which) fail(`${verb} mouse: the button is left, right or middle`);
        command = verb === "hold" ? { kind: "hold-mouse", button: which! } : { kind: "release-mouse", button: which! };
        break;
      }
      const keys = parseKeys(what);
      if (!keys || keys.length !== 1) fail(`${verb}: one key, e.g. ${verb} shift`);
      command = verb === "hold" ? { kind: "hold-key", key: keys![0] } : { kind: "release-key", key: keys![0] };
      break;
    }
    case "wait":
      command = { kind: "wait", ms: Math.round(args.number("MS", 0, PARSE_LIMITS.waitMs)) };
      break;
    case "inspect":
    case "highlight": {
      const x = args.coordinate("X");
      const y = args.coordinate("Y");
      const width = args.number("W", 1, PARSE_LIMITS.coordinate);
      const height = args.number("H", 1, PARSE_LIMITS.coordinate);
      command = { kind: verb === "inspect" ? "inspect" : "highlight", x, y, width, height };
      break;
    }
    case "say":
      command = { kind: "say", text: args.string("the reply", PARSE_LIMITS.sayChars) };
      break;
    case "done":
      command = { kind: "done", summary: args.left ? args.string("the summary", PARSE_LIMITS.doneChars, { allowEmpty: true }) : "" };
      break;
    case "note":
      command = { kind: "note", text: args.string("the note", PARSE_LIMITS.noteChars) };
      break;
    case "task": {
      const sub = args.word("add, activate or done").toLowerCase();
      if (sub === "add") command = { kind: "task-add", text: args.string("the task", PARSE_LIMITS.noteChars) };
      else if (sub === "activate" || sub === "done") {
        const id = args.word("a task id");
        if (!/^[A-Za-z0-9_-]{1,40}$/.test(id)) fail(`task ${sub}: “${id.slice(0, 20)}” isn't a task id`);
        command = sub === "activate" ? { kind: "task-activate", id } : { kind: "task-done", id };
      } else fail(`task: “${sub.slice(0, 20)}” isn't add, activate or done`);
      break;
    }
    case "focus": {
      const element = args.element();
      if (element === null) fail("focus needs an element, e.g. focus #3");
      command = { kind: "focus-element", element: element! };
      break;
    }
    case "open":
      command = { kind: "open", target: args.string("an app, folder or address", PARSE_LIMITS.openChars).trim() };
      break;
    case "point": {
      const element = args.element();
      if (element !== null) {
        const label = args.optionalString("the label", PARSE_LIMITS.labelChars);
        command = { kind: "point-element", element, ...(label ? { label } : {}) };
      } else {
        const x = args.coordinate("X");
        const y = args.coordinate("Y");
        const label = args.optionalString("the label", PARSE_LIMITS.labelChars);
        command = { kind: "point", x, y, ...(label ? { label } : {}) };
      }
      break;
    }
    case "circle":
      command = { kind: "circle", x: args.coordinate("X"), y: args.coordinate("Y"), r: args.number("R", 1, PARSE_LIMITS.coordinate) };
      break;
    case "arrow":
      command = { kind: "arrow", fromX: args.coordinate("X1"), fromY: args.coordinate("Y1"), toX: args.coordinate("X2"), toY: args.coordinate("Y2") };
      break;
    case "clear":
      command = { kind: "clear" };
      break;
    default:
      command = fail(`unknown command “${verb}”`);
  }
  args.end();
  return command;
}

/** Parse one command line. Never throws. */
export function parseLine(input: string): ParsedLine {
  const line = String(input ?? "").trim();
  if (line.length > PARSE_LIMITS.lineChars) return { ok: false, line: line.slice(0, 200), error: "the line is too long" };
  try {
    return { ok: true, command: parseTokens(tokenize(line)), line };
  } catch (error) {
    if (error instanceof LineError) return { ok: false, line, error: error.message };
    return { ok: false, line, error: "the line couldn't be read" };
  }
}

/** Whether a line starts with a command verb: other lines are the model's prose, ignored rather than reported. */
export function looksLikeCommand(line: string): boolean {
  const first = /^\s*(\S+)/.exec(String(line ?? ""))?.[1]?.toLowerCase() || "";
  return PILOT_VERBS.has(first);
}

/** The command written back as one grammar line (for logs, the planner's history and confirmation pills). */
export function formatCommand(command: PilotCommand): string {
  switch (command.kind) {
    case "move": return `move ${command.x} ${command.y}`;
    case "click": return `click ${command.x} ${command.y}${command.button !== "left" ? ` ${command.button}` : ""}${command.count !== 1 ? ` x${command.count}` : ""}`;
    case "double": return `double ${command.x} ${command.y}`;
    case "drag": return `drag ${command.fromX} ${command.fromY} ${command.toX} ${command.toY}`;
    case "scroll": return `scroll ${command.x} ${command.y} ${command.dx} ${command.dy}`;
    case "type": return `type ${quote(command.text)}`;
    case "press": return `press ${command.keys.join("+")}`;
    case "hold-key": return `hold ${command.key}`;
    case "release-key": return `release ${command.key}`;
    case "hold-mouse": return `hold mouse ${command.button}`;
    case "release-mouse": return `release mouse ${command.button}`;
    case "wait": return `wait ${command.ms}`;
    case "inspect": return `inspect ${command.x} ${command.y} ${command.width} ${command.height}`;
    case "say": return `say ${quote(command.text)}`;
    case "done": return `done ${quote(command.summary)}`;
    case "task-add": return `task add ${quote(command.text)}`;
    case "task-activate": return `task activate ${command.id}`;
    case "task-done": return `task done ${command.id}`;
    case "note": return `note ${quote(command.text)}`;
    case "press-element": return `press #${command.element}`;
    case "type-element": return `type #${command.element} ${quote(command.text)}`;
    case "focus-element": return `focus #${command.element}`;
    case "open": return `open ${quote(command.target)}`;
    case "point": return `point ${command.x} ${command.y}${command.label ? ` ${quote(command.label)}` : ""}`;
    case "point-element": return `point #${command.element}${command.label ? ` ${quote(command.label)}` : ""}`;
    case "circle": return `circle ${command.x} ${command.y} ${command.r}`;
    case "arrow": return `arrow ${command.fromX} ${command.fromY} ${command.toX} ${command.toY}`;
    case "highlight": return `highlight ${command.x} ${command.y} ${command.width} ${command.height}`;
    case "clear": return "clear";
  }
}

/** A raw line from the model with fences, bullets and numbering removed; null when nothing is left. */
export function cleanLine(raw: string): string | null {
  let line = String(raw ?? "").replace(/\r$/, "").trim();
  if (!line || line.startsWith("```")) return null;
  line = line.replace(/^(?:[-*•]\s+|\d{1,3}[.)]\s+)/, "").trim();
  if (line.startsWith("`") && line.endsWith("`") && line.length > 2) line = line.slice(1, -1).trim();
  return line || null;
}

/**
 * Feed text chunks as they stream in; `onLine` gets each complete, cleaned line
 * the moment its newline arrives, and the last line at end(). Blank lines,
 * ``` fences and bullets are dropped.
 */
export function createLineSplitter(onLine: (line: string) => void) {
  let buffer = "";
  let ended = false;
  const emit = (raw: string) => {
    const line = cleanLine(raw);
    if (line !== null) onLine(line);
  };
  return {
    push(chunk: string) {
      if (ended || !chunk) return;
      buffer += chunk;
      let newline = buffer.indexOf("\n");
      while (newline >= 0) {
        const raw = buffer.slice(0, newline);
        buffer = buffer.slice(newline + 1);
        emit(raw);
        newline = buffer.indexOf("\n");
      }
      // A runaway line with no newline: drop it rather than grow without bound.
      if (buffer.length > PARSE_LIMITS.lineChars * 4) buffer = "";
    },
    end() {
      if (ended) return;
      ended = true;
      const rest = buffer;
      buffer = "";
      if (rest) emit(rest);
    },
  };
}
