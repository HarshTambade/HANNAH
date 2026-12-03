import { afterEach, describe, expect, it, vi } from "vitest";
import { _proposedPlans, getComputerTools } from "../services/HannahOSTools";

const plan = (over: Record<string, unknown> = {}) => ({
  id: "p1", hash: "a".repeat(64), request: "restart cups", understood: "Restart cups.service", capabilities: ["services"], inspected: [],
  steps: [{ action: "service.restart", params: { unit: "cups.service" }, why: "Stops and starts cups.service.", risk: "privileged",
    decision: { allowed: true, needsConfirmation: true, polkitAction: "org.hannah.os.privileged", reason: "Needs an administrator." },
    status: "proposed", result: null, verification: null, error: null }],
  source: "rules", status: "proposed", notes: [], report: null, needsApproval: true, ...over,
});

function bridge(answers: Record<string, unknown>) {
  const calls: Array<[string, Record<string, unknown> | undefined]> = [];
  vi.stubGlobal("window", { hannahOS: {
    available: async () => true,
    call: async (method: string, params?: Record<string, unknown>) => { calls.push([method, params]); return { ok: true, result: answers[method] }; },
  } });
  return calls;
}

afterEach(() => {
  vi.unstubAllGlobals();
  _proposedPlans.clear();
});

describe("HANNAH OS chat tools", () => {
  it("are offered only where the desktop bridge exists", () => {
    expect(getComputerTools()).toEqual([]);
    bridge({});
    expect(getComputerTools().map((tool) => tool.name)).toEqual(["computer_task", "computer_task_approve", "computer_app_info", "computer_app_plan"]);
  });

  it("propose a plan, then approve it with the hash kept by the app, never one from the model", async () => {
    const done = plan({ status: "done", report: "Restarted.", steps: [{ ...plan().steps[0], status: "done", verification: { verified: true, detail: "active" } }] });
    const calls = bridge({ "intelligence.ask": plan(), "intelligence.approve": done });
    const [ask, approve] = getComputerTools();
    expect(approve.requiresApproval).toBe(true);
    const proposedResult = await ask.execute({ request: "restart the printer service" }) as { planId: string; needsApproval: boolean; steps: Array<{ risk: string }> };
    expect(proposedResult).toMatchObject({ planId: "p1", needsApproval: true });
    expect(proposedResult.steps[0].risk).toBe("System change");
    expect(approve.approvalDetails?.({ planId: "p1" })).toMatchObject({ password: expect.stringContaining("administrator password") });
    const result = await approve.execute({ planId: "p1", hash: "b".repeat(64) }) as { status: string; steps: Array<{ outcome: string }> };
    expect(calls.at(-1)).toEqual(["intelligence.approve", { plan_id: "p1", plan_hash: "a".repeat(64) }]);
    expect(result.status).toBe("done");
    expect(result.steps[0].outcome).toBe("Done and checked");
  });

  it("refuse to approve a plan this conversation didn't propose, or one already finished", async () => {
    const calls = bridge({ "intelligence.ask": plan({ status: "done" }) });
    const [ask, approve] = getComputerTools();
    expect(await approve.execute({ planId: "nope" })).toMatchObject({ error: expect.stringContaining("wasn't proposed") });
    await ask.execute({ request: "which app uses the most memory" });
    expect(await approve.execute({ planId: "p1" })).toMatchObject({ error: expect.stringContaining("already done") });
    expect(calls.filter(([method]) => method === "intelligence.approve")).toHaveLength(0);
  });
});

const installStep = {
  action: "apps.install", params: { source: "flatpak", id: "org.gimp.GIMP" }, why: "Installs org.gimp.GIMP from flatpak.", risk: "privileged",
  decision: { allowed: true, needsConfirmation: true, polkitAction: "org.hannah.os.privileged", reason: "Needs an administrator." },
  status: "proposed", result: null, verification: null, error: null,
  package: { source: "flatpak", id: "org.gimp.GIMP", origin: "flathub", verified: true, permissions: ["Can read and change all your files and most of the system."], broadPermissions: true },
};

describe("HANNAH OS app tools", () => {
  const tool = (name: string) => getComputerTools().find((item) => item.name === name)!;

  it("look a package up read-only, refusing injected ids before calling HANNAH OS", async () => {
    const calls = bridge({ "apps.info": { source: "flatpak", id: "org.gimp.GIMP", name: "GIMP", installed: false, origin: "flathub", verified: true,
      permissions: { summary: ["Uses the network."], broad: false }, desktopEntries: [{ id: "org.gimp.GIMP.desktop", name: "GIMP" }], unknown: [], errors: {} } });
    const info = tool("computer_app_info");
    expect(info.requiresApproval).toBeFalsy();
    expect(await info.execute({ source: "flatpak", id: "org.gimp.GIMP" })).toMatchObject({ source: "flatpak, flathub (verified)", permissions: "Uses the network.",
      apps: [{ desktopId: "org.gimp.GIMP.desktop", name: "GIMP" }] });
    expect(await info.execute({ source: "apt", id: "vlc; reboot" })).toMatchObject({ error: expect.any(String) });
    expect(await info.execute({ source: "pip", id: "requests" })).toMatchObject({ error: expect.any(String) });
    expect(calls).toHaveLength(1);
  });

  it("propose app plans that run only through computer_task_approve, whose card shows the source and permissions", async () => {
    const calls = bridge({ "apps.plan": plan({ id: "p2", request: "apps install flatpak org.gimp.GIMP", steps: [installStep] }) });
    const propose = tool("computer_app_plan");
    expect(propose.requiresApproval).toBeFalsy();
    const proposed = await propose.execute({ op: "install", source: "flatpak", id: "org.gimp.GIMP" }) as { planId: string; steps: Array<{ package?: { source: string; permissions: string } }> };
    expect(calls).toEqual([["apps.plan", { op: "install", source: "flatpak", id: "org.gimp.GIMP" }]]);
    expect(proposed.planId).toBe("p2");
    expect(proposed.steps[0].package).toEqual({ source: "flatpak, flathub (verified)", permissions: "Can read and change all your files and most of the system.", problem: undefined });
    const details = tool("computer_task_approve").approvalDetails?.({ planId: "p2" }) as Record<string, string>;
    expect(details.packages).toContain("org.gimp.GIMP: from flatpak, flathub (verified). Permissions: Can read and change all your files");
    for (const bad of [{ op: "launch", desktopId: "vlc" }, { op: "launch", desktopId: "../vlc.desktop" }, { op: "install", source: "apt", id: "$(reboot)" },
      { op: "update", source: "pip" }, { op: "shell", command: "sh" }]) {
      expect(await propose.execute(bad), JSON.stringify(bad)).toMatchObject({ error: expect.any(String) });
    }
    expect(calls).toHaveLength(1);
    expect(calls.some(([method]) => method === "intelligence.approve")).toBe(false);
  });
});
