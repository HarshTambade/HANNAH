/**
 * "This computer" (/system): HANNAH OS's Intelligence Service from the app.
 *
 * The real bridge (window.hannahOS) exists only in the HANNAH desktop app on
 * HANNAH OS (client/electron-hannah-os.ts). These tests install a TEST DOUBLE
 * of it with page.addInitScript: a scripted service that answers with plans in
 * the shape hannah_os/plan.py writes, and records every call so the tests can
 * check what the screen sent. Nothing here talks to a real HANNAH OS.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const HASH = "b".repeat(64);

/** Installs the test double. `approve` waits until the test calls window.__testReleaseApproval(). */
async function installFakeHannahOS(page: Page) {
  await page.addInitScript((hash) => {
    // These tests are about /system: the HANNAH OS first run (components/firstrun) has already been finished.
    localStorage.setItem("hannah.os.firstRun.done.v1", "1");
    const step = (action: string, risk: string, decision: Record<string, unknown>, extra: Record<string, unknown> = {}) => ({ action, params: {}, why: "", risk, decision, status: "proposed", result: null, verification: null, error: null, ...extra });
    const plan = {
      id: "e2e0plan0000001", hash, request: "Prepare this computer for ROS development", understood: "Install the ROS 2 development tools, make a workspace, and start your approved patrol mission.",
      capabilities: ["packages", "files", "robots"],
      inspected: [{ action: "process.top", result: [{ pid: 812, name: "code", memoryBytes: 1_288_490_188, cpuPercent: 7.5 }, { pid: 77, name: "gnome-shell", memoryBytes: 401_000_000, cpuPercent: 2.1 }] }, { action: "sensors.temperatures", result: { cpu: 58.5, nvme: 41 } }],
      steps: [
        step("package.install", "privileged", { allowed: true, needsConfirmation: true, polkitAction: "org.hannah.os.privileged", reason: "Needs an administrator (org.hannah.os.privileged) after you confirm it." }, { params: { packages: ["ros-jazzy-desktop"] }, why: "ROS 2 itself." }),
        step("files.mkdir", "user", { allowed: true, needsConfirmation: true, polkitAction: null, reason: "Changes only your own files or session; confirm it first." }, { params: { path: "~/ros_ws/src" }, why: "A workspace for your packages." }),
        step("robot.mission.start", "safety-critical", { allowed: false, needsConfirmation: false, polkitAction: null, reason: "Robot and machine motion is never run by the broker; it goes through the robot's safety chain and approval." }, { params: { mission: "patrol" }, why: "You asked to start it." }),
      ],
      source: "model:qwen2.5-7b", workspace: "default", created: 1_764_000_000, status: "proposed", notes: [], report: null, needsApproval: true,
    };
    const done = {
      ...plan, status: "done", report: "ROS 2 is installed and ~/ros_ws/src exists. The patrol mission was not started here: start it from Robots.",
      steps: [
        { ...plan.steps[0], status: "done", verification: { verified: true, detail: "dpkg lists ros-jazzy-desktop 0.11.0", observed: null } },
        { ...plan.steps[1], status: "done", verification: { verified: true, detail: "The folder exists and is yours", observed: null } },
        { ...plan.steps[2], status: "refused" },
      ],
    };
    const calls: Array<{ method: string; params: unknown }> = [];
    let release: () => void = () => undefined;
    const answers: Record<string, unknown> = {
      "intelligence.hello": { protocolVersion: 1, privacy: "local", model: "qwen2.5-7b", modelReachable: true },
      "system.summary": { cpu: { usagePercent: 12.5, cores: 8 }, memory: { usedBytes: 6 * 1024 ** 3, totalBytes: 16 * 1024 ** 3 }, storage: { freeBytes: 210 * 1024 ** 3 }, temperature: { cpu: 58.5 }, battery: null, network: { online: true, interface: "wlp2s0" } },
      "devices.list": { devices: [{ bus: "usb", name: "Arduino Uno", path: "/dev/ttyACM0", capabilities: ["serial"], permissions: ["dialout group"], limitations: ["Writes need an administrator"] }, { bus: "i2c", name: "BME280", capabilities: ["temperature", "humidity"] }] },
      "apps.list": { apps: [{ source: "deb", name: "Firefox", id: "firefox", version: "128" }, { source: "flatpak", name: "Blender", id: "org.blender.Blender" }], skills: [{ name: "ROS setup", description: "Prepares a ROS 2 workspace." }] },
      "models.recommend": { models: [{ name: "qwen2.5-7b", reason: "Fits in 16 GB with room for your apps." }] },
      "memory.list": { memories: [{ id: "m1", text: "My robot is called Scout.", kind: "note", workspace: "default" }] },
      "memory.export": { memories: [] },
    };
    // A scripted stand-in for the desktop app's bridge: same two functions, same answer envelope.
    (window as unknown as Record<string, unknown>).hannahOS = {
      available: async () => true,
      call: async (method: string, params: Record<string, unknown>) => {
        calls.push({ method, params });
        if (method === "intelligence.ask") return { ok: true, result: plan };
        if (method === "intelligence.cancel") return { ok: true, result: { cancelled: true } };
        if (method === "intelligence.approve") {
          await new Promise<void>((resolve) => { release = resolve; });
          return params.plan_hash === hash ? { ok: true, result: done } : { ok: false, error: { code: "not-authorized", message: "The plan changed after it was shown." } };
        }
        if (method === "memory.forget") { answers["memory.list"] = { memories: [] }; return { ok: true, result: { forgotten: true } }; }
        return method in answers ? { ok: true, result: answers[method] } : { ok: false, error: { code: "unknown-method", message: `No method ${method}.` } };
      },
    };
    Object.assign(window, { __testHannahOSCalls: calls, __testReleaseApproval: () => release() });
  }, HASH);
}

const calls = (page: Page) => page.evaluate(() => (window as unknown as { __testHannahOSCalls: Array<{ method: string; params: Record<string, unknown> }> }).__testHannahOSCalls);

test("without HANNAH OS the screen says where it works and shows nothing else", async ({ page }) => {
  await page.goto("/system");
  await expect(page).toHaveTitle("This computer · HANNAH");
  await expect(page.getByRole("heading", { name: "This computer", level: 1 })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Only in the HANNAH desktop app on HANNAH OS" })).toBeVisible();
  await expect(page.getByRole("link", { name: "About HANNAH OS" })).toHaveAttribute("href", "/hannah-os");
  await expect(page.getByLabel("Ask HANNAH to do something on this computer")).toHaveCount(0);
  await expect(page.getByRole("tablist", { name: "This computer" })).toHaveCount(0);
  await page.getByRole("link", { name: "About HANNAH OS" }).click();
  await expect(page).toHaveURL(/\/hannah-os$/);
});

test("ask, read the plan, approve with its hash, wait for the password dialog, read the report", async ({ page }) => {
  await installFakeHannahOS(page);
  await page.goto("/system");
  const box = page.getByLabel("Ask HANNAH to do something on this computer");
  await expect(box).toBeVisible();
  await page.getByRole("button", { name: "Prepare this computer for ROS development" }).click();

  const plan = page.getByTestId("plan");
  await expect(plan.getByTestId("plan-understood")).toHaveText(/Install the ROS 2 development tools/);
  await expect(plan).toContainText("Planned with qwen2.5-7b");
  await expect(plan).toContainText("3 steps, 1 needs your administrator password, 1 handed to Robots.");
  // What was inspected, readably: a process table and temperatures.
  await expect(plan.getByRole("columnheader", { name: "Memory bytes" })).toBeVisible();
  await expect(plan.getByRole("cell", { name: "1.2 GB" })).toBeVisible();
  await expect(plan.getByText("58.5 °C")).toBeVisible();
  const steps = plan.getByTestId("plan-step");
  await expect(steps).toHaveCount(3);
  await expect(steps.nth(0)).toContainText("System change");
  await expect(steps.nth(0).getByTestId("needs-password")).toBeVisible();
  await expect(steps.nth(1)).toContainText("Your files");
  await expect(steps.nth(2)).toContainText("Robot motion");
  await expect(steps.nth(2).getByTestId("handed-to-robots").getByRole("link", { name: "Open Robots" })).toHaveAttribute("href", "/robotics");

  await page.getByRole("button", { name: "Approve and run" }).click();
  await expect(page.getByTestId("plan-waiting")).toContainText("Waiting for your password in the system dialog");
  await expect(page.getByRole("button", { name: "Approve and run" })).toHaveCount(0);
  const approve = (await calls(page)).filter((item) => item.method === "intelligence.approve");
  expect(approve).toEqual([{ method: "intelligence.approve", params: { plan_id: "e2e0plan0000001", plan_hash: HASH } }]);

  await page.evaluate(() => (window as unknown as { __testReleaseApproval: () => void }).__testReleaseApproval());
  await expect(page.getByTestId("plan-report")).toContainText("ROS 2 is installed and ~/ros_ws/src exists.");
  await expect(page.locator('[data-outcome="verified"]')).toHaveCount(2);
  await expect(page.locator('[data-outcome="verified"]').first()).toContainText("dpkg lists ros-jazzy-desktop 0.11.0");
  await expect(page.getByTestId("plan-waiting")).toHaveCount(0);
  if (process.env.HANNAH_E2E_SHOTS) await page.screenshot({ path: `${process.env.HANNAH_E2E_SHOTS}/system-report.png`, fullPage: true });
});

test("a plan can be cancelled, and nothing is approved", async ({ page }) => {
  await installFakeHannahOS(page);
  await page.goto("/system");
  await page.getByLabel("Ask HANNAH to do something on this computer").fill("Is my computer overheating?");
  await page.getByRole("button", { name: "Make a plan" }).click();
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText("Cancelled. Nothing was changed.")).toBeVisible();
  const sent = await calls(page);
  expect(sent.map((item) => item.method)).toEqual(["intelligence.ask", "intelligence.cancel"]);
  expect(sent[0].params).toEqual({ text: "Is my computer overheating?" });
  expect(sent[1].params).toEqual({ plan_id: "e2e0plan0000001" });
});

test("overview, devices, apps, AI settings and memory come from the service", async ({ page }) => {
  await installFakeHannahOS(page);
  await page.goto("/system");
  const tabs = page.getByRole("tablist", { name: "This computer" });
  await tabs.getByRole("tab", { name: "Overview" }).click();
  await expect(page.getByTestId("tile-memory")).toContainText("6.0 GB");
  await expect(page.getByTestId("tile-battery")).toContainText("Not measurable");
  await expect(page.getByTestId("tile-temperature")).toContainText("58.5 °C");
  // Arrow keys move between tabs.
  await tabs.getByRole("tab", { name: "Overview" }).press("ArrowRight");
  await expect(tabs.getByRole("tab", { name: "Devices" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("heading", { name: /USB/ })).toBeVisible();
  await expect(page.getByTestId("device").first()).toContainText("Writes need an administrator");
  await tabs.getByRole("tab", { name: "Apps" }).click();
  await expect(page.getByText("Blender", { exact: true })).toBeVisible();
  await expect(page.getByText("ROS setup", { exact: true })).toBeVisible();
  await tabs.getByRole("tab", { name: "AI settings" }).click();
  await expect(page.getByTestId("system-hello")).toContainText("local");
  await expect(page.getByText("Fits in 16 GB with room for your apps.")).toBeVisible();
  await tabs.getByRole("tab", { name: "Memory" }).click();
  await expect(page.getByText("My robot is called Scout.")).toBeVisible();
  await page.getByRole("button", { name: "Forget: My robot is called Scout." }).click();
  await expect(page.getByText("Nothing is stored.")).toBeVisible();
  expect((await calls(page)).find((item) => item.method === "memory.forget")?.params).toEqual({ id: "m1" });
});

test("hannah://ask opens the screen with the ask box focused", async ({ page }) => {
  await installFakeHannahOS(page);
  await page.goto("/system?ask=1");
  await expect(page.getByLabel("Ask HANNAH to do something on this computer")).toBeFocused();
  await expect(page).toHaveURL(/\/system$/);
});

test("a request from the file manager fills the ask box and waits to be sent", async ({ page }) => {
  await installFakeHannahOS(page);
  await page.goto(`/system?ask=1&q=${encodeURIComponent("Organize the files in /home/ana/Downloads")}`);
  const box = page.getByLabel("Ask HANNAH to do something on this computer");
  await expect(box).toHaveValue("Organize the files in /home/ana/Downloads");
  await expect(box).toBeFocused();
  await expect(page.getByTestId("plan-step")).toHaveCount(0);
  await expect(page).toHaveURL(/\/system$/);
});

test("the screen works at phone width and has no serious accessibility violations", async ({ page }) => {
  await installFakeHannahOS(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/system");
  await page.getByRole("button", { name: "Prepare this computer for ROS development" }).click();
  await expect(page.getByTestId("plan-step")).toHaveCount(3);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  const blocking = results.violations.filter((violation) => violation.impact === "serious" || violation.impact === "critical");
  expect(blocking.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(", ")}`)).toEqual([]);
  if (process.env.HANNAH_E2E_SHOTS) await page.screenshot({ path: `${process.env.HANNAH_E2E_SHOTS}/system-phone.png`, fullPage: true });
});
