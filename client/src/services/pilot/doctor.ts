/**
 * Pilot doctor: can HANNAH Pilot work on this computer, and if not, what to
 * change, in plain words with the exact settings page. Checks: the desktop app
 * and its control permissions, the engine, which AI providers are set up (names
 * only, never keys), whether the planner model answers (the server's
 * /api/pilot/doctor, one tiny call), the MCP server, and local Whisper when one
 * is configured (loopback only). Nothing is changed. Design follows Freefall's
 * `doctor` (MIT, see NOTICE.md).
 */
import { Account } from "../Account";
import { apiFetch, apiUrl, getAccountHint } from "../api";
import { desktopFilesAvailable, hannahDesktop, type ControlStatus } from "../DesktopFiles";
import { pilotMcpPlugin, type PilotMcpStatus } from "./mcpBridge";
import { pilotEngine } from "./registry";

export type DoctorStatus = "ok" | "warn" | "fail" | "skip";
export type DoctorCheck = { id: string; label: string; status: DoctorStatus; detail: string; fix?: string; settingsUrl?: string };
export type DoctorReport = { at: number; checks: DoctorCheck[]; fixes: string[]; ready: boolean };

/** What the server's /api/pilot/doctor answers (server/pilot-doctor.js). */
export type ServerDoctor = {
  providers: Array<{ id: string; label: string; vision: boolean }>;
  planner: { provider: { id: string; label: string }; model: string; vision: boolean | null; answered: boolean; latencyMs: number | null; error: string | null } | null;
};

export type DoctorDeps = {
  /** Running inside the HANNAH desktop app. */
  desktop: boolean;
  controlStatus?: () => Promise<ControlStatus>;
  engineRegistered?: () => boolean;
  /** Provider names saved on the signed-in account (Settings → Account), or null when not signed in. */
  accountProviders?: () => Promise<string[] | null>;
  serverDoctor?: () => Promise<ServerDoctor>;
  mcpStatus?: () => Promise<PilotMcpStatus | null>;
  whisperUrl?: string | null;
  fetchImpl?: typeof fetch;
  now?: () => number;
};

export const WHISPER_URL_KEY = "hannah.pilot.voice.whisperUrl";

type Help = { page: string; url?: string; how: string };

/** Where to grant each permission, per platform. */
export function permissionHelp(platform: string, kind: "accessibility" | "screen"): Help {
  if (platform === "darwin") {
    return kind === "accessibility"
      ? { page: "System Settings → Privacy & Security → Accessibility", url: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility", how: "Turn HANNAH on in the list (add it with + if it isn't there), then quit and reopen HANNAH." }
      : { page: "System Settings → Privacy & Security → Screen & System Audio Recording", url: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture", how: "Turn HANNAH on in the list, then quit and reopen HANNAH." };
  }
  if (platform === "win32") {
    return kind === "accessibility"
      ? { page: "Windows UI Automation (no setting to turn on)", how: "Windows doesn't ask for this permission. If control is unavailable, reinstall HANNAH so its control helper (hannah-control.exe) is in place, and let PowerShell run if your organization restricts it." }
      : { page: "Settings → Privacy & security", how: "Windows doesn't ask for screen permission. If HANNAH can't see the screen, check that security software isn't blocking screen capture." };
  }
  if (platform === "linux") {
    return kind === "accessibility"
      ? { page: "Settings → Accessibility (assistive technologies)", how: "Turn on assistive technologies (GNOME: gsettings set org.gnome.desktop.interface toolkit-accessibility true), make sure python3-gi and AT-SPI (at-spi2-core) are installed, then log out and back in." }
      : { page: "The screen-sharing prompt (Wayland) or nothing (X11)", how: "On Wayland, allow HANNAH in the screen-sharing prompt when it appears; on X11 there is nothing to grant." };
  }
  return { page: "the HANNAH desktop app", how: "Pilot acts on Windows, macOS and Linux through the HANNAH desktop app." };
}

/** The desktop app's control status as checks. */
export function controlChecks(status: ControlStatus | null, error?: string): DoctorCheck[] {
  if (!status) {
    return [{ id: "control", label: "Computer control", status: "fail", detail: error ? `HANNAH couldn't read its control status: ${error}` : "HANNAH couldn't read its control status.", fix: "Quit and reopen HANNAH. If it keeps happening, reinstall the desktop app." }];
  }
  const checks: DoctorCheck[] = [];
  const access = permissionHelp(status.platform, "accessibility");
  const screen = permissionHelp(status.platform, "screen");
  checks.push(status.accessibility === false
    ? { id: "accessibility", label: "Accessibility", status: "fail", detail: "HANNAH can't read or press buttons in other apps yet.", fix: `Open ${access.page}. ${access.how}`, ...(access.url ? { settingsUrl: access.url } : {}) }
    : { id: "accessibility", label: "Accessibility", status: status.accessibility === true ? "ok" : "skip", detail: status.accessibility === true ? "HANNAH can read and press controls in other apps." : `${access.page}: nothing to check here.` });
  checks.push(status.screenRecording === false
    ? { id: "screen", label: "Screen recording", status: "fail", detail: "HANNAH can't see the screen yet.", fix: `Open ${screen.page}. ${screen.how}`, ...(screen.url ? { settingsUrl: screen.url } : {}) }
    : { id: "screen", label: "Screen recording", status: status.screenRecording === true ? "ok" : "skip", detail: status.screenRecording === true ? "HANNAH can see the screen." : `${screen.page}: nothing to check here.` });
  checks.push(status.available
    ? { id: "control", label: "Computer control", status: "ok", detail: `Available on this ${platformName(status.platform)} computer${status.frontmost?.name ? `; ${status.frontmost.name} is in front` : ""}.` }
    : { id: "control", label: "Computer control", status: "fail", detail: status.reason || "Computer control isn't available on this computer.", fix: status.accessibility === false || status.screenRecording === false ? "Grant the permissions above, then quit and reopen HANNAH." : `${access.how}` });
  return checks;
}

function platformName(platform: string) {
  return platform === "darwin" ? "Mac" : platform === "win32" ? "Windows" : platform === "linux" ? "Linux" : platform;
}

/** Providers set up for this session, by name: the server's, plus the account's saved keys. */
export function providerCheck(server: ServerDoctor | null, accountProviders: string[] | null, serverError?: string): DoctorCheck {
  const names = new Set<string>([...(server?.providers ?? []).map((provider) => provider.label), ...(accountProviders ?? [])]);
  if (!names.size) {
    return {
      id: "providers", label: "AI providers", status: "fail",
      detail: serverError ? `HANNAH couldn't ask the server which providers you can use: ${serverError}` : "No AI provider is set up for you.",
      fix: accountProviders === null ? "Connect with your own key (Settings → Connection) or sign in and add a key in Settings → Account." : "Add a provider key in Settings → Account (for example Anthropic, OpenAI, Gemini or OpenRouter), or connect a local model.",
    };
  }
  const seeing = (server?.providers ?? []).filter((provider) => provider.vision).map((provider) => provider.label);
  const list = [...names].sort().join(", ");
  if (server && !seeing.length) {
    return { id: "providers", label: "AI providers", status: "warn", detail: `Set up: ${list}. None of them has a model that can see images, and Pilot plans from screenshots.`, fix: "Add a key for a provider with vision models (Anthropic, OpenAI, Gemini, OpenRouter or Groq), or pull a vision model in Ollama (for example qwen2.5vl)." };
  }
  return { id: "providers", label: "AI providers", status: "ok", detail: `Set up: ${list}.${seeing.length ? ` Can see the screen: ${seeing.join(", ")}.` : ""}` };
}

/** Did the planner model answer the server's tiny test call? */
export function plannerCheck(server: ServerDoctor | null, serverError?: string): DoctorCheck {
  if (!server) return { id: "planner", label: "Planner model", status: "fail", detail: serverError ? `The server didn't answer: ${serverError}` : "The server didn't answer.", fix: "Check the connection (Settings → Connection). If you self-host, update the server so it has /api/pilot/doctor." };
  const planner = server.planner;
  if (!planner) return { id: "planner", label: "Planner model", status: "fail", detail: "There's no model to plan with.", fix: "Add a provider key in Settings → Account, then run the doctor again." };
  const name = `${planner.provider.label} ${planner.model}`;
  if (!planner.answered) return { id: "planner", label: "Planner model", status: "fail", detail: `${name} didn't answer${planner.error ? `: ${planner.error}` : "."}`, fix: "Check the key and the model in Settings → Models, or pick another provider." };
  if (planner.vision === false) return { id: "planner", label: "Planner model", status: "warn", detail: `${name} answered in ${planner.latencyMs ?? "?"} ms, but it can't see images.`, fix: "Pick a model that sees images for Pilot (Settings → Models)." };
  return { id: "planner", label: "Planner model", status: "ok", detail: `${name} answered in ${planner.latencyMs ?? "?"} ms${planner.vision === null ? "; whether it sees images isn't documented" : " and sees images"}.` };
}

export function mcpCheck(status: PilotMcpStatus | null, error?: string): DoctorCheck {
  if (!status) return { id: "mcp", label: "MCP server", status: "skip", detail: error ? `Couldn't read the MCP server's status: ${error}` : "Other agents can use Pilot through the desktop app's MCP server." };
  if (!status.enabled) return { id: "mcp", label: "MCP server", status: "skip", detail: "Off (Settings → Pilot → MCP). Turn it on only if you want other agents to use Pilot." };
  if (status.state === "listening") {
    return status.pageReady === false
      ? { id: "mcp", label: "MCP server", status: "warn", detail: `Listening on ${status.url}, but this window isn't answering for Pilot yet.`, fix: "Keep HANNAH's window open (it can be hidden) so it can answer MCP calls." }
      : { id: "mcp", label: "MCP server", status: "ok", detail: `Listening on ${status.url} (this computer only, token required).` };
  }
  return { id: "mcp", label: "MCP server", status: "fail", detail: status.error || "It's on but not listening.", fix: "Pick another port in Settings → Pilot → MCP, or turn it off and on again." };
}

/** Local Whisper must be on this computer: 127.0.0.1 or ::1, plain address, no credentials. Null when fine. */
export function whisperUrlProblem(raw: string): string | null {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return "The local Whisper address isn't a valid URL.";
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") return "The local Whisper address must start with http://.";
  if (url.username || url.password) return "The local Whisper address must not contain a user name or password.";
  if (!["127.0.0.1", "[::1]"].includes(url.hostname)) return "Local Whisper must run on this computer: use 127.0.0.1 (or ::1) in its address.";
  return null;
}

export async function whisperCheck(raw: string | null | undefined, fetchImpl: typeof fetch = fetch): Promise<DoctorCheck> {
  const value = (raw ?? "").trim();
  if (!value) return { id: "whisper", label: "Local Whisper", status: "skip", detail: "Not set up; speech goes to the configured provider." };
  const problem = whisperUrlProblem(value);
  if (problem) return { id: "whisper", label: "Local Whisper", status: "fail", detail: problem, fix: "Change it in Settings → Pilot → Voice, for example http://127.0.0.1:8080." };
  const started = Date.now();
  try {
    // Any answer, even 404, means a server is listening there.
    await fetchImpl(value, { method: "GET", redirect: "error", signal: AbortSignal.timeout(3000), credentials: "omit", cache: "no-store" });
    return { id: "whisper", label: "Local Whisper", status: "ok", detail: `Answering at ${value} in ${Date.now() - started} ms.` };
  } catch {
    return { id: "whisper", label: "Local Whisper", status: "fail", detail: `Nothing answered at ${value}.`, fix: "Start your Whisper server (for example whisper.cpp's server), or clear the address in Settings → Pilot → Voice to use the configured provider." };
  }
}

const message = (error: unknown) => (error instanceof Error ? error.message : String(error));

/** Run every check. Each one fails on its own; the doctor itself never throws. */
export async function runPilotDoctor(deps: DoctorDeps): Promise<DoctorReport> {
  const now = deps.now ?? Date.now;
  const checks: DoctorCheck[] = [];
  if (!deps.desktop) {
    checks.push({ id: "desktop", label: "Desktop app", status: "fail", detail: "Pilot acts on your screen from the HANNAH desktop app (Windows, macOS, Linux), not from a browser or phone.", fix: "Install the HANNAH desktop app and open the doctor there." });
  } else {
    checks.push({ id: "desktop", label: "Desktop app", status: "ok", detail: "Running in the HANNAH desktop app." });
    if (deps.controlStatus) {
      try {
        checks.push(...controlChecks(await deps.controlStatus()));
      } catch (error) {
        checks.push(...controlChecks(null, message(error)));
      }
    }
    if (deps.engineRegistered) {
      checks.push(deps.engineRegistered()
        ? { id: "engine", label: "Pilot engine", status: "ok", detail: "Pilot is running in this window." }
        : { id: "engine", label: "Pilot engine", status: "fail", detail: "Pilot hasn't started in this window.", fix: "Update HANNAH to a version with Pilot, then reopen it." });
    }
  }

  const [server, account] = await Promise.all([
    deps.serverDoctor ? deps.serverDoctor().then((value) => ({ value, error: undefined as string | undefined }), (error) => ({ value: null, error: message(error) })) : Promise.resolve({ value: null, error: "not checked" }),
    deps.accountProviders ? deps.accountProviders().catch(() => null) : Promise.resolve(null),
  ]);
  checks.push(providerCheck(server.value, account, server.error));
  checks.push(plannerCheck(server.value, server.error));

  if (deps.desktop && deps.mcpStatus) {
    try {
      checks.push(mcpCheck(await deps.mcpStatus()));
    } catch (error) {
      checks.push(mcpCheck(null, message(error)));
    }
  }
  checks.push(await whisperCheck(deps.whisperUrl, deps.fetchImpl));

  const fixes = checks.filter((check) => check.fix && (check.status === "fail" || check.status === "warn")).map((check) => `${check.label}: ${check.fix}`);
  return { at: now(), checks, fixes, ready: !checks.some((check) => check.status === "fail") };
}

/** The doctor wired to this app: the desktop plugin, the account, the server. */
export function defaultDoctorDeps(): DoctorDeps {
  const desktop = desktopFilesAvailable();
  const setting = (key: string) => {
    try {
      return window.localStorage.getItem(key) || "";
    } catch {
      return "";
    }
  };
  return {
    desktop,
    controlStatus: desktop ? () => hannahDesktop().controlStatus() : undefined,
    engineRegistered: () => pilotEngine() !== null,
    accountProviders: async () => (getAccountHint() ? (await Account.credentials()).credentials.map((item) => item.label || item.providerId) : null),
    serverDoctor: async () => {
      const provider = setting("hannah.cloudProvider");
      const model = provider ? setting(`hannah.cloudModel:${provider}`) : "";
      const response = await apiFetch(apiUrl("/api/pilot/doctor"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...(provider ? { provider } : {}), ...(model ? { model } : {}) }),
        signal: AbortSignal.timeout(25_000),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof body?.error === "string" ? body.error : `HTTP ${response.status}`);
      return body as ServerDoctor;
    },
    mcpStatus: async () => pilotMcpPlugin()?.pilotMcpStatus() ?? null,
    whisperUrl: setting(WHISPER_URL_KEY) || null,
  };
}
