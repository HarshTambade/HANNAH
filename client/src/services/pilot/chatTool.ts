/**
 * `pilot_run`: HANNAH's chat agent hands a screen task to Pilot ("open my
 * downloads and sort by date"). Pilot's own gate asks before sending,
 * deleting, paying or typing credentials, with its countdown pill, so this
 * tool doesn't add an approval card. Where Pilot can't run (web, phones) the
 * tool says so plainly instead of pretending.
 */
import type { HANNAHTool } from "../DeviceTools";
import { PILOT_MODES, type PilotMode, type PilotRun } from "./protocol";
import { pilotEngine } from "./registry";

export const PILOT_UNAVAILABLE = "HANNAH Pilot runs only in the HANNAH desktop app (Windows, macOS or Linux). It isn't available here, so nothing was done on the screen. Tell the user to open the desktop app to use Pilot.";

function summarize(run: PilotRun) {
  const performed = run.steps.filter((step) => step.outcome === "ran").length;
  const status = run.state === "done" ? "done" : run.state === "stopped" ? "stopped" : run.state === "failed" ? "failed" : run.state;
  return {
    status,
    mode: run.mode,
    summary: run.summary,
    error: run.error,
    steps: run.steps.slice(-12).map((step) => ({ line: step.line, outcome: step.outcome, ...(step.detail ? { detail: step.detail } : {}) })),
    performed,
    note: status === "done"
      ? (run.mode === "dry-run" ? "Dry run: nothing was actually done. Say so." : "Pilot finished. Describe what it did from the steps; don't claim more.")
      : "Pilot did NOT finish. Tell the user exactly this outcome.",
  };
}

export async function runPilotTool(args: Record<string, unknown>) {
  const engine = pilotEngine();
  if (!engine) return { status: "unavailable", message: PILOT_UNAVAILABLE };
  const text = typeof args.text === "string" ? args.text.trim() : "";
  if (!text) return { status: "failed", message: "Give Pilot the task in words, for example “open Downloads and sort by date”." };
  const mode = typeof args.mode === "string" && (PILOT_MODES as readonly string[]).includes(args.mode) ? args.mode as PilotMode : undefined;
  if (args.mode !== undefined && !mode) return { status: "failed", message: `mode must be one of: ${PILOT_MODES.join(", ")}.` };
  const run = await engine.run(text, mode ? { mode } : {});
  return summarize(run);
}

export const pilotRunTool: HANNAHTool = {
  name: "pilot_run",
  description: "Hand a task on the user's computer screen to HANNAH Pilot, which sees the screen and clicks, types and scrolls in apps (desktop app only). Use for “do this in that app” requests. Modes: background (default, acts through accessibility), drive (real mouse and keyboard, only if the user allowed it), dry-run (shows what it would do), guide (points the way, never acts). Pilot asks the user itself before sending, deleting, paying or typing passwords.",
  inputSchema: {
    type: "object",
    properties: {
      text: { type: "string", description: "The task, in the user's words." },
      mode: { type: "string", enum: [...PILOT_MODES], description: "Optional; the user's current Pilot mode when omitted." },
    },
    required: ["text"],
  },
  execute: runPilotTool,
};

/** The Pilot chat tools (always offered: off the desktop the tool explains that Pilot isn't available). */
export function getPilotChatTools(): HANNAHTool[] {
  return [pilotRunTool];
}
