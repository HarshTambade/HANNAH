import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

const platform = vi.hoisted(() => ({ name: "web" }));
vi.mock("@capacitor/core", async (original) => {
  const actual = await original<typeof import("@capacitor/core")>();
  return { ...actual, Capacitor: { ...actual.Capacitor, getPlatform: () => platform.name } };
});

import { pilotAvailableHere } from "../components/pilot/availability";
import { APP_NOTES_KEY, APP_NOTES_LIMITS, localAppNotesStore, readAppNotes, sanitizeAppNotes, setAppNotes } from "../components/pilot/notesAdapter";
import { PilotMcpSettingsSlot, PilotSettingsSection } from "../components/pilot/PilotSettings";
import { formatMs, modeChoices, needsDisclosure, PILOT_TIMINGS_KEY, readTimings, sharingLine, shortcutLabel } from "../components/pilot/pilotUi";
import { acceptPilotDisclosure, PILOT_DISCLOSURE_KEY, pilotDisclosureText, readPilotPrefs } from "../services/pilot/host";
import type { PilotRun } from "../services/pilot/protocol";

function memoryStore(values: Record<string, string> = {}) {
  const map = new Map(Object.entries(values));
  return { getItem: (key: string) => map.get(key) ?? null, setItem: (key: string, value: string) => { map.set(key, value); }, removeItem: (key: string) => { map.delete(key); }, map };
}

describe("Pilot disclosure", () => {
  it("shows until accepted once, then never again", () => {
    const store = memoryStore();
    expect(needsDisclosure(readPilotPrefs(store))).toBe(true);
    acceptPilotDisclosure(store, () => 42);
    expect(store.map.get(PILOT_DISCLOSURE_KEY)).toBe("42");
    expect(needsDisclosure(readPilotPrefs(store))).toBe(false);
  });

  it("names the provider, or says 'your AI provider'", () => {
    expect(pilotDisclosureText("Anthropic")).toBe("HANNAH sends your screen, your voice and the text of the app you are using to Anthropic while Pilot is running.");
    expect(pilotDisclosureText(null)).toContain("to your AI provider while Pilot is running.");
  });
});

describe("Pilot per-app notes", () => {
  it("keeps at most 10 apps, 5 notes each, 300 characters a note", () => {
    const raw: Record<string, unknown> = {};
    for (let index = 0; index < 14; index += 1) raw[`App ${index}`] = Array.from({ length: 8 }, (_, note) => `note ${note} ${"x".repeat(400)}`);
    raw["Bad"] = "not a list";
    const clean = sanitizeAppNotes(raw);
    expect(Object.keys(clean)).toHaveLength(APP_NOTES_LIMITS.apps);
    for (const notes of Object.values(clean)) {
      expect(notes).toHaveLength(APP_NOTES_LIMITS.notesPerApp);
      for (const note of notes) expect(note.length).toBeLessThanOrEqual(APP_NOTES_LIMITS.noteChars);
    }
    expect(sanitizeAppNotes(null)).toEqual({});
    expect(sanitizeAppNotes(["x"])).toEqual({});
  });

  it("reads and writes the engine's key and shape", () => {
    const store = memoryStore();
    expect(setAppNotes("Mail", ["  Sign emails 'Best, Sam'  ", ""], store)).toEqual({ Mail: ["Sign emails 'Best, Sam'"] });
    expect(JSON.parse(store.map.get(APP_NOTES_KEY)!)).toEqual({ Mail: ["Sign emails 'Best, Sam'"] });
    // The same app in another case replaces, not duplicates.
    expect(setAppNotes("mail", ["Use the work account"], store)).toEqual({ Mail: ["Use the work account"] });
    expect(setAppNotes("Mail", [], store)).toEqual({});
    expect(store.map.has(APP_NOTES_KEY)).toBe(false);
    store.setItem(APP_NOTES_KEY, "{broken");
    expect(readAppNotes(store)).toEqual({});
  });

  it("doesn't add an eleventh app", () => {
    const store = memoryStore();
    for (let index = 0; index < 10; index += 1) setAppNotes(`App ${index}`, ["n"], store);
    const notes = localAppNotesStore(store);
    expect(Object.keys(notes.setApp("One too many", ["n"]))).toHaveLength(10);
    expect(notes.read()["One too many"]).toBeUndefined();
    expect(notes.setApp("App 3", ["changed"])["App 3"]).toEqual(["changed"]);
  });
});

describe("Pilot screen helpers", () => {
  it("offers Drive only when it's allowed", () => {
    expect(modeChoices(false).find((choice) => choice.mode === "drive")).toMatchObject({ disabled: true, hint: expect.stringMatching(/Allow Drive mode/) });
    expect(modeChoices(true).every((choice) => !choice.disabled)).toBe(true);
  });

  it("says where the screen goes", () => {
    const run = { sharing: { provider: "Anthropic", scope: "one-app", app: "Mail" } } as PilotRun;
    expect(sharingLine(run)).toBe("Screen → Anthropic · one app: Mail");
    expect(sharingLine({ sharing: { provider: "OpenAI", scope: "whole-screen" } } as PilotRun)).toBe("Screen → OpenAI · whole screen");
    expect(sharingLine(null)).toBe("Nothing is shared while Pilot is idle.");
  });

  it("reads recent timings newest first and skips malformed ones", () => {
    const store = memoryStore({ [PILOT_TIMINGS_KEY]: JSON.stringify([
      { id: "a", runId: "r", at: 1, command: "click", observation: 10, transport: 20, inference: 30, dispatch: 4, appResponse: 50, feedback: 6 },
      { id: "b", runId: "r", at: 2, command: "instant", observation: -1, transport: "x" },
      { nope: true },
    ]) });
    const timings = readTimings(store);
    expect(timings.map((timing) => timing.id)).toEqual(["b", "a"]);
    expect(timings[0]).toMatchObject({ observation: 0, transport: 0 });
    expect(readTimings(memoryStore({ [PILOT_TIMINGS_KEY]: "nope" }))).toEqual([]);
    expect(formatMs(12)).toBe("12 ms");
    expect(formatMs(1500)).toBe("1.5 s");
    expect(formatMs(12_400)).toBe("12 s");
  });

  it("shows shortcuts the platform's way", () => {
    expect(shortcutLabel("Control+Shift+Space", true)).toBe("⌃⇧Space");
    expect(shortcutLabel("Control+Space", false)).toBe("Ctrl+Space");
    expect(shortcutLabel(null, true)).toBe("");
  });
});

describe("where Pilot shows", () => {
  it("only in the desktop app, and not in HANNAH Lite", () => {
    platform.name = "web";
    expect(pilotAvailableHere({})).toBe(false);
    platform.name = "android";
    expect(pilotAvailableHere({})).toBe(false);
    platform.name = "electron";
    expect(pilotAvailableHere({})).toBe(true);
    expect(pilotAvailableHere({ __hannahLite: { shell: "lite" } })).toBe(false);
    platform.name = "web";
  });

  it("Settings → Pilot renders nothing on the web; the MCP slot renders only what it's given", () => {
    expect(renderToStaticMarkup(createElement(PilotSettingsSection))).toBe("");
    expect(renderToStaticMarkup(createElement(PilotMcpSettingsSlot))).toBe("");
    expect(renderToStaticMarkup(createElement(PilotMcpSettingsSlot, null, "MCP"))).toContain("MCP");
  });
});
