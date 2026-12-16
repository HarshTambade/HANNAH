import { afterEach, describe, expect, it } from "vitest";
import { getPilotChatTools, PILOT_UNAVAILABLE, runPilotTool } from "../services/pilot/chatTool";
import type { PilotEngine, PilotRun } from "../services/pilot/protocol";
import { registerPilotEngine } from "../services/pilot/registry";

describe("pilot_run chat tool", () => {
  afterEach(() => registerPilotEngine(null));

  it("says plainly that Pilot isn't available off the desktop", async () => {
    registerPilotEngine(null);
    expect(getPilotChatTools().map((tool) => tool.name)).toEqual(["pilot_run"]);
    expect(await runPilotTool({ text: "open Notes" })).toEqual({ status: "unavailable", message: PILOT_UNAVAILABLE });
  });

  it("hands the task to the registered engine and reports the outcome honestly", async () => {
    const calls: Array<[string, unknown]> = [];
    const run: PilotRun = { id: "r", request: "open Notes", mode: "dry-run", state: "done", startedAt: 0, finishedAt: 1, steps: [{ line: 'open "Notes"', outcome: "dry-run", at: 1 }], summary: "Done.", error: null, sharing: null };
    registerPilotEngine({ run: async (text: string, options: unknown) => { calls.push([text, options]); return run; } } as unknown as PilotEngine);
    const result = await runPilotTool({ text: " open Notes ", mode: "dry-run" }) as { status: string; note: string; performed: number };
    expect(calls).toEqual([["open Notes", { mode: "dry-run" }]]);
    expect(result.status).toBe("done");
    expect(result.performed).toBe(0);
    expect(result.note).toMatch(/Dry run/);
    expect(await runPilotTool({ text: "x", mode: "yolo" })).toMatchObject({ status: "failed" });
    expect(await runPilotTool({})).toMatchObject({ status: "failed" });
    registerPilotEngine({ run: async () => ({ ...run, mode: "background", state: "failed", error: "No vision model." }) } as unknown as PilotEngine);
    expect(await runPilotTool({ text: "x" })).toMatchObject({ status: "failed", error: "No vision model.", note: expect.stringMatching(/did NOT finish/) });
  });
});
