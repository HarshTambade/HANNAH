/**
 * Live mode tools, without the transport: what `find` returns, and the rule
 * that raw coordinates in `act` lines are accepted only near a box `find`
 * returned in this session (docs/PILOT.md, "Live mode").
 */
import type { ControlElement } from "../../DesktopFiles";
import type { PilotObservation } from "../protocol";

export const LIVE_TOOL_NAMES = ["act", "find", "check", "say", "task"] as const;
export type LiveToolName = (typeof LIVE_TOOL_NAMES)[number];

/** How far (screenshot pixels) a raw coordinate may be from a box `find` returned. */
export const COORDINATE_SLACK_PX = 48;

export type Box = { x: number; y: number; width: number; height: number };
export type FoundElement = { element: number; role: string; label: string; box: Box | null };

/** Distance from a point to a box (0 inside it). */
export function distanceToBox(x: number, y: number, box: Box) {
  const dx = Math.max(box.x - x, 0, x - (box.x + box.width));
  const dy = Math.max(box.y - y, 0, y - (box.y + box.height));
  return Math.hypot(dx, dy);
}

const NUMBER = String.raw`-?\d+(?:\.\d+)?`;
/** Commands whose arguments start with coordinates, and how many points they carry. */
const COORDINATE_COMMANDS: Record<string, number> = { move: 1, click: 1, double: 1, scroll: 1, inspect: 1, point: 1, circle: 1, highlight: 1, drag: 2, arrow: 2 };

/** The raw points in one command line (none for element commands or non-pointing commands). */
export function coordinatesIn(line: string): Array<{ x: number; y: number }> {
  const match = new RegExp(`^\\s*([a-z]+)\\s+(${NUMBER})\\s+(${NUMBER})(?:\\s+(${NUMBER})\\s+(${NUMBER}))?`, "i").exec(line);
  if (!match) return [];
  const points = COORDINATE_COMMANDS[match[1].toLowerCase()];
  if (!points) return [];
  const out = [{ x: Number(match[2]), y: Number(match[3]) }];
  if (points === 2 && match[4] !== undefined && match[5] !== undefined) out.push({ x: Number(match[4]), y: Number(match[5]) });
  return out;
}

/**
 * Split `act` lines into those that may run and those refused because a raw
 * coordinate isn't within `slack` of any box found this session. Element
 * references (#N) and lines without coordinates pass; the engine's gate and
 * mode still apply to everything that passes.
 */
export function filterActLines(lines: string[], boxes: Box[], slack = COORDINATE_SLACK_PX) {
  const allowed: string[] = [];
  const refused: Array<{ line: string; error: string }> = [];
  for (const raw of lines) {
    const line = String(raw ?? "").trim();
    if (!line) continue;
    const points = coordinatesIn(line);
    const far = points.find((point) => !boxes.some((box) => distanceToBox(point.x, point.y, box) <= slack));
    if (far) refused.push({ line, error: `raw coordinates (${far.x}, ${far.y}) aren't near anything find returned; use find, then #N` });
    else allowed.push(line);
  }
  return { allowed, refused };
}

function words(text: string) {
  return text.toLowerCase().normalize("NFKD").replace(/[^\p{L}\p{N}\s]/gu, " ").split(/\s+/).filter((word) => word.length > 1 && !STOP_WORDS.has(word));
}
const STOP_WORDS = new Set(["the", "a", "an", "to", "of", "in", "on", "at", "for", "button", "field", "box", "link", "that", "this", "my", "me", "with", "and", "or"]);

/**
 * Elements of an observation that match a description, best first. Element
 * numbers are 1-based positions in `observation.elements`, which is the list
 * `#N` refers to. Password fields are listed by role only: their value is
 * never returned.
 */
export function matchElements(observation: Pick<PilotObservation, "elements">, description: string, limit = 8): FoundElement[] {
  const wanted = words(description);
  const scored: Array<{ found: FoundElement; score: number }> = [];
  observation.elements.forEach((element: ControlElement, index) => {
    const label = element.label?.trim() ?? "";
    const haystack = `${label} ${element.secure ? "" : element.value ?? ""} ${element.role}`;
    const have = new Set(words(haystack));
    const hits = wanted.filter((word) => have.has(word) || [...have].some((other) => other.startsWith(word) || (word.startsWith(other) && other.length > 2))).length;
    const roleHint = /button|link|field|box|menu|tab|checkbox/i.exec(description)?.[0]?.toLowerCase();
    const roleBonus = roleHint && element.role.toLowerCase().includes(roleHint) ? 0.5 : 0;
    const score = wanted.length ? hits / wanted.length + roleBonus : roleBonus;
    if (score <= 0 || (element.enabled === false && score < 1)) return;
    scored.push({ found: { element: index + 1, role: element.role, label: element.secure ? "(password field)" : label.slice(0, 120), box: element.frame ? { ...element.frame } : null }, score });
  });
  return scored.sort((a, b) => b.score - a.score || a.found.element - b.found.element).slice(0, limit).map((entry) => entry.found);
}
