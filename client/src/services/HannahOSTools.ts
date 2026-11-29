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
 * Robot motion is never run from here: the plan hands it to the Robots screen.
 */
import type { HANNAHTool } from "./DeviceTools";
import { describePlan, hasHannahOSBridge, HannahOS, RISK_LABEL, isRisk, stepOutcome, type Plan } from "./HannahOS";

/** Plans this conversation proposed, by id: the approval uses the hash from here. */
const proposed = new Map<string, Plan>();
const KEEP = 20;

function remember(plan: Plan) {
  proposed.set(plan.id, plan);
  while (proposed.size > KEEP) proposed.delete(proposed.keys().next().value as string);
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
];

/** Only in the desktop app on HANNAH OS; everywhere else no prompt carries these tools. */
export function getComputerTools(): HANNAHTool[] {
  return hasHannahOSBridge() ? tools : [];
}

export const COMPUTER_TOOL_NAMES = tools.map((tool) => tool.name);

/** For tests. */
export const _proposedPlans = proposed;
