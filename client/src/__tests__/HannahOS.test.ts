import { mkdtempSync, rmSync } from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { IntelligenceClient, intelligenceSocketPath, RpcConnection } from "../../electron-hannah-os-client";
import SystemPage, { notMeasurable, PlanView, SYSTEM_EXAMPLES, UnavailableNotice, ValueView } from "../components/SystemPage";
import {
  describePlan, formatValue, groupBy, HannahOS, HannahOSError, isHandedToRobots, listFrom, needsPassword, normalizeHello, normalizePlan,
  RISK_MEANING, riskLabel, stepOutcome, type HannahOSBridge,
} from "../services/HannahOS";
import { encodeRequest, INTELLIGENCE_METHOD_NAMES, LineDecoder, MAX_LINE_BYTES, parseAnswer, utf8Length, validateCall } from "../services/hannahOSProtocol";

const HASH = "a".repeat(64);

/** A plan as hannah_os/plan.py Plan.to_json() writes it. */
function rawPlan(over: Record<string, unknown> = {}) {
  return {
    id: "3f2a9c1b7d4e5f60", hash: HASH, request: "Prepare this computer for ROS development", understood: "Install the ROS 2 development tools and check them.",
    capabilities: ["packages", "robots"], inspected: [{ action: "process.top", result: [{ pid: 412, name: "gnome-shell", memoryBytes: 412_000_000, cpuPercent: 3.2 }] }, { action: "sensors.temperatures", result: { cpu: 61.5, nvme: 44 } }],
    steps: [
      { action: "package.install", params: { packages: ["ros-jazzy-desktop"] }, why: "ROS 2 itself.", risk: "privileged", decision: { allowed: true, needsConfirmation: true, polkitAction: "org.hannah.os.privileged", reason: "Needs an administrator (org.hannah.os.privileged) after you confirm it." }, status: "proposed", result: null, verification: null, error: null },
      { action: "files.mkdir", params: { path: "~/ros_ws/src" }, why: "A workspace.", risk: "user", decision: { allowed: true, needsConfirmation: true, polkitAction: null, reason: "Changes only your own files or session; confirm it first." }, status: "proposed", result: null, verification: null, error: null },
      { action: "robot.mission.start", params: { mission: "patrol" }, why: "You asked to start it.", risk: "safety-critical", decision: { allowed: false, needsConfirmation: false, polkitAction: null, reason: "Robot and machine motion is never run by the broker; it goes through the robot's safety chain and approval." }, status: "proposed", result: null, verification: null, error: null },
    ],
    source: "rules", workspace: "default", created: 1_700_000_000, status: "proposed", notes: [], report: null, needsApproval: true,
    ...over,
  };
}

describe("HANNAH OS protocol", () => {
  it("allows only the Intelligence Service's methods", () => {
    expect(INTELLIGENCE_METHOD_NAMES).toContain("intelligence.approve");
    expect(validateCall("broker.run", {}).ok).toBe(false);
    expect(validateCall("intelligence.hello", undefined)).toEqual({ ok: true, params: {} });
    expect(validateCall(42, {}).ok).toBe(false);
  });

  it("checks parameter names, types and sizes", () => {
    expect(validateCall("intelligence.ask", { text: "  is it hot?  " })).toEqual({ ok: true, params: { text: "is it hot?" } });
    expect(validateCall("intelligence.ask", { text: "" }).ok).toBe(false);
    expect(validateCall("intelligence.ask", { text: "x".repeat(4001) }).ok).toBe(false);
    expect(validateCall("intelligence.ask", { text: "hi", shell: "rm -rf /" }).ok).toBe(false);
    expect(validateCall("intelligence.ask", { text: "hi", workspace: "../etc" }).ok).toBe(false);
    expect(validateCall("intelligence.ask", [1]).ok).toBe(false);
    expect(validateCall("intelligence.approve", { plan_id: "p1", plan_hash: "abc" }).ok).toBe(false);
    expect(validateCall("intelligence.approve", { plan_id: "p1", plan_hash: HASH, steps: [0, 0, 2] })).toEqual({ ok: true, params: { plan_id: "p1", plan_hash: HASH, steps: [0, 2] } });
    expect(validateCall("intelligence.approve", { plan_id: "p1", plan_hash: HASH, steps: [-1] }).ok).toBe(false);
    expect(validateCall("intelligence.approve", { plan_hash: HASH }).ok).toBe(false);
    expect(validateCall("memory.forget", { id: 7 }).ok).toBe(true);
    expect(validateCall("memory.forget", { id: { $ne: 1 } }).ok).toBe(false);
    expect(validateCall("memory.remember", { text: "likes tea", kind: "Pref!" }).ok).toBe(false);
  });

  it("frames requests and refuses ones over 1 MiB", () => {
    expect(encodeRequest(1, "intelligence.hello", {})).toBe('{"id":1,"method":"intelligence.hello","params":{}}\n');
    expect(() => encodeRequest(2, "memory.remember", { text: "x".repeat(MAX_LINE_BYTES) })).toThrow(/1 MiB/);
    expect(utf8Length("aé€😀")).toBe(1 + 2 + 3 + 4);
  });

  it("splits a stream into lines across chunks and refuses an oversized line", () => {
    const decoder = new LineDecoder(32);
    expect(decoder.push('{"id":1,')).toEqual([]);
    expect(decoder.push('"result":2}\n{"id":2,"result":3}\n\n')).toEqual(['{"id":1,"result":2}', '{"id":2,"result":3}']);
    expect(() => decoder.push("x".repeat(40))).toThrow(/larger than 1 MiB/);
    expect(decoder.push('{"id":3,"result":1}\r\n')).toEqual(['{"id":3,"result":1}']);
  });

  it("reads answers and errors", () => {
    expect(parseAnswer('{"id":4,"result":{"ok":1}}')).toEqual({ id: 4, result: { ok: 1 } });
    expect(parseAnswer('{"id":5,"error":{"code":"refused","message":"no","data":{"x":1}}}')).toEqual({ id: 5, error: { code: "refused", message: "no", data: { x: 1 } } });
    expect(() => parseAnswer("not json")).toThrow();
    expect(() => parseAnswer('{"result":1}')).toThrow();
  });
});

describe("the desktop app's socket client", () => {
  let dir = "";
  let server: net.Server | null = null;
  const sockets = new Set<net.Socket>();

  beforeEach(() => { dir = mkdtempSync(path.join(os.tmpdir(), "hos-")); });
  afterEach(async () => {
    for (const socket of sockets) socket.destroy();
    sockets.clear();
    await new Promise<void>((resolve) => (server ? server.close(() => resolve()) : resolve()));
    server = null;
    rmSync(dir, { recursive: true, force: true });
  });

  /** A stand-in for hannah_os/rpc.py: answers each line with handler(request). */
  function serve(handler: (request: { id: number; method: string; params: Record<string, unknown> }, socket: net.Socket) => unknown) {
    const file = path.join(dir, "intelligence.sock");
    server = net.createServer((socket) => {
      sockets.add(socket);
      socket.setEncoding("utf8");
      const decoder = new LineDecoder();
      socket.on("data", (chunk: string) => {
        for (const line of decoder.push(chunk)) {
          const request = JSON.parse(line);
          const answer = handler(request, socket);
          if (answer !== undefined) socket.write(`${JSON.stringify(answer)}\n`);
        }
      });
    });
    return new Promise<string>((resolve) => server!.listen(file, () => resolve(file)));
  }

  it("finds the socket where hannah_os/api.py puts it", () => {
    expect(intelligenceSocketPath({ HANNAH_OS_INTELLIGENCE_SOCKET: "/tmp/x.sock" }, 1000)).toBe("/tmp/x.sock");
    expect(intelligenceSocketPath({ XDG_RUNTIME_DIR: "/run/user/1000" }, 1000)).toBe("/run/user/1000/hannah/intelligence.sock");
    expect(intelligenceSocketPath({}, 1000)).toBe("/run/hannah/user/1000/hannah/intelligence.sock");
  });

  it("matches answers to requests by id, out of order", async () => {
    const held: Array<() => void> = [];
    const file = await serve((request, socket) => {
      if (request.method === "intelligence.plans") { held.push(() => socket.write(`${JSON.stringify({ id: request.id, result: ["late"] })}\n`)); return undefined; }
      return { id: request.id, result: { method: request.method, params: request.params } };
    });
    const connection = new RpcConnection(file);
    const slow = connection.call("intelligence.plans", {});
    const fast = await connection.call("system.summary", {});
    expect(fast).toEqual({ ok: true, result: { method: "system.summary", params: {} } });
    held.forEach((release) => release());
    expect(await slow).toEqual({ ok: true, result: ["late"] });
    connection.close();
  });

  it("passes service errors through, times out, and reconnects after the service restarts", async () => {
    const file = await serve((request) => (request.method === "intelligence.cancel" ? { id: request.id, error: { code: "unknown-action", message: "No such plan." } } : request.method === "intelligence.plans" ? undefined : { id: request.id, result: "ok" }));
    const connection = new RpcConnection(file);
    expect(await connection.call("intelligence.cancel", { plan_id: "x" })).toEqual({ ok: false, error: { code: "unknown-action", message: "No such plan." } });
    const timedOut = await connection.call("intelligence.plans", {}, 50);
    expect(timedOut.ok === false && timedOut.error.code).toBe("timeout");
    expect(connection.inFlight).toBe(0);
    for (const socket of sockets) socket.destroy();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(await connection.call("intelligence.hello", {})).toEqual({ ok: true, result: "ok" });
    connection.close();
  });

  it("fails waiting calls when the service sends more than 1 MiB on one line", async () => {
    const file = await serve((request, socket) => { socket.write(`{"id":${request.id},"result":"${"x".repeat(MAX_LINE_BYTES)}"}\n`); return undefined; });
    const connection = new RpcConnection(file);
    const answer = await connection.call("memory.export", {});
    expect(answer.ok === false && answer.error.code).toBe("too-large");
    connection.close();
  });

  it("validates before sending and reports a missing service", async () => {
    let seen = 0;
    const file = await serve((request) => { seen += 1; return { id: request.id, result: request.params }; });
    const client = new IntelligenceClient(() => file);
    expect(client.available()).toBe(true);
    const refused = await client.call("broker.run", { action: "service.restart" });
    expect(refused.ok === false && refused.error.code).toBe("invalid-params");
    expect(seen).toBe(0);
    expect(await client.call("intelligence.approve", { plan_id: "p1", plan_hash: HASH })).toEqual({ ok: true, result: { plan_id: "p1", plan_hash: HASH } });
    client.close();
    const missing = new IntelligenceClient(() => path.join(dir, "nothing.sock"));
    expect(missing.available()).toBe(false);
    const answer = await missing.call("intelligence.hello", {});
    expect(answer.ok === false && answer.error.code).toBe("not-connected");
  });
});

describe("HannahOS service", () => {
  function fakeBridge(answers: Record<string, unknown>) {
    const call = vi.fn(async (method: string, _params?: Record<string, unknown>) => {
      const answer = answers[method];
      if (answer instanceof Error) return { ok: false as const, error: { code: "refused", message: answer.message } };
      return { ok: true as const, result: answer };
    });
    const bridge: HannahOSBridge = { available: async () => true, call };
    vi.stubGlobal("window", { hannahOS: bridge, location: { search: "", pathname: "/system", hash: "" } });
    return call;
  }

  it("is unavailable without the desktop bridge", async () => {
    expect(await HannahOS.available()).toBe(false);
    await expect(HannahOS.hello()).rejects.toMatchObject({ code: "not-connected" });
  });

  it("approves with the plan's id and hash, and nothing else", async () => {
    const call = fakeBridge({ "intelligence.ask": rawPlan(), "intelligence.approve": rawPlan({ status: "done", report: "Installed and checked." }) });
    expect(await HannahOS.available()).toBe(true);
    const plan = await HannahOS.ask("Prepare this computer for ROS development");
    expect(call).toHaveBeenLastCalledWith("intelligence.ask", { text: "Prepare this computer for ROS development" });
    const done = await HannahOS.approve(plan);
    expect(call).toHaveBeenLastCalledWith("intelligence.approve", { plan_id: "3f2a9c1b7d4e5f60", plan_hash: HASH });
    expect(done.report).toBe("Installed and checked.");
  });

  it("turns a service error into a HannahOSError with its code", async () => {
    fakeBridge({ "intelligence.cancel": new Error("Already approved.") });
    const failure = await HannahOS.cancel({ id: "p1" }).catch((error) => error);
    expect(failure).toBeInstanceOf(HannahOSError);
    expect(failure).toMatchObject({ code: "refused", message: "Already approved." });
  });

  it("refuses a plan without a valid hash", () => {
    expect(() => normalizePlan(rawPlan({ hash: "short" }))).toThrow(/hash/);
    expect(() => normalizePlan({ hash: HASH, steps: [] })).toThrow(/id/);
  });

  it("describes a plan's risks: passwords, robot hand-off, the highest risk", () => {
    const plan = normalizePlan(rawPlan());
    const description = describePlan(plan);
    expect(description).toMatchObject({ stepCount: 3, runnable: 2, passwordSteps: 1, handedOff: 1, highestRisk: "safety-critical", finished: false });
    expect(description.summary).toBe("3 steps, 1 needs your administrator password, 1 handed to Robots.");
    expect(needsPassword(plan.steps[0])).toBe(true);
    expect(needsPassword(plan.steps[1])).toBe(false);
    expect(isHandedToRobots(plan.steps[2])).toBe(true);
    expect(riskLabel("destructive")).toBe("Can't be undone");
    expect(RISK_MEANING.privileged).toContain("administrator's password");
    expect(describePlan(normalizePlan(rawPlan({ steps: [] }))).summary).toMatch(/only looked/);
  });

  it("says what happened to each step", () => {
    const [step] = normalizePlan(rawPlan()).steps;
    expect(stepOutcome(step).kind).toBe("pending");
    expect(stepOutcome({ ...step, status: "done", verification: { verified: true, detail: "dpkg lists ros-jazzy-desktop" } })).toMatchObject({ kind: "verified", detail: "dpkg lists ros-jazzy-desktop" });
    expect(stepOutcome({ ...step, status: "done", verification: { verified: false, detail: "not listed" } }).kind).toBe("unverified");
    expect(stepOutcome({ ...step, status: "failed", error: { message: "polkit didn't authorize it." } })).toMatchObject({ kind: "failed", detail: "polkit didn't authorize it." });
  });

  it("reads hello in its possible shapes and formats measured values honestly", () => {
    expect(normalizeHello({ protocolVersion: 1, privacy: "local", model: { name: "qwen2.5:7b" }, modelReachable: false })).toMatchObject({ protocolVersion: 1, privacy: "local", model: "qwen2.5:7b", modelReachable: false });
    expect(normalizeHello({})).toMatchObject({ privacy: null, model: null, modelReachable: null });
    expect(formatValue("usedBytes", 8 * 1024 ** 3)).toBe("8.0 GB");
    expect(formatValue("cpuPercent", 12.34)).toBe("12.3%");
    expect(formatValue("celsius", 61.55)).toBe("61.6 °C");
    expect(formatValue("battery", null)).toBe("not measurable");
    expect(notMeasurable(null)).toBe("");
    expect(notMeasurable({ measurable: false, reason: "No battery." })).toBe("No battery.");
    expect(notMeasurable({ percent: 80 })).toBeNull();
    expect(groupBy(listFrom({ devices: [{ bus: "usb", name: "a" }, { bus: "i2c", name: "b" }, { bus: "usb", name: "c" }] }, "devices"), "bus").map(([bus, items]) => [bus, items.length])).toEqual([["usb", 2], ["i2c", 1]]);
  });
});

describe("This computer screen", () => {
  const render = (element: Parameters<typeof renderToStaticMarkup>[0]) => renderToStaticMarkup(element);

  it("explains it works only on HANNAH OS when there's no bridge, with no data of its own", () => {
    const html = render(createElement(SystemPage));
    expect(html).toContain("This computer");
    expect(html).toContain("Only in the HANNAH desktop app on HANNAH OS");
    expect(html).toContain('href="/hannah-os"');
    expect(html).not.toContain("Ask HANNAH to do something");
    expect(html).not.toContain("CPU");
    expect(render(createElement(UnavailableNotice))).toContain("macOS, Windows or Android");
  });

  it("checks for the service first when the bridge is there", () => {
    vi.stubGlobal("window", { hannahOS: { available: async () => true, call: async () => ({ ok: true, result: null }) }, location: { search: "" } });
    expect(render(createElement(SystemPage))).toContain("Looking for HANNAH OS");
  });

  it("shows the plan: understood, inspected as tables, each step's risk and rule, the password note and the robot hand-off", () => {
    const plan = normalizePlan(rawPlan());
    const html = render(createElement(PlanView, { plan, phase: "planned" }));
    expect(html).toContain("Install the ROS 2 development tools and check them.");
    expect(html).toContain("<th scope=\"col\"");
    expect(html).toContain("gnome-shell");
    expect(html).toContain("393 MB");
    expect(html).toContain("61.5 °C");
    expect(html).toContain("System change");
    expect(html).toContain("Your files");
    expect(html).toContain("Robot motion");
    expect(html).toContain("Needs an administrator (org.hannah.os.privileged) after you confirm it.");
    expect(html).toContain("Needs your administrator password");
    expect(html).toContain("Handed to Robots");
    expect(html).toContain('href="/robotics"');
    expect(html).toContain("Approve and run");
    expect(html).toContain("Cancel");
    expect(html).toContain(`data-plan-hash="${HASH}"`);
  });

  it("waits for the system's password dialog while a privileged plan is approved", () => {
    const plan = normalizePlan(rawPlan());
    const html = render(createElement(PlanView, { plan, phase: "approving" }));
    expect(html).toContain("Waiting for your password in the system dialog");
    expect(html).not.toContain("Approve and run");
    const userOnly = normalizePlan(rawPlan({ steps: [rawPlan().steps[1]] }));
    expect(render(createElement(PlanView, { plan: userOnly, phase: "approving" }))).toContain("Running the approved steps");
  });

  it("shows results with ticks and crosses, and the report", () => {
    const base = rawPlan();
    const steps = base.steps as Array<Record<string, unknown>>;
    const plan = normalizePlan({ ...base, status: "done", report: "1 step done and checked, 1 failed.", steps: [
      { ...steps[0], status: "done", verification: { verified: true, detail: "dpkg lists ros-jazzy-desktop", observed: null } },
      { ...steps[1], status: "failed", error: { code: "failed", message: "The folder exists and isn't empty." } },
      steps[2],
    ] });
    const html = render(createElement(PlanView, { plan, phase: "finished" }));
    expect(html).toContain('data-outcome="verified"');
    expect(html).toContain("Done and checked: dpkg lists ros-jazzy-desktop");
    expect(html).toContain('data-outcome="failed"');
    expect(html).toContain("The folder exists and isn&#x27;t empty.");
    expect(html).toContain("1 step done and checked, 1 failed.");
    expect(html).not.toContain("Approve and run");
  });

  it("offers the specification's example requests", () => {
    expect(SYSTEM_EXAMPLES).toHaveLength(8);
    expect(SYSTEM_EXAMPLES).toContain("Why did this service fail?");
  });

  it("renders unknown values without inventing them", () => {
    expect(render(createElement(ValueView, { value: null }))).toContain("not measurable");
    expect(render(createElement(ValueView, { value: [] }))).toContain("none");
  });
});
