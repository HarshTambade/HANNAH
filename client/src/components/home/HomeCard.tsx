import type { ReactNode } from "react";
import { RefreshCw } from "lucide-react";
import type { CardResult } from "../../services/desktopHome";

export const CARD_FRAME = "flex min-w-0 flex-col rounded-[1.5rem] bg-white/90 p-4 shadow-[0_12px_30px_-20px_rgba(38,44,74,0.4)] sm:p-5";

export function relativeTime(time: number | null | undefined, now = Date.now()) {
  if (!time) return "unknown time";
  const seconds = Math.round((now - time) / 1000);
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 86_400) return `${Math.round(seconds / 3600)} h ago`;
  return new Date(time).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

/**
 * One home card: a titled region that shows its result's state. "Loading"
 * while the first answer is on its way, the reason when the source is
 * unavailable, a short line when there's nothing, and `children` with the
 * data otherwise. A refresh button reloads only this card.
 */
export function HomeCard<T>({ id, title, icon, result, busy = false, onRefresh, action, className = "", children }: {
  id: string;
  title: string;
  icon?: ReactNode;
  result: CardResult<T> | null;
  busy?: boolean;
  onRefresh?: () => void;
  action?: ReactNode;
  className?: string;
  children: (data: T) => ReactNode;
}) {
  const headingId = `home-${id}-title`;
  return (
    <section className={`${CARD_FRAME} ${className}`} aria-labelledby={headingId} aria-busy={busy || result === null} data-card={id} data-state={result?.state ?? "loading"}>
      <div className="flex items-start justify-between gap-2">
        <h2 id={headingId} className="flex items-center gap-2 text-sm font-semibold text-ink">{icon}{title}</h2>
        <div className="flex items-center gap-1">
          {action}
          {onRefresh && (
            <button type="button" onClick={onRefresh} disabled={busy} aria-label={`Refresh ${title}`} title={`Refresh ${title}`}
              className="flex h-8 w-8 items-center justify-center rounded-lg text-slate-500 outline-none transition hover:bg-slate-100 hover:text-ink focus-visible:ring-2 focus-visible:ring-brand-300 disabled:opacity-50">
              <RefreshCw size={14} className={busy ? "animate-spin motion-reduce:animate-none" : ""} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>
      <div className="mt-3 flex min-h-0 flex-1 flex-col">
        {result === null ? (
          <p className="text-sm text-slate-600">Loading…</p>
        ) : result.state === "unavailable" ? (
          <p className="rounded-xl border border-dashed border-slate-300 px-3 py-3 text-sm text-slate-700"><span className="font-semibold">Unavailable.</span> {result.reason}</p>
        ) : result.state === "empty" ? (
          <p className="text-sm text-slate-600">{result.reason ?? "Nothing here yet."}</p>
        ) : (
          <>
            {children(result.data)}
            {result.reason && <p role="note" className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-900">{result.reason}</p>}
          </>
        )}
      </div>
    </section>
  );
}

export function StatusDot({ tone }: { tone: "green" | "amber" | "red" | "slate" | "blue" }) {
  const colors = { green: "bg-emerald-500", amber: "bg-amber-500", red: "bg-rose-500", slate: "bg-slate-400", blue: "bg-sky-500" };
  return <span className={`inline-block h-2 w-2 shrink-0 rounded-full ${colors[tone]}`} aria-hidden="true" />;
}
