/** Every alert and every recorded action: the audit log. */
import { useState } from "react";
import { emailSecurity, words, type AuditEntry } from "../../services/EmailSecurity";
import { Button, Card, Empty, Loading, Problem, SeverityChip, useLoad, when } from "./parts";

export function describeAudit(entry: AuditEntry): string {
  const detail = Object.entries(entry.detail || {}).filter(([, value]) => value !== null && value !== "" && typeof value !== "object").slice(0, 4).map(([key, value]) => `${words(key)}: ${String(value)}`).join(" · ");
  return `${words(entry.action)}${entry.result !== "ok" ? ` (${words(entry.result)})` : ""}${detail ? ` · ${detail}` : ""}`;
}

export default function HistoryTab({ onOpenEmail }: { onOpenEmail: (id: string) => void }) {
  const alerts = useLoad(() => emailSecurity.alerts("all"));
  const first = useLoad(() => emailSecurity.audit());
  const [older, setOlder] = useState<AuditEntry[]>([]);
  const [end, setEnd] = useState("");
  const entries = [...(first.data ?? []), ...older];
  const report = useLoad(() => emailSecurity.daily());

  const more = async () => {
    const last = entries[entries.length - 1];
    if (!last) return;
    try {
      const page = await emailSecurity.audit(last.timestamp);
      setOlder((list) => [...list, ...page]);
      if (!page.length) setEnd("That's all.");
    } catch (problem) {
      setEnd(problem instanceof Error ? problem.message : "Couldn't load more.");
    }
  };

  return (
    <div className="space-y-4">
      <Card title="Today's report" testId="security-daily-report">
        <Problem text={report.error} onRetry={report.reload} />
        <p className="text-sm text-slate-700">{report.data?.summary ?? "…"}</p>
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Threat history" testId="security-alert-history">
          <Problem text={alerts.error} onRetry={alerts.reload} />
          {!alerts.data && <Loading what="alerts" />}
          {alerts.data && !alerts.data.length && <Empty text="No alerts yet." />}
          <ul className="divide-y divide-slate-100">
            {alerts.data?.map((alert) => (
              <li key={alert.id} className="py-2 text-sm">
                <div className="flex flex-wrap items-center gap-2"><SeverityChip severity={alert.severity} /><span className="min-w-0 flex-1 font-medium">{alert.title}</span><span className="text-xs text-slate-500">{when(alert.created_at)}{alert.acknowledged_at ? " · done" : ""}</span></div>
                {alert.subject && <p className="break-words text-xs text-slate-600">“{alert.subject}” · {alert.action_taken}</p>}
                {alert.email_id && <button type="button" onClick={() => onOpenEmail(alert.email_id as string)} className="text-xs font-semibold underline">Open the email</button>}
              </li>
            ))}
          </ul>
        </Card>
        <Card title="Audit log" testId="security-audit">
          <p className="mb-2 text-xs text-slate-600">Everything done, by you, a developer key or HANNAH itself.</p>
          <Problem text={first.error} onRetry={first.reload} />
          {!first.data && <Loading what="the audit log" />}
          {first.data && !entries.length && <Empty text="Nothing recorded yet." />}
          <ul className="divide-y divide-slate-100">
            {entries.map((entry) => (
              <li key={entry.id} className="py-1.5 text-xs">
                <span className="text-slate-500">{when(entry.timestamp)} · {entry.actor_type === "system" ? "HANNAH" : entry.actor_type === "api_key" ? "developer key" : "you"}</span>
                <p className="break-words text-slate-800">{describeAudit(entry)}</p>
              </li>
            ))}
          </ul>
          {entries.length >= 100 && !end && <div className="mt-2"><Button onClick={() => void more()}>Older</Button></div>}
          {end && <p className="mt-2 text-xs text-slate-500">{end}</p>}
        </Card>
      </div>
    </div>
  );
}
