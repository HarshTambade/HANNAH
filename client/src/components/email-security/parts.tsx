/** Small pieces every email security tab uses. */
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { tone, words, type AlertSeverity } from "../../services/EmailSecurity";

/** Load something, with a loading state, an error a person can read, and a way to load it again. */
export function useLoad<T>(load: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const run = useCallback(load, deps);
  const reload = useCallback(async () => {
    setLoading(true);
    try {
      setData(await run());
      setError("");
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "Couldn't load this.");
    } finally {
      setLoading(false);
    }
  }, [run]);
  useEffect(() => { void reload(); }, [reload]);
  return { data, error, loading, reload, setData };
}

/** Run an action, keep its error, and say when it is busy. */
export function useAction() {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const run = useCallback(async (key: string, work: () => Promise<unknown>, done?: string) => {
    setBusy(key); setError(""); setNotice("");
    try {
      await work();
      if (done) setNotice(done);
      return true;
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : "That didn't work.");
      return false;
    } finally {
      setBusy("");
    }
  }, []);
  return { busy, error, notice, run, setNotice };
}

export function Card({ title, children, action, testId }: { title?: string; children: ReactNode; action?: ReactNode; testId?: string }) {
  return (
    <section className="rounded-2xl border border-slate-200 bg-white/90 p-4 shadow-sm" data-testid={testId}>
      {(title || action) && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          {title && <h2 className="text-base font-semibold text-slate-900">{title}</h2>}
          {action}
        </div>
      )}
      {children}
    </section>
  );
}

export function Loading({ what }: { what: string }) {
  return <p className="text-sm text-slate-500" role="status">Loading {what}…</p>;
}

export function Problem({ text, onRetry }: { text: string; onRetry?: () => void }) {
  if (!text) return null;
  return (
    <p className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800" role="alert">
      {text} {onRetry && <button type="button" onClick={onRetry} className="ml-1 font-semibold underline">Try again</button>}
    </p>
  );
}

export function Notice({ text }: { text: string }) {
  return text ? <p className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800" role="status">{text}</p> : null;
}

const CHIPS = { danger: "bg-rose-100 text-rose-800", warning: "bg-amber-100 text-amber-900", calm: "bg-slate-100 text-slate-700" };

export function SeverityChip({ severity }: { severity: AlertSeverity | null | undefined }) {
  if (!severity) return null;
  return <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${CHIPS[tone(severity)]}`}>{severity}</span>;
}

const KINDS: Record<string, "danger" | "warning" | "calm"> = {
  phishing: "danger", malware_delivery: "danger", impersonation: "danger", business_email_compromise: "danger", credential_theft: "danger", financial_fraud: "danger",
  suspicious: "warning", unknown: "warning", spam: "calm", legitimate: "calm", promotional: "calm", transactional: "calm", newsletter: "calm",
  malicious: "danger", error: "warning", unverified: "warning", pending: "calm", clean: "calm", unsupported: "calm",
};

export function Chip({ value }: { value: string | null | undefined }) {
  if (!value) return <span className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-500">not checked yet</span>;
  return <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${CHIPS[KINDS[value] || "calm"]}`}>{words(value)}</span>;
}

export function Empty({ text }: { text: string }) {
  return <p className="rounded-xl border border-dashed border-slate-200 px-3 py-4 text-center text-sm text-slate-500">{text}</p>;
}

export function when(value: string | null | undefined) {
  return value ? new Date(value).toLocaleString() : "—";
}

export function size(bytes: number) {
  return bytes >= 1_048_576 ? `${(bytes / 1_048_576).toFixed(1)} MB` : bytes >= 1024 ? `${Math.round(bytes / 1024)} KB` : `${bytes} B`;
}

/** A button that asks once more before something that changes a mailbox. */
export function ConfirmButton({ label, question, onConfirm, busy, danger = false }: { label: string; question: string; onConfirm: () => void; busy?: boolean; danger?: boolean }) {
  const [asking, setAsking] = useState(false);
  if (asking) {
    return (
      <span className="inline-flex flex-wrap items-center gap-1.5 text-xs">
        <span className="text-slate-700">{question}</span>
        <button type="button" disabled={busy} onClick={() => { setAsking(false); onConfirm(); }} className={`rounded-lg px-2 py-1 font-semibold text-white disabled:opacity-50 ${danger ? "bg-rose-700" : "bg-slate-900"}`}>Yes</button>
        <button type="button" onClick={() => setAsking(false)} className="rounded-lg border border-slate-300 px-2 py-1">No</button>
      </span>
    );
  }
  return <button type="button" disabled={busy} onClick={() => setAsking(true)} className={`rounded-lg border px-2.5 py-1 text-xs font-semibold disabled:opacity-50 ${danger ? "border-rose-300 text-rose-800 hover:bg-rose-50" : "border-slate-300 text-slate-800 hover:bg-slate-50"}`}>{label}</button>;
}

export function Button({ children, onClick, busy, primary = false, testId }: { children: ReactNode; onClick: () => void; busy?: boolean; primary?: boolean; testId?: string }) {
  return <button type="button" disabled={busy} onClick={onClick} data-testid={testId} className={`rounded-lg px-2.5 py-1 text-xs font-semibold disabled:opacity-50 ${primary ? "bg-slate-900 text-white" : "border border-slate-300 text-slate-800 hover:bg-slate-50"}`}>{children}</button>;
}
