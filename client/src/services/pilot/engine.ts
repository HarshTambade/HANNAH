/**
 * Placeholder until the engine lands: the real createPilotEngine (instant commands,
 * streaming planner, executor, safety gate, clocks) replaces this file.
 */
import type { PilotEngine, PilotHost } from "./protocol";

export type PilotEngineOptions = {
  /** Server base for /api/pilot/plan and /api/pilot/decide; defaults to the app's API. */
  fetchImpl?: typeof fetch;
  now?: () => number;
};

export function createPilotEngine(_host: PilotHost, _options: PilotEngineOptions = {}): PilotEngine {
  throw new Error("HANNAH Pilot isn't built into this version yet.");
}
