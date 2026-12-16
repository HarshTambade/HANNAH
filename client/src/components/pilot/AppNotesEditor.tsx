import { useMemo, useState } from "react";
import { APP_NOTES_LIMITS, localAppNotesStore, type AppNotesStore } from "./notesAdapter";

/**
 * Per-app notes for Pilot: instructions for one app only, sent only while that app is the target or in
 * front. They never turn confirmations off. The store is a prop so another store can be swapped in.
 */
export default function AppNotesEditor({ store, apps = [] }: { store?: AppNotesStore; apps?: string[] }) {
  const notesStore = useMemo(() => store ?? localAppNotesStore(), [store]);
  const [notes, setNotes] = useState(() => notesStore.read());
  const [app, setApp] = useState("");
  const [draft, setDraft] = useState("");
  const names = Object.keys(notes);
  const full = names.length >= APP_NOTES_LIMITS.apps && !names.some((name) => name.toLowerCase() === app.trim().toLowerCase());
  const current = notes[names.find((name) => name.toLowerCase() === app.trim().toLowerCase()) ?? ""] ?? [];

  const add = () => {
    const text = draft.trim();
    if (!app.trim() || !text || current.length >= APP_NOTES_LIMITS.notesPerApp) return;
    setNotes(notesStore.setApp(app, [...current, text]));
    setDraft("");
  };
  const remove = (name: string, index: number) => setNotes(notesStore.setApp(name, (notes[name] ?? []).filter((_, at) => at !== index)));

  return (
    <section aria-labelledby="pilot-notes-title" className="space-y-3">
      <div>
        <h3 id="pilot-notes-title" className="text-sm font-semibold text-ink">Notes for one app</h3>
        <p className="mt-1 text-xs text-slate-500">Like “In Mail, sign emails ‘Best, Sam’”. Sent only while that app is the one Pilot works in. Up to {APP_NOTES_LIMITS.apps} apps, {APP_NOTES_LIMITS.notesPerApp} notes each. They never turn confirmations off.</p>
      </div>
      {names.length ? (
        <ul className="space-y-2">
          {names.map((name) => (
            <li key={name} className="rounded-lg border border-slate-200 bg-white p-2">
              <p className="text-xs font-semibold text-ink">{name}</p>
              <ul className="mt-1 space-y-1">
                {notes[name].map((note, index) => (
                  <li key={`${name}-${index}`} className="flex items-start justify-between gap-2 text-sm text-slate-700">
                    <span className="min-w-0 break-words">{note}</span>
                    <button type="button" className="shrink-0 text-xs text-slate-500 underline hover:text-ink" onClick={() => remove(name, index)} aria-label={`Remove note for ${name}: ${note}`}>Remove</button>
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      ) : <p className="text-xs text-slate-500">No notes yet.</p>}
      <form className="grid gap-2 sm:grid-cols-[10rem_minmax(0,1fr)_auto]" onSubmit={(event) => { event.preventDefault(); add(); }}>
        <label className="block">
          <span className="sr-only">App</span>
          <input list="pilot-notes-apps" value={app} onChange={(event) => setApp(event.target.value)} maxLength={APP_NOTES_LIMITS.appChars} placeholder="App" className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-sm" />
          <datalist id="pilot-notes-apps">{apps.map((name) => <option key={name} value={name} />)}</datalist>
        </label>
        <label className="block">
          <span className="sr-only">Note</span>
          <input value={draft} onChange={(event) => setDraft(event.target.value)} maxLength={APP_NOTES_LIMITS.noteChars} placeholder="Note" className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-sm" />
        </label>
        <button type="submit" disabled={!app.trim() || !draft.trim() || full || current.length >= APP_NOTES_LIMITS.notesPerApp} className="rounded-lg bg-ink px-3 py-1.5 text-sm font-medium text-white disabled:opacity-40">Add note</button>
      </form>
      {full ? <p className="text-xs text-amber-700">Notes are kept for {APP_NOTES_LIMITS.apps} apps at most. Remove one app's notes to add another.</p> : null}
      {!full && current.length >= APP_NOTES_LIMITS.notesPerApp ? <p className="text-xs text-amber-700">{app.trim()} has {APP_NOTES_LIMITS.notesPerApp} notes already.</p> : null}
    </section>
  );
}
