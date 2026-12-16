/**
 * The six clocks of every Pilot action (observation, transport, inference,
 * dispatch, app response, feedback), kept on this device only: a ring buffer
 * of at most 500 records in localStorage. Numbers and the command kind only,
 * never screen content or text.
 */
import type { PilotTiming } from "./protocol";
import { defaultStorage, readJson, writeJson, type StorageLike } from "./storage";

export const TIMINGS_KEY = "hannah.pilot.timings";
export const MAX_TIMINGS = 500;

/** Moments of one action, as timestamps in milliseconds. Missing marks count as 0 ms. */
export type ClockMarks = {
  captured?: number;
  frameReady?: number;
  requestSent?: number;
  firstByte?: number;
  lineComplete?: number;
  posted?: number;
  changed?: number;
  feedback?: number;
};

const span = (from?: number, to?: number) => (Number.isFinite(from) && Number.isFinite(to) ? Math.max(0, Math.round((to as number) - (from as number))) : 0);

/** One PilotTiming from the marks of an action. */
export function timingFromMarks(marks: ClockMarks, meta: Pick<PilotTiming, "id" | "runId" | "at" | "command">): PilotTiming {
  return {
    ...meta,
    observation: span(marks.captured, marks.frameReady),
    transport: span(marks.requestSent, marks.firstByte),
    inference: span(marks.firstByte, marks.lineComplete),
    dispatch: span(marks.lineComplete, marks.posted),
    appResponse: span(marks.posted, marks.changed),
    feedback: span(marks.changed ?? marks.posted, marks.feedback),
  };
}

const FIELDS = ["observation", "transport", "inference", "dispatch", "appResponse", "feedback"] as const;

function valid(record: unknown): record is PilotTiming {
  const r = record as PilotTiming;
  return Boolean(r) && typeof r.id === "string" && typeof r.runId === "string" && Number.isFinite(r.at) && typeof r.command === "string" && FIELDS.every((field) => Number.isFinite(r[field]));
}

/** Only the timing fields, so nothing else can ride along into storage. */
function clean(t: PilotTiming): PilotTiming {
  return { id: t.id.slice(0, 64), runId: t.runId.slice(0, 64), at: t.at, command: t.command, observation: t.observation, transport: t.transport, inference: t.inference, dispatch: t.dispatch, appResponse: t.appResponse, feedback: t.feedback };
}

export function createTimingStore(storage: StorageLike | null = defaultStorage(), max = MAX_TIMINGS) {
  let memory: PilotTiming[] = readJson<unknown[]>(storage, TIMINGS_KEY, []).filter(valid).slice(-max);
  return {
    record(timing: PilotTiming) {
      if (!valid(timing)) return;
      memory = [...memory, clean(timing)].slice(-max);
      writeJson(storage, TIMINGS_KEY, memory);
    },
    list(runId?: string): PilotTiming[] {
      return runId ? memory.filter((t) => t.runId === runId) : [...memory];
    },
    clear() {
      memory = [];
      storage?.removeItem(TIMINGS_KEY);
    },
  };
}
export type TimingStore = ReturnType<typeof createTimingStore>;

/** A fixed-width text table of timings (newest last), for Settings → Pilot → Recent runs. */
export function formatTimingTable(timings: PilotTiming[], limit = 20): string {
  const rows = timings.slice(-limit);
  const header = ["command", "observe", "transport", "inference", "dispatch", "app", "feedback", "total"];
  const body = rows.map((t) => [t.command, ...FIELDS.map((field) => `${t[field]}`), `${FIELDS.reduce((sum, field) => sum + t[field], 0)}`]);
  if (!body.length) return "No Pilot actions recorded yet.";
  const widths = header.map((h, i) => Math.max(h.length, ...body.map((row) => row[i].length)));
  const line = (cells: string[]) => cells.map((cell, i) => (i === 0 ? cell.padEnd(widths[i]) : cell.padStart(widths[i]))).join("  ").trimEnd();
  return [line(header), line(widths.map((w) => "-".repeat(w))), ...body.map(line), "", "All times in milliseconds."].join("\n");
}
