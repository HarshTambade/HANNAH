/**
 * Incoming mail and what each check found. The email's own content is never
 * shown here: no HTML, no links to click. Only what HANNAH concluded about it.
 */
import { useState } from "react";
import { emailSecurity, words, type Analysis, type MailItem } from "../../services/EmailSecurity";
import { Button, Card, Chip, ConfirmButton, Empty, Loading, Notice, Problem, SeverityChip, size, useAction, useLoad, when } from "./parts";

const PAGE = 30;

/** What the checks concluded. Everything is plain text: React escapes it, and nothing becomes a link. */
export function AnalysisView({ found }: { found: Analysis }) {
  const auth = found.authentication_results;
  return (
    <div className="space-y-2" data-testid="security-analysis">
      <div className="flex flex-wrap items-center gap-2"><Chip value={found.classification} /><SeverityChip severity={found.severity} /><span className="text-xs text-slate-600">certainty of the rules {Math.round(found.confidence_score * 100)}% · recommended: {words(found.recommended_action)}</span></div>
      <p className="whitespace-pre-line text-slate-800">{found.explanation}</p>
      {found.awaiting_model && <p className="text-xs text-amber-800">The local model hasn't read this email yet; only the fixed checks have.</p>}
      {found.evidence.length > 0 && (
        <ul className="space-y-1">
          {found.evidence.filter((item) => item.severity !== "info").map((item) => (
            <li key={`${item.source}:${item.code}`} className="flex gap-2 text-xs"><SeverityChip severity={item.severity} /><span className="min-w-0 break-words text-slate-700">{item.detail}</span></li>
          ))}
        </ul>
      )}
      {auth && <p className="text-xs text-slate-600">Sender checks{auth.trusted ? "" : " (none recorded by the provider)"}: SPF {auth.spf}, DKIM {auth.dkim}, DMARC {auth.dmarc}{auth.aligned ? ", matches the sender" : ", doesn't match the sender"}{auth.sending_ip ? ` · sent from ${auth.sending_ip}` : ""}</p>}
      {found.link_domains.length > 0 && <p className="break-words text-xs text-slate-600">Links go to: {found.link_domains.join(", ")}</p>}
      <p className="text-xs text-slate-500">Checked {when(found.analyzed_at)} · {found.model_version}</p>
    </div>
  );
}

export function EmailDetail({ emailId, onClose }: { emailId: string; onClose: () => void }) {
  const email = useLoad(() => emailSecurity.email(emailId), [emailId]);
  const threat = useLoad(async () => {
    try {
      return await emailSecurity.threat(emailId);
    } catch (problem) {
      // Not analyzed yet: the detail still shows, without a verdict.
      if ((problem as { status?: number }).status === 404) return null;
      throw problem;
    }
  }, [emailId]);
  const action = useAction();
  const found = threat.data?.analysis;
  const held = threat.data?.quarantine;

  return (
    <Card title="Email" action={<Button onClick={onClose}>Close</Button>} testId="security-email-detail">
      <Problem text={email.error || threat.error || action.error} onRetry={() => { void email.reload(); void threat.reload(); }} />
      <Notice text={action.notice} />
      {!email.data && <Loading what="the email" />}
      {email.data && (
        <div className="space-y-3 text-sm">
          <div>
            <p className="break-words text-base font-semibold text-slate-900">{email.data.subject || "(no subject)"}</p>
            <p className="break-all text-slate-700">From {email.data.sender_name ? `${email.data.sender_name} <${email.data.sender_email}>` : email.data.sender_email}{email.data.reply_to ? ` · replies go to ${email.data.reply_to}` : ""}</p>
            <p className="text-xs text-slate-500">Received {when(email.data.received_at)}{email.data.content_stored ? "" : " · its content is no longer kept"}</p>
          </div>
          {found ? (
            <AnalysisView found={found} />
          ) : !threat.loading && <p className="text-slate-600">Not checked yet. That doesn't mean it is safe.</p>}
          {email.data.attachments.length > 0 && (
            <div>
              <p className="text-xs font-semibold text-slate-700">Attachments</p>
              <ul className="mt-1 space-y-1">
                {email.data.attachments.map((item) => <li key={item.id} className="flex flex-wrap items-center gap-2 text-xs"><span className="break-all">{item.filename || "(no name)"}</span><span className="text-slate-500">{size(item.file_size)}</span><Chip value={item.scan_status} /></li>)}
              </ul>
            </div>
          )}
          {threat.data && threat.data.actions.length > 0 && (
            <div>
              <p className="text-xs font-semibold text-slate-700">What HANNAH did</p>
              <ul className="mt-1 space-y-1 text-xs text-slate-700">
                {threat.data.actions.map((item) => <li key={item.id}>{when(item.created_at)} · {words(item.action_type)}: {words(item.action_status)}{item.action_reason ? ` · ${item.action_reason}` : ""}</li>)}
              </ul>
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            {email.data.content_stored && <Button busy={action.busy === "again"} onClick={() => void action.run("again", () => emailSecurity.analyzeAgain(emailId), "Queued. The result appears here when it is ready.")}>Check again</Button>}
            {held?.quarantine_status === "quarantined" ? (
              <ConfirmButton label="Release" question="Put it back where it was?" busy={action.busy === "release"} onConfirm={() => void action.run("release", () => emailSecurity.release(held.id), "Released.").then(() => threat.reload())} />
            ) : (
              <ConfirmButton label="Quarantine" question="Move it out of the inbox?" busy={action.busy === "quarantine"} danger onConfirm={() => void action.run("quarantine", () => emailSecurity.quarantineEmail(emailId), "Quarantined.").then(() => threat.reload())} />
            )}
          </div>
        </div>
      )}
    </Card>
  );
}

export default function MailTab({ openEmail, onOpenEmail }: { openEmail: string | null; onOpenEmail: (id: string | null) => void }) {
  const accounts = useLoad(() => emailSecurity.accounts());
  const [accountId, setAccountId] = useState("");
  const [older, setOlder] = useState<MailItem[]>([]);
  const first = useLoad(async () => { setOlder([]); return emailSecurity.emails({ accountId: accountId || undefined, limit: PAGE }); }, [accountId]);
  const [more, setMore] = useState("");
  const shown = [...(first.data ?? []), ...older];
  const last = shown[shown.length - 1];

  const loadMore = async () => {
    if (!last) return;
    try {
      const page = await emailSecurity.emails({ accountId: accountId || undefined, limit: PAGE, before: last.received_at, beforeId: last.id });
      setOlder((list) => [...list, ...page]);
      if (!page.length) setMore("That's all.");
    } catch (problem) {
      setMore(problem instanceof Error ? problem.message : "Couldn't load more.");
    }
  };

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <Card title="Incoming email" action={
        <select aria-label="Mailbox" value={accountId} onChange={(event) => setAccountId(event.target.value)} className="rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs">
          <option value="">All mailboxes</option>
          {accounts.data?.map((account) => <option key={account.id} value={account.id}>{account.email_address}</option>)}
        </select>
      } testId="security-mail-list">
        <Problem text={first.error} onRetry={first.reload} />
        {!first.data && first.loading && <Loading what="email" />}
        {first.data && !shown.length && <Empty text="No email checked yet." />}
        <ul className="divide-y divide-slate-100">
          {shown.map((item) => (
            <li key={item.id}>
              <button type="button" onClick={() => onOpenEmail(item.id)} aria-current={openEmail === item.id} className={`w-full px-1 py-2 text-left text-sm hover:bg-slate-50 ${openEmail === item.id ? "bg-slate-100" : ""}`}>
                <span className="flex flex-wrap items-center gap-2"><Chip value={item.classification} /><span className="min-w-0 flex-1 truncate font-medium text-slate-900">{item.subject || "(no subject)"}</span></span>
                <span className="block truncate text-xs text-slate-600">{item.sender_email} · {when(item.received_at)}{item.processing_status === "failed" ? " · couldn't be checked" : ""}</span>
              </button>
            </li>
          ))}
        </ul>
        {shown.length >= PAGE && !more && <div className="mt-2"><Button onClick={() => void loadMore()}>Older</Button></div>}
        {more && <p className="mt-2 text-xs text-slate-500">{more}</p>}
      </Card>
      {openEmail ? <EmailDetail emailId={openEmail} onClose={() => onOpenEmail(null)} /> : <Card><Empty text="Choose an email to see what HANNAH found." /></Card>}
    </div>
  );
}
