import { describe, expect, it, vi } from "vitest";

vi.mock("../services/api", () => ({
  apiUrl: (path: string) => `https://hannah.test${path}`,
  apiFetch: vi.fn(),
  isAccountSession: () => false,
}));

import { KIND_ORDER, UniversalSearch, excerpt, matches, runSearch, titleRank, type DeviceReaders, type SearchSource } from "../services/UniversalSearch";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { SearchPaletteView, isPaletteShortcut, paletteKeyAction, paletteStatus, trapTabIndex } from "../components/SearchPalette";

const emptyDevice: DeviceReaders = { projects: () => [], projectChats: () => [], chat: () => [], notes: () => [] };

function serverFetch(body: unknown, status = 200) {
  return vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const serverBody = {
  results: [
    { kind: "task", id: "task_1", title: "Write the quarterly report", snippet: "queued", target: { screen: "workforce", id: "task_1" } },
    { kind: "project", id: "proj_1", title: "Report project (synced copy)", snippet: "", target: { screen: "conversation", id: "proj_1" } },
    { kind: "skill", id: "skill_1", title: "Report formatting", snippet: "draft", target: { screen: "skills", id: "skill_1" } },
    { kind: "secret", id: "nope", title: "Should be ignored", target: { screen: "vault" } },
  ],
  groups: { task: { status: "ok" }, project: { status: "ok" }, skill: { status: "ok" }, device: { status: "unavailable" } },
};

describe("matching and ranking", () => {
  it("needs every word of the query, in any field", () => {
    expect(matches({ title: "Weekly report", keywords: ["routine"] }, "report routine")).toBe(true);
    expect(matches({ title: "Weekly report" }, "report invoice")).toBe(false);
  });

  it("ranks exact, prefix, word prefix, contains, then elsewhere", () => {
    expect(titleRank("Report", "report")).toBe(0);
    expect(titleRank("Reports due", "report")).toBe(1);
    expect(titleRank("Weekly report", "report")).toBe(2);
    expect(titleRank("Misreported", "report")).toBe(3);
    expect(titleRank("Finance", "report")).toBe(4);
  });

  it("leaves secrets out of excerpts", () => {
    expect(excerpt("my key is sk-abcdefghijklmnopqrstuvwxyz0123456789abcd", "key")).toBe("");
    expect(excerpt("A long note about the quarterly report and more", "report")).toContain("report");
  });

  it("orders results the same way every time", async () => {
    const source: SearchSource = {
      id: "fixed",
      kinds: ["task"],
      search: () => [
        { kind: "task", id: "c", title: "Misreported totals", target: { type: "navigate", screen: "workforce" } },
        { kind: "task", id: "b", title: "Weekly report", target: { type: "navigate", screen: "workforce" } },
        { kind: "task", id: "a", title: "Report", target: { type: "navigate", screen: "workforce" } },
        { kind: "task", id: "d", title: "Finance", snippet: "report inside", target: { type: "navigate", screen: "workforce" } },
      ],
    };
    const first = await runSearch("report", [source]);
    const second = await runSearch("report", [source]);
    expect(first.groups[0].results.map((item) => item.id)).toEqual(["a", "b", "c", "d"]);
    expect(second).toEqual(first);
  });
});

describe("merging sources", () => {
  it("groups screens, settings, device data, account records and HANNAH actions by kind", async () => {
    const fetcher = serverFetch(serverBody);
    const outcome = await UniversalSearch.search("report", {
      isSignedIn: () => true,
      fetcher,
      settings: [{ id: "privacy", title: "Privacy", description: "What reports are shared", keywords: ["data"] }],
      readers: {
        projects: () => [{ id: "proj_1", name: "Report project", instructions: "Short answers" }],
        projectChats: () => [{ id: "pc_1", projectId: "proj_1", title: "Report outline" }],
        chat: () => [{ id: "m1", role: "user", content: "Can you draft the report?" }, { id: "m2", role: "system", content: "report system prompt" }],
        notes: () => [
          { id: "n1", content: "The report goes to finance", sensitivity: "normal", layer: "long_term" },
          { id: "n2", content: "Medical report from my doctor", sensitivity: "sensitive", layer: "long_term" },
        ],
      },
      hannahOS: async () => [{ id: "act_1", title: "Generate a system report", description: "Reads system status" }],
    });
    const kinds = outcome.groups.map((group) => group.kind);
    // In the fixed group order.
    expect(kinds).toEqual(KIND_ORDER.filter((kind) => kinds.includes(kind)));
    expect(kinds).toEqual(["setting", "action", "project", "chat", "note", "task", "skill", "device"]);
    const byKind = Object.fromEntries(outcome.groups.map((group) => [group.kind, group]));
    // The device copy of a project wins over its synced copy from the account.
    expect(byKind.project.results).toHaveLength(1);
    expect(byKind.project.results[0]).toMatchObject({ source: "device", title: "Report project" });
    expect(byKind.chat.results.map((item) => item.id)).toEqual(["pc_1", "m1"]);
    expect(byKind.note.results.map((item) => item.id)).toEqual(["n1"]);
    expect(byKind.setting.results[0].target).toEqual({ type: "navigate", screen: "settings", section: "privacy" });
    expect(byKind.task.results[0].target).toEqual({ type: "navigate", screen: "workforce", id: "task_1" });
    // A HANNAH action only opens Ask.
    expect(byKind.action.results[0].target).toEqual({ type: "ask", prompt: "Generate a system report" });
    // The server said device search failed: that group says so.
    expect(byKind.device.status).toBe("unavailable");
    expect(byKind.device.results).toEqual([]);
    expect(JSON.stringify(outcome)).not.toContain("Should be ignored");
    const url = String(fetcher.mock.calls[0][0]);
    expect(url).toContain("https://hannah.test/api/search?");
    expect(new URL(url).searchParams.get("q")).toBe("report");
  });

  it("finds app screens by their page titles", async () => {
    const outcome = await UniversalSearch.search("skill", { isSignedIn: () => false, readers: emptyDevice });
    expect(outcome.groups[0].kind).toBe("screen");
    expect(outcome.groups[0].results[0]).toMatchObject({ title: "Skill Library", target: { type: "navigate", screen: "skills" } });
    const none = await UniversalSearch.search("page not found", { isSignedIn: () => false, readers: emptyDevice });
    expect(none.groups).toEqual([]);
  });
});

describe("failure isolation", () => {
  it("a failing account search marks its groups unavailable and the rest still show", async () => {
    const fetcher = vi.fn(async () => { throw new TypeError("offline"); });
    const outcome = await UniversalSearch.search("skill", { isSignedIn: () => true, fetcher, readers: emptyDevice });
    const screen = outcome.groups.find((group) => group.kind === "screen");
    expect(screen?.status).toBe("ok");
    expect(screen?.results.length).toBeGreaterThan(0);
    for (const kind of ["task", "skill", "bot", "device", "memory", "routine", "artifact"]) {
      expect(outcome.groups.find((group) => group.kind === kind)?.status).toBe("unavailable");
    }
  });

  it("a server error status counts as unavailable", async () => {
    const outcome = await UniversalSearch.search("skill", { isSignedIn: () => true, fetcher: serverFetch({ error: "x" }, 503), readers: emptyDevice });
    expect(outcome.groups.find((group) => group.kind === "task")?.status).toBe("unavailable");
  });

  it("a source that never answers times out without holding back the others", async () => {
    const hanging: SearchSource = { id: "slow", kinds: ["action"], search: () => new Promise(() => {}) };
    const throwing: SearchSource = { id: "bad", kinds: ["note"], search: () => { throw new Error("storage blocked"); } };
    const quick: SearchSource = { id: "quick", kinds: ["setting"], search: () => [{ kind: "setting", id: "s", title: "Sound", target: { type: "navigate", screen: "settings" } }] };
    const started = Date.now();
    const outcome = await runSearch("sound", [hanging, throwing, quick], { timeoutMs: 30 });
    expect(Date.now() - started).toBeLessThan(1_000);
    expect(outcome.groups.map((group) => [group.kind, group.status])).toEqual([["setting", "ok"], ["action", "unavailable"], ["note", "unavailable"]]);
  });

  it("leaves out projects and chats whose name looks like a secret", async () => {
    const token = "ghp_abcdefghijklmnopqrstuvwxyz0123456789";
    const outcome = await UniversalSearch.search("ghp", {
      isSignedIn: () => false,
      readers: {
        ...emptyDevice,
        projects: () => [{ id: "p1", name: `Deploy ${token}`, instructions: "" }],
        projectChats: () => [{ id: "c1", projectId: "p1", title: `Token ${token}` }],
      },
    });
    expect(JSON.stringify(outcome)).not.toContain(token);
    expect(outcome.groups.some((group) => group.kind === "project" || group.kind === "chat")).toBe(false);
  });

  it("a device store that throws doesn't hide screens", async () => {
    const outcome = await UniversalSearch.search("skill", { isSignedIn: () => false, readers: { ...emptyDevice, notes: () => { throw new Error("blocked"); } } });
    expect(outcome.groups.find((group) => group.kind === "screen")?.status).toBe("ok");
    expect(outcome.groups.find((group) => group.kind === "note")?.status).toBe("unavailable");
  });
});

describe("signed out", () => {
  it("never calls the server", async () => {
    const fetcher = serverFetch(serverBody);
    const outcome = await UniversalSearch.search("report", { isSignedIn: () => false, fetcher, readers: emptyDevice });
    expect(fetcher).not.toHaveBeenCalled();
    expect(outcome.groups.some((group) => group.kind === "task")).toBe(false);
  });

  it("uses the app's account session check by default", async () => {
    const api = await import("../services/api");
    const outcome = await UniversalSearch.search("report", { readers: emptyDevice });
    expect(api.apiFetch).not.toHaveBeenCalled();
    expect(outcome.groups).toEqual([]);
  });

  it("an empty query searches nothing", async () => {
    const fetcher = serverFetch(serverBody);
    expect(await UniversalSearch.search("   ", { isSignedIn: () => true, fetcher, readers: emptyDevice })).toEqual({ query: "", groups: [] });
    expect(fetcher).not.toHaveBeenCalled();
  });
});

describe("palette shortcut", () => {
  it("is Ctrl+K or Cmd+K, without Shift or Alt", () => {
    const key = (overrides: Partial<KeyboardEvent>) => ({ key: "k", ctrlKey: false, metaKey: false, shiftKey: false, altKey: false, ...overrides });
    expect(isPaletteShortcut(key({ ctrlKey: true }))).toBe(true);
    expect(isPaletteShortcut(key({ metaKey: true, key: "K" }))).toBe(true);
    expect(isPaletteShortcut(key({}))).toBe(false);
    expect(isPaletteShortcut(key({ ctrlKey: true, shiftKey: true }))).toBe(false);
    expect(isPaletteShortcut(key({ ctrlKey: true, key: "j" }))).toBe(false);
  });
});

describe("palette keyboard", () => {
  const state = { activeIndex: 0, count: 4, query: "rep" };
  it("arrows wrap, Page keys clamp, Enter chooses the active result, Escape closes", () => {
    expect(paletteKeyAction({ ...state, key: "ArrowDown" })).toEqual({ type: "move", to: 1 });
    expect(paletteKeyAction({ ...state, key: "ArrowUp" })).toEqual({ type: "move", to: 3 });
    expect(paletteKeyAction({ ...state, activeIndex: 3, key: "ArrowDown" })).toEqual({ type: "move", to: 0 });
    expect(paletteKeyAction({ ...state, key: "PageDown" })).toEqual({ type: "move", to: 3 });
    expect(paletteKeyAction({ ...state, activeIndex: 2, key: "PageUp" })).toEqual({ type: "move", to: 0 });
    expect(paletteKeyAction({ ...state, activeIndex: 2, key: "Enter" })).toEqual({ type: "choose", index: 2 });
    expect(paletteKeyAction({ ...state, key: "Escape" })).toEqual({ type: "close" });
  });

  it("Home/End move the active result only with an empty box or Ctrl; otherwise the caret moves", () => {
    expect(paletteKeyAction({ ...state, key: "Home" })).toBeNull();
    expect(paletteKeyAction({ ...state, key: "End", ctrlKey: true })).toEqual({ type: "move", to: 3 });
    expect(paletteKeyAction({ ...state, activeIndex: 2, query: "", key: "Home" })).toEqual({ type: "move", to: 0 });
  });

  it("with no results, Enter and arrows do nothing and other keys reach the input", () => {
    const none = { activeIndex: -1, count: 0, query: "zz" };
    expect(paletteKeyAction({ ...none, key: "Enter" })).toEqual({ type: "none" });
    expect(paletteKeyAction({ ...none, key: "ArrowDown" })).toEqual({ type: "none" });
    expect(paletteKeyAction({ ...none, key: "a" })).toBeNull();
    expect(paletteKeyAction({ ...none, key: "Tab" })).toBeNull();
  });

  it("Tab and Shift+Tab cycle inside the dialog", () => {
    // Order: [search box, Close].
    expect(trapTabIndex(0, 2, false)).toBe(1);
    expect(trapTabIndex(1, 2, false)).toBe(0);
    expect(trapTabIndex(0, 2, true)).toBe(1);
    expect(trapTabIndex(1, 2, true)).toBe(0);
    expect(trapTabIndex(-1, 2, false)).toBe(0);
    expect(trapTabIndex(-1, 2, true)).toBe(1);
    expect(trapTabIndex(-1, 0, false)).toBe(-1);
  });
});

describe("palette markup", () => {
  const outcome = {
    query: "report",
    groups: [
      { kind: "screen" as const, label: "Screens", status: "ok" as const, results: [
        { kind: "screen" as const, id: "skills", title: "Skill Library", source: "screens", rank: 1, target: { type: "navigate" as const, screen: "skills" as const } },
      ] },
      { kind: "action" as const, label: "HANNAH actions", status: "ok" as const, results: [
        { kind: "action" as const, id: "a1", title: "Generate a report", source: "hannah-os", rank: 1, target: { type: "ask" as const, prompt: "Generate a report" } },
      ] },
      { kind: "task" as const, label: "Tasks", status: "unavailable" as const, results: [] },
    ],
  };
  const render = (activeIndex: number) => renderToStaticMarkup(createElement(SearchPaletteView, {
    baseId: "p", query: "report", outcome, activeIndex, status: paletteStatus("report", false, outcome),
    onQueryChange: () => {}, onActivate: () => {}, onChoose: () => {}, onClose: () => {},
  }));

  it("is a modal dialog with a combobox pointing at the active option", () => {
    const html = render(1);
    expect(html).toContain('role="dialog"');
    expect(html).toContain('aria-modal="true"');
    expect(html).toMatch(/role="combobox"[^>]*aria-expanded="true"[^>]*aria-controls="p-list"/);
    expect(html).toContain('aria-activedescendant="p-opt-1"');
    expect(html).toMatch(/id="p-opt-1" role="option" aria-selected="true"/);
    expect(html).toMatch(/id="p-opt-0" role="option" aria-selected="false"/);
    expect(html).toContain("nothing runs until you approve");
  });

  it("marks an unavailable group and announces it in the live region", () => {
    const html = render(0);
    expect(html).toMatch(/Tasks<\/span><span[^>]*>unavailable<\/span>/);
    expect(html).toMatch(/aria-live="polite"[^>]*>2 results; Tasks unavailable\.</);
    expect(paletteStatus("zz", false, { query: "zz", groups: [outcome.groups[2]] })).toBe("No results. Tasks unavailable.");
    expect(paletteStatus("", false, outcome)).toMatch(/^Type to search/);
    expect(paletteStatus("zz", true, outcome)).toBe("Searching…");
  });

  it("with no active option, the combobox names none", () => {
    const html = renderToStaticMarkup(createElement(SearchPaletteView, {
      baseId: "p", query: "", outcome: { query: "", groups: [] }, activeIndex: -1, status: "",
      onQueryChange: () => {}, onActivate: () => {}, onChoose: () => {}, onClose: () => {},
    }));
    expect(html).not.toContain("aria-activedescendant");
    expect(html).toContain('aria-expanded="false"');
  });
});
