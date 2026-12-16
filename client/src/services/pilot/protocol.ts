/**
 * HANNAH Pilot: talk, and HANNAH acts on the screen. The shared contract between
 * the engine (planner, instant commands, executor, safety, clocks), the desktop
 * host (overlay, shortcuts, screen capture, input), Live mode and the MCP server.
 * See docs/PILOT.md. Types only: every module that needs one of these imports it
 * from here, so the pieces can be built and tested apart.
 *
 * The command grammar and the mode, Guide and Live designs follow Freefall
 * (MIT, https://github.com/walidboulanouar/freefall); see NOTICE.md.
 */

import type { ControlObservation } from "../DesktopFiles";

/** How Pilot acts. Dry-run plans and shows the target; Guide points and draws but never acts. */
export type PilotMode = "dry-run" | "background" | "drive" | "guide";
export const PILOT_MODES: readonly PilotMode[] = ["dry-run", "background", "drive", "guide"];

/** Screenshot pixels (the frame the model saw), top-left origin. The host maps them to screen points. */
export type Point = { x: number; y: number };
export type MouseButton = "left" | "right" | "middle";

/** One parsed command line. `#N` refers to element N of the latest observation's list. */
export type PilotCommand =
  | { kind: "move"; x: number; y: number }
  | { kind: "click"; x: number; y: number; button: MouseButton; count: number }
  | { kind: "double"; x: number; y: number }
  | { kind: "drag"; fromX: number; fromY: number; toX: number; toY: number }
  | { kind: "scroll"; x: number; y: number; dx: number; dy: number }
  | { kind: "type"; text: string }
  | { kind: "press"; keys: string[] }
  | { kind: "hold-key"; key: string }
  | { kind: "release-key"; key: string }
  | { kind: "hold-mouse"; button: MouseButton }
  | { kind: "release-mouse"; button: MouseButton }
  | { kind: "wait"; ms: number }
  | { kind: "inspect"; x: number; y: number; width: number; height: number }
  | { kind: "say"; text: string }
  | { kind: "done"; summary: string }
  | { kind: "task-add"; text: string }
  | { kind: "task-activate"; id: string }
  | { kind: "task-done"; id: string }
  | { kind: "note"; text: string }
  | { kind: "press-element"; element: number }
  | { kind: "type-element"; element: number; text: string }
  | { kind: "focus-element"; element: number }
  | { kind: "open"; target: string }
  | { kind: "point"; x: number; y: number; label?: string }
  | { kind: "point-element"; element: number; label?: string }
  | { kind: "circle"; x: number; y: number; r: number }
  | { kind: "arrow"; fromX: number; fromY: number; toX: number; toY: number }
  | { kind: "highlight"; x: number; y: number; width: number; height: number }
  | { kind: "clear" };

export type PilotCommandKind = PilotCommand["kind"];

/** Commands that change something on the computer. Guide refuses all of them; Dry-run posts none of them. */
export const ACTING_COMMANDS: ReadonlySet<PilotCommandKind> = new Set<PilotCommandKind>([
  "move", "click", "double", "drag", "scroll", "type", "press", "hold-key", "release-key", "hold-mouse", "release-mouse",
  "press-element", "type-element", "focus-element", "open",
]);
/** Drawing on the overlay. Allowed in every mode. */
export const INK_COMMANDS: ReadonlySet<PilotCommandKind> = new Set<PilotCommandKind>(["point", "point-element", "circle", "arrow", "highlight", "clear"]);

/** A line that didn't parse: the planner is told, and nothing runs. */
export type ParseError = { line: string; error: string };
export type ParsedLine = { ok: true; command: PilotCommand; line: string } | ({ ok: false } & ParseError);

/** What the safety gate decided for one command. */
export type GateDecision =
  | { verdict: "run" }
  | { verdict: "confirm"; reason: string; summary: string; risk: "send" | "delete" | "pay" | "credentials" | "system" | "other" }
  | { verdict: "refuse"; reason: string };

/** The six clocks of one action, in milliseconds. Kept locally only. */
export type PilotTiming = {
  id: string;
  runId: string;
  at: number;
  command: PilotCommandKind | "instant" | "live";
  /** frame captured → frame ready to send */
  observation: number;
  /** request sent → first byte back */
  transport: number;
  /** first byte → this command's line complete */
  inference: number;
  /** line complete → input posted */
  dispatch: number;
  /** input posted → the app's state changed (or the verification observation returned) */
  appResponse: number;
  /** change → the user saw feedback (overlay or reply) */
  feedback: number;
};

/** Bounded questions for the fast decision lane. */
export type DecisionQuestion =
  | { kind: "for-me"; transcript: string }
  | { kind: "done"; goal: string }
  | { kind: "risky"; command: string }
  | { kind: "stale"; plan: string[] }
  | { kind: "pick"; question: string; options: string[] };
export type DecisionAnswer = { kind: DecisionQuestion["kind"]; answer: boolean | string; confidence: number; via: "model" | "heuristic" };

/** A screenshot as sent to a model. */
export type PilotFrame = { base64: string; mediaType: "image/png" | "image/jpeg"; width: number; height: number; capturedAt: number; changed: boolean };

/** One observation: accessibility (from control.mjs) plus the frame. */
export type PilotObservation = ControlObservation & { frame?: PilotFrame };

/** Messages the engine sends to the on-screen overlay (Electron, transparent, click-through). Coordinates in screenshot pixels. */
export type OverlayMessage =
  | { kind: "target"; x: number; y: number; label?: string; state: "planning" | "acting" | "waiting" | "done" }
  | { kind: "ink"; shape: "point"; x: number; y: number; label?: string }
  | { kind: "ink"; shape: "circle"; x: number; y: number; r: number }
  | { kind: "ink"; shape: "arrow"; fromX: number; fromY: number; toX: number; toY: number }
  | { kind: "ink"; shape: "highlight"; x: number; y: number; width: number; height: number }
  | { kind: "clear" }
  | { kind: "bubble"; text: string; speaking?: boolean }
  | { kind: "status"; text: string; sharingWith?: string }
  | { kind: "hide" };

/** Where the frames go while Pilot runs: shown in the status line ("Screen → Anthropic"). */
export type Sharing = { provider: string; scope: "whole-screen" | "one-app"; app?: string };

/**
 * What the engine needs from the computer. The desktop implementation (host.ts)
 * talks to Electron; tests use a fake. Every call may throw; the engine reports it.
 */
export interface PilotHost {
  /** Accessibility of the target (or frontmost) app, plus a fresh frame when `frame` is set. */
  observe(options: { app?: string; frame?: boolean }): Promise<PilotObservation>;
  /** Post one acting command, already gated. Element commands carry the element's path. */
  perform(command: PilotCommand, context: { mode: PilotMode; observationId: string; elementPath?: string }): Promise<{ ok: boolean; message: string; changed?: boolean }>;
  overlay(message: OverlayMessage): void;
  /** Countdown confirmation pill (Cancel / Now). Resolves true to go ahead. */
  confirm(summary: string, countdownMs: number): Promise<boolean>;
  /** Esc twice anywhere. */
  onStop(listener: () => void): () => void;
  /** The user moved the mouse or typed (Drive and Dry-run hand control back). */
  onUserInput(listener: () => void): () => void;
  /** Push-to-talk shortcut held / released, with the pointer position at release. */
  onPushToTalk(listener: (event: { phase: "down" | "up"; pointer?: Point }) => void): () => void;
  /** Whether this computer can act at all (permissions, platform), in plain words when not. */
  status(): Promise<{ available: boolean; reason: string | null }>;
}

export type PilotRunState = "idle" | "listening" | "planning" | "acting" | "waiting-confirmation" | "done" | "failed" | "stopped";

export type PilotRun = {
  id: string;
  request: string;
  mode: PilotMode;
  state: PilotRunState;
  startedAt: number;
  finishedAt: number | null;
  /** Lines the planner wrote, with what happened to each. */
  steps: Array<{ line: string; outcome: "ran" | "dry-run" | "refused" | "declined" | "failed" | "ink" | "said"; detail?: string; at: number }>;
  summary: string | null;
  error: string | null;
  sharing: Sharing | null;
};

/** The engine's public face: the UI, Live mode, the chat tool and the MCP server all use this. */
export interface PilotEngine {
  /** Instant command if the text matches one, else a planned run. */
  run(text: string, options?: { mode?: PilotMode; app?: string; pointer?: Point }): Promise<PilotRun>;
  /** Run command lines directly (MCP `act`, Live `act`): parsed, gated and executed like planner lines. */
  act(lines: string[], options?: { mode?: PilotMode }): Promise<PilotRun>;
  decide(questions: DecisionQuestion[]): Promise<DecisionAnswer[]>;
  stop(reason?: string): void;
  mode(): PilotMode;
  setMode(mode: PilotMode): void;
  current(): PilotRun | null;
  runs(): PilotRun[];
  timings(runId?: string): PilotTiming[];
  subscribe(listener: (run: PilotRun | null) => void): () => void;
}
