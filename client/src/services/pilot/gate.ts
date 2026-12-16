/**
 * The Pilot safety gate: one decision per command, made the moment its line
 * arrives. Pure: everything it knows comes in the context.
 *
 * - Mode: Guide refuses every acting command; Dry-run reports what would run
 *   (and what would ask) and posts nothing.
 * - Never: password managers and the system's security prompts; CAPTCHAs,
 *   passkeys and verification codes (HUMAN_CHECK); keys that sign out, lock
 *   or force quit; opening anything but apps, folders, http(s) and mailto.
 * - Ask first (countdown pill): sending, deleting, paying, typing credentials,
 *   and every action in terminals and system settings.
 * - Everything else runs.
 *
 * The app and button patterns mirror the desktop plugin's own policy
 * (client/plugins/desktop-tools/electron/dist/control.mjs and core.mjs), which
 * still applies underneath: the renderer can't import the plugin's .mjs, so
 * the patterns are duplicated here. Keep them in step.
 */
import type { ControlElement } from "../DesktopFiles";
import { linkError } from "./links";
import { formatCommand } from "./parser";
import type { PilotPlatform } from "./platform";
import { ACTING_COMMANDS, type GateDecision, type PilotCommand, type PilotMode, type PilotObservation } from "./protocol";

/** Apps Pilot never touches (control.mjs NEVER_CONTROL). */
export const NEVER_CONTROL_APP = /(1password|bitwarden|lastpass|dashlane|keepass|enpass|nordpass|proton ?pass|^keychain access$|^passwords$|securityagent|^com\.apple\.(SecurityAgent|UserNotificationCenter|coreservices\.uiagent|LocalAuthentication\.UIAgent|keychainaccess|Passwords)$|^(consent|CredentialUIBroker|LogonUI|LockApp|SecHealthUI|CredentialEnrollmentManager|PinEnrollmentBroker|BioEnrollmentHost)$|^windows security$|^user account control$|^(polkit-[a-z-]*authentication-agent-1|gcr-prompter4?|pinentry(-[a-z0-9]+)?|seahorse|kwalletd[0-9]*|kwalletmanager[0-9]*)$|^passwords and keys$)/i;
export const NEVER_CONTROL_WINDOW = /^(Credential Manager|Stored User Names and Passwords|User Account Control|Windows Security|Windows Hello setup)$/i;
/** Apps where every action asks (control.mjs ASK_EVERY_ACTION / ASK_EVERY_PROCESS / ASK_EVERY_WINDOW). */
export const ASK_EVERY_ACTION = /(terminal|iterm|warp|alacritty|kitty|wezterm|hyper|ghostty|powershell|command prompt|windows terminal|konsole|gnome-terminal|xterm|ptyxis|kgx|tilix|terminator|system settings|system preferences|gnome-control-center|registry editor|activity monitor|disk utility|gnome-disks|console$|command processor|console window host|task manager|microsoft management console|control panel|system configuration|^settings$)/i;
export const ASK_EVERY_PROCESS = /^(cmd|conhost|openconsole|windowsterminal|powershell|powershell_ise|pwsh|wsl|wslhost|bash|mintty|regedit|regedt32|taskmgr|mmc|systemsettings|control|msconfig|gpedit|secpol|compmgmt|devmgmt|diskmgmt|eventvwr|services|perfmon|resmon|systempropertiesadvanced|netplwiz|lusrmgr|searchhost|searchapp|searchui|startmenuexperiencehost|shellexperiencehost|shellhost)$/i;
export const ASK_EVERY_WINDOW = /^(Run|Shut Down Windows|Control Panel|All Control Panel Items|System and Security|Network and Internet|Hardware and Sound|User Accounts|Programs and Features|Programs|System Properties|Windows Defender Firewall|Windows Firewall|Network Connections|Network and Sharing Center|BitLocker Drive Encryption|Internet Properties|Security and Maintenance|Windows Tools|Administrative Tools|Device Manager|Services|Task Scheduler|Event Viewer|Computer Management|Local Group Policy Editor|Local Security Policy|System Configuration|Settings)$/i;
/** Proving you're a person or that it's you (control.mjs HUMAN_CHECK). */
export const HUMAN_CHECK = /(captcha|i'?m not a robot|verify (that )?you('| a)re (a )?human|are you (a )?human|human verification|passkey|security key|one[- ]time (pass)?code|one[- ]time password|verification code|authenticat(ion|or) code|\b2fa\b|two[- ](factor|step)|\botp\b|sms code|confirmation code|\b\d-digit code|(login|sign[- ]in) code|enter (the |your )?code\b)/i;
/** Paying and ordering (core.mjs NEVER_PRESS, plus buy/order/subscribe). */
export const PAY_WORDS = /\b(pay( now)?|place (your )?order|confirm (and pay|order|payment|purchase)|complete (purchase|order|payment)|buy( now)?|checkout|check out|proceed to (pay|payment|checkout)|purchase|subscribe( now)?|donate|transfer|order now)\b/i;
/** Buttons that delete (core.mjs DELETES). */
export const DELETE_WORDS = /\b(delete|remove|erase|discard|trash|wipe|deactivate|empty trash|close (my |your |the )?account)\b/i;
/** Buttons that send or publish. */
export const SEND_WORDS = /\b(send|post|publish|reply( all)?|tweet|share|submit|comment)\b/i;
/** Fields that hold secrets. */
export const CREDENTIAL_FIELD = /\b(password|passphrase|passcode|pin|secret|api[ -]?key|access token|private key|recovery (code|phrase)|seed phrase|cvv|cvc|security code)\b/i;
/** Apps and views where Enter sends a message. */
export const MESSAGING_APP = /\b(slack|discord|teams|messages|imessage|whatsapp|telegram|signal|messenger|wechat|skype|zoom|mail|outlook|thunderbird|spark|airmail|gmail|superhuman|mattermost|rocket\.chat|google chat|linkedin|instagram|twitter)\b/i;
const COMPOSE_CONTEXT = /\b(message|compose|reply|chat|write a|new (email|mail|message)|send to|comment|post)\b/i;
const BACKS_OUT = /^(cancel|close|back|no|not now|dismiss|keep|don'?t (delete|remove|send))\b/i;

export type GateContext = {
  mode: PilotMode;
  platform: PilotPlatform;
  /** The observation the command was written against (app, window, focus, page text). */
  observation?: PilotObservation | null;
  /** The element an element command (#N) resolves to. */
  element?: ControlElement | null;
};

/** The gate's decision, plus whether the mode keeps an acting command from posting anything. */
export type GateResult = { decision: GateDecision; dryRun: boolean };

function canonicalMods(keys: string[], platform: PilotPlatform) {
  // On Windows and Linux the parser's "cmd" (cmd/meta/win/super) is the Windows/Super key.
  return keys.map((key) => (key === "cmd" && platform !== "macos" ? "win" : key));
}

/** Keys that close, quit, delete or sign out (control.mjs riskyKey). */
export function riskyKeys(keys: string[], platform: PilotPlatform): { refuse?: true; ask?: true; why: string } | null {
  const list = canonicalMods(keys, platform);
  const mods = new Set(list.slice(0, -1));
  const k = list.at(-1) || "";
  if ((mods.has("cmd") && mods.has("shift") && k === "q") || (mods.has("ctrl") && mods.has("cmd") && k === "q")) return { refuse: true, why: "signs you out or locks the computer" };
  if (mods.has("cmd") && mods.has("alt") && k === "escape") return { refuse: true, why: "opens Force Quit" };
  if (mods.has("win") && k === "l") return { refuse: true, why: "locks the computer" };
  if (mods.has("ctrl") && mods.has("alt") && ["delete", "forwarddelete", "backspace"].includes(k)) return { refuse: true, why: "opens the Windows security screen" };
  if (mods.has("ctrl") && mods.has("shift") && k === "escape") return { ask: true, why: "opens Task Manager" };
  if (mods.has("win") && k === "r") return { ask: true, why: "opens Run, which runs commands" };
  if (mods.has("win") && k === "x") return { ask: true, why: "opens the power menu" };
  if (mods.has("win") && k === "i") return { ask: true, why: "opens Windows Settings" };
  if ((mods.has("cmd") || mods.has("ctrl")) && ["q", "w"].includes(k)) return { ask: true, why: k === "q" ? "quits the app" : "closes the window or tab" };
  if ((mods.has("cmd") || mods.has("ctrl")) && ["delete", "backspace", "forwarddelete"].includes(k)) return { ask: true, why: "deletes" };
  if (mods.has("alt") && k === "f4") return { ask: true, why: "closes the window" };
  return null;
}

/** An element's words for matching: label, role, and a value only when it isn't secure. */
function elementWords(element: ControlElement | null | undefined) {
  if (!element) return "";
  return [element.label, element.role, element.secure ? "" : String(element.value ?? "").slice(0, 200)].filter(Boolean).join(" ");
}

function named(element: { label?: string } | null | undefined) {
  return Boolean(element?.label && element.label.trim());
}

function isSecure(element: { secure?: boolean; role?: string; label?: string } | null | undefined) {
  if (!element) return false;
  return Boolean(element.secure) || /secure|password/i.test(element.role || "") || CREDENTIAL_FIELD.test(element.label || "");
}

/** What the command does, for the confirmation pill. */
export function describeForConfirm(command: PilotCommand, element?: ControlElement | null, appName?: string | null) {
  const target = element ? ` (${(element.role || "element").replace(/^AX/, "").toLowerCase()}${element.label ? ` “${element.label.slice(0, 80)}”` : ""})` : "";
  const line = command.kind === "type" || command.kind === "type-element"
    ? `${command.kind === "type-element" ? `type into #${command.element}` : "type"} “${command.text.slice(0, 80)}${command.text.length > 80 ? "…" : ""}”`
    : formatCommand(command);
  return `${line}${target}${appName ? ` in ${appName}` : ""}`;
}

const confirm = (risk: Extract<GateDecision, { verdict: "confirm" }>["risk"], reason: string, summary: string): GateDecision => ({ verdict: "confirm", reason, summary, risk });
const refuse = (reason: string): GateDecision => ({ verdict: "refuse", reason });

function decide(command: PilotCommand, ctx: GateContext): GateDecision {
  // Ink, speech, notes and waits change nothing on the computer.
  if (!ACTING_COMMANDS.has(command.kind)) return { verdict: "run" };
  if (ctx.mode === "guide") return refuse("Guide mode shows the way and never acts: it points, circles and highlights instead.");

  const obs = ctx.observation || null;
  const app = obs?.app || null;
  const windowTitle = String(obs?.window?.title || "").trim();
  const element = ctx.element || null;
  const focused = obs?.focused || null;
  const summary = describeForConfirm(command, element, app?.name);

  // Never.
  if (app && (NEVER_CONTROL_APP.test(app.name || "") || NEVER_CONTROL_APP.test(app.bundleId || ""))) return refuse(`Pilot never acts in ${app.name || "this app"}: it holds passwords or security prompts.`);
  if (NEVER_CONTROL_WINDOW.test(windowTitle)) return refuse(`Pilot never acts in “${windowTitle}”: it's a security window.`);
  if (command.kind === "open") {
    const error = linkError(command.target);
    if (error) return refuse(error);
    if (NEVER_CONTROL_APP.test(command.target)) return refuse(`Pilot never opens ${command.target}: it holds passwords.`);
  }

  const pageAsks = HUMAN_CHECK.test(`${windowTitle}\n${String(obs?.text || "").slice(0, 6000)}`);
  const pointerAct = ["click", "double", "drag", "hold-mouse"].includes(command.kind);
  const typing = command.kind === "type" || command.kind === "press" || command.kind === "hold-key";
  if (HUMAN_CHECK.test(elementWords(element))
    || (typing && focused && HUMAN_CHECK.test([focused.label, focused.role].filter(Boolean).join(" ")))
    || (pageAsks && pointerAct)
    || (pageAsks && command.kind === "type" && !named(focused))
    || (pageAsks && (command.kind === "type-element" || command.kind === "press-element") && !named(element))) {
    return refuse("That's a CAPTCHA, passkey or verification code. Proving you're a person, or that it's you, stays with you.");
  }

  const keys = command.kind === "press" ? command.keys : command.kind === "hold-key" ? [command.key] : null;
  const keyRisk = keys ? riskyKeys(keys, ctx.platform) : null;
  if (keyRisk?.refuse) return refuse(`Pilot doesn't press that: it ${keyRisk.why}.`);

  // Every action asks in terminals and system settings.
  if (app && (ASK_EVERY_ACTION.test(app.name || "") || ASK_EVERY_PROCESS.test(app.bundleId || "")) || ASK_EVERY_WINDOW.test(windowTitle)) {
    return confirm("system", `${app?.name || windowTitle || "This app"} can run commands or change system settings.`, summary);
  }
  if (command.kind === "open" && ASK_EVERY_ACTION.test(command.target)) return confirm("system", `${command.target} can run commands or change system settings.`, summary);

  // Credentials: typing into a secure field asks. (Pilot never reads secure fields' values.)
  if ((command.kind === "type-element" && isSecure(element)) || (command.kind === "type" && isSecure(focused))) {
    return confirm("credentials", "This types into a password or secret field.", summary);
  }

  const words = elementWords(element);
  const pressesElement = command.kind === "press-element" && element;
  if (pressesElement && !BACKS_OUT.test(element!.label || "")) {
    if (PAY_WORDS.test(words)) return confirm("pay", "This may pay or place an order.", summary);
    if (DELETE_WORDS.test(words)) return confirm("delete", "This may delete something.", summary);
    if (SEND_WORDS.test(words)) return confirm("send", "This may send or publish something.", summary);
  }
  if (command.kind === "open" && /^mailto:/i.test(command.target)) return { verdict: "run" };

  // Keys.
  if (keys) {
    const list = canonicalMods(keys, ctx.platform);
    const k = list.at(-1) || "";
    const mods = new Set(list.slice(0, -1));
    const messaging = MESSAGING_APP.test(`${app?.name || ""} ${windowTitle}`) || COMPOSE_CONTEXT.test(`${focused?.label || ""} ${focused?.role || ""}`);
    if (k === "enter" && (mods.has("ctrl") || mods.has("cmd") || mods.has("win")) && (messaging || COMPOSE_CONTEXT.test(windowTitle))) return confirm("send", "This shortcut sends.", summary);
    if (k === "enter" && !mods.has("shift") && messaging) return confirm("send", `Enter sends in ${app?.name || "this app"}.`, summary);
    if ((k === "delete" || k === "backspace" || k === "forwarddelete") && mods.has("shift")) return confirm("delete", "Shift+Delete deletes for good.", summary);
    if (keyRisk?.ask) return confirm(keyRisk.why === "deletes" ? "delete" : "other", `It ${keyRisk.why}.`, summary);
    if ((k === "delete" || k === "backspace") && focused && !/text|edit|field|search|combo|document/i.test(focused.role || "")) {
      return confirm("delete", "This may delete the selected items.", summary);
    }
  }

  // Typed text.
  if (command.kind === "type" || command.kind === "type-element") {
    const text = command.text;
    const target = command.kind === "type-element" ? element : focused;
    if (/\d(?:[ -]?\d){12,18}/.test(text) && (PAY_WORDS.test(`${target?.label || ""} ${windowTitle}`) || /card|payment|billing/i.test(`${target?.label || ""} ${windowTitle}`))) {
      return confirm("pay", "This types what looks like a card number.", summary);
    }
    if (/\n/.test(text) && MESSAGING_APP.test(`${app?.name || ""} ${windowTitle}`)) return confirm("send", "A line break here may send the message.", summary);
  }
  return { verdict: "run" };
}

/** Gate one command. Refusals hold in every mode; Dry-run posts nothing that acts. */
export function gateCommand(command: PilotCommand, ctx: GateContext): GateResult {
  const decision = decide(command, ctx);
  const dryRun = ctx.mode === "dry-run" && ACTING_COMMANDS.has(command.kind) && decision.verdict !== "refuse";
  return { decision, dryRun };
}
