/** Attachment and link checks, and the threat intelligence this server has. */
import { useState } from "react";
import { emailSecurity, words } from "../../services/EmailSecurity";
import { Button, Card, Chip, Empty, Loading, Problem, size, useLoad, when } from "./parts";

const ATTACHMENT_STATES = ["", "malicious", "suspicious", "error", "unverified", "clean"];

export default function ScannersTab({ onOpenEmail }: { onOpenEmail: (id: string) => void }) {
  const [state, setState] = useState("");
  const files = useLoad(() => emailSecurity.attachments(state || undefined), [state]);
  const domains = useLoad(() => emailSecurity.domains());
  const integrations = useLoad(() => emailSecurity.integrations());
  const model = useLoad(() => emailSecurity.localModel());

  return (
    <div className="space-y-4">
      <Card title="Threat intelligence on this server" testId="security-integrations">
        <Problem text={integrations.error} onRetry={integrations.reload} />
        {!integrations.data && <Loading what="the set-up" />}
        <ul className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {integrations.data?.map((item) => (
            <li key={item.name} className="rounded-xl border border-slate-200 p-3 text-sm">
              <p className="flex items-center gap-2 font-medium text-slate-900"><span className={`h-2 w-2 rounded-full ${item.configured ? "bg-emerald-500" : "bg-slate-300"}`} aria-hidden="true" />{item.name}</p>
              <p className="text-xs text-slate-600">{item.configured ? "Set up" : "Not set up"}{item.note && !/^(not )?set up\.?$/i.test(item.note) ? ` · ${item.note}` : ""}</p>
            </li>
          ))}
        </ul>
        {model.data?.configured && <p className="mt-2 text-xs text-slate-600">Local model {model.data.model}: {model.data.available ? "available" : model.data.problem}</p>}
      </Card>
      <Card title="Attachment scanner" action={
        <select aria-label="Scan result" value={state} onChange={(event) => setState(event.target.value)} className="rounded-lg border border-slate-300 bg-white px-2 py-1 text-xs">
          {ATTACHMENT_STATES.map((value) => <option key={value} value={value}>{value ? words(value) : "All"}</option>)}
        </select>
      } testId="security-attachments">
        <p className="mb-2 text-xs text-slate-600">Files are read, never opened or run. "Unverified" means nothing was found but no malware scanner looked.</p>
        <Problem text={files.error} onRetry={files.reload} />
        {!files.data && <Loading what="attachments" />}
        {files.data && !files.data.length && <Empty text="No attachments." />}
        <ul className="divide-y divide-slate-100">
          {files.data?.map((item) => (
            <li key={item.id} className="py-2 text-sm">
              <div className="flex flex-wrap items-center gap-2"><Chip value={item.scan_status} /><span className="min-w-0 flex-1 break-all font-medium">{item.filename || "(no name)"}</span><span className="text-xs text-slate-500">{size(item.file_size)}{item.detected_mime_type ? ` · ${item.detected_mime_type}` : ""}</span><Button onClick={() => onOpenEmail(item.email_id)}>Email</Button></div>
              <p className="break-all text-xs text-slate-600">{item.sender_email} · {when(item.received_at)}{item.sha256 ? ` · SHA-256 ${item.sha256.slice(0, 16)}…` : ""}</p>
              {(item.found.length > 0 || Object.keys(item.scanners).length > 0) && <p className="text-xs text-slate-600">{[...item.found.map(words), ...Object.entries(item.scanners).map(([scanner, result]) => `${scanner}: ${result}`)].join(" · ")}</p>}
            </li>
          ))}
        </ul>
      </Card>
      <Card title="Link scanner" testId="security-links">
        <p className="mb-2 text-xs text-slate-600">Where links go, by domain. Full addresses are kept sealed: they can hold your personal tokens. Nothing here opens a link.</p>
        <Problem text={domains.error} onRetry={domains.reload} />
        {!domains.data && <Loading what="links" />}
        {domains.data && !domains.data.length && <Empty text="No links yet." />}
        <ul className="divide-y divide-slate-100">
          {domains.data?.map((item) => (
            <li key={item.domain} className="flex flex-wrap items-center gap-2 py-2 text-sm">
              <Chip value={item.worst_status} /><span className="min-w-0 flex-1 break-all font-medium">{item.domain}</span>
              <span className="text-xs text-slate-500">{item.links} link{item.links === 1 ? "" : "s"} in {item.emails} email{item.emails === 1 ? "" : "s"} · reputation {words(item.worst_reputation)} · {when(item.last_seen)}</span>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
