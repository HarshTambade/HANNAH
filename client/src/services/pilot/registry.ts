/**
 * The one Pilot engine of this app. The desktop shell creates it at start with its
 * host and registers it here; the Pilot screen, the chat tool, Live mode and the
 * MCP bridge read it from here (null where Pilot can't run, e.g. web and phones).
 */
import type { PilotEngine } from "./protocol";

let engine: PilotEngine | null = null;
const listeners = new Set<(engine: PilotEngine | null) => void>();

export function registerPilotEngine(next: PilotEngine | null) {
  engine = next;
  for (const listener of listeners) listener(engine);
}

export function pilotEngine(): PilotEngine | null {
  return engine;
}

export function onPilotEngine(listener: (engine: PilotEngine | null) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
