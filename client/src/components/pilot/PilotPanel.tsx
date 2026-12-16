import { useCallback, useEffect, useState, type FormEvent } from "react";
import { hannahDesktop, type PilotHostInfo } from "../../services/DesktopFiles";
import { acceptPilotDisclosure, configurePilotShortcut, PILOT_KEYS, readPilotPrefs, writePilotPref } from "../../services/pilot/host";
import type { PilotEngine, PilotMode, PilotRun } from "../../services/pilot/protocol";
import { onPilotEngine, pilotEngine } from "../../services/pilot/registry";
import AppNotesEditor from "./AppNotesEditor";
import DisclosureModal from "./DisclosureModal";
import { modeChoices, needsDisclosure, readTimings, RUN_STATE_LABEL, sharingLine, shortcutLabel, STEP_OUTCOME_LABEL } from "./pilotUi";
import RecentRuns from "./RecentRuns";
import { PilotLiveToggle } from "./live";

/**
 * The Pilot screen (desktop app only): ask, pick a mode, watch the run, stop it. Private mode and per-app
 * notes live here too; Settings → Pilot has the shortcut, Drive and spoken replies.
 */

const card = "deck-card tone-plain";
const isMac = typeof navigator !== "undefined" && /Mac/i.test(navigator.platform || navigator.userAgent || "");

function useEngine() {
  const [engine, setEngine] = useState<PilotEngine | null>(() => pilotEngine());
  useEffect(() => onPilotEngine(setEngine), []);
  return engine;
}

function useRun(engine: PilotEngine | null) {
  const [run, setRun] = useState<PilotRun | null>(() => engine?.current() ?? engine?.runs()[0] ?? null);
  useEffect(() => {
    if (!engine) return;
    setRun(engine.current() ?? engine.runs()[0] ?? null);
    return engine.subscribe((next) => setRun(next ?? engine.runs()[0] ?? null));
  }, [engine]);
  return run;
}

const ACTIVE = new Set<PilotRun["state"]>(["listening", "planning", "acting", "waiting-confirmation"]);

export default function PilotPanel() {
  const engine = useEngine();
  const run = useRun(engine);
  const [prefs, setPrefs] = useState(() => readPilotPrefs());
  const [mode, setMode] = useState<PilotMode>(() => prefs.defaultMode);
  const [text, setText] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [apps, setApps] = useState<string[]>([]);
  const [hostInfo, setHostInfo] = useState<PilotHostInfo | null>(null);
  const [timings, setTimings] = useState(() => readTimings());
  const active = Boolean(run && ACTIVE.has(run.state));
  const refreshPrefs = () => setPrefs(readPilotPrefs());

  useEffect(() => {
    void hannahDesktop().pilotHostInfo().then(setHostInfo, () => setHostInfo(null));
    void hannahDesktop().runningApps().then(({ apps: list }) => setApps(list.map((item) => item.name)), () => setApps([]));
  }, []);
  // A finished run adds its clocks.
  useEffect(() => { if (!active) setTimings(readTimings()); }, [active, run?.id]);

  const start = useCallback(async (request: string) => {
    if (!engine) return;
    setError(null);
    try {
      const current = readPilotPrefs();
      await engine.run(request, { mode, ...(current.privateMode && current.privateApp ? { app: current.privateApp } : {}) });
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
    }
  }, [engine, mode]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const request = text.trim();
    if (!request || !engine || active) return;
    if (prefs.privateMode && !prefs.privateApp) { setError("Private mode is on: pick the app Pilot may see."); return; }
    if (needsDisclosure(prefs)) { setPending(request); return; }
    setText("");
    void start(request);
  };

  const accept = () => {
    acceptPilotDisclosure();
    const next = readPilotPrefs();
    setPrefs(next);
    void configurePilotShortcut(next).then((info) => { if (info) setHostInfo(info); });
    const request = pending;
    setPending(null);
    if (request) { setText(""); void start(request); }
  };

  const choosePrivate = (on: boolean) => { writePilotPref(PILOT_KEYS.privateMode, on); refreshPrefs(); };
  const chooseApp = (name: string) => { writePilotPref(PILOT_KEYS.privateApp, name || null); refreshPrefs(); };
  const talk = hostInfo?.pushToTalk;

  return (
    <div className="mx-auto max-w-4xl space-y-4 px-3 pb-12 pt-5 sm:px-6 sm:pt-8" data-testid="pilot-panel">
      <header>
        <h1 className="text-xl font-semibold text-ink">Pilot</h1>
        <p className="mt-1 text-sm text-slate-600">Say or type what to do, and HANNAH does it on this computer. <strong>Esc twice stops everything.</strong></p>
        {engine ? <div className="mt-2"><PilotLiveToggle /></div> : null}
      </header>

      {!engine ? (
        <p className="rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-800" role="status">Pilot couldn't start on this computer. Settings → Pilot → Check setup says what's missing; your notes and settings below are kept.</p>
      ) : null}

      <section className="deck-frame" aria-label="Ask Pilot">
        <div className={card}>
          <form onSubmit={submit} className="flex flex-col gap-2 sm:flex-row">
            <label className="min-w-0 flex-1">
              <span className="sr-only">What should I do?</span>
              <input value={text} onChange={(event) => setText(event.target.value)} placeholder="What should I do?" maxLength={2000} disabled={!engine} className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm" />
            </label>
            <button type="submit" disabled={!engine || active || !text.trim()} className="rounded-xl bg-ink px-4 py-2 text-sm font-medium text-white disabled:opacity-40">Go</button>
            {active ? <button type="button" onClick={() => engine?.stop("stopped from the Pilot screen")} className="rounded-xl bg-rose-600 px-4 py-2 text-sm font-medium text-white">Stop</button> : null}
          </form>
          {talk?.enabled && talk.accelerator ? (
            <p className="mt-2 text-xs text-slate-500">Talk: {shortcutLabel(talk.accelerator, isMac)} — press to talk, press again to send.{talk.registered ? "" : ` ${talk.error ?? ""}`}</p>
          ) : null}
          <fieldset className="mt-3 flex flex-wrap gap-2">
            <legend className="sr-only">Mode</legend>
            {modeChoices(prefs.allowDrive).map((choice) => (
              <label key={choice.mode} title={choice.hint} className={`flex items-center gap-2 rounded-lg border px-3 py-1.5 text-sm ${choice.disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer"} ${mode === choice.mode ? "border-sky-500 bg-sky-50" : "border-slate-200 bg-white"}`}>
                <input type="radio" name="pilot-mode" value={choice.mode} checked={mode === choice.mode} disabled={choice.disabled || active} onChange={() => { setMode(choice.mode); engine?.setMode(choice.mode); }} />
                {choice.label}
              </label>
            ))}
          </fieldset>
          <p className="mt-1 text-xs text-slate-500">{modeChoices(prefs.allowDrive).find((choice) => choice.mode === mode)?.hint}</p>
          <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
            <label className="flex items-center gap-2"><input type="checkbox" checked={prefs.privateMode} onChange={(event) => choosePrivate(event.target.checked)} disabled={active} /> Private mode (share one app)</label>
            {prefs.privateMode ? (
              <label className="flex items-center gap-2">
                <span className="sr-only">App to share</span>
                <select value={prefs.privateApp ?? ""} onChange={(event) => chooseApp(event.target.value)} disabled={active} className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-sm">
                  <option value="">Pick an app…</option>
                  {[...new Set([...(prefs.privateApp ? [prefs.privateApp] : []), ...apps])].map((name) => <option key={name} value={name}>{name}</option>)}
                </select>
              </label>
            ) : null}
          </div>
          <p className="mt-2 text-xs text-slate-500" role="status" data-testid="pilot-sharing">{sharingLine(active ? run : null)}</p>
          {error ? <p className="mt-2 text-sm text-rose-700" role="alert">{error}</p> : null}
        </div>
      </section>

      {run ? (
        <section className="deck-frame" aria-label="Current run">
          <div className={card}>
            <div className="flex items-baseline justify-between gap-2">
              <h2 className="min-w-0 truncate text-sm font-semibold text-ink">“{run.request}”</h2>
              <span className="shrink-0 text-xs text-slate-500">{RUN_STATE_LABEL[run.state]} · {run.mode}</span>
            </div>
            <ol className="mt-2 space-y-1" aria-live="polite">
              {run.steps.map((step, index) => (
                <li key={`${step.at}-${index}`} className="flex gap-2 text-sm">
                  <span className={`w-16 shrink-0 text-xs font-medium ${step.outcome === "ran" ? "text-emerald-700" : step.outcome === "failed" || step.outcome === "refused" ? "text-rose-700" : "text-slate-500"}`}>{STEP_OUTCOME_LABEL[step.outcome]}</span>
                  <span className="min-w-0 break-words font-mono text-xs text-slate-700">{step.line}{step.detail ? <span className="font-sans text-slate-500"> — {step.detail}</span> : null}</span>
                </li>
              ))}
            </ol>
            {run.summary ? <p className="mt-2 text-sm text-slate-700">{run.summary}</p> : null}
            {run.error ? <p className="mt-2 text-sm text-rose-700">{run.error}</p> : null}
          </div>
        </section>
      ) : null}

      <section className="deck-frame" aria-label="Notes for one app">
        <div className={card}><AppNotesEditor apps={apps} /></div>
      </section>

      <section className="deck-frame" aria-label="Recent runs">
        <div className={card}><RecentRuns timings={timings} /></div>
      </section>

      {pending !== null ? <DisclosureModal provider={run?.sharing?.provider} onAccept={accept} onCancel={() => setPending(null)} /> : null}
    </div>
  );
}
