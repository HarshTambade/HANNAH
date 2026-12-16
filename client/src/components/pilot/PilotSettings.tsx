import { useEffect, useState, type ReactNode } from "react";
import { hannahDesktop, type PilotHostInfo } from "../../services/DesktopFiles";
import { configurePilotShortcut, PILOT_KEYS, pilotAvailableHere, readPilotPrefs, writePilotPref } from "../../services/pilot/host";
import type { PilotMode } from "../../services/pilot/protocol";
import { MODE_INFO, readTimings, shortcutLabel } from "./pilotUi";
import RecentRuns from "./RecentRuns";

/**
 * Settings → Pilot (desktop app only): the talk shortcut, Allow Drive mode, the default mode, spoken
 * replies, Private mode, the MCP slot and the recent runs table.
 */

const isMac = typeof navigator !== "undefined" && /Mac/i.test(navigator.platform || navigator.userAgent || "");

/** Where the MCP settings (another module) go; nothing when none is given. */
export function PilotMcpSettingsSlot({ children }: { children?: ReactNode }) {
  return children ? <div data-testid="pilot-mcp-slot">{children}</div> : null;
}

export function PilotSettings({ mcp }: { mcp?: ReactNode }) {
  const [prefs, setPrefs] = useState(() => readPilotPrefs());
  const [info, setInfo] = useState<PilotHostInfo | null>(null);
  const [shortcut, setShortcut] = useState(() => (prefs.pushToTalk === "off" ? "" : prefs.pushToTalk));
  const refresh = () => setPrefs(readPilotPrefs());

  useEffect(() => { void hannahDesktop().pilotHostInfo().then(setInfo, () => setInfo(null)); }, []);

  const applyShortcut = async (value: string) => {
    writePilotPref(PILOT_KEYS.pushToTalk, value);
    const next = readPilotPrefs();
    setPrefs(next);
    const result = await configurePilotShortcut(next);
    if (result) setInfo(result);
  };

  const setAllowDrive = (on: boolean) => {
    if (on && !window.confirm("Allow Drive mode?\n\nIn Drive, Pilot uses your real mouse and keyboard. Move the mouse to take over; Esc twice stops everything. Confirmations still ask before sending, deleting or paying.")) return;
    writePilotPref(PILOT_KEYS.allowDrive, on);
    if (!on && readPilotPrefs().defaultMode === "drive") writePilotPref(PILOT_KEYS.defaultMode, "background");
    refresh();
  };

  const talk = info?.pushToTalk;
  return (
    <section aria-labelledby="pilot-settings-title" className="space-y-4" data-testid="pilot-settings">
      <div>
        <h3 id="pilot-settings-title" className="text-sm font-semibold text-ink">Pilot</h3>
        <p className="mt-1 text-xs text-slate-500">HANNAH acts on this computer when you ask. Esc twice stops everything.</p>
      </div>

      <div className="space-y-1">
        <label className="block text-sm font-medium text-ink" htmlFor="pilot-talk-shortcut">Talk shortcut</label>
        <div className="flex flex-wrap gap-2">
          <input id="pilot-talk-shortcut" value={shortcut} onChange={(event) => setShortcut(event.target.value)} placeholder={talk?.accelerator ?? "Control+Space"} maxLength={60} className="w-56 rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-sm" />
          <button type="button" onClick={() => void applyShortcut(shortcut.trim())} className="rounded-lg bg-ink px-3 py-1.5 text-sm font-medium text-white">Save</button>
          <button type="button" onClick={() => { setShortcut(""); void applyShortcut(""); }} className="rounded-lg border border-slate-200 px-3 py-1.5 text-sm">Default</button>
          <button type="button" onClick={() => { setShortcut(""); void applyShortcut("off"); }} className="rounded-lg border border-slate-200 px-3 py-1.5 text-sm">Off</button>
        </div>
        <p className="text-xs text-slate-500" role="status">
          {prefs.pushToTalk === "off" ? "No talk shortcut." : !prefs.disclosureAccepted ? "The shortcut turns on after you start Pilot the first time." : talk?.registered ? `${shortcutLabel(talk.accelerator, isMac)}: ${talk.behavior}` : talk?.error ?? ""}
        </p>
        <p className="text-xs text-slate-500">Default: Control+Space, or Control+Shift+Space where Control+Space switches the input source.</p>
      </div>

      <label className="flex items-start gap-2 text-sm">
        <input type="checkbox" checked={prefs.allowDrive} onChange={(event) => setAllowDrive(event.target.checked)} className="mt-0.5" />
        <span><span className="font-medium text-ink">Allow Drive mode</span><span className="block text-xs text-slate-500">Real mouse and keyboard. Off: Pilot works through the app's controls and never moves your pointer.</span></span>
      </label>

      <label className="block text-sm">
        <span className="font-medium text-ink">Default mode</span>
        <select value={prefs.defaultMode} onChange={(event) => { writePilotPref(PILOT_KEYS.defaultMode, event.target.value); refresh(); }} className="mt-1 block rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-sm">
          {(Object.keys(MODE_INFO) as PilotMode[]).map((mode) => <option key={mode} value={mode} disabled={mode === "drive" && !prefs.allowDrive}>{MODE_INFO[mode].label}</option>)}
        </select>
      </label>

      <label className="flex items-start gap-2 text-sm">
        <input type="checkbox" checked={prefs.speakReplies} onChange={(event) => { writePilotPref(PILOT_KEYS.speakReplies, event.target.checked); refresh(); }} className="mt-0.5" />
        <span><span className="font-medium text-ink">Spoken replies</span><span className="block text-xs text-slate-500">Off by default. Uses this device's own voice; the talk shortcut or Esc stops it.</span></span>
      </label>

      <label className="flex items-start gap-2 text-sm">
        <input type="checkbox" checked={prefs.privateMode} onChange={(event) => { writePilotPref(PILOT_KEYS.privateMode, event.target.checked); refresh(); }} className="mt-0.5" />
        <span><span className="font-medium text-ink">Private mode</span><span className="block text-xs text-slate-500">Share one app only (pick it on the Pilot screen): the rest of the screen is blacked out, and Pilot refuses rather than share more.</span></span>
      </label>

      <PilotMcpSettingsSlot>{mcp}</PilotMcpSettingsSlot>

      <RecentRuns timings={readTimings()} />
    </section>
  );
}

/** Settings → Pilot, beside the other sections; nothing on the web, on phones or in HANNAH Lite. */
export function PilotSettingsSection({ mcp }: { mcp?: ReactNode }) {
  if (!pilotAvailableHere()) return null;
  return (
    <div className="mx-auto w-full max-w-3xl px-4 pb-12 sm:px-6">
      <section className="deck-frame" aria-label="Pilot" id="pilot-settings">
        <div className="deck-card tone-plain">
          <PilotSettings mcp={mcp} />
        </div>
      </section>
    </div>
  );
}
