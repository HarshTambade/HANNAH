/**
 * Per-app notes: short instructions for one app only ("In Mail, sign emails
 * 'Best, Sam'"), sent to the planner only while that app is the target or in
 * front. Up to 10 apps, 5 notes each, 300 characters a note. Notes are
 * advice to the planner; they never turn a confirmation off (the gate doesn't
 * read them).
 */
import { defaultStorage, readJson, writeJson, type StorageLike } from "./storage";

export const NOTES_KEY = "hannah.pilot.appNotes";
export const NOTE_LIMITS = Object.freeze({ apps: 10, notesPerApp: 5, chars: 300, appNameChars: 120 });

export type AppNotes = Record<string, string[]>;

const key = (app: string) => String(app ?? "").trim().toLowerCase();

function sanitize(raw: unknown): AppNotes {
  const out: AppNotes = {};
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return out;
  for (const [app, notes] of Object.entries(raw as Record<string, unknown>)) {
    if (Object.keys(out).length >= NOTE_LIMITS.apps) break;
    const name = app.trim().slice(0, NOTE_LIMITS.appNameChars);
    if (!name || !Array.isArray(notes)) continue;
    const list = notes.filter((note): note is string => typeof note === "string" && Boolean(note.trim())).map((note) => note.trim().slice(0, NOTE_LIMITS.chars)).slice(0, NOTE_LIMITS.notesPerApp);
    if (list.length) out[name] = list;
  }
  return out;
}

export function createNotesStore(storage: StorageLike | null = defaultStorage()) {
  let notes = sanitize(readJson<unknown>(storage, NOTES_KEY, {}));
  const save = () => writeJson(storage, NOTES_KEY, notes);
  const findApp = (app: string) => Object.keys(notes).find((name) => key(name) === key(app));
  return {
    all(): AppNotes {
      return Object.fromEntries(Object.entries(notes).map(([app, list]) => [app, [...list]]));
    },
    /** This app's notes (case-insensitive), or none. */
    notesFor(app: string | null | undefined): string[] {
      if (!app || !key(app)) return [];
      const name = findApp(app);
      return name ? [...notes[name]] : [];
    },
    add(app: string, note: string) {
      const name = String(app ?? "").trim().slice(0, NOTE_LIMITS.appNameChars);
      const text = String(note ?? "").trim();
      if (!name) throw new Error("Say which app the note is for.");
      if (!text) throw new Error("The note is empty.");
      if (text.length > NOTE_LIMITS.chars) throw new Error(`A note can be up to ${NOTE_LIMITS.chars} characters.`);
      const existing = findApp(name);
      if (!existing && Object.keys(notes).length >= NOTE_LIMITS.apps) throw new Error(`Pilot keeps notes for up to ${NOTE_LIMITS.apps} apps. Remove one first.`);
      const list = existing ? notes[existing] : [];
      if (list.length >= NOTE_LIMITS.notesPerApp) throw new Error(`Each app can have up to ${NOTE_LIMITS.notesPerApp} notes.`);
      notes = { ...notes, [existing || name]: [...list, text] };
      save();
    },
    remove(app: string, index: number) {
      const name = findApp(app);
      if (!name) return;
      const list = notes[name].filter((_, i) => i !== index);
      const next = { ...notes };
      if (list.length) next[name] = list;
      else delete next[name];
      notes = next;
      save();
    },
    clear(app?: string) {
      if (app === undefined) notes = {};
      else {
        const name = findApp(app);
        if (!name) return;
        const next = { ...notes };
        delete next[name];
        notes = next;
      }
      save();
    },
  };
}
export type NotesStore = ReturnType<typeof createNotesStore>;

/** This app's notes from this device's store. */
export function notesFor(appName: string | null | undefined, storage: StorageLike | null = defaultStorage()): string[] {
  return createNotesStore(storage).notesFor(appName);
}
