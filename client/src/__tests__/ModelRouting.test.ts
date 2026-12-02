import { beforeEach, describe, expect, it, vi } from "vitest";

const fetchMock = vi.fn();
vi.mock("../services/api", () => ({
  apiUrl: (path: string) => `https://hannah.test${path}`,
  apiHeaders: (init?: HeadersInit) => new Headers(init),
  apiFetch: (...args: unknown[]) => fetchMock(...args),
}));

function memoryStorage(initial: Record<string, string> = {}) {
  const store = new Map(Object.entries(initial));
  return { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); }, removeItem: (key: string) => { store.delete(key); } };
}

const routing = () => import("../services/ModelRouting");
const estimate = (over: Record<string, unknown>) => ({ inputTokens: 100, outputTokens: 700, assumption: "about 700 reply tokens", usd: null, basis: "unverified", ...over });

describe("ModelRouting", () => {
  beforeEach(() => {
    vi.resetModules();
    fetchMock.mockReset();
    vi.stubGlobal("window", { localStorage: memoryStorage(), dispatchEvent: () => true });
    vi.stubGlobal("CustomEvent", class { constructor(readonly type: string, readonly init?: unknown) {} });
  });

  it("defaults to Balanced and cleans up stored values", async () => {
    const { readRoutingPreferences, DEFAULT_ROUTING } = await routing();
    expect(readRoutingPreferences()).toEqual(DEFAULT_ROUTING);
    vi.stubGlobal("window", { localStorage: memoryStorage({ "hannah.routing.v1": JSON.stringify({ mode: "turbo", providers: ["groq", "groq", "../x"], maxTier: "huge", confirmAboveUsd: -4 }) }), dispatchEvent: () => true });
    const cleaned = (await routing()).readRoutingPreferences();
    expect(cleaned).toEqual({ mode: "balanced", providers: ["groq"], maxTier: null, localOnly: false, confirmAboveUsd: 0.05 });
  });

  it("saves preferences and builds the server's routing field", async () => {
    const { saveRoutingPreferences, readRoutingPreferences, routingRequest } = await routing();
    saveRoutingPreferences({ mode: "private" });
    expect(routingRequest()).toEqual({ mode: "private" });
    saveRoutingPreferences({ mode: "custom", providers: ["groq", "openai"], maxTier: "strong", localOnly: true });
    expect(readRoutingPreferences().mode).toBe("custom");
    expect(routingRequest()).toEqual({ mode: "custom", providers: ["groq", "openai"], maxTier: "strong", localOnly: true });
    // Custom-only fields are not sent in other modes.
    saveRoutingPreferences({ mode: "budget" });
    expect(routingRequest()).toEqual({ mode: "budget" });
  });

  it("asks before sending only for a verified estimate at or above the threshold", async () => {
    const { needsCostConfirmation } = await routing();
    const threshold = { confirmAboveUsd: 0.05 };
    expect(needsCostConfirmation({ estimate: estimate({ usd: 0.08, basis: "verified" }) as never }, threshold)).toBe(true);
    expect(needsCostConfirmation({ estimate: estimate({ usd: 0.01, basis: "verified" }) as never }, threshold)).toBe(false);
    expect(needsCostConfirmation({ estimate: estimate({ usd: null, basis: "unverified" }) as never }, threshold)).toBe(false);
    expect(needsCostConfirmation({ estimate: estimate({ usd: 0, basis: "local" }) as never }, { confirmAboveUsd: 0 })).toBe(false);
    expect(needsCostConfirmation(null, threshold)).toBe(false);
  });

  it("never shows a number without a verified price", async () => {
    const { costLabel } = await routing();
    expect(costLabel(estimate({}) as never)).toBe("No verified price");
    expect(costLabel(estimate({ usd: 0, basis: "local" }) as never)).toMatch(/self-hosted/);
    expect(costLabel(estimate({ usd: 0.0123, basis: "verified", verified: "2026-11-01" }) as never)).toBe("about $0.01 (price checked 2026-11-01)");
    expect(costLabel(estimate({ usd: 0.00002, basis: "verified", verified: "2026-11-01" }) as never)).toMatch(/^under \$0\.0001/);
  });

  it("previews a route and surfaces the server's reason when there is none", async () => {
    const { previewRoute, RoutePreviewError, saveRoutingPreferences } = await routing();
    saveRoutingPreferences({ mode: "private" });
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ providerId: "ollama", model: "qwen3:8b", local: true }), { status: 200 }));
    const preview = await previewRoute([{ role: "user", content: "hi" }], { providerId: "groq", groqApiKey: "gsk_test" });
    expect(preview.providerId).toBe("ollama");
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("https://hannah.test/api/route/preview");
    expect(JSON.parse(init.body as string)).toEqual({ messages: [{ role: "user", content: "hi" }], routing: { mode: "private" }, provider: "groq" });
    expect(new Headers(init.headers).get("X-Groq-API-Key")).toBe("gsk_test");

    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ error: "Private mode only uses models on your own hardware…", code: "no_private_route" }), { status: 409 }));
    await expect(previewRoute([{ role: "user", content: "hi" }])).rejects.toMatchObject({ code: "no_private_route" });
    expect(RoutePreviewError).toBeDefined();
  });

  it("offers the server's eight modes, in order, with what each permits", async () => {
    const { ROUTING_MODES } = await routing();
    expect(ROUTING_MODES.map((mode) => mode.id)).toEqual(["balanced", "quality", "budget", "fastest", "local", "private", "offline", "custom"]);
    // Kept in step with server/router.js MODES (order aside).
    const { MODES } = (await import("../../../server/router.js")) as unknown as { MODES: string[] };
    expect([...ROUTING_MODES.map((mode) => mode.id)].sort()).toEqual([...MODES].sort());
    const byId = Object.fromEntries(ROUTING_MODES.map((mode) => [mode.id, mode]));
    expect(byId.local.label).toBe("Local only");
    expect(byId.local.description).toMatch(/not even to your local network/);
    expect(byId.private.description).toMatch(/your local network or a server you declared/);
    expect(byId.offline.description).toMatch(/nothing that needs the internet/);
  });

  it("saves and restores Local only and Offline, and sends them as the routing mode", async () => {
    const { saveRoutingPreferences, routingRequest } = await routing();
    const store = (window as unknown as { localStorage: Storage }).localStorage;
    saveRoutingPreferences({ mode: "local" });
    expect(JSON.parse(store.getItem("hannah.routing.v1")!).mode).toBe("local");
    expect(routingRequest()).toEqual({ mode: "local" });
    saveRoutingPreferences({ mode: "offline", confirmAboveUsd: 0.2 });
    // A fresh module (a reload) reads the same preference back.
    vi.resetModules();
    const reloaded = await routing();
    expect(reloaded.readRoutingPreferences()).toMatchObject({ mode: "offline", confirmAboveUsd: 0.2 });
    expect(reloaded.routingRequest()).toEqual({ mode: "offline" });
  });

  it("loads the capability matrix and shows unknown as unknown", async () => {
    const { loadCapabilityMatrix, capabilityText } = await routing();
    const matrix = [{ providerId: "ollama", providerLabel: "Ollama (local)", privacy: "this-device", healthy: null, latencyMs: null, samples: 0, models: [] }];
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ matrix }), { status: 200 }));
    expect(await loadCapabilityMatrix()).toEqual(matrix);
    expect((fetchMock.mock.calls[0] as [string])[0]).toBe("https://hannah.test/api/models?view=capabilities");
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ error: "nope" }), { status: 500 }));
    await expect(loadCapabilityMatrix()).rejects.toThrow("nope");

    expect(capabilityText(null)).toBe("unknown");
    expect(capabilityText(undefined)).toBe("unknown");
    expect(capabilityText(true)).toBe("yes");
    expect(capabilityText(false)).toBe("no");
    expect(capabilityText("json_schema")).toBe("JSON schema");
    expect(capabilityText("json_object")).toBe("JSON mode");
    expect(capabilityText(131072)).toBe("131,072");
    expect(capabilityText(128000)).toBe("128,000");
    expect(capabilityText(1048576)).toBe("1,048,576");
  });
});
