import { useState } from "react";
import { LITE_REASON_TEXT, savePerformanceSetting, usePerformanceMode, type PerformanceSetting } from "../services/performanceMode";

/**
 * Settings → Performance: Auto, Lite or Full (services/performanceMode).
 * Shown beside the companion settings; the change applies at once.
 */

const OPTIONS: Array<{ value: PerformanceSetting; label: string }> = [
  { value: "auto", label: "Auto" },
  { value: "lite", label: "Lite" },
  { value: "full", label: "Full" },
];

export default function PerformanceSettings() {
  const decision = usePerformanceMode();
  const [unsaved, setUnsaved] = useState(false);
  const why = decision.reasons.map((reason) => LITE_REASON_TEXT[reason]).join("; ");
  const autoSummary = decision.autoTier === "lite"
    ? `Auto chose Lite here: ${why}.`
    : "Auto chose Full here: this device looks fast enough.";

  return (
    <section aria-labelledby="performance-settings-title" className="space-y-3" data-perf-setting={decision.setting} data-perf-tier={decision.tier}>
      <div>
        <h3 id="performance-settings-title" className="text-sm font-semibold text-ink">Performance</h3>
        <p className="mt-1 text-xs text-slate-500">
          Lite turns off blur and heavy effects, shows the 2D companion by default and pauses some background checks while HANNAH is out of sight. For older or low-memory devices.
        </p>
      </div>
      <fieldset className="flex flex-wrap gap-2">
        <legend className="sr-only">Performance mode</legend>
        {OPTIONS.map((option) => (
          <label key={option.value} className={`flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-1.5 text-sm ${decision.setting === option.value ? "border-sky-500 bg-sky-50" : "border-slate-200 bg-white"}`}>
            <input
              type="radio"
              name="performance-mode"
              value={option.value}
              checked={decision.setting === option.value}
              onChange={() => setUnsaved(!savePerformanceSetting(option.value).stored)}
            />
            {option.label}
          </label>
        ))}
      </fieldset>
      <p className="text-xs text-slate-500" role="status">
        {decision.setting === "auto" ? autoSummary : `${decision.tier === "lite" ? "Lite" : "Full"} is on. ${autoSummary}`}
      </p>
      {unsaved ? (
        <p className="text-xs text-amber-700">This browser isn't keeping site data, so the choice lasts until this page closes.</p>
      ) : null}
    </section>
  );
}
