/**
 * Per-app notes for HANNAH Pilot ("In Mail, sign emails 'Best, Sam'"), kept on this device in
 * localStorage under `hannah.pilot.appNotes` as `{ [app]: string[] }`. The engine reads the same key and
 * shape and sends an app's notes only while that app is the target or in front.
 * Limits: 10 apps, 5 notes each, 300 characters a note.
 */

export const APP_NOTES_KEY = "hannah.pilot.appNotes";
export const APP_NOTES_LIMITS = { apps: 10, notesPerApp: 5, noteChars: 300, appChars: 120 } as const;

export type AppNotes = Record<string, string[]>;
type Store = Pick<Storage, "getItem" | "setItem" | "removeItem">;

/** What the notes editor needs; the default is localStorage. */
export interface AppNotesStore {
  read(): AppNotes;
  /** Replace one app's notes (an empty list removes the app). Returns everything as saved, within the limits. */
  setApp(app: string, notes: string[]): AppNotes;
}

const browserStore = (): Store | null => { try { return typeof localStorage === "undefined" ? null : localStorage; } catch { return null; } };

const cleanApp = (app: unknown) => String(app ?? "").replace(/\s+/g, " ").trim().slice(0, APP_NOTES_LIMITS.appChars);
const cleanNote = (note: unknown) => String(note ?? "").replace(/\s+/g, " ").trim().slice(0, APP_NOTES_LIMITS.noteChars);

/** Any stored value → valid notes: at most 10 apps (first kept), 5 non-empty notes each, 300 characters each. */
export function sanitizeAppNotes(raw: unknown): AppNotes {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out: AppNotes = {};
  for (const [name, list] of Object.entries(raw as Record<string, unknown>)) {
    if (Object.keys(out).length >= APP_NOTES_LIMITS.apps) break;
    const app = cleanApp(name);
    if (!app || !Array.isArray(list) || Object.prototype.hasOwnProperty.call(out, app)) continue;
    const notes = list.map(cleanNote).filter(Boolean).slice(0, APP_NOTES_LIMITS.notesPerApp);
    if (notes.length) out[app] = notes;
  }
  return out;
}

export function readAppNotes(store: Store | null = browserStore()): AppNotes {
  try {
    return sanitizeAppNotes(JSON.parse(store?.getItem(APP_NOTES_KEY) ?? "{}"));
  } catch {
    return {};
  }
}

/** Replace one app's notes. A new app beyond the tenth isn't added (the result says what was kept). */
export function setAppNotes(app: string, notes: string[], store: Store | null = browserStore()): AppNotes {
  const name = cleanApp(app);
  const current = readAppNotes(store);
  if (!name) return current;
  const existing = Object.keys(current).find((key) => key.toLowerCase() === name.toLowerCase());
  const cleaned = notes.map(cleanNote).filter(Boolean).slice(0, APP_NOTES_LIMITS.notesPerApp);
  const next: AppNotes = { ...current };
  if (existing) delete next[existing];
  if (cleaned.length) {
    if (!existing && Object.keys(next).length >= APP_NOTES_LIMITS.apps) return current;
    next[existing ?? name] = cleaned;
  }
  const saved = sanitizeAppNotes(next);
  try {
    if (Object.keys(saved).length) store?.setItem(APP_NOTES_KEY, JSON.stringify(saved));
    else store?.removeItem(APP_NOTES_KEY);
  } catch { /* not kept: the editor still shows it for now */ }
  return saved;
}

export const localAppNotesStore = (store: Store | null = browserStore()): AppNotesStore => ({
  read: () => readAppNotes(store),
  setApp: (app, notes) => setAppNotes(app, notes, store),
});
