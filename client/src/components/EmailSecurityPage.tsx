/**
 * The email security dashboard: the email security service (email-security/)
 * through HANNAH's server. Needs an account; a server without the service says so.
 *
 * Nothing from an email's body is shown, and no link from an email can be
 * clicked here: only what HANNAH concluded about it.
 */
import { useEffect, useState } from "react";
import { History, Inbox, LayoutDashboard, Lock, MailWarning, ScanSearch, Settings2, ShieldBan } from "lucide-react";
import { isAccountSession } from "../services/api";
import { connectCodeFrom, emailSecurity } from "../services/EmailSecurity";
import { PanelBoundary } from "./robotops/PanelBoundary";
import BlocksTab from "./email-security/BlocksTab";
import HistoryTab from "./email-security/HistoryTab";
import MailTab from "./email-security/MailTab";
import OverviewTab from "./email-security/OverviewTab";
import QuarantineTab from "./email-security/QuarantineTab";
import ScannersTab from "./email-security/ScannersTab";
import SettingsTab from "./email-security/SettingsTab";
import { Notice, Problem, useLoad } from "./email-security/parts";

type Tab = "overview" | "mail" | "quarantine" | "blocks" | "scanners" | "history" | "settings";
const TABS: Array<{ id: Tab; label: string; Icon: typeof Inbox }> = [
  { id: "overview", label: "Overview", Icon: LayoutDashboard },
  { id: "mail", label: "Incoming", Icon: Inbox },
  { id: "quarantine", label: "Quarantine", Icon: MailWarning },
  { id: "blocks", label: "Blocks", Icon: ShieldBan },
  { id: "scanners", label: "Scanners", Icon: ScanSearch },
  { id: "history", label: "History", Icon: History },
  { id: "settings", label: "Settings", Icon: Settings2 },
];

export default function EmailSecurityPage() {
  const [tab, setTab] = useState<Tab>("overview");
  const [openEmail, setOpenEmail] = useState<string | null>(null);
  const [connected, setConnected] = useState("");
  const [connectError, setConnectError] = useState("");
  const signedIn = isAccountSession();
  // Is the service there at all? One light call; its absence is said once, not in every tab.
  const reachable = useLoad(async () => (signedIn ? emailSecurity.integrations() : null), [signedIn]);
  const missing = (reachable.error && /not set up|404/i.test(reachable.error)) || false;

  // Back from a provider's sign-in: the code is after the # and goes to the service once,
  // whether the page loads fresh or only its # changes.
  useEffect(() => {
    if (!signedIn) return;
    const finish = () => {
      const code = connectCodeFrom(window.location.hash);
      if (!code) return;
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
      setTab("settings");
      setConnected(""); setConnectError("");
      void emailSecurity.complete(code).then((account) => setConnected(`Connected ${account.email_address}.`)).catch((problem: unknown) => setConnectError(problem instanceof Error ? problem.message : "The connection couldn't be finished."));
    };
    finish();
    window.addEventListener("hashchange", finish);
    return () => window.removeEventListener("hashchange", finish);
  }, [signedIn]);

  const open = (id: string | null) => { setOpenEmail(id); if (id) setTab("mail"); };

  return (
    <main className="mx-auto max-w-6xl space-y-4 px-3 pb-24 sm:px-6 2xl:max-w-7xl" data-testid="email-security-page">
      <div>
        <h1 className="flex items-center gap-2.5 text-2xl font-semibold tracking-tight text-slate-900"><span className="flex h-9 w-9 items-center justify-center rounded-xl bg-slate-900 text-white"><Lock className="h-5 w-5" aria-hidden="true" /></span>Email security</h1>
        <p className="mt-1 text-sm text-slate-600">Phishing, scams and dangerous files in your Gmail and Outlook: what HANNAH checked, what it did, and what you can undo.</p>
      </div>
      {!signedIn && <p className="rounded-xl border border-slate-200 bg-white p-4 text-sm text-slate-700">Sign in to your HANNAH account (Settings → Account) to protect your email.</p>}
      {signedIn && missing && <p className="rounded-xl border border-slate-200 bg-white p-4 text-sm text-slate-700">Email security isn't set up on this server. Its operator can add it; see email-security/README.md.</p>}
      {signedIn && !missing && (
        <>
          <Problem text={connectError} />
          <Notice text={connected} />
          <div role="tablist" aria-label="Email security sections" className="flex flex-wrap gap-1 rounded-2xl border border-slate-200 bg-white/70 p-1" data-testid="email-security-tabs">
            {TABS.map(({ id, label, Icon }) => (
              <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => setTab(id)} className={`inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-sm font-medium transition ${tab === id ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-slate-100"}`}>
                <Icon className="h-4 w-4" aria-hidden="true" />{label}
              </button>
            ))}
          </div>
          <div role="tabpanel" aria-label={TABS.find((item) => item.id === tab)?.label}>
            <PanelBoundary name={TABS.find((item) => item.id === tab)?.label ?? "This section"} key={tab}>
              {tab === "overview" && <OverviewTab onOpenEmail={open} onOpenTab={setTab} />}
              {tab === "mail" && <MailTab openEmail={openEmail} onOpenEmail={open} />}
              {tab === "quarantine" && <QuarantineTab onOpenEmail={open} />}
              {tab === "blocks" && <BlocksTab />}
              {tab === "scanners" && <ScannersTab onOpenEmail={open} />}
              {tab === "history" && <HistoryTab onOpenEmail={open} />}
              {tab === "settings" && <SettingsTab />}
            </PanelBoundary>
          </div>
        </>
      )}
    </main>
  );
}
