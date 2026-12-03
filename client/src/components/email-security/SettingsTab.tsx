/** Mailboxes and their permissions, protection, alerts, privacy and retention. */
import { useState } from "react";
import { Capacitor } from "@capacitor/core";
import { emailSecurity, words, type SecuritySettings, type SettingsChange } from "../../services/EmailSecurity";
import { Button, Card, ConfirmButton, Empty, Loading, Notice, Problem, useAction, useLoad, when } from "./parts";

function Toggle({ label, hint, checked, onChange, disabled }: { label: string; hint?: string; checked: boolean; onChange: (value: boolean) => void; disabled?: boolean }) {
  return (
    <label className="flex items-start gap-2 text-sm">
      <input type="checkbox" className="mt-1" checked={checked} disabled={disabled} onChange={(event) => onChange(event.target.checked)} />
      <span><span className="text-slate-900">{label}</span>{hint && <span className="block text-xs text-slate-500">{hint}</span>}</span>
    </label>
  );
}

function Connect({ onConnected }: { onConnected: () => void }) {
  const [protection, setProtection] = useState(true);
  const [filters, setFilters] = useState(false);
  const [code, setCode] = useState("");
  const action = useAction();
  const start = (provider: "gmail" | "outlook") => void action.run(provider, async () => {
    const { authorization_url: url } = await emailSecurity.connect(provider, { protection, filters });
    // The provider's own sign-in page: in a new window in the browser, in the system browser in the apps.
    if (Capacitor.isNativePlatform()) window.open(url, "_system");
    else window.open(url, "_blank", "noopener,noreferrer");
  }, "Finish signing in with the provider. If it shows a code, paste it below.");
  const finish = () => void action.run("code", () => emailSecurity.complete(code.trim()), "Connected.").then((ok) => { if (ok) { setCode(""); onConnected(); } });

  return (
    <div className="space-y-2 rounded-xl border border-slate-200 p-3">
      <p className="text-sm font-medium text-slate-900">Connect a mailbox</p>
      <Toggle label="Let HANNAH quarantine and label messages" hint="Without this HANNAH only reads, and tells you what it would have done." checked={protection} onChange={(value) => { setProtection(value); if (!value) setFilters(false); }} />
      <Toggle label="Also let it create mailbox filters for blocked senders" hint="Gmail filters or Outlook rules. Asks for one more permission." checked={filters} onChange={(value) => { setFilters(value); if (value) setProtection(true); }} />
      <div className="flex flex-wrap gap-2">
        <Button primary busy={action.busy === "gmail"} onClick={() => start("gmail")}>Connect Gmail</Button>
        <Button primary busy={action.busy === "outlook"} onClick={() => start("outlook")}>Connect Outlook</Button>
      </div>
      <form className="flex flex-wrap gap-2" onSubmit={(event) => { event.preventDefault(); finish(); }}>
        <input value={code} onChange={(event) => setCode(event.target.value)} placeholder="Code from the sign-in page" aria-label="Code from the sign-in page" className="min-w-[14rem] flex-1 rounded-lg border border-slate-300 px-2 py-1 text-sm" />
        <button type="submit" disabled={code.trim().length < 20 || action.busy === "code"} className="rounded-lg border border-slate-300 px-2.5 py-1 text-xs font-semibold disabled:opacity-50">Finish</button>
      </form>
      <p className="text-xs text-slate-500">Only paste a code from a connection you started yourself.</p>
      <Problem text={action.error} />
      <Notice text={action.notice} />
    </div>
  );
}

export default function SettingsTab() {
  const accounts = useLoad(() => emailSecurity.accounts());
  const settings = useLoad(() => emailSecurity.settings());
  const action = useAction();
  const current = settings.data;

  const change = (patch: SettingsChange) => void action.run("settings", async () => { settings.setData(await emailSecurity.saveSettings(patch)); }, "Saved.");
  const alerts = (patch: Partial<SecuritySettings["alert_preferences"]>) => change({ alert_preferences: patch });
  const privacy = (patch: Partial<SecuritySettings["privacy_settings"]>) => change({ privacy_settings: patch });
  const keep = (patch: Partial<SecuritySettings["retention_settings"]>) => change({ retention_settings: patch });

  return (
    <div className="space-y-4">
      <Problem text={action.error} />
      <Notice text={action.notice} />
      <Card title="Mailboxes" testId="security-accounts">
        <Problem text={accounts.error} onRetry={accounts.reload} />
        {!accounts.data && <Loading what="mailboxes" />}
        {accounts.data && !accounts.data.length && <Empty text="No mailbox is connected." />}
        <ul className="mb-3 space-y-2">
          {accounts.data?.map((account) => (
            <li key={account.id} className="rounded-xl border border-slate-200 p-3 text-sm">
              <p className="break-all font-medium text-slate-900">{account.email_address}</p>
              <p className="text-xs text-slate-600">{words(account.provider)} · {words(account.connection_status)} · {account.protection ? "may quarantine and label" : "read-only"}{account.filters ? " · may create filters" : ""} · checked {when(account.last_synced_at)}</p>
              {account.last_error && <p className="text-xs text-amber-800">{account.last_error}</p>}
              <div className="mt-2 flex flex-wrap gap-2">
                {account.connection_status === "connected" && <Button busy={action.busy === account.id} onClick={() => void action.run(account.id, () => emailSecurity.syncNow(account.id), "Checking for new mail.")}>Check now</Button>}
                <ConfirmButton label="Disconnect" question="Disconnect and delete everything HANNAH read from this mailbox? The audit log stays." danger busy={action.busy === account.id} onConfirm={() => void action.run(account.id, async () => {
                  const result = await emailSecurity.disconnect(account.id);
                  action.setNotice(result.note ? `Disconnected. ${result.note}` : "Disconnected.");
                }).then((ok) => { if (ok) void accounts.reload(); })} />
              </div>
            </li>
          ))}
        </ul>
        <Connect onConnected={() => void accounts.reload()} />
      </Card>
      <Problem text={settings.error} onRetry={settings.reload} />
      {!current && <Loading what="settings" />}
      {current && (
        <div className="grid gap-4 lg:grid-cols-2">
          <Card title="Protection" testId="security-protection">
            {current.automation_disabled_by_operator && <p className="mb-2 rounded-lg bg-amber-50 px-2 py-1 text-xs text-amber-900">The server's operator has turned automatic actions off for everyone.</p>}
            <div className="space-y-2">
              <Toggle label="Quarantine confirmed threats automatically" hint="Reversible: release puts it back exactly where it was." checked={current.automatic_quarantine_enabled} onChange={(value) => change({ automatic_quarantine_enabled: value })} disabled={action.busy === "settings"} />
              <label className="block text-sm text-slate-900">When HANNAH isn't sure
                <select value={current.uncertain_email_policy} onChange={(event) => change({ uncertain_email_policy: event.target.value as SecuritySettings["uncertain_email_policy"] })} className="mt-1 block rounded-lg border border-slate-300 bg-white px-2 py-1 text-sm">
                  <option value="flag">Flag it and ask me</option>
                  <option value="review_quarantine">Hold it in quarantine until I review it</option>
                </select>
              </label>
            </div>
          </Card>
          <Card title="Alerts" testId="security-alert-settings">
            <div className="space-y-2">
              <label className="block text-sm text-slate-900">Notify me from
                <select value={current.alert_preferences.minimum_severity} onChange={(event) => alerts({ minimum_severity: event.target.value as SecuritySettings["alert_preferences"]["minimum_severity"] })} className="mt-1 block rounded-lg border border-slate-300 bg-white px-2 py-1 text-sm">
                  {["low", "medium", "high", "critical"].map((level) => <option key={level} value={level}>{level} up</option>)}
                </select>
              </label>
              <Toggle label="Desktop notifications" checked={current.alert_preferences.desktop} onChange={(value) => alerts({ desktop: value })} />
              <Toggle label="Phone notifications (Android)" checked={current.alert_preferences.android} onChange={(value) => alerts({ android: value })} />
              <Toggle label="Say high and critical alerts aloud" hint="Codes, numbers, subjects and addresses are never spoken." checked={current.alert_preferences.voice} onChange={(value) => alerts({ voice: value })} />
              <Toggle label="Daily summary" checked={current.alert_preferences.daily_summary} onChange={(value) => alerts({ daily_summary: value })} />
              {current.alert_preferences.daily_summary && (
                <label className="block text-sm text-slate-900">after (UTC)
                  <input type="number" min={0} max={23} value={current.alert_preferences.daily_summary_hour_utc} onChange={(event) => alerts({ daily_summary_hour_utc: Number(event.target.value) })} className="ml-2 w-16 rounded-lg border border-slate-300 px-2 py-1 text-sm" />:00
                </label>
              )}
            </div>
          </Card>
          <Card title="Privacy and permissions" testId="security-privacy">
            <div className="space-y-2">
              <Toggle label="Ask reputation services about indicators" hint="Only file hashes, domain names, the sending server and links without their query leave this system." checked={current.privacy_settings.threat_intelligence_lookups} onChange={(value) => privacy({ threat_intelligence_lookups: value })} />
              <Toggle label="Ask link shorteners where their links go" hint="The destination itself is never opened." checked={current.privacy_settings.expand_short_links} onChange={(value) => privacy({ expand_short_links: value })} />
              <p className="text-xs text-slate-500">Email content isn't sent to any cloud AI, and attachments are never uploaded.</p>
            </div>
          </Card>
          <Card title="What is kept" testId="security-retention">
            <div className="space-y-2 text-sm">
              {([["email_content_days", "Email content, sealed", 0, 90], ["analysis_days", "Analyses", 30, 1095], ["audit_days", "Audit log", 365, 3650]] as const).map(([key, label, min, max]) => (
                <label key={key} className="flex items-center justify-between gap-2">{label}
                  <span><input type="number" min={min} max={max} defaultValue={current.retention_settings[key]} onBlur={(event) => { const days = Number(event.target.value); if (days !== current.retention_settings[key]) keep({ [key]: days }); }} className="w-20 rounded-lg border border-slate-300 px-2 py-1 text-sm" /> days</span>
                </label>
              ))}
            </div>
          </Card>
        </div>
      )}
    </div>
  );
}
