/** HANNAH Pilot Live mode: see LiveSession.ts and docs/PILOT.md ("Live mode"). */
export { LiveSession, fetchLiveSession, desktopFrame, desktopObserve } from "./LiveSession";
export type { LiveSessionDeps, LiveSocket, LiveState, LiveStatus } from "./LiveSession";
export { COORDINATE_SLACK_PX, LIVE_TOOL_NAMES, filterActLines, matchElements, coordinatesIn, distanceToBox } from "./tools";
export type { Box, FoundElement, LiveToolName } from "./tools";
export { codecFor, openaiCodec, geminiCodec } from "./transports";
export type { LiveCodec, LiveEvent, LiveGrant } from "./transports";
export { browserMicrophone, toPcm16, pcm16ToBase64 } from "./audio";
export type { Microphone, MicrophoneChunk } from "./audio";

import { LiveSession, type LiveSessionDeps } from "./LiveSession";

let shared: LiveSession | null = null;
/** The app's one Live session (the toggle and the desktop shell share it). */
export function liveSession(): LiveSession {
  shared ??= new LiveSession();
  return shared;
}

/** The desktop shell sets the session up with its own host (frames, observation, Esc twice) before first use. */
export function configureLiveSession(deps: LiveSessionDeps): LiveSession {
  if (!shared) shared = new LiveSession(deps);
  return shared;
}
