/**
 * Email security alerts anywhere in the app. The email security service decides
 * what counts and on which device (POST /api/email-security/alerts/claim); this
 * shows each alert once, as a toast, as a system notification when the app is in
 * the background (only with permission already given; it never asks), and aloud
 * when the person chose spoken alerts and turned the voice on.
 *
 * What a notification and the voice say comes from the service, which leaves out
 * the subject, the address and every number: a subject can hold a one-time code.
 */
import { useEffect, useState } from "react";
import { Capacitor } from "@capacitor/core";
import { LocalNotifications } from "@capacitor/local-notifications";
import { ShieldAlert, X } from "lucide-react";
import { ACCOUNT_EVENT, isAccountSession } from "../services/api";
import { alertTitle, emailSecurity, notificationNumber, tone, type SecurityAlert } from "../services/EmailSecurity";
import { VoiceOut } from "../services/VoiceEngines";
import { readSpeechLanguage } from "../services/voiceStyle";

const POLL_MS = 30_000;
const TONES = {
  danger: "border-rose-300 bg-rose-50 text-rose-900",
  warning: "border-amber-300 bg-amber-50 text-amber-900",
  calm: "border-slate-200 bg-white text-slate-800",
};

async function systemNotify(alert: SecurityAlert) {
  try {
    if (Capacitor.isNativePlatform()) {
      if ((await LocalNotifications.checkPermissions()).display !== "granted") return;
      await LocalNotifications.schedule({ notifications: [{ id: notificationNumber(alert.id), title: alertTitle(alert), body: alert.notification_text }] });
      return;
    }
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
    const notification = new Notification(alertTitle(alert), { body: alert.notification_text, tag: `hannah-email-security-${alert.id}` });
    notification.onclick = () => { window.focus(); notification.close(); };
  } catch {
    // Some WebViews expose Notification but can't construct it.
  }
}

function voiceOn() {
  try {
    return window.localStorage.getItem("hannah.voiceEnabled") === "true";
  } catch {
    return false;
  }
}

export default function SecurityAlerts() {
  const [signedIn, setSignedIn] = useState(isAccountSession);
  const [alerts, setAlerts] = useState<SecurityAlert[]>([]);
  const [busy, setBusy] = useState("");
  const [problem, setProblem] = useState("");

  useEffect(() => {
    const sync = () => setSignedIn(isAccountSession());
    window.addEventListener(ACCOUNT_EVENT, sync);
    return () => window.removeEventListener(ACCOUNT_EVENT, sync);
  }, []);

  useEffect(() => {
    if (!signedIn) { setAlerts([]); return; }
    let stopped = false;
    let unavailable = false;
    const channel = Capacitor.getPlatform() === "android" ? "android" : "desktop";
    let configured = false;
    const check = async () => {
      if (unavailable) return;
      try {
        // Ask first whether the service is set up, so a server without it never sees a failing request.
        if (!configured) {
          if (!(await emailSecurity.configured())) { unavailable = true; return; }
          configured = true;
        }
        const fresh = await emailSecurity.claim(channel);
        if (stopped || !fresh.length) return;
        setAlerts((current) => [...current.filter((item) => !fresh.some((entry) => entry.id === item.id)), ...fresh].slice(-3));
        const hidden = document.visibilityState !== "visible";
        for (const alert of fresh) {
          if (hidden) await systemNotify(alert);
          if (alert.deliver.voice && voiceOn()) await VoiceOut.speak(alert.spoken, readSpeechLanguage()).catch(() => undefined);
        }
      } catch (error) {
        // Not set up on this server: stop asking. Offline or signed out: try again later.
        if ((error as { reason?: string }).reason === "not-configured" || (error as { status?: number }).status === 404) unavailable = true;
      }
    };
    void check();
    const timer = window.setInterval(() => void check(), POLL_MS);
    const onFocus = () => void check();
    window.addEventListener("focus", onFocus);
    return () => { stopped = true; window.clearInterval(timer); window.removeEventListener("focus", onFocus); };
  }, [signedIn]);

  const close = (id: string) => setAlerts((list) => list.filter((item) => item.id !== id));
  const act = async (alert: SecurityAlert, work: () => Promise<unknown>) => {
    setBusy(alert.id); setProblem("");
    try { await work(); close(alert.id); }
    catch (error) { setProblem(error instanceof Error ? error.message : "That didn't work."); }
    finally { setBusy(""); }
  };

  if (!alerts.length) return null;
  return (
    <div className="pointer-events-none fixed bottom-24 right-3 z-50 flex w-[min(24rem,calc(100vw-1.5rem))] flex-col gap-2 md:bottom-4" aria-live="assertive" data-testid="security-alerts">
      {problem && <p className="pointer-events-auto rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs text-rose-800" role="alert">{problem}</p>}
      {alerts.map((alert) => (
        <div key={alert.id} className={`pointer-events-auto rounded-xl border p-3 text-sm shadow-lg ${TONES[tone(alert.severity)]}`} role="alert">
          <div className="flex items-start gap-2">
            <ShieldAlert size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <p className="font-semibold">{alertTitle(alert)}</p>
              {alert.kind === "email" ? (
                <>
                  <p className="mt-0.5 break-words">{alert.subject ? `“${alert.subject}”` : "An email"}{alert.sender ? ` from ${alert.sender}` : ""}{alert.account ? ` to ${alert.account}` : ""}</p>
                  <p className="mt-1">{alert.reason}</p>
                  <p className="mt-1 text-xs"><span className="font-semibold">Done:</span> {alert.action_taken}</p>
                  <p className="text-xs"><span className="font-semibold">Next:</span> {alert.next_step}</p>
                </>
              ) : <p className="mt-0.5">{alert.reason}</p>}
            </div>
            <button type="button" onClick={() => close(alert.id)} className="rounded p-0.5 opacity-60 hover:opacity-100" aria-label="Hide"><X size={14} /></button>
          </div>
          <div className="mt-2 flex flex-wrap gap-2">
            <button type="button" disabled={busy === alert.id} onClick={() => void act(alert, () => emailSecurity.acknowledge(alert.id))} className="rounded-lg bg-slate-900 px-2.5 py-1 text-xs font-semibold text-white disabled:opacity-50">Got it</button>
            {alert.quarantine_id && (
              <button type="button" disabled={busy === alert.id} onClick={() => void act(alert, () => emailSecurity.release(alert.quarantine_id as string))} className="rounded-lg border border-current px-2.5 py-1 text-xs font-semibold disabled:opacity-50">I expected it: release</button>
            )}
          </div>
        </div>
      ))}
    </div>
  );
}
