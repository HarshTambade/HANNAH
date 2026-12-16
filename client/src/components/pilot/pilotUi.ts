/** Pure helpers behind the Pilot screen and Settings → Pilot (tested in PilotUi.test.ts). */
import type { PilotMode, PilotRun, PilotTiming } from "../../services/pilot/protocol";
import type { PilotPrefs } from "../../services/pilot/host";

export const PILOT_TIMINGS_KEY = "hannah.pilot.timings";
type Store = Pick<Storage, "getItem">;
const browserStore = (): Store | null => { try { return typeof localStorage === "undefined" ? null : localStorage; } catch { return null; } };

export const MODE_INFO: Record<PilotMode, { label: string; hint: string }> = {
  "dry-run": { label: "Dry-run", hint: "Plans and shows the target. Posts nothing." },
  background: { label: "Background", hint: "Acts through the app's controls. Your pointer never moves." },
  drive: { label: "Drive", hint: "Real mouse and keyboard. Move the mouse to take over." },
  guide: { label: "Guide", hint: "Shows you where, and never acts." },
};

export function modeChoices(allowDrive: boolean): Array<{ mode: PilotMode; label: string; hint: string; disabled: boolean }> {
  return (["dry-run", "background", "drive", "guide"] as const).map((mode) => ({
    mode,
    ...MODE_INFO[mode],
    disabled: mode === "drive" && !allowDrive,
    ...(mode === "drive" && !allowDrive ? { hint: "Turn on “Allow Drive mode” in Settings → Pilot first." } : {}),
  }));
}

/** The disclosure shows before the first frame is ever sent, and only until it is accepted once. */
export const needsDisclosure = (prefs: Pick<PilotPrefs, "disclosureAccepted">) => !prefs.disclosureAccepted;

/** "Screen → Anthropic · one app: Mail", or what's shared while idle. */
export function sharingLine(run: PilotRun | null): string {
  const sharing = run?.sharing;
  if (!run || !sharing) return "Nothing is shared while Pilot is idle.";
  const scope = sharing.scope === "one-app" ? ` · one app${sharing.app ? `: ${sharing.app}` : ""}` : " · whole screen";
  return `Screen → ${sharing.provider}${scope}`;
}

const finite = (value: unknown) => (typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : 0);

/** The six clocks kept on this device, newest first. Anything malformed is skipped. */
export function readTimings(store: Store | null = browserStore(), limit = 20): PilotTiming[] {
  let raw: unknown;
  try { raw = JSON.parse(store?.getItem(PILOT_TIMINGS_KEY) ?? "[]"); } catch { return []; }
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((item): item is PilotTiming => Boolean(item) && typeof item === "object" && typeof (item as PilotTiming).id === "string" && typeof (item as PilotTiming).command === "string")
    .map((item) => ({
      id: item.id, runId: String(item.runId ?? ""), at: finite(item.at), command: item.command,
      observation: finite(item.observation), transport: finite(item.transport), inference: finite(item.inference),
      dispatch: finite(item.dispatch), appResponse: finite(item.appResponse), feedback: finite(item.feedback),
    }))
    .sort((a, b) => b.at - a.at)
    .slice(0, limit);
}

export const TIMING_COLUMNS = [
  ["observation", "Observe"], ["transport", "Network"], ["inference", "Model"], ["dispatch", "Dispatch"], ["appResponse", "App"], ["feedback", "Feedback"],
] as const;

export function formatMs(ms: number) {
  if (ms >= 10_000) return `${Math.round(ms / 1000)} s`;
  if (ms >= 1000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.round(ms)} ms`;
}

/** "Control+Shift+Space" → "⌃⇧Space" on a Mac, "Ctrl+Shift+Space" elsewhere. */
export function shortcutLabel(accelerator: string | null | undefined, mac: boolean) {
  if (!accelerator) return "";
  if (!mac) return accelerator.replace(/\bControl\b/g, "Ctrl");
  const symbols: Record<string, string> = { control: "⌃", ctrl: "⌃", shift: "⇧", alt: "⌥", option: "⌥", command: "⌘", cmd: "⌘" };
  return accelerator.split("+").map((part) => symbols[part.toLowerCase()] ?? part).join("");
}

export const STEP_OUTCOME_LABEL: Record<PilotRun["steps"][number]["outcome"], string> = {
  ran: "Done", "dry-run": "Planned", refused: "Refused", declined: "Declined", failed: "Failed", ink: "Shown", said: "Said",
};

export const RUN_STATE_LABEL: Record<PilotRun["state"], string> = {
  idle: "Idle", listening: "Listening", planning: "Planning", acting: "Acting", "waiting-confirmation": "Waiting for you", done: "Done", failed: "Failed", stopped: "Stopped",
};
