import { ArrowRight, Zap } from "lucide-react";
import type { QuickAction } from "../../services/desktopHome";
import { CARD_FRAME } from "./HomeCard";

/** Shortcuts: each navigates or opens a prefilled Ask; an unavailable one is disabled and says why. */
export function QuickActionsCard({ actions, onRun }: { actions: QuickAction[]; onRun: (action: QuickAction) => void }) {
  return (
    <section className={CARD_FRAME} aria-labelledby="home-quick-title" data-card="quick-actions" data-state="ok">
      <h2 id="home-quick-title" className="flex items-center gap-2 text-sm font-semibold text-ink"><Zap size={16} aria-hidden="true" /> Quick actions</h2>
      <ul className="mt-3 grid gap-1.5 sm:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2">
        {actions.map((action) => (
          <li key={action.id}>
            <button type="button" onClick={() => onRun(action)} disabled={!action.available} aria-describedby={`quick-${action.id}-detail`}
              className="group flex w-full items-center gap-2 rounded-xl bg-slate-50 px-3 py-2 text-left outline-none transition hover:bg-[#eef0fb] focus-visible:ring-2 focus-visible:ring-brand-300 disabled:cursor-not-allowed disabled:opacity-70 disabled:hover:bg-slate-50">
              <span className="min-w-0 flex-1">
                <span className="block text-sm font-medium text-ink">{action.label}</span>
                <span id={`quick-${action.id}-detail`} className="block truncate text-xs text-slate-600">{action.available ? action.detail : `Unavailable: ${action.reason ?? "not here"}`}</span>
              </span>
              {action.available && <ArrowRight size={14} className="shrink-0 text-slate-400 transition group-hover:translate-x-0.5 group-hover:text-ink" aria-hidden="true" />}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
