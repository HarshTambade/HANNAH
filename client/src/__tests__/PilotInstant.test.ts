import { describe, expect, it } from "vitest";
import { matchInstant, NEEDS_FRAME, NOTCH_PX, REPEAT_WINDOW_MS, type InstantContext } from "../services/pilot/instant";
import { instantLink, linkError } from "../services/pilot/links";

const base: InstantContext = { platform: "windows", now: 100_000, frame: { width: 1000, height: 800 } };
const commands = (text: string, ctx: Partial<InstantContext> = {}) => {
  const result = matchInstant(text, { ...base, ...ctx });
  if (!result) return null;
  if (!result.ok) return { refused: result.reason };
  return result.commands;
};

describe("instant commands", () => {
  it("scrolls by notches, a bit, a lot, pages; at the pointer or the frame centre", () => {
    expect(commands("scroll down")).toEqual([{ kind: "scroll", x: 500, y: 400, dx: 0, dy: 3 * NOTCH_PX }]);
    expect(commands("Scroll up 5.")).toEqual([{ kind: "scroll", x: 500, y: 400, dx: 0, dy: -5 * NOTCH_PX }]);
    expect(commands("please scroll down a bit")).toEqual([{ kind: "scroll", x: 500, y: 400, dx: 0, dy: NOTCH_PX }]);
    expect(commands("scroll down a lot!")).toEqual([{ kind: "scroll", x: 500, y: 400, dx: 0, dy: 8 * NOTCH_PX }]);
    expect(commands("scroll down", { pointer: { x: 10, y: 20 } })).toEqual([{ kind: "scroll", x: 10, y: 20, dx: 0, dy: 3 * NOTCH_PX }]);
    expect(commands("page down")).toEqual([{ kind: "scroll", x: 500, y: 400, dx: 0, dy: 680 }]);
    expect(commands("scroll down 99")).toBeNull();
    expect(commands("scroll down", { frame: undefined })).toEqual({ refused: NEEDS_FRAME });
  });

  it("switches tabs and zooms with the platform's modifier", () => {
    expect(commands("next tab")).toEqual([{ kind: "press", keys: ["ctrl", "tab"] }]);
    expect(commands("go to the previous tab")).toEqual([{ kind: "press", keys: ["ctrl", "shift", "tab"] }]);
    expect(commands("zoom in")).toEqual([{ kind: "press", keys: ["ctrl", "="] }]);
    expect(commands("zoom out", { platform: "linux" })).toEqual([{ kind: "press", keys: ["ctrl", "-"] }]);
    expect(commands("Zoom in", { platform: "macos" })).toEqual([{ kind: "press", keys: ["cmd", "="] }]);
  });

  it("presses chords written in words or with plus signs", () => {
    expect(commands("press ctrl+t")).toEqual([{ kind: "press", keys: ["ctrl", "t"] }]);
    expect(commands("press command shift t")).toEqual([{ kind: "press", keys: ["cmd", "shift", "t"] }]);
    expect(commands("press the enter key")).toEqual([{ kind: "press", keys: ["enter"] }]);
    expect(commands("press escape.")).toEqual([{ kind: "press", keys: ["escape"] }]);
    expect(commands("press the big red button")).toBeNull();
  });

  it("clicks at the pointer, and refuses without one", () => {
    const pointer = { x: 40.4, y: 50.6 };
    expect(commands("click", { pointer })).toEqual([{ kind: "click", x: 40, y: 51, button: "left", count: 1 }]);
    expect(commands("double click here", { pointer })).toEqual([{ kind: "double", x: 40, y: 51 }]);
    expect(commands("right-click that", { pointer })).toEqual([{ kind: "click", x: 40, y: 51, button: "right", count: 1 }]);
    expect(commands("click")).toEqual({ refused: expect.stringMatching(/Point at what to click/) });
    expect(commands("click", { pointer: { x: 5000, y: 5 } })).toEqual({ refused: expect.stringMatching(/Point/) });
    expect(commands("click the send button", { pointer })).toBeNull();
  });

  it("types literal text, and leaves task-like text to the planner", () => {
    expect(commands("type hello world")).toEqual([{ kind: "type", text: "hello world" }]);
    expect(commands("type Hello.")).toEqual([{ kind: "type", text: "Hello" }]);
    expect(commands('type "Dear Anna, and then some."')).toEqual([{ kind: "type", text: "Dear Anna, and then some." }]);
    expect(commands("type ‘quoted’")).toEqual([{ kind: "type", text: "quoted" }]);
    expect(commands("type a reply to Anna")).toBeNull();
    expect(commands("type hello and then press enter")).toBeNull();
    expect(commands("type hi then send")).toBeNull();
    expect(commands(`type ${"word ".repeat(20)}`)).toBeNull();
  });

  it("opens apps, folders, addresses and mail drafts", () => {
    expect(commands("open Notepad")).toEqual([{ kind: "open", target: "Notepad" }]);
    expect(commands("open the Downloads folder")).toEqual([{ kind: "open", target: "Downloads" }]);
    expect(commands("open Visual Studio Code")).toEqual([{ kind: "open", target: "Visual Studio Code" }]);
    expect(commands("open example.com")).toEqual([{ kind: "open", target: "https://example.com" }]);
    expect(commands("open https://example.com/a?b=c")).toEqual([{ kind: "open", target: "https://example.com/a?b=c" }]);
    expect(commands("open mailto:sam@example.com?subject=Hi&body=Hello")).toEqual([{ kind: "open", target: "mailto:sam@example.com?subject=Hi&body=Hello" }]);
    expect(commands("open mailto:sam@example.com?cc=x@y.z")).toEqual({ refused: expect.stringMatching(/subject and a body/) });
    expect(commands("open javascript:alert(1)")).toEqual({ refused: expect.stringMatching(/only web addresses/) });
    expect(commands("open file:///etc/passwd")).toEqual({ refused: expect.stringMatching(/only web addresses/) });
    expect(commands("open the settings and turn on dark mode")).toBeNull();
    expect(commands("open a new tab")).toBeNull();
    expect(commands("open Notes.app")).toEqual([{ kind: "open", target: "Notes.app" }]);
  });

  it("repeats the last scroll within 15 s; 'a little more' is half", () => {
    const lastScroll = { at: 95_000, dx: 0, dy: 360 };
    expect(commands("again", { lastScroll })).toEqual([{ kind: "scroll", x: 500, y: 400, dx: 0, dy: 360 }]);
    expect(commands("a little more", { lastScroll })).toEqual([{ kind: "scroll", x: 500, y: 400, dx: 0, dy: 180 }]);
    expect(commands("A tiny bit more.", { lastScroll: { at: 95_000, dx: 0, dy: -60 } })).toEqual([{ kind: "scroll", x: 500, y: 400, dx: 0, dy: -40 }]);
    expect(commands("again", { lastScroll: { at: 100_000 - REPEAT_WINDOW_MS - 1, dx: 0, dy: 360 } })).toBeNull();
    expect(commands("again")).toBeNull();
  });

  it("sends everything else to the planner", () => {
    for (const text of ["sort my downloads by date", "what's on my screen?", "reply to Anna saying yes", "scroll down\nand click"]) expect(commands(text)).toBeNull();
  });
});

describe("open links", () => {
  it("knows addresses from app names", () => {
    expect(instantLink("example.co.uk/path")).toBe("https://example.co.uk/path");
    expect(instantLink("com.apple.Notes")).toBeNull();
    expect(instantLink("Notes.app")).toBeNull();
    expect(instantLink("Downloads")).toBeNull();
    expect(linkError("C:\\Users\\sam")).toBeNull();
    expect(linkError("https://user:pw@example.com")).toMatch(/isn't valid/);
    expect(linkError("https://exa mple.com")).toMatch(/encode spaces/);
  });
});
