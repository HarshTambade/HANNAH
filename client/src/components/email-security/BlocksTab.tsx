/** Blocked senders and domains, other blocks, and what HANNAH has seen in harmful mail. */
import { useState } from "react";
import { emailSecurity, words, type Indicator, type IndicatorType } from "../../services/EmailSecurity";
import { Card, ConfirmButton, Empty, Loading, Notice, Problem, useAction, useLoad, when } from "./parts";

type Blockable = Exclude<IndicatorType, "url">;
const TYPES: Array<[Blockable, string, string]> = [
  ["sender_email", "Sender address", "someone@example.com"], ["sender_domain", "Domain", "example.com"], ["url_hostname", "Link destination", "login.example.net"],
  ["infrastructure_ip", "Sending server's address", "203.0.113.9"], ["file_sha256", "File (SHA-256)", "64 characters"],
];

function BlockList({ title, rows, busy, onRemove, empty, testId }: { title: string; rows: Indicator[]; busy: string; onRemove: (row: Indicator) => void; empty: string; testId: string }) {
  return (
    <Card title={title} testId={testId}>
      {!rows.length && <Empty text={empty} />}
      <ul className="divide-y divide-slate-100">
        {rows.map((row) => (
          <li key={row.id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
            <span className="min-w-0 flex-1 break-all font-medium text-slate-900">{row.indicator_value}</span>
            <span className="text-xs text-slate-600">{row.evidence_source === "automatic" ? "blocked automatically" : "blocked by you"}{row.expires_at ? ` until ${when(row.expires_at)}` : ""}{row.provider_filters ? ` · also a filter in ${row.provider_filters} mailbox${row.provider_filters === 1 ? "" : "es"}` : ""}</span>
            {row.note && <span className="w-full text-xs text-slate-500">{row.note}</span>}
            <ConfirmButton label="Remove" question="Stop blocking this?" busy={busy === row.id} onConfirm={() => onRemove(row)} />
          </li>
        ))}
      </ul>
    </Card>
  );
}

export default function BlocksTab() {
  const blocked = useLoad(() => emailSecurity.indicators("blocked"));
  const seen = useLoad(() => emailSecurity.indicators("observed"));
  const action = useAction();
  const [kind, setKind] = useState<Blockable>("sender_email");
  const [value, setValue] = useState("");
  const [days, setDays] = useState("");
  const [filter, setFilter] = useState(true);
  const now = Date.now();
  const active = (blocked.data ?? []).filter((row) => !row.expires_at || Date.parse(row.expires_at) > now);
  const remove = (row: Indicator) => void action.run(row.id, () => emailSecurity.unblock(row.id), "No longer blocked.").then((ok) => { if (ok) void blocked.reload(); });
  const ipBlock = kind === "infrastructure_ip";

  const submit = () => void action.run("add", () => emailSecurity.block({ indicator_type: kind, value: value.trim(), days: days ? Number(days) : null, provider_filter: filter }), "Blocked.").then((ok) => {
    if (ok) { setValue(""); setDays(""); void blocked.reload(); }
  });

  return (
    <div className="space-y-4">
      <Problem text={action.error || blocked.error} onRetry={blocked.reload} />
      <Notice text={action.notice} />
      <Card title="Block">
        <form className="flex flex-wrap items-end gap-2 text-sm" onSubmit={(event) => { event.preventDefault(); submit(); }}>
          <label className="flex flex-col gap-1 text-xs text-slate-700">What
            <select value={kind} onChange={(event) => setKind(event.target.value as Blockable)} className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-sm">
              {TYPES.map(([type, label]) => <option key={type} value={type}>{label}</option>)}
            </select>
          </label>
          <label className="flex min-w-[12rem] flex-1 flex-col gap-1 text-xs text-slate-700">Value
            <input required value={value} onChange={(event) => setValue(event.target.value)} placeholder={TYPES.find(([type]) => type === kind)?.[2]} className="rounded-lg border border-slate-300 px-2 py-1.5 text-sm" />
          </label>
          <label className="flex w-28 flex-col gap-1 text-xs text-slate-700">For days{ipBlock ? " (at most 30)" : ""}
            <input type="number" min={1} max={ipBlock ? 30 : 3650} required={ipBlock} value={days} onChange={(event) => setDays(event.target.value)} placeholder={ipBlock ? "1–30" : "until removed"} className="rounded-lg border border-slate-300 px-2 py-1.5 text-sm" />
          </label>
          {(kind === "sender_email" || kind === "sender_domain") && (
            <label className="flex items-center gap-1.5 text-xs text-slate-700"><input type="checkbox" checked={filter} onChange={(event) => setFilter(event.target.checked)} />Also a filter in the mailbox, where allowed</label>
          )}
          <button type="submit" disabled={action.busy === "add"} className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50">Block</button>
        </form>
        <p className="mt-2 text-xs text-slate-500">Domains everyone uses, such as gmail.com, and well-known companies' domains can't be blocked; block a single address instead. A sending server's address only counts as a sign, because mail servers are shared.</p>
      </Card>
      {!blocked.data && <Loading what="blocks" />}
      {blocked.data && (
        <div className="grid gap-4 lg:grid-cols-2">
          <BlockList title="Blocked senders" rows={active.filter((row) => row.indicator_type === "sender_email")} busy={action.busy} onRemove={remove} empty="No sender is blocked." testId="security-blocked-senders" />
          <BlockList title="Blocked domains" rows={active.filter((row) => row.indicator_type === "sender_domain")} busy={action.busy} onRemove={remove} empty="No domain is blocked." testId="security-blocked-domains" />
          <BlockList title="Other blocks" rows={active.filter((row) => !["sender_email", "sender_domain"].includes(row.indicator_type))} busy={action.busy} onRemove={remove} empty="No link, server or file is blocked." testId="security-blocked-other" />
          <Card title="Seen in harmful email" testId="security-observed">
            <p className="mb-2 text-xs text-slate-600">Kept as evidence for later; not blocked.</p>
            <Problem text={seen.error} onRetry={seen.reload} />
            {seen.data && !seen.data.length && <Empty text="Nothing yet." />}
            <ul className="divide-y divide-slate-100 text-sm">
              {seen.data?.slice(0, 50).map((row) => <li key={row.id} className="flex flex-wrap gap-2 py-1.5"><span className="text-xs text-slate-500">{words(row.indicator_type)}</span><span className="min-w-0 flex-1 break-all">{row.indicator_value}</span><span className="text-xs text-slate-500">{words(row.threat_category)} · {when(row.last_seen)}</span></li>)}
            </ul>
          </Card>
        </div>
      )}
    </div>
  );
}
