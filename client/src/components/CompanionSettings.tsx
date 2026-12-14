import { useMemo, useState } from "react";
import { hideCompanion, rememberDisplayChoice, saveCompanionPrefs, showCompanion, threeDChosenExplicitly, useCompanionPrefs, type CompanionDisplay, type CompanionMotion } from "../services/avatar/companionPrefs";
import { useLiteMode } from "../services/performanceMode";
import PerformanceSettings from "./PerformanceSettings";
import { cachedGpuProbe, decideCompanionMode, FALLBACK_REASON_TEXT } from "../services/avatar/gpuSupport";

/**
 * Companion settings: how HANNAH's character is shown (3D, 2D or hidden) and
 * how much she moves. Self-contained; it reads and saves companionPrefs, and
 * every AvatarScene on the page follows at once.
 */

const DISPLAY_OPTIONS: Array<{ value: CompanionDisplay; label: string; hint: string }> = [
  { value: "3d", label: "3D character", hint: "Needs 3D graphics (WebGL)." },
  { value: "2d", label: "2D portrait", hint: "Light on battery and older computers." },
  { value: "hidden", label: "Hidden", hint: "No character; chat and everything else still work." },
];

const MOTION_OPTIONS: Array<{ value: CompanionMotion; label: string }> = [
  { value: "system", label: "Follow system setting" },
  { value: "reduced", label: "Reduced motion" },
  { value: "full", label: "Full motion" },
];

export default function CompanionSettings() {
  const prefs = useCompanionPrefs();
  const lite = useLiteMode();
  // Lite mode shows the 2D portrait unless 3D was picked here; the choices show what is really in effect.
  const liteDefault2d = lite && prefs.display === "3d" && !threeDChosenExplicitly();
  const shownDisplay: CompanionDisplay = liteDefault2d ? "2d" : prefs.display;
  const [unsaved, setUnsaved] = useState(false);
  const probe = useMemo(() => cachedGpuProbe(), []);
  // Whether 3D could run here at all, whatever the user picked.
  const capability = useMemo(() => decideCompanionMode(probe, { display: "3d", motion: "system" }), [probe]);
  const threeDAvailable = capability.mode === "3d";
  const unavailableBecause = capability.reasons.map((reason) => FALLBACK_REASON_TEXT[reason]).join("; ");

  const save = (change: Parameters<typeof saveCompanionPrefs>[0]) => {
    if (change.display) rememberDisplayChoice(change.display);
    // Hiding goes through hideCompanion so "Show HANNAH" brings back the display she had.
    const { stored } = change.display === "hidden" ? hideCompanion() : saveCompanionPrefs(change);
    setUnsaved(!stored);
  };
  const toggleHidden = () => {
    const { stored } = prefs.display === "hidden" ? showCompanion(threeDAvailable) : hideCompanion();
    setUnsaved(!stored);
  };

  return (
    <section aria-labelledby="companion-settings-title" className="space-y-4">
      <div>
        <h3 id="companion-settings-title" className="text-sm font-semibold text-ink">Companion</h3>
        <p className="mt-1 text-xs text-slate-500">How HANNAH's character appears in chat and in the companion window.</p>
      </div>

      <fieldset className="space-y-2">
        <legend className="text-xs font-medium text-slate-700">Display</legend>
        {DISPLAY_OPTIONS.map((option) => {
          const disabled = option.value === "3d" && !threeDAvailable;
          return (
            <label key={option.value} className={`flex items-start gap-2 rounded-lg border px-3 py-2 text-sm ${shownDisplay === option.value ? "border-sky-500 bg-sky-50" : "border-slate-200 bg-white"} ${disabled ? "opacity-60" : "cursor-pointer"}`}>
              <input
                type="radio"
                name="companion-display"
                value={option.value}
                checked={shownDisplay === option.value}
                disabled={disabled}
                onChange={() => save({ display: option.value })}
                className="mt-0.5"
              />
              <span>
                <span className="block font-medium text-ink">{option.label}</span>
                <span className="block text-xs text-slate-500">
                  {disabled
                    ? `Unavailable: ${unavailableBecause}. The 2D portrait is shown instead.`
                    : option.value === "2d" && liteDefault2d ? `${option.hint} Lite mode's default here.` : option.hint}
                </span>
              </span>
            </label>
          );
        })}
      </fieldset>

      <fieldset className="space-y-2">
        <legend className="text-xs font-medium text-slate-700">Motion</legend>
        <div className="flex flex-wrap gap-2">
          {MOTION_OPTIONS.map((option) => (
            <label key={option.value} className={`flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-1.5 text-sm ${prefs.motion === option.value ? "border-sky-500 bg-sky-50" : "border-slate-200 bg-white"}`}>
              <input type="radio" name="companion-motion" value={option.value} checked={prefs.motion === option.value} onChange={() => save({ motion: option.value })} />
              {option.label}
            </label>
          ))}
        </div>
      </fieldset>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={toggleHidden}
          className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-ink hover:bg-slate-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
          aria-pressed={prefs.display === "hidden"}
        >
          {prefs.display === "hidden" ? "Show HANNAH" : "Hide HANNAH"}
        </button>
        <p className="text-xs text-slate-500">
          Desktop app: open the floating companion window from the tray menu (Companion Window). It is off until you turn it on.
        </p>
      </div>

      <p className="text-xs text-slate-500">
        She shows idle, listening, thinking, speaking and sleeping from the chat, works while the agent acts, waits
        when something needs your approval, and looks concerned when a request fails. Explaining is built but not
        yet reported (replies don't stream), so you won't see it yet.
      </p>

      {unsaved ? (
        <p role="status" className="text-xs text-amber-700">This browser isn't keeping site data, so the choice lasts until this page closes.</p>
      ) : null}
    </section>
  );
}

/**
 * Settings → Companion: display (3D, 2D, hidden) and motion, with the
 * Performance (Auto / Lite / Full) choice beside it. Shown under the
 * settings page until the settings screen gets its own Companion Character
 * section (it then moves there).
 */
export function CompanionSettingsSection() {
  return (
    <div className="mx-auto w-full max-w-3xl px-4 pb-12 sm:px-6">
      <section className="deck-frame" aria-label="Companion character" id="companion-settings">
        <div className="deck-card tone-plain">
          <CompanionSettings />
        </div>
      </section>
      <section className="deck-frame mt-4" aria-label="Performance" id="performance-settings">
        <div className="deck-card tone-plain">
          <PerformanceSettings />
        </div>
      </section>
    </div>
  );
}
