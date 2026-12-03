/** Quarantined, suspicious and to-review mail, and what a person can do with each. */
import { useState } from "react";
import { emailSecurity, words } from "../../services/EmailSecurity";
import { Button, Card, Chip, ConfirmButton, Empty, Loading, Notice, Problem, SeverityChip, useAction, useLoad, when } from "./parts";

const STATES = [["quarantined", "In quarantine"], ["released", "Released"], ["deleted", "In the bin"], ["failed", "Couldn't be quarantined"]] as const;

export default function QuarantineTab({ onOpenEmail }: { onOpenEmail: (id: string) => void }) {
  const [state, setState] = useState<string>("quarantined");
  const held = useLoad(() => emailSecurity.quarantine(state), [state]);
  const threats = useLoad(() => emailSecurity.threats());
  const action = useAction();
  const after = (ok: boolean) => { if (ok) { void held.reload(); void threats.reload(); } };
  const suspicious = (threats.data ?? []).filter((item) => item.recommended_action !== "quarantine" || !(held.data ?? []).some((row) => row.email_id === item.email_id));

  return (
    <div className="space-y-4">
      <Problem text={action.error} />
      <Notice text={action.notice} />
      <Card title="Quarantine" action={
        <div className="flex flex-wrap gap-1" role="group" aria-label="Which">
          {STATES.map(([value, label]) => <button key={value} type="button" aria-pressed={state === value} onClick={() => setState(value)} className={`rounded-full px-2.5 py-1 text-xs ${state === value ? "bg-slate-900 text-white" : "border border-slate-300 text-slate-700"}`}>{label}</button>)}
        </div>
      } testId="security-quarantine">
        <Problem text={held.error} onRetry={held.reload} />
        {!held.data && <Loading what="quarantine" />}
        {held.data && !held.data.length && <Empty text={state === "quarantined" ? "Nothing is in quarantine." : "None."} />}
        <ul className="space-y-2">
          {held.data?.map((row) => (
            <li key={row.id} className="rounded-xl border border-slate-200 p-3 text-sm">
              <button type="button" onClick={() => onOpenEmail(row.email_id)} className="text-left font-semibold text-slate-900 underline-offset-2 hover:underline">{row.subject || "(no subject)"}</button>
              <p className="break-all text-xs text-slate-600">{row.sender_email} · received {when(row.received_at)} · {row.kind === "review" ? "held for your review" : row.kind === "manual" ? "quarantined by you" : "quarantined automatically"} {when(row.quarantine_timestamp)}</p>
              <p className="mt-1 text-slate-700">{row.quarantine_reason}</p>
              {row.quarantine_status === "quarantined" && (
                <div className="mt-2 flex flex-wrap gap-2">
                  <ConfirmButton label="Release" question="Put it back where it was?" busy={action.busy === row.id} onConfirm={() => void action.run(row.id, () => emailSecurity.release(row.id), "Released.").then(after)} />
                  <ConfirmButton label="Not a threat: release" question="Release it and tell HANNAH it was wrong about this sender?" busy={action.busy === row.id} onConfirm={() => void action.run(row.id, () => emailSecurity.release(row.id, true), "Released. HANNAH will remember this sender.").then(after)} />
                  <ConfirmButton label="Report as a threat" question="Confirm it is a threat and block its sender where that is safe?" busy={action.busy === row.id} danger onConfirm={() => void action.run(row.id, async () => {
                    const result = await emailSecurity.report(row.id);
                    action.setNotice(result.sender_blocked ? "Reported, and its sender is blocked." : `Reported. ${result.note ?? ""}`);
                  }).then(after)} />
                  <ConfirmButton label="Move to the bin" question="Move it to the mailbox's bin? The provider keeps it there for a while." busy={action.busy === row.id} danger onConfirm={() => void action.run(row.id, () => emailSecurity.toBin(row.id), "Moved to the bin.").then(after)} />
                </div>
              )}
              {row.released_at && <p className="mt-1 text-xs text-slate-500">Released {when(row.released_at)}</p>}
            </li>
          ))}
        </ul>
      </Card>
      <Card title="Suspicious and to review" testId="security-suspicious">
        <p className="mb-2 text-xs text-slate-600">Threats and doubtful emails that aren't in quarantine. Don't open their links or attachments until you have checked them.</p>
        <Problem text={threats.error} onRetry={threats.reload} />
        {!threats.data && <Loading what="threats" />}
        {threats.data && !suspicious.length && <Empty text="Nothing to review." />}
        <ul className="divide-y divide-slate-100">
          {suspicious.map((item) => (
            <li key={item.email_id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
              <Chip value={item.classification} /><SeverityChip severity={item.severity} />
              <span className="min-w-0 flex-1 truncate">{item.subject || "(no subject)"}</span>
              <span className="text-xs text-slate-500">{item.sender_email} · {words(item.recommended_action)}</span>
              <Button onClick={() => onOpenEmail(item.email_id)}>Open</Button>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
