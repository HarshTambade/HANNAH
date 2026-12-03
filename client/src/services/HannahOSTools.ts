/**
 * Chat tools for HANNAH OS: ask the computer the app runs on to do something.
 *
 * Offered only in the desktop app on HANNAH OS (where the bridge to the
 * Intelligence Service exists). The model can't run anything itself:
 * - computer_task sends the request in plain words to the Intelligence Service,
 *   which inspects the system with read-only actions and proposes a plan of
 *   allowlisted steps. A plan that only reads is answered at once.
 * - computer_task_approve runs a proposed plan after HANNAH's approval card,
 *   with the plan's hash kept here (never taken from the model), so exactly the
 *   steps the person saw are run. The broker then asks polkit for the
 *   administrator's password where a step needs it, and verifies every step.
 * - computer_app_info reads one package (version, where it comes from and
 *   whether that source is verified, licence, and a Flatpak's permissions).
 * - computer_app_plan proposes opening, installing, removing or updating an app
 *   as a plan, exactly like computer_task; it runs only through
 *   computer_task_approve, whose approval card shows the package's source and
 *   permissions.
 * Robot motion is never run from here: the plan hands it to the Robots screen.
 */
import type { HANNAHTool } from "./DeviceTools";
import { describePlan, hasHannahOSBridge, HannahOS, RISK_LABEL, isRisk, stepOutcome, type AppPlanRequest, type Plan, type StepPackage } from "./HannahOS";
import { DESKTOP_ID, PACKAGE_ID } from "./hannahOSProtocol";

/** Plans this conversation proposed, by id: the approval uses the hash from here. */
const proposed = new Map<string, Plan>();
const KEEP = 20;

function remember(plan: Plan) {
  proposed.set(plan.id, plan);
  while (proposed.size > KEEP) proposed.delete(proposed.keys().next().value as string);
}

/** A package on a step, in words for the model and the approval card. */
export function packageWords(pkg: StepPackage | null) {
  if (!pkg) return undefined;
  const verdict = pkg.verified === true ? "verified" : pkg.verified === false ? "NOT a verified source" : "source not checked";
  const where = [pkg.source, pkg.origin || pkg.originUrl].filter(Boolean).join(", ");
  const permissions = pkg.permissions ? (pkg.permissions.length ? pkg.permissions.join(" ") : "none beyond its sandbox") : pkg.permissionsNote ?? "not reported";
  return { source: `${where} (${verdict})`, permissions, problem: pkg.sourceProblem ?? pkg.unavailable ?? undefined };
}

function summarize(plan: Plan) {
  const description = describePlan(plan);
  return {
    planId: plan.id,
    status: plan.status,
    understood: plan.understood,
    summary: description.summary,
    steps: plan.steps.map((step, index) => ({
      number: index + 1,
      action: step.action,
      why: step.why,
      risk: isRisk(step.risk) ? RISK_LABEL[step.risk] : String(step.risk),
      status: step.status,
      outcome: stepOutcome(step).label,
      reason: step.decision?.reason ?? step.error?.message ?? undefined,
      package: packageWords(step.package),
    })),
    notes: plan.notes,
    report: plan.report,
    needsApproval: plan.status === "proposed" && plan.needsApproval,
  };
}

const tools: HANNAHTool[] = [
  {
    name: "computer_task",
    description:
      "Ask this computer (HANNAH OS) to do or check something, in plain words: which app uses the most memory, is it overheating, why a service failed, connect a Bluetooth device, install an app or a development environment, organize a folder. " +
      "HANNAH OS inspects the system and answers read-only questions at once (use the report as the answer). For changes it returns a proposed plan: tell the user what each step does and its risk, and call computer_task_approve only if they want it. " +
      "Never claim a change happened from this tool's result alone. Robot motion is handed to the Robots screen, not run.",
    inputSchema: { type: "object", properties: { request: { type: "string", description: "What the user wants done or checked, in their words." } }, required: ["request"] },
    execute: async (args) => {
      const request = typeof args.request === "string" ? args.request.trim().slice(0, 2000) : "";
      if (!request) return { error: "Say what to do on this computer." };
      const plan = await HannahOS.ask(request);
      remember(plan);
      return summarize(plan);
    },
  },
  {
    name: "computer_task_approve",
    description:
      "Run a plan computer_task proposed, after the user agreed. Exactly the steps they were shown run; steps that change the system ask for the administrator's password in a system dialog. " +
      "Report each step's outcome as the result gives it: \"done and checked\" only when it says so; say plainly when a step failed, was refused or couldn't be verified.",
    inputSchema: { type: "object", properties: { planId: { type: "string", description: "The planId computer_task returned." } }, required: ["planId"] },
    requiresApproval: true,
    approvalDetails: (args) => {
      const plan = proposed.get(String(args.planId ?? ""));
      if (!plan) return { plan: "Unknown plan: it will be refused." };
      return {
        request: plan.request,
        steps: plan.steps.map((step, index) => `${index + 1}. ${step.why || step.action} (${isRisk(step.risk) ? RISK_LABEL[step.risk] : step.risk})`).join("\n"),
        ...(plan.steps.some((step) => step.package) ? {
          packages: plan.steps.flatMap((step) => {
            const words = packageWords(step.package);
            return words ? [`${step.package?.id}: from ${words.source}. Permissions: ${words.permissions}`] : [];
          }).join("\n"),
        } : {}),
        password: describePlan(plan).passwordSteps ? "Your administrator password will be asked for in a system dialog." : "No password needed.",
      };
    },
    execute: async (args) => {
      const plan = proposed.get(String(args.planId ?? ""));
      if (!plan) return { error: "That plan wasn't proposed in this conversation. Ask computer_task again." };
      if (plan.status !== "proposed") return { error: `That plan is already ${plan.status}.`, ...summarize(plan) };
      const finished = await HannahOS.approve(plan);
      remember(finished);
      return summarize(finished);
    },
  },
  {
    name: "computer_app_info",
    description:
      "Look up one app package on this computer (HANNAH OS) before suggesting to install, open or remove it: version, where it comes from and whether that source is verified, size, licence, and for a Flatpak the permissions it has. Reads only. " +
      "source is apt, snap or flatpak; id is the package id (vlc, org.gimp.GIMP).",
    inputSchema: {
      type: "object",
      properties: { source: { type: "string", enum: ["apt", "snap", "flatpak"] }, id: { type: "string", description: "The package id." } },
      required: ["source", "id"],
    },
    execute: async (args) => {
      const source = String(args.source ?? "") as "apt" | "snap" | "flatpak";
      const id = typeof args.id === "string" ? args.id.trim() : "";
      if (!(source in PACKAGE_ID) || !PACKAGE_ID[source].test(id)) return { error: "Give a source (apt, snap or flatpak) and a valid package id." };
      const info = await HannahOS.appInfo(source, id);
      return {
        name: info.name, summary: info.summary, installed: info.installed, version: info.version, license: info.license,
        ...packageWords(info), unknown: info.unknown, apps: info.desktopEntries.map((entry) => ({ desktopId: entry.id, name: entry.name })),
      };
    },
  },
  {
    name: "computer_app_plan",
    description:
      "Propose opening, installing, removing or updating an app on this computer (HANNAH OS). It returns a plan like computer_task's: tell the user the source and permissions it shows, and call computer_task_approve only if they want it. Nothing runs from this tool. " +
      "op launch takes desktopId (like org.gnome.TextEditor.desktop, from computer_app_info's apps); install and remove take source and id; update takes an optional source. An unverified source is refused.",
    inputSchema: {
      type: "object",
      properties: {
        op: { type: "string", enum: ["launch", "install", "remove", "update"] },
        desktopId: { type: "string" },
        source: { type: "string", enum: ["apt", "snap", "flatpak"] },
        id: { type: "string" },
      },
      required: ["op"],
    },
    execute: async (args) => {
      const op = String(args.op ?? "");
      const source = typeof args.source === "string" ? args.source : undefined;
      const id = typeof args.id === "string" ? args.id.trim() : "";
      let request: AppPlanRequest;
      if (op === "launch") {
        const desktopId = typeof args.desktopId === "string" ? args.desktopId.trim() : "";
        if (!DESKTOP_ID.test(desktopId)) return { error: "launch needs a desktopId ending in .desktop." };
        request = { op, desktop_id: desktopId };
      } else if (op === "install" || op === "remove") {
        if (!source || !(source in PACKAGE_ID) || !PACKAGE_ID[source as keyof typeof PACKAGE_ID].test(id)) return { error: `${op} needs a source (apt, snap or flatpak) and a valid package id.` };
        request = { op, source: source as "apt" | "snap" | "flatpak", id };
      } else if (op === "update") {
        if (source && !(source in PACKAGE_ID)) return { error: "update takes apt, snap or flatpak." };
        request = source ? { op, source: source as "apt" | "snap" | "flatpak" } : { op };
      } else {
        return { error: "op must be launch, install, remove or update." };
      }
      const plan = await HannahOS.planApp(request);
      remember(plan);
      return summarize(plan);
    },
  },
];

/** Only in the desktop app on HANNAH OS; everywhere else no prompt carries these tools. */
export function getComputerTools(): HANNAHTool[] {
  return hasHannahOSBridge() ? tools : [];
}

export const COMPUTER_TOOL_NAMES = tools.map((tool) => tool.name);

/** For tests. */
export const _proposedPlans = proposed;
