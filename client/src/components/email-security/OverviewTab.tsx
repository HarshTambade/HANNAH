/** The figures, the trend, open alerts and the mailboxes at a glance. */
import { useState } from "react";
import { emailSecurity, words, type TrendDay } from "../../services/EmailSecurity";
import { Button, Card, Empty, Loading, Problem, SeverityChip, useAction, useLoad, when } from "./parts";

const PERIODS = [7, 30, 90];

function Stat({ label, value, hint }: { label: string; value: number | string; hint?: string }) {
  return (
    <div className="rounded-2xl border border-slate-200 bg-white/90 p-3">
      <p className="text-xs text-slate-500">{label}</p>
      <p className="mt-1 text-2xl font-light text-slate-900">{value}</p>
      {hint && <p className="mt-0.5 text-xs text-slate-500">{hint}</p>}
    </div>
  );
}

export function TrendBars({ days }: { days: TrendDay[] }) {
  const highest = Math.max(1, ...days.map((day) => day.analyzed));
  return (
    <div>
      <div className="flex h-32 items-end gap-0.5" role="img" aria-label={`Emails checked per day: ${days.reduce((sum, day) => sum + day.analyzed, 0)} in ${days.length} days, ${days.reduce((sum, day) => sum + day.threats, 0)} threats`}>
        {days.map((day) => (
          <div key={day.day} className="flex h-full min-w-0 flex-1 flex-col justify-end" title={`${day.day}: ${day.analyzed} checked, ${day.threats} threats, ${day.suspicious} suspicious`}>
            {[["threats", "bg-rose-500"], ["suspicious", "bg-amber-400"], ["unknown", "bg-slate-300"], ["legitimate", "bg-emerald-400"]].map(([key, color]) => {
              const count = day[key as keyof TrendDay] as number;
              return count ? <div key={key} className={color} style={{ height: `${(count / highest) * 100}%` }} /> : null;
            })}
          </div>
        ))}
      </div>
      <div className="mt-2 flex flex-wrap gap-3 text-xs text-slate-600">
        <span><span className="mr-1 inline-block h-2 w-2 rounded-sm bg-rose-500" />Threats</span>
        <span><span className="mr-1 inline-block h-2 w-2 rounded-sm bg-amber-400" />Suspicious</span>
        <span><span className="mr-1 inline-block h-2 w-2 rounded-sm bg-slate-300" />Not decided</span>
        <span><span className="mr-1 inline-block h-2 w-2 rounded-sm bg-emerald-400" />Fine</span>
      </div>
    </div>
  );
}

export default function OverviewTab({ onOpenEmail, onOpenTab }: { onOpenEmail: (id: string) => void; onOpenTab: (tab: "quarantine" | "settings") => void }) {
  const [days, setDays] = useState(30);
  const overview = useLoad(() => emailSecurity.overview(days), [days]);
  const trends = useLoad(() => emailSecurity.trends(days), [days]);
  const alerts = useLoad(() => emailSecurity.alerts("open"));
  const accounts = useLoad(() => emailSecurity.accounts());
  const action = useAction();
  const figures = overview.data;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Period">
        {PERIODS.map((period) => (
          <button key={period} type="button" aria-pressed={days === period} onClick={() => setDays(period)} className={`rounded-full px-3 py-1 text-xs font-medium ${days === period ? "bg-slate-900 text-white" : "border border-slate-300 text-slate-700"}`}>Last {period} days</button>
        ))}
      </div>
      <Problem text={overview.error} onRetry={overview.reload} />
      {!figures && overview.loading && <Loading what="the figures" />}
      {figures && (
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5" data-testid="security-figures">
          <Stat label="Emails checked" value={figures.analyzed} />
          <Stat label="Fine" value={figures.legitimate} />
          <Stat label="Suspicious" value={figures.suspicious} hint={figures.unknown ? `${figures.unknown} not decided` : undefined} />
          <Stat label="Phishing and scams" value={figures.phishing} />
          <Stat label="Malware" value={figures.malware} />
          <Stat label="In quarantine" value={figures.quarantined} />
          <Stat label="Blocks in force" value={figures.blocked_indicators} />
          <Stat label="Waiting for your review" value={figures.pending_reviews} />
          <Stat label="Released as not a threat" value={figures.false_positive_reports} />
          <Stat label="Open alerts" value={figures.open_alerts} />
        </div>
      )}
      <Card title={`Emails checked, last ${days} days`}>
        <Problem text={trends.error} onRetry={trends.reload} />
        {trends.data ? <TrendBars days={trends.data} /> : <Loading what="the trend" />}
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Open alerts" testId="security-open-alerts">
          <Problem text={alerts.error || action.error} onRetry={alerts.reload} />
          {alerts.data && !alerts.data.length && <Empty text="No open alerts." />}
          <ul className="space-y-2">
            {alerts.data?.map((alert) => (
              <li key={alert.id} className="rounded-xl border border-slate-200 p-3 text-sm">
                <div className="flex flex-wrap items-center gap-2"><SeverityChip severity={alert.severity} /><span className="font-semibold text-slate-900">{alert.title}</span></div>
                {alert.subject && <p className="mt-1 break-words text-slate-700">“{alert.subject}” from {alert.sender}</p>}
                <p className="mt-1 text-slate-700">{alert.reason}</p>
                {alert.kind === "email" && <p className="mt-1 text-xs text-slate-600"><b>Done:</b> {alert.action_taken} <b>Next:</b> {alert.next_step}</p>}
                <div className="mt-2 flex flex-wrap gap-2">
                  <Button busy={action.busy === alert.id} onClick={() => void action.run(alert.id, () => emailSecurity.acknowledge(alert.id)).then((ok) => { if (ok) void alerts.reload(); })}>Got it</Button>
                  {alert.email_id && <Button onClick={() => onOpenEmail(alert.email_id as string)}>Open the email</Button>}
                  {alert.quarantine_id && <Button onClick={() => onOpenTab("quarantine")}>Quarantine</Button>}
                </div>
              </li>
            ))}
          </ul>
        </Card>
        <Card title="Mailboxes" action={<Button onClick={() => onOpenTab("settings")}>Manage</Button>}>
          <Problem text={accounts.error} onRetry={accounts.reload} />
          {accounts.data && !accounts.data.length && <Empty text="No mailbox is connected yet. Connect one under Settings." />}
          <ul className="space-y-2">
            {accounts.data?.map((account) => (
              <li key={account.id} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 p-3 text-sm">
                <span className="min-w-0 break-all font-medium text-slate-900">{account.email_address}</span>
                <span className="text-xs text-slate-600">{words(account.provider)} · {account.connection_status === "connected" ? (account.protection ? "protected" : "read-only") : words(account.connection_status)} · checked {when(account.last_synced_at)}</span>
                {account.last_error && <span className="w-full text-xs text-amber-800">{account.last_error}</span>}
              </li>
            ))}
          </ul>
        </Card>
      </div>
    </div>
  );
}
