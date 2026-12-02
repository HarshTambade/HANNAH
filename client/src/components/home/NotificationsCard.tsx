import { Bell, ShieldAlert } from "lucide-react";
import type { CardResult, NotificationsSnapshot } from "../../services/desktopHome";
import { HomeCard, relativeTime, StatusDot } from "./HomeCard";

const RISK_TONE: Record<string, string> = {
  low: "bg-slate-100 text-slate-700",
  medium: "bg-sky-50 text-sky-800",
  high: "bg-amber-50 text-amber-900",
  critical: "bg-rose-50 text-rose-800",
};
const CATEGORY: Record<string, { label: string; tone: "amber" | "red" | "green" | "slate" }> = {
  approvals: { label: "Approval", tone: "amber" },
  failures: { label: "Blocked", tone: "red" },
  completions: { label: "Finished", tone: "green" },
};

/**
 * Pending approvals and the latest teammate notifications. Approvals are
 * decided on the Activity screen (with the full request in view), never from
 * here: "Review" only opens it.
 */
export function NotificationsCard({ result, busy, onRefresh, onReview }: { result: CardResult<NotificationsSnapshot> | null; busy: boolean; onRefresh: () => void; onReview: () => void }) {
  return (
    <HomeCard id="notifications" title="Approvals and notifications" icon={<Bell size={16} aria-hidden="true" />} result={result} busy={busy} onRefresh={onRefresh}>
      {(data) => (
        <>
          {data.approvals.length > 0 && (
            <div>
              <h3 className="flex items-center gap-1.5 text-xs font-semibold text-amber-900"><ShieldAlert size={14} aria-hidden="true" /> {data.approvals.length} waiting for your approval</h3>
              <ul className="mt-1.5 space-y-1.5">
                {data.approvals.slice(0, 3).map((item) => (
                  <li key={item.id} className="flex items-center gap-2 rounded-xl bg-amber-50/70 px-3 py-2">
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium text-ink" title={item.title}>{item.title}</span>
                      <span className="block truncate text-xs text-slate-600">{item.agent ?? "A teammate"} · {relativeTime(item.requestedAt)}</span>
                    </span>
                    <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium ${RISK_TONE[item.risk] ?? RISK_TONE.medium}`}>{item.risk} risk</span>
                  </li>
                ))}
              </ul>
              <button type="button" onClick={onReview} className="btn-outline mt-2 text-xs">Review approvals</button>
            </div>
          )}
          {data.notifications.length > 0 && (
            <div className={data.approvals.length ? "mt-3" : ""}>
              <h3 className="text-xs font-semibold text-slate-700">Latest</h3>
              <ul className="mt-1.5 space-y-1.5">
                {data.notifications.map((item) => {
                  const category = CATEGORY[item.category] ?? { label: item.category, tone: "slate" as const };
                  return (
                    <li key={item.id} className="flex items-start gap-2 text-sm">
                      <span className="mt-1.5"><StatusDot tone={category.tone} /></span>
                      <span className="min-w-0 flex-1">
                        <span className="line-clamp-2 text-slate-800">{item.text || category.label}</span>
                        <span className="block text-xs text-slate-500">{category.label} · {relativeTime(item.createdAt)}</span>
                      </span>
                    </li>
                  );
                })}
              </ul>
            </div>
          )}
        </>
      )}
    </HomeCard>
  );
}
