import { describe, expect, it } from "vitest";
import { cleanLine, createLineSplitter, formatCommand, looksLikeCommand, normalizeKey, parseKeys, parseLine, quote } from "../services/pilot/parser";
import type { PilotCommand } from "../services/pilot/protocol";

const ok = (line: string): PilotCommand => {
  const parsed = parseLine(line);
  if (!parsed.ok) throw new Error(`${line}: ${parsed.error}`);
  return parsed.command;
};
const bad = (line: string) => {
  const parsed = parseLine(line);
  expect(parsed.ok, line).toBe(false);
  return parsed.ok ? "" : parsed.error;
};

describe("Pilot grammar", () => {
  it("parses every pointer form", () => {
    expect(ok("move 10 20")).toEqual({ kind: "move", x: 10, y: 20 });
    expect(ok("click 5 6")).toEqual({ kind: "click", x: 5, y: 6, button: "left", count: 1 });
    expect(ok("click 5 6 right x2")).toEqual({ kind: "click", x: 5, y: 6, button: "right", count: 2 });
    expect(ok("click 5 6 x3 middle")).toEqual({ kind: "click", x: 5, y: 6, button: "middle", count: 3 });
    expect(ok("CLICK 5.5 6")).toEqual({ kind: "click", x: 5.5, y: 6, button: "left", count: 1 });
    expect(ok("double 1 2")).toEqual({ kind: "double", x: 1, y: 2 });
    expect(ok("drag 1 2 3 4")).toEqual({ kind: "drag", fromX: 1, fromY: 2, toX: 3, toY: 4 });
    expect(ok("scroll 100 200 0 -360")).toEqual({ kind: "scroll", x: 100, y: 200, dx: 0, dy: -360 });
    expect(ok("inspect 1 2 30 40")).toEqual({ kind: "inspect", x: 1, y: 2, width: 30, height: 40 });
  });

  it("parses keys, holds and waits", () => {
    expect(ok("press cmd+shift+t")).toEqual({ kind: "press", keys: ["cmd", "shift", "t"] });
    expect(ok("press Control+Return")).toEqual({ kind: "press", keys: ["ctrl", "enter"] });
    expect(ok("press option+F12")).toEqual({ kind: "press", keys: ["alt", "f12"] });
    expect(ok("press ctrl++")).toEqual({ kind: "press", keys: ["ctrl", "+"] });
    expect(ok("press t+cmd")).toEqual({ kind: "press", keys: ["cmd", "t"] });
    expect(ok("hold shift")).toEqual({ kind: "hold-key", key: "shift" });
    expect(ok("release Super")).toEqual({ kind: "release-key", key: "cmd" });
    expect(ok("hold mouse")).toEqual({ kind: "hold-mouse", button: "left" });
    expect(ok("hold mouse right")).toEqual({ kind: "hold-mouse", button: "right" });
    expect(ok("release mouse middle")).toEqual({ kind: "release-mouse", button: "middle" });
    expect(ok("wait 500")).toEqual({ kind: "wait", ms: 500 });
  });

  it("parses strings with escapes", () => {
    expect(ok('type "hello \\"world\\" \\\\ ok"')).toEqual({ kind: "type", text: 'hello "world" \\ ok' });
    expect(ok('type "line\\nnext"')).toEqual({ kind: "type", text: "line\nnext" });
    expect(ok('say "On it"')).toEqual({ kind: "say", text: "On it" });
    expect(ok('done "Sorted by date"')).toEqual({ kind: "done", summary: "Sorted by date" });
    expect(ok("done")).toEqual({ kind: "done", summary: "" });
    expect(ok('note "Menu is under View"')).toEqual({ kind: "note", text: "Menu is under View" });
    expect(ok('task add "reply to Anna"')).toEqual({ kind: "task-add", text: "reply to Anna" });
    expect(ok("task activate t-1")).toEqual({ kind: "task-activate", id: "t-1" });
    expect(ok("task done t_2")).toEqual({ kind: "task-done", id: "t_2" });
    expect(ok('open "Notepad"')).toEqual({ kind: "open", target: "Notepad" });
    expect(ok('open "mailto:a@b.c?subject=Hi"')).toEqual({ kind: "open", target: "mailto:a@b.c?subject=Hi" });
  });

  it("parses element references and ink", () => {
    expect(ok("press #12")).toEqual({ kind: "press-element", element: 12 });
    expect(ok('type #3 "Sam"')).toEqual({ kind: "type-element", element: 3, text: "Sam" });
    expect(ok("focus #7")).toEqual({ kind: "focus-element", element: 7 });
    expect(ok('point #4 "Here"')).toEqual({ kind: "point-element", element: 4, label: "Here" });
    expect(ok("point #4")).toEqual({ kind: "point-element", element: 4 });
    expect(ok('point 10 20 "Apply"')).toEqual({ kind: "point", x: 10, y: 20, label: "Apply" });
    expect(ok("circle 10 20 30")).toEqual({ kind: "circle", x: 10, y: 20, r: 30 });
    expect(ok("arrow 1 2 3 4")).toEqual({ kind: "arrow", fromX: 1, fromY: 2, toX: 3, toY: 4 });
    expect(ok("highlight 1 2 3 4")).toEqual({ kind: "highlight", x: 1, y: 2, width: 3, height: 4 });
    expect(ok("clear")).toEqual({ kind: "clear" });
  });

  it("rejects malformed lines with a reason", () => {
    expect(bad("")).toMatch(/empty/);
    expect(bad("jump 1 2")).toMatch(/unknown command/);
    expect(bad("click 1")).toMatch(/needs Y/);
    expect(bad("click 1 2 3")).toMatch(/unexpected/);
    expect(bad("click 1 2 x9")).toMatch(/count/);
    expect(bad("click 1 2 left left")).toMatch(/unexpected/);
    expect(bad("click -5 2")).toMatch(/between/);
    expect(bad("click 1e3 2")).toMatch(/must be a number/);
    expect(bad("click NaN 2")).toMatch(/must be a number/);
    expect(bad("move 99999999 2")).toMatch(/between/);
    expect(bad("scroll 1 2 0 0")).toMatch(/both 0/);
    expect(bad("wait 20000")).toMatch(/between/);
    expect(bad("type hello")).toMatch(/double quotes/);
    expect(bad('type "open')).toMatch(/isn't closed/);
    expect(bad('type "a\\qb"')).toMatch(/unknown escape/);
    expect(bad('type "a"b')).toMatch(/space after/);
    expect(bad('type ""')).toMatch(/empty/);
    expect(bad(`type "${"x".repeat(2001)}"`)).toMatch(/longer than/);
    expect(bad("press cmd+banana")).toMatch(/unknown key/);
    expect(bad("press a+b")).toMatch(/unknown key/);
    expect(bad("press cmd+cmd")).toMatch(/unknown key/);
    expect(bad("hold cmd+t")).toMatch(/one key/);
    expect(bad("hold mouse sideways")).toMatch(/left, right or middle/);
    expect(bad("press #0")).toMatch(/out of range/);
    expect(bad("press #x")).toMatch(/element reference/);
    expect(bad("focus 3")).toMatch(/needs an element/);
    expect(bad("task delete 1")).toMatch(/isn't add/);
    expect(bad("task done bad!id")).toMatch(/task id/);
    expect(bad("circle 1 2 0")).toMatch(/between/);
    expect(bad("clear now")).toMatch(/unexpected/);
    expect(bad('"type" 1')).toMatch(/starts with a command/);
  });

  it("normalizes key names", () => {
    expect(["command", "meta", "win", "super", "⌘"].map(normalizeKey)).toEqual(["cmd", "cmd", "cmd", "cmd", "cmd"]);
    expect(["control", "Ctrl"].map(normalizeKey)).toEqual(["ctrl", "ctrl"]);
    expect(["option", "alt"].map(normalizeKey)).toEqual(["alt", "alt"]);
    expect(["Return", "esc", "ArrowUp", "page_down", "F24", "f25", "Q", "="].map(normalizeKey)).toEqual(["enter", "escape", "up", "pagedown", "f24", null, "q", "="]);
    expect(parseKeys("")).toBeNull();
    expect(parseKeys("a+b+c+d+e+f")).toBeNull();
  });

  it("round-trips through formatCommand", () => {
    for (const line of ["click 5 6 right x2", 'type "a \\"b\\""', "press cmd+t", "hold mouse right", 'point #4 "Here"', "scroll 1 2 0 -120", 'open "Notes"', "task done t1"]) {
      expect(formatCommand(ok(line))).toBe(line);
    }
    expect(quote('a"b\\c')).toBe('"a\\"b\\\\c"');
  });

  it("tells commands from prose", () => {
    expect(looksLikeCommand("click 1 2")).toBe(true);
    expect(looksLikeCommand("Sure! Here's the plan:")).toBe(false);
  });
});

describe("streaming splitter", () => {
  it("emits each line as soon as its newline arrives, whatever the chunk boundaries", () => {
    const lines: string[] = [];
    const splitter = createLineSplitter((line) => lines.push(line));
    splitter.push("cli");
    expect(lines).toEqual([]);
    splitter.push("ck 1 2\npress c");
    expect(lines).toEqual(["click 1 2"]);
    splitter.push("md+t\r\n\n\n");
    expect(lines).toEqual(["click 1 2", "press cmd+t"]);
    splitter.push('done "ok"');
    expect(lines).toHaveLength(2);
    splitter.end();
    expect(lines).toEqual(["click 1 2", "press cmd+t", 'done "ok"']);
    splitter.push("more\n");
    expect(lines).toHaveLength(3);
  });

  it("drops fences, bullets and numbering the model may add", () => {
    const lines: string[] = [];
    const splitter = createLineSplitter((line) => lines.push(line));
    for (const char of "```\n- click 1 2\n* press enter\n1. wait 5\n`clear`\n```text\n   \n") splitter.push(char);
    splitter.end();
    expect(lines).toEqual(["click 1 2", "press enter", "wait 5", "clear"]);
    expect(cleanLine("   ")).toBeNull();
  });
});
