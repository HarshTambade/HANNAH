/**
 * What HANNAH's companion character is doing, decided from what the app is doing.
 *
 * The machine is pure: no React, no DOM, no clock of its own. The app passes its signals and
 * the current time; the machine answers with the state to show and when it
 * should be asked again (for a pending change or for falling asleep).
 *
 * Priority, highest first (the first rule that matches wins):
 *   1. sleeping   the companion's window is hidden or minimized (nobody can see her)
 *   2. warning    something failed, or an action waits for the user's approval
 *   3. listening  the user is talking to her
 *   4. explaining a long answer is streaming (she presents it)
 *   5. speaking   she is talking or presenting a reply
 *   6. thinking   a reply is being prepared
 *   7. working    an agent task runs in the background
 *   8. sleeping   nothing has happened for SLEEP_AFTER_MS
 *   9. happy      the conversation's emotion is happy (or surprised)
 *  10. concerned  the conversation's emotion is sad or angry
 *  11. idle       anything else
 *
 * Debounce: a state of higher priority than the one shown takes over at once
 * (she reacts immediately when spoken to or when something goes wrong). A
 * state of lower priority must hold for FALL_DELAY_MS before it shows, so
 * the gaps between sentences, streamed chunks or tool calls don't make her
 * flicker between speaking, thinking and idle.
 */
import { useEffect, useRef, useState } from "react";
import type { Emotion } from "../../types";

export const COMPANION_STATES = ["idle", "listening", "thinking", "speaking", "happy", "concerned", "working", "explaining", "warning", "sleeping"] as const;
export type CompanionState = (typeof COMPANION_STATES)[number];

export type CompanionSignals = {
  listening: boolean;
  thinking: boolean;
  speaking: boolean;
  /** An agent or workforce task runs in the background. */
  agentTaskRunning: boolean;
  /** A long answer is streaming. */
  explaining: boolean;
  /** An action waits for the user's approval. */
  waitingApproval: boolean;
  /** Something failed that the user should know about. */
  error: boolean;
  emotion: Emotion;
  /** Milliseconds since the user last touched the app. */
  idleMs: number;
  /** The window showing the companion is hidden or minimized. */
  windowHidden: boolean;
};

export const SLEEP_AFTER_MS = 5 * 60 * 1000;
export const FALL_DELAY_MS = 700;

export const DEFAULT_SIGNALS: CompanionSignals = {
  listening: false, thinking: false, speaking: false, agentTaskRunning: false, explaining: false,
  waitingApproval: false, error: false, emotion: "neutral", idleMs: 0, windowHidden: false,
};

/** Rank used for debouncing: lower number = higher priority. */
export const STATE_PRIORITY: Record<CompanionState, number> = {
  warning: 1, listening: 2, explaining: 3, speaking: 4, thinking: 5, working: 6, sleeping: 7, happy: 8, concerned: 9, idle: 10,
};

/** Human wording for screen readers and labels. */
export const STATE_LABELS: Record<CompanionState, string> = {
  idle: "idle", listening: "listening", thinking: "thinking", speaking: "speaking", happy: "happy", concerned: "concerned",
  working: "working on a task", explaining: "explaining", warning: "needs your attention", sleeping: "sleeping",
};

/** The state the signals ask for, with no debouncing. */
export function resolveCompanionState(signals: CompanionSignals): CompanionState {
  if (signals.windowHidden) return "sleeping";
  if (signals.error || signals.waitingApproval) return "warning";
  if (signals.listening) return "listening";
  if (signals.explaining) return "explaining";
  if (signals.speaking) return "speaking";
  if (signals.thinking) return "thinking";
  if (signals.agentTaskRunning) return "working";
  if (signals.idleMs >= SLEEP_AFTER_MS) return "sleeping";
  if (signals.emotion === "happy" || signals.emotion === "surprised") return "happy";
  if (signals.emotion === "sad" || signals.emotion === "angry") return "concerned";
  return "idle";
}

/** Rank of a resolved state for debouncing. A hidden window outranks everything. */
function rank(state: CompanionState, signals: CompanionSignals) {
  return state === "sleeping" && signals.windowHidden ? 0 : STATE_PRIORITY[state];
}

export type CompanionStep = {
  state: CompanionState;
  /** Call update again after this many ms (a pending change, or the sleep threshold), or null if nothing is due. */
  recheckInMs: number | null;
};

export class CompanionStateMachine {
  private shown: CompanionState;
  private shownRank: number;
  private pending: { state: CompanionState; since: number } | null = null;
  private lastBusyAt: number | null = null;
  private wasBusy = false;

  constructor(initial: CompanionState = "idle", private readonly fallDelayMs = FALL_DELAY_MS) {
    this.shown = initial;
    this.shownRank = STATE_PRIORITY[initial];
  }

  get state() {
    return this.shown;
  }

  update(input: CompanionSignals, now: number): CompanionStep {
    // Idle time counts from the user's last touch or from the end of her last activity,
    // whichever is later: a long voice conversation is not five idle minutes.
    const busy = input.listening || input.thinking || input.speaking || input.explaining || input.agentTaskRunning || input.waitingApproval || input.error;
    if (busy || this.wasBusy) this.lastBusyAt = now;
    this.wasBusy = busy;
    const signals = this.lastBusyAt === null ? input : { ...input, idleMs: Math.min(input.idleMs, Math.max(0, now - this.lastBusyAt)) };
    const wanted = resolveCompanionState(signals);
    const wantedRank = rank(wanted, signals);
    let recheckInMs: number | null = null;
    if (wanted === this.shown) {
      this.pending = null;
      this.shownRank = wantedRank;
    } else if (wantedRank < this.shownRank) {
      // Higher priority: at once.
      this.shown = wanted;
      this.shownRank = wantedRank;
      this.pending = null;
    } else {
      if (!this.pending || this.pending.state !== wanted) this.pending = { state: wanted, since: now };
      const waited = now - this.pending.since;
      if (waited >= this.fallDelayMs) {
        this.shown = wanted;
        this.shownRank = wantedRank;
        this.pending = null;
      } else {
        recheckInMs = this.fallDelayMs - waited;
      }
    }
    // Falling asleep needs no new signal, only time: say when to look again.
    if (recheckInMs === null && !signals.windowHidden && this.shown !== "sleeping" && signals.idleMs < SLEEP_AFTER_MS) {
      recheckInMs = SLEEP_AFTER_MS - signals.idleMs;
    }
    return { state: this.shown, recheckInMs };
  }
}

/**
 * Signals other parts of the app report, as a window event:
 * `window.dispatchEvent(new CustomEvent(COMPANION_SIGNAL_EVENT, { detail: { agentTaskRunning: true } }))`.
 * Only the keys below are accepted; anything else is ignored.
 */
export const COMPANION_SIGNAL_EVENT = "hannah:companion-signal";
export type ReportedSignals = Partial<Pick<CompanionSignals, "agentTaskRunning" | "explaining" | "waitingApproval" | "error">>;
const REPORTED_KEYS = ["agentTaskRunning", "explaining", "waitingApproval", "error"] as const;

/** Keep only the known boolean keys of an event's detail. */
export function readReportedSignals(detail: unknown): ReportedSignals {
  const out: ReportedSignals = {};
  if (!detail || typeof detail !== "object") return out;
  for (const key of REPORTED_KEYS) {
    const value = (detail as Record<string, unknown>)[key];
    if (typeof value === "boolean") out[key] = value;
  }
  return out;
}

/** Report signals from anywhere in the app (no-op without a window). */
export function reportCompanionSignals(signals: ReportedSignals) {
  try { window.dispatchEvent(new CustomEvent(COMPANION_SIGNAL_EVENT, { detail: signals })); } catch { /* no window here */ }
}

/** The four activities the chat reports today, as signals. */
export function signalsFromActivity(activity: string): Pick<CompanionSignals, "listening" | "thinking" | "speaking"> {
  return { listening: activity === "listening", thinking: activity === "thinking", speaking: activity === "speaking" };
}

export function isCompanionState(value: unknown): value is CompanionState {
  return typeof value === "string" && (COMPANION_STATES as readonly string[]).includes(value);
}

// ---------- React glue (the only part that touches React or the DOM) ----------

/**
 * The debounced state for `signals`, with idle time measured from
 * `lastInteractionAt` (ms timestamp). Re-evaluated on its own when a pending
 * change or the sleep threshold is due, so the caller needn't re-render on a clock.
 */
export function useCompanionState(signals: Omit<CompanionSignals, "idleMs">, lastInteractionAt: number): CompanionState {
  const machine = useRef<CompanionStateMachine | null>(null);
  machine.current ??= new CompanionStateMachine(resolveCompanionState({ ...signals, idleMs: Math.max(0, Date.now() - lastInteractionAt) }));
  const [state, setState] = useState<CompanionState>(machine.current.state);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const step = machine.current!.update({ ...signals, idleMs: Math.max(0, Date.now() - lastInteractionAt) }, Date.now());
    setState(step.state);
    if (step.recheckInMs === null) return;
    const timer = window.setTimeout(() => setTick((value) => value + 1), Math.max(16, step.recheckInMs + 5));
    return () => window.clearTimeout(timer);
    // `signals` is compared field by field so a new object with the same values does nothing.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tick, lastInteractionAt, signals.listening, signals.thinking, signals.speaking, signals.agentTaskRunning, signals.explaining, signals.waitingApproval, signals.error, signals.emotion, signals.windowHidden]);
  return state;
}

/** Re-record the last interaction at most this often: idle time only matters against SLEEP_AFTER_MS. */
const INTERACTION_RESOLUTION_MS = 30_000;

/**
 * When the user last pressed a key, clicked, touched or scrolled in this page
 * (ms timestamp, to within 30 s). It changes at most twice a minute, so the
 * component using it doesn't re-render on every keystroke; after a long idle
 * spell the first touch updates it at once.
 */
export function useLastInteraction(): number {
  const [last, setLast] = useState(() => Date.now());
  useEffect(() => {
    let recorded = Date.now();
    const mark = () => {
      const now = Date.now();
      if (now - recorded < INTERACTION_RESOLUTION_MS) return;
      recorded = now;
      setLast(now);
    };
    const events = ["pointerdown", "keydown", "wheel", "touchstart"] as const;
    for (const name of events) window.addEventListener(name, mark, { passive: true });
    return () => {
      for (const name of events) window.removeEventListener(name, mark);
    };
  }, []);
  return last;
}

/** Whether this page is hidden (minimized window, background tab). */
export function usePageHidden(): boolean {
  const [hidden, setHidden] = useState(() => typeof document !== "undefined" && document.visibilityState === "hidden");
  useEffect(() => {
    const update = () => setHidden(document.visibilityState === "hidden");
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);
  return hidden;
}

/** Signals reported through COMPANION_SIGNAL_EVENT, merged as they arrive. */
export function useReportedSignals(): ReportedSignals {
  const [reported, setReported] = useState<ReportedSignals>({});
  useEffect(() => {
    const onSignal = (event: Event) => {
      const next = readReportedSignals((event as CustomEvent).detail);
      if (Object.keys(next).length) setReported((current) => ({ ...current, ...next }));
    };
    window.addEventListener(COMPANION_SIGNAL_EVENT, onSignal);
    return () => window.removeEventListener(COMPANION_SIGNAL_EVENT, onSignal);
  }, []);
  return reported;
}
