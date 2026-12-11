/**
 * Permission modes and autopilot, as the model sees them (desktop app only).
 *
 *   desktop_autopilot_start    ask the person, in one system dialog, to let HANNAH
 *                              work on a task without asking at each step
 *   desktop_autopilot_finish   end autopilot when the task is done
 *
 * The rules live in Electron's main process (plugins/desktop-tools/electron/dist/policy.mjs):
 * the mode and the person's rules, what always asks, and autopilot's scope and
 * time limit. These tools can only ask for autopilot; the person decides.
 * permissionNote() tells the model which mode is active, so it plans for the
 * dialogs the person will (or won't) see.
 */
import type { HANNAHTool } from "./DeviceTools";
import { desktopFilesAvailable, hannahDesktop, type PermissionStatus } from "./DesktopFiles";

const ALWAYS_ASKS = "Paying, deleting or overwriting outside the shared folders, destructive commands (rm -rf, sudo, git push --force, curl | sh, disk tools), 2FA codes, CAPTCHAs, passkeys, password managers, terminals and System Settings always ask the user, whatever the mode; CAPTCHAs and codes are for the user to answer.";

/** The sentence the model gets about the active mode. Exported for tests. */
export function describePermissions(status: PermissionStatus, at = Date.now()): string {
  const autopilot = status.autopilot;
  if (autopilot && autopilot.expiresAt > at) {
    const minutes = Math.max(1, Math.round((autopilot.expiresAt - at) / 60_000));
    const scope = [
      autopilot.folders.length ? `folders ${autopilot.folders.join(", ")}` : "",
      autopilot.apps.length ? `apps ${autopilot.apps.join(", ")}` : "",
      autopilot.browser ? "HANNAH's browser" : "",
      autopilot.servers?.length ? `the user's MCP servers ${autopilot.servers.join(", ")}` : "",
    ].filter(Boolean).join("; ");
    return `[Desktop permissions: autopilot is on for “${autopilot.task}” for about ${minutes} more minutes, covering ${scope || "nothing"}. Inside that scope, actions run without a dialog; anything outside it asks. ${ALWAYS_ASKS} The user can press Stop at any moment: if a tool result says it was declined or stopped, stop and tell them. When the task is done, call desktop_autopilot_finish.]`;
  }
  const mode = status.mode === "risky-only"
    ? "Ask for risky only: reading shared files, looking at the screen and browsing don't ask; writing files, running commands, acting in apps and sending ask in a system dialog unless the user's own rule allows them"
    : "Ask every time: each file write, command, app action and send asks the user in a system dialog (rules the user saved still apply)";
  const rules = status.rules.length ? ` The user has ${status.rules.length} always-allow rule${status.rules.length === 1 ? "" : "s"}.` : "";
  return `[Desktop permissions: ${mode}.${rules} ${ALWAYS_ASKS} For a long task with many steps in the user's shared folders or apps, you may offer autopilot with desktop_autopilot_start; the user approves it in a system dialog.]`;
}

/** The note for this turn, or "" when the desktop tools aren't in play or the plugin doesn't answer quickly. */
export async function permissionNote(toolNames: string[]): Promise<string> {
  if (!desktopFilesAvailable() || !toolNames.some((name) => /^(desktop_|browser_|youtube_)/.test(name))) return "";
  try {
    const status = await Promise.race([
      hannahDesktop().permissionStatus(),
      new Promise<never>((_, reject) => setTimeout(() => reject(new Error("timeout")), 1500)),
    ]);
    return describePermissions(status);
  } catch {
    return "";
  }
}

const list = (value: unknown) => (Array.isArray(value) ? value.map((item) => String(item)).filter(Boolean) : typeof value === "string" && value.trim() ? value.split(",").map((item) => item.trim()).filter(Boolean) : []);

const tools: HANNAHTool[] = [
  {
    name: "desktop_autopilot_start",
    asksUser: true,
    description: "Ask the user to let HANNAH work on one task without a dialog at every step (autopilot). Name the task, the shared folders, the apps and the user's MCP servers it needs (only those), whether HANNAH's browser is needed, and minutes (default 30). The user approves or declines in a system dialog that shows all of it. Inside that scope, file writes, commands, app actions and the named MCP servers' ordinary tools then run without asking until the task is done, the time is up or the user presses Stop. Paying, deleting outside the folders, destructive commands, MCP tools that always ask (destructive, paying, deleting, commands, settings), 2FA codes, CAPTCHAs, passkeys, password managers, terminals and System Settings still ask. Use it only for multi-step tasks the user asked for; never to get around a dialog they declined.",
    inputSchema: {
      type: "object",
      properties: {
        task: { type: "string", description: "The task, in the user's words." },
        folders: { type: "array", items: { type: "string" }, description: "Names of shared folders the task needs (see desktop_folders)." },
        apps: { type: "array", items: { type: "string" }, description: "Names of apps the task needs, such as “Visual Studio Code”." },
        browser: { type: "boolean", description: "Whether the task needs HANNAH's own browser." },
        servers: { type: "array", items: { type: "string" }, description: "Names of the user's own MCP servers whose tools the task needs (Settings → Desktop access → MCP servers)." },
        minutes: { type: "number", description: "Time limit, default 30, at most 120." },
      },
      required: ["task"],
    },
    execute: async (args) => {
      const state = await hannahDesktop().startAutopilot({
        task: String(args.task ?? "").slice(0, 300),
        folders: list(args.folders),
        apps: list(args.apps),
        browser: args.browser === true,
        servers: list(args.servers),
        minutes: typeof args.minutes === "number" ? args.minutes : undefined,
      });
      return { started: true, task: state.task, folders: state.folders, apps: state.apps, browser: state.browser, servers: state.servers, until: new Date(state.expiresAt).toISOString(), note: "Autopilot is on. Work inside this scope; anything outside it, and anything risky, still asks. Call desktop_autopilot_finish when the task is done." };
    },
  },
  {
    name: "desktop_autopilot_finish",
    description: "End autopilot because the task is done (or can't be done). After this, every step asks the user again.",
    inputSchema: { type: "object", properties: { summary: { type: "string", description: "One sentence on what was done." } } },
    execute: async () => {
      const result = await hannahDesktop().stopAutopilot({ reason: "finished" });
      return { ended: result.stopped, note: result.stopped ? "Autopilot is off." : "Autopilot wasn't on (it may have ended or been stopped by the user)." };
    },
  },
];

/** The autopilot tools, only in the desktop app. */
export function getDesktopPermissionTools(): HANNAHTool[] {
  return desktopFilesAvailable() ? tools : [];
}

export const DESKTOP_PERMISSION_TOOL_NAMES = tools.map((tool) => tool.name);
