import { describe, expect, it } from "vitest";
import { createTimingStore, formatTimingTable, MAX_TIMINGS, TIMINGS_KEY, timingFromMarks } from "../services/pilot/clocks";
import { createNotesStore, NOTES_KEY, notesFor } from "../services/pilot/notes";
import { memoryStorage } from "../services/pilot/storage";

const timing = (i: number, runId = "r1") => timingFromMarks(
  { captured: 0, frameReady: 5, requestSent: 10, firstByte: 40, lineComplete: 90, posted: 95, changed: 140, feedback: 150 },
  { id: `t${i}`, runId, at: i, command: "click" },
);

describe("Pilot clocks", () => {
  it("turns marks into the six clocks, clamping and defaulting", () => {
    expect(timing(1)).toEqual({ id: "t1", runId: "r1", at: 1, command: "click", observation: 5, transport: 30, inference: 50, dispatch: 5, appResponse: 45, feedback: 10 });
    expect(timingFromMarks({ posted: 10, changed: 5 }, { id: "x", runId: "r", at: 0, command: "instant" })).toMatchObject({ observation: 0, transport: 0, appResponse: 0 });
  });

  it("keeps a bounded ring buffer in storage, numbers only", () => {
    const storage = memoryStorage();
    const store = createTimingStore(storage);
    for (let i = 0; i < MAX_TIMINGS + 20; i += 1) store.record(timing(i, i % 2 ? "a" : "b"));
    expect(store.list()).toHaveLength(MAX_TIMINGS);
    expect(store.list()[0].id).toBe("t20");
    expect(store.list("a").every((t) => t.runId === "a")).toBe(true);
    store.record({ ...timing(999), screen: "secret pixels" } as never);
    const saved = JSON.parse(storage.getItem(TIMINGS_KEY)!);
    expect(saved).toHaveLength(MAX_TIMINGS);
    expect(JSON.stringify(saved)).not.toMatch(/secret/);
    expect(createTimingStore(storage).list()).toHaveLength(MAX_TIMINGS);
    store.record({ id: "bad" } as never);
    expect(store.list()).toHaveLength(MAX_TIMINGS);
    store.clear();
    expect(store.list()).toEqual([]);
    expect(storage.getItem(TIMINGS_KEY)).toBeNull();
  });

  it("formats a table", () => {
    expect(formatTimingTable([])).toMatch(/No Pilot actions/);
    const table = formatTimingTable([timing(1)]);
    expect(table.split("\n")[0]).toMatch(/^command\s+observe\s+transport\s+inference\s+dispatch\s+app\s+feedback\s+total$/);
    expect(table).toMatch(/click\s+5\s+30\s+50\s+5\s+45\s+10\s+145/);
  });

  it("survives broken storage", () => {
    const storage = memoryStorage();
    storage.setItem(TIMINGS_KEY, "{not json");
    expect(createTimingStore(storage).list()).toEqual([]);
    expect(createTimingStore(null).list()).toEqual([]);
  });
});

describe("Pilot per-app notes", () => {
  it("stores notes per app, case-insensitively, within limits", () => {
    const storage = memoryStorage();
    const store = createNotesStore(storage);
    store.add("Mail", "Sign emails 'Best, Sam'");
    store.add("mail", "Use the Work account");
    expect(store.notesFor("MAIL")).toEqual(["Sign emails 'Best, Sam'", "Use the Work account"]);
    expect(notesFor("Mail", storage)).toHaveLength(2);
    expect(store.notesFor("Slack")).toEqual([]);
    expect(store.notesFor(null)).toEqual([]);
    expect(() => store.add("Mail", "x".repeat(301))).toThrow(/300 characters/);
    expect(() => store.add("Mail", "  ")).toThrow(/empty/);
    for (let i = 0; i < 3; i += 1) store.add("Mail", `note ${i}`);
    expect(() => store.add("Mail", "sixth")).toThrow(/5 notes/);
    for (let i = 1; i < 10; i += 1) store.add(`App ${i}`, "n");
    expect(() => store.add("Eleventh", "n")).toThrow(/10 apps/);
    store.remove("Mail", 0);
    expect(store.notesFor("Mail")[0]).toBe("Use the Work account");
    store.clear("App 1");
    expect(store.notesFor("App 1")).toEqual([]);
    expect(Object.keys(JSON.parse(storage.getItem(NOTES_KEY)!))).toHaveLength(9);
  });

  it("sanitizes whatever is in storage", () => {
    const storage = memoryStorage();
    storage.setItem(NOTES_KEY, JSON.stringify({ Mail: ["ok", 5, "", "x".repeat(400), "a", "b", "c", "d"], Bad: "nope", ...Object.fromEntries(Array.from({ length: 12 }, (_, i) => [`A${i}`, ["n"]])) }));
    const all = createNotesStore(storage).all();
    expect(Object.keys(all)).toHaveLength(10);
    expect(all.Mail).toHaveLength(5);
    expect(all.Mail[1]).toHaveLength(300);
  });
});
