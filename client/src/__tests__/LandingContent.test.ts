import { createRequire } from "node:module";
import { describe, expect, it } from "vitest";
import { AUTOMATION } from "../content/landing";

// The site's integration list must match the engine: every listed step exists, with the same status.
const require = createRequire(import.meta.url);
const { REGISTRY } = require("../../../server/workflows/nodes.js") as { REGISTRY: Map<string, { status: string; label: string }> };

describe("landing automation content", () => {
  it("names only steps the workflow engine has, with their real status", () => {
    for (const item of AUTOMATION.integrations) {
      const node = REGISTRY.get(item.type);
      expect(node, `${item.name} (${item.type}) isn't a workflow node`).toBeTruthy();
      expect(item.status, `${item.name} is listed as ${item.status} but the engine says ${node!.status}`).toBe(node!.status);
    }
  });
});

describe("landing model and agent content", () => {
  it("lists Auto's routing modes exactly as the app defines them", async () => {
    const { ROUTING_MODES: app } = await import("../services/ModelRouting");
    const { ROUTING_MODES: site } = await import("../content/landing");
    expect(site.map(([label, text]) => ({ label, description: text }))).toEqual(app.map(({ label, description }) => ({ label, description })));
  });

  it("names only cloud providers the server supports", async () => {
    const { MODEL_PROVIDERS } = await import("../content/landing");
    const { listProviders } = require("../../../server/providers/catalog.js") as { listProviders: () => Array<{ label: string; local?: boolean }> };
    const labels = listProviders().map((provider) => provider.label.replace(/ \(.*\)$/, ""));
    for (const name of MODEL_PROVIDERS.cloud) expect(labels, `${name} isn't a server provider`).toContain(name);
  });

  it("marks the desktop workflow steps with the engine's status", async () => {
    const { AGENTS } = await import("../content/landing");
    expect(AGENTS.computer.find((item) => item.name === "Desktop tasks from workflows")?.status).toBe(REGISTRY.get("device.browser")!.status);
  });
});

describe("landing devices content", () => {
  it("names only protocols the hub has an adapter for, and keeps saying no physical device was tested", async () => {
    const { DEVICES, FAQS, ROADMAP } = await import("../content/landing");
    const profiles = require("../../../server/devices/profiles.js") as { ADAPTERS: Record<string, unknown>; NOT_BUILT: Record<string, string>; builtin: () => Array<Record<string, unknown>>; compatibility: (profile: unknown) => { level: string } };
    expect(DEVICES.protocols.map((item) => item.id).sort()).toEqual(Object.keys(profiles.ADAPTERS).sort());
    for (const item of DEVICES.notBuilt) expect(profiles.NOT_BUILT[item.id], item.label).toBeTruthy();
    // "None is called plug and play" has to be true of what ships.
    expect(profiles.builtin().some((profile) => profiles.compatibility(profile).level === "plug-and-play")).toBe(false);
    expect(profiles.builtin().every((profile) => profile.simulated === true)).toBe(true);
    expect(DEVICES.status).toBe("beta");
    const limits = DEVICES.limits.join(" ");
    expect(limits).toMatch(/No physical device has been connected/);
    expect(limits).toMatch(/none is called plug and play/);
    expect(limits).toMatch(/No HANNAH OS image has been released yet/);
    expect(limits).toMatch(/not a safety system/);
    expect(FAQS.find((item) => /lights, plugs and sensors/.test(item.q))?.a).toMatch(/with real ones it is untested/);
    expect(ROADMAP[0][1]).toMatch(/simulated/);
  });
});

describe("landing robotics content", () => {
  it("names only capabilities the robot contract has as implemented, and keeps saying it is simulation only", async () => {
    const { ROBOTICS, FAQS, ROADMAP, CAPABILITIES } = await import("../content/landing");
    const contract = require("../../../server/robotics/contract.js") as { capability: (id: string) => { status: string } | undefined };
    for (const item of ROBOTICS.capabilities) expect(contract.capability(item.id)?.status, `${item.label} (${item.id})`).toBe("implemented");
    // Nothing on the site may read as if a physical robot had been driven.
    expect(ROBOTICS.status).toBe("beta");
    expect(ROBOTICS.limits.join(" ")).toMatch(/built-in simulators/);
    expect(ROBOTICS.limits.join(" ")).toMatch(/No physical robot has been connected/);
    expect(ROBOTICS.limits.join(" ")).toMatch(/not safety-certified.*not an emergency stop/);
    expect(FAQS.find((item) => item.q === "Can HANNAH control a robot?")?.a).toMatch(/on real hardware, not yet/);
    expect(ROADMAP.some(([title]) => /Gazebo and on real hardware/.test(title))).toBe(true);
    expect(CAPABILITIES.find((item) => /Robots/.test(item.title))?.description).toMatch(/not yet run on a physical robot/);
    // The steps a commissioning needs, as the site says them.
    const { ORDER } = require("../../../server/robotics/commissioning.js") as { ORDER: string[] };
    expect(ROBOTICS.also.join(" ")).toContain(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"][ORDER.length] + " checks");
  });
});

describe("landing HANNAH OS content", () => {
  it("uses the server's own operating modes and command checks, and keeps saying nothing physical has run", async () => {
    const { HANNAH_OS, FAQS } = await import("../content/landing");
    const { MODES, MODE_IDS } = require("../../../server/robotics/autonomy.js") as { MODES: Record<string, { label: string }>; MODE_IDS: string[] };
    const { STEPS, STEP_TITLE } = require("../../../server/robotics/chain.js") as { STEPS: string[]; STEP_TITLE: Record<string, string> };
    expect(HANNAH_OS.modes.map(([label]) => label)).toEqual(MODE_IDS.map((id) => MODES[id].label));
    expect([...HANNAH_OS.chain]).toEqual(STEPS.map((step) => STEP_TITLE[step]));
    expect(HANNAH_OS.status).toBe("beta");
    const limits = HANNAH_OS.limits.join(" ");
    expect(limits).toMatch(/Nothing has run on a physical robot/);
    expect(limits).toMatch(/haven't been built or booted/);
    expect(limits).toMatch(/not safety-certified/);
    expect(FAQS.find((item) => item.q === "What is HANNAH OS?")?.a).toMatch(/no physical robot has been connected/);
  });

  it("names the editions the image build defines and the risk classes the app shows", async () => {
    const { HANNAH_OS } = await import("../content/landing");
    const { RISKS, RISK_LABEL, RISK_MEANING } = await import("../services/HannahOS");
    const { readFileSync } = await import("node:fs");
    const editions = JSON.parse(readFileSync(new URL("../../../hannah-os/images/editions.json", import.meta.url), "utf8")) as { editions: Array<{ id: string }> };
    expect(HANNAH_OS.editions.map((item) => item.id)).toEqual(editions.editions.map((item) => item.id));
    // The app's words, which are the broker's (hannah-os/platform/hannah_os/actions.py RISK_MEANING).
    expect(HANNAH_OS.risks.map(([label, meaning]) => [label, meaning])).toEqual(RISKS.map((risk) => [RISK_LABEL[risk], RISK_MEANING[risk]]));
  });
});
