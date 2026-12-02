/**
 * "This computer": HANNAH OS's Intelligence Service from the app. Ask for
 * something in plain words, read the plan (what was understood, what was
 * looked at, each step with its risk and the rule that applies), approve it
 * with the plan's hash, and read what was checked afterwards.
 *
 * Only the HANNAH desktop app on HANNAH OS has `window.hannahOS`
 * (services/HannahOS.ts). Anywhere else the screen says so and shows nothing
 * else: no sample data.
 */
import { useCallback, useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent, type MouseEvent, type ReactNode } from "react";
import {
  AppWindow, BatteryMedium, Bot, Brain, CircleCheck, CircleX, Clock, Cpu, Download, HardDrive, KeyRound, LoaderCircle,
  MemoryStick, Monitor, ShieldAlert, ShieldCheck, ShieldQuestion, Sparkles, Thermometer, Trash2, Usb, Wifi,
} from "lucide-react";
import { PanelBoundary } from "./robotops/PanelBoundary";
import AppManager from "./system/AppManager";
import {
  describePlan, formatValue, groupBy, HannahOS, HannahOSError, hasHannahOSBridge, humanize, isHandedToRobots, listFrom, needsPassword,
  riskLabel, riskMeaning, riskTone, stepOutcome, type Hello, type Plan, type PlanStep, type StepPackage,
} from "../services/HannahOS";
import { pathForLandingTab, pathForScreen } from "../routes";

const base = import.meta.env.BASE_URL;
export const card = "rounded-2xl border border-slate-200/80 bg-white p-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)] sm:p-5";
export const button = "inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50";
export const primary = "inline-flex items-center justify-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50";
export const input = "w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900";

/** Requests HANNAH OS is built to plan (the HANNAH OS specification's examples). */
export const SYSTEM_EXAMPLES = [
  "Install a development environment",
  "Which app uses the most memory?",
  "Connect my Bluetooth device",
  "Prepare this computer for ROS development",
  "Create a project folder and organize these files",
  "Is my computer overheating?",
  "Start my approved robot mission",
  "Why did this service fail?",
];

export function errorText(error: unknown) {
  if (error instanceof HannahOSError) {
    if (error.code === "not-connected") return `HANNAH OS isn't answering: ${error.message}`;
    if (error.code === "timeout") return error.message;
    return error.message || `HANNAH OS reported ${error.code}.`;
  }
  return error instanceof Error ? error.message : String(error);
}

export function Notice({ tone = "slate", children, role }: { tone?: "slate" | "amber" | "rose" | "emerald" | "sky"; children: ReactNode; role?: "alert" | "status" | "note" }) {
  const tones = {
    slate: "border-slate-200 bg-slate-50 text-slate-700",
    amber: "border-amber-200 bg-amber-50 text-amber-900",
    rose: "border-rose-200 bg-rose-50 text-rose-800",
    emerald: "border-emerald-200 bg-emerald-50 text-emerald-800",
    sky: "border-sky-200 bg-sky-50 text-sky-900",
  };
  return <div role={role} className={`rounded-xl border px-3 py-2 text-sm ${tones[tone]}`}>{children}</div>;
}

/** Plain left click: stay in the app instead of loading the page again. */
function inApp(event: MouseEvent<HTMLAnchorElement>, go?: () => void) {
  if (!go || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  go();
}

// ---------- not on HANNAH OS ----------

export function UnavailableNotice() {
  return (
    <section className={card} aria-labelledby="system-unavailable" data-testid="system-unavailable">
      <h2 id="system-unavailable" className="text-lg font-semibold text-slate-900">Only in the HANNAH desktop app on HANNAH OS</h2>
      <p className="mt-2 max-w-2xl text-[15px] leading-6 text-slate-600">
        This screen controls the computer it runs on, through HANNAH OS's own services: it asks the operating system, shows you a plan,
        and changes nothing until you approve it (with your administrator password when the system needs one). Here — on the website,
        macOS, Windows or Android — there's no HANNAH OS to ask, so there is nothing to show.
      </p>
      <a href={pathForLandingTab("os", base)} className={`${button} mt-4`}>About HANNAH OS</a>
    </section>
  );
}

function ServiceDownNotice({ onRetry }: { onRetry: () => void }) {
  return (
    <section className={card} aria-labelledby="system-down" data-testid="system-service-down">
      <h2 id="system-down" className="text-lg font-semibold text-slate-900">HANNAH OS's Intelligence Service isn't running for you</h2>
      <p className="mt-2 max-w-2xl text-[15px] leading-6 text-slate-600">This is HANNAH OS, but the per-user Intelligence Service hasn't opened its socket yet. It starts with your desktop session; if you just signed in, give it a moment.</p>
      <button type="button" className={`${button} mt-4`} onClick={onRetry}>Check again</button>
    </section>
  );
}

// ---------- values the service measured or found ----------

const MAX_ROWS = 25;

/** Anything the service returned, readable: lists of records as tables, records as label/value pairs. */
export function ValueView({ value, label, depth = 0 }: { value: unknown; label?: string; depth?: number }) {
  if (value === null || value === undefined) return <span className="text-slate-500">not measurable</span>;
  if (typeof value !== "object") return <span className="whitespace-pre-wrap break-words">{formatValue(label ?? "", value)}</span>;
  if (Array.isArray(value)) {
    if (!value.length) return <span className="text-slate-500">none</span>;
    const rows = value.filter((item) => item && typeof item === "object" && !Array.isArray(item)) as Array<Record<string, unknown>>;
    if (rows.length === value.length) {
      const columns = [...new Set(rows.slice(0, MAX_ROWS).flatMap((row) => Object.keys(row)))].slice(0, 7);
      return (
        <div className="max-w-full overflow-x-auto">
          <table className="min-w-full text-left text-[13px]">
            {label && <caption className="sr-only">{humanize(label)}</caption>}
            <thead><tr>{columns.map((column) => <th key={column} scope="col" className="whitespace-nowrap border-b border-slate-200 px-2 py-1 font-medium text-slate-600">{humanize(column)}</th>)}</tr></thead>
            <tbody>
              {rows.slice(0, MAX_ROWS).map((row, index) => (
                <tr key={index} className="border-b border-slate-100 last:border-0">
                  {columns.map((column) => <td key={column} className="px-2 py-1 align-top text-slate-800">{typeof row[column] === "object" && row[column] !== null ? JSON.stringify(row[column]).slice(0, 120) : formatValue(column, row[column])}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
          {rows.length > MAX_ROWS && <p className="mt-1 text-xs text-slate-500">and {rows.length - MAX_ROWS} more</p>}
        </div>
      );
    }
    return <ul className="list-disc space-y-0.5 pl-5">{value.slice(0, MAX_ROWS).map((item, index) => <li key={index}><ValueView value={item} depth={depth + 1} /></li>)}</ul>;
  }
  const entries = Object.entries(value as Record<string, unknown>);
  if (!entries.length) return <span className="text-slate-500">nothing reported</span>;
  if (depth >= 2) return <code className="break-all text-xs">{JSON.stringify(value).slice(0, 300)}</code>;
  // Under a temperatures heading, bare numbers are degrees Celsius (what the hardware layer reports).
  const unit = (key: string) => (/temp|thermal/i.test(label ?? "") ? "celsius" : key);
  return (
    <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-3 gap-y-1 text-[13px]">
      {entries.slice(0, 30).map(([key, item]) => (
        <div key={key} className="contents">
          <dt className="text-slate-500">{humanize(key)}</dt>
          <dd className="min-w-0 text-slate-800">{item !== null && typeof item === "object" ? <ValueView value={item} label={key} depth={depth + 1} /> : formatValue(typeof item === "number" ? unit(key) : key, item)}</dd>
        </div>
      ))}
    </dl>
  );
}

// ---------- the plan ----------

export type AskPhase = "idle" | "asking" | "planned" | "approving" | "finished" | "cancelled";

function RiskChip({ risk }: { risk: string }) {
  return <span className={`inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-semibold ${riskTone(risk)}`} title={riskMeaning(risk)}>{riskLabel(risk)}</span>;
}

function OutcomeLine({ step }: { step: PlanStep }) {
  const outcome = stepOutcome(step);
  if (outcome.kind === "pending" || outcome.kind === "handed-off") return null;
  const Icon = outcome.kind === "verified" ? CircleCheck : outcome.kind === "failed" || outcome.kind === "unverified" ? CircleX : outcome.kind === "running" ? LoaderCircle : Clock;
  const tone = outcome.kind === "verified" ? "text-emerald-700" : outcome.kind === "failed" ? "text-rose-700" : outcome.kind === "unverified" ? "text-amber-800" : "text-slate-600";
  return (
    <p className={`mt-2 flex items-start gap-1.5 text-sm font-medium ${tone}`} data-testid="step-outcome" data-outcome={outcome.kind}>
      <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${outcome.kind === "running" ? "animate-spin" : ""}`} aria-hidden="true" />
      <span>{outcome.label}{outcome.detail ? `: ${outcome.detail}` : ""}</span>
    </p>
  );
}

/** Where a package comes from and what it may do: shown on install and remove steps before anyone approves them. */
export function PackageDetails({ pkg }: { pkg: StepPackage }) {
  const Icon = pkg.verified === true ? ShieldCheck : pkg.verified === false ? ShieldAlert : ShieldQuestion;
  const tone = pkg.verified === true ? "text-emerald-800" : pkg.verified === false ? "text-rose-800" : "text-slate-700";
  const where = pkg.origin || pkg.originUrl;
  return (
    <div className="mt-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm" data-testid="step-package" data-verified={String(pkg.verified)}>
      <p className={`flex items-start gap-1.5 font-medium ${tone}`}>
        <Icon className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
        <span>
          Source: {pkg.source}{where ? ` · ${where}` : ""}
          {pkg.verified === true ? " (verified)" : pkg.verified === false ? " (not a verified source)" : " (couldn't be checked)"}
        </span>
      </p>
      {pkg.originUrl && pkg.originUrl !== where && <p className="mt-0.5 break-all font-mono text-xs text-slate-500">{pkg.originUrl}</p>}
      {pkg.sourceProblem && <p className="mt-1 text-rose-800">{pkg.sourceProblem}</p>}
      {pkg.unavailable && <p className="mt-1 text-slate-600">{pkg.unavailable}</p>}
      {(pkg.version || pkg.license || pkg.publisher) && (
        <p className="mt-1 text-xs text-slate-600">{[pkg.version && `version ${pkg.version}`, pkg.license && `licence ${pkg.license}`, pkg.publisher && `publisher ${pkg.publisher}`].filter(Boolean).join(" · ")}</p>
      )}
      {pkg.permissions && (
        <div className="mt-2">
          <p className="font-medium text-slate-800">Permissions{pkg.broadPermissions ? <span className="ml-2 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-xs font-semibold text-amber-900">reaches outside its sandbox</span> : null}</p>
          {pkg.permissions.length ? (
            <ul className="mt-1 list-disc space-y-0.5 pl-5 text-slate-700" data-testid="step-permissions">{pkg.permissions.map((item) => <li key={item}>{item}</li>)}</ul>
          ) : <p className="mt-1 text-slate-600">None beyond its own sandbox.</p>}
        </div>
      )}
      {!pkg.permissions && pkg.permissionsNote && <p className="mt-1 text-slate-700">{pkg.permissionsNote}</p>}
    </div>
  );
}

function StepItem({ step, index, onOpenRobots }: { step: PlanStep; index: number; onOpenRobots?: () => void }) {
  const handed = isHandedToRobots(step);
  const params = Object.entries(step.params);
  return (
    <li className="rounded-xl border border-slate-200 bg-white p-3 sm:p-4" data-testid="plan-step" data-risk={step.risk}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-slate-100 font-mono text-xs font-semibold text-slate-700" aria-hidden="true">{index + 1}</span>
        <h4 className="min-w-0 break-all font-mono text-sm font-semibold text-slate-900"><span className="sr-only">Step {index + 1}: </span>{step.action}</h4>
        <RiskChip risk={step.risk} />
        {handed && <span className="inline-flex items-center gap-1 rounded-full border border-slate-300 bg-white px-2 py-0.5 text-xs font-semibold text-slate-800"><Bot className="h-3.5 w-3.5" aria-hidden="true" />Handed to Robots</span>}
      </div>
      {step.why && <p className="mt-2 text-sm text-slate-700">{step.why}</p>}
      <p className="mt-1 text-xs text-slate-500">{riskMeaning(step.risk)}</p>
      {params.length > 0 && (
        <dl className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
          {params.map(([key, value]) => <div key={key} className="flex gap-1"><dt className="text-slate-500">{humanize(key)}:</dt><dd className="break-all font-mono text-slate-800">{Array.isArray(value) && value.every((item) => typeof item !== "object") ? value.join(", ") : typeof value === "object" ? JSON.stringify(value) : String(value)}</dd></div>)}
        </dl>
      )}
      {step.package && <PackageDetails pkg={step.package} />}
      {step.decision?.reason && !handed && <p className="mt-2 text-sm text-slate-600"><span className="font-medium text-slate-700">Rule: </span>{step.decision.reason}</p>}
      {needsPassword(step) && (
        <p className="mt-2 flex items-start gap-1.5 text-sm text-amber-900" data-testid="needs-password"><KeyRound className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />Needs your administrator password. The system asks for it in its own dialog when this step runs; HANNAH never sees it.</p>
      )}
      {handed && (
        <div className="mt-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm text-slate-700" data-testid="handed-to-robots">
          <p>HANNAH OS never moves a robot or machine. This step is for the Robots screen, where the robot's own safety chain checks it and you approve it there.</p>
          <a href={pathForScreen("robotics", base)} onClick={(event) => inApp(event, onOpenRobots)} className={`${button} mt-2`}><Bot className="h-4 w-4" aria-hidden="true" />Open Robots</a>
        </div>
      )}
      <OutcomeLine step={step} />
      {step.result !== null && step.result !== undefined && !handed && (
        <details className="mt-2 text-sm">
          <summary className="cursor-pointer text-slate-600">What it returned</summary>
          <div className="mt-2"><ValueView value={step.result} label={step.action} /></div>
        </details>
      )}
    </li>
  );
}

type PlanViewProps = {
  plan: Plan;
  phase: AskPhase;
  onApprove?: () => void;
  onCancel?: () => void;
  onOpenRobots?: () => void;
};

export function PlanView({ plan, phase, onApprove, onCancel, onOpenRobots }: PlanViewProps) {
  const description = describePlan(plan);
  const finished = phase === "finished" || description.finished;
  const source = plan.source.startsWith("model:") ? `Planned with ${plan.source.slice(6)}` : plan.source === "app" ? "Asked for on the Apps screen" : "Planned by HANNAH OS's rules";
  return (
    <section className={card} aria-labelledby="plan-heading" data-testid="plan" data-plan-hash={plan.hash}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 id="plan-heading" className="text-lg font-semibold text-slate-900">{finished ? "What HANNAH did" : "What HANNAH proposes"}</h3>
          <p className="mt-1 text-sm text-slate-600">{description.summary}</p>
        </div>
        <p className="text-xs text-slate-500">{source} · plan <span className="font-mono">{plan.hash.slice(0, 12)}</span></p>
      </div>

      <div className="mt-4 space-y-4">
        <div>
          <h4 className="text-sm font-semibold text-slate-800">Understood</h4>
          <p className="mt-1 text-[15px] text-slate-800" data-testid="plan-understood">{plan.understood || plan.request}</p>
        </div>
        {plan.capabilities.length > 0 && (
          <div>
            <h4 className="text-sm font-semibold text-slate-800">Capabilities it needs</h4>
            <ul className="mt-1 flex flex-wrap gap-1.5">{plan.capabilities.map((item) => <li key={item} className="rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 text-xs text-slate-700">{item}</li>)}</ul>
          </div>
        )}
        {plan.inspected.length > 0 && (
          <div>
            <h4 className="text-sm font-semibold text-slate-800">What HANNAH looked at</h4>
            <ul className="mt-2 space-y-3">
              {plan.inspected.map((item, index) => (
                <li key={`${item.action}-${index}`} className="rounded-xl border border-slate-200 bg-slate-50/60 p-3" data-testid="plan-inspected">
                  <p className="mb-2 font-mono text-xs font-semibold text-slate-700">{item.action}</p>
                  <ValueView value={item.result} label={item.action} />
                </li>
              ))}
            </ul>
          </div>
        )}
        {plan.notes.length > 0 && <ul className="list-disc space-y-1 pl-5 text-sm text-slate-600">{plan.notes.map((note) => <li key={note}>{note}</li>)}</ul>}
        {plan.steps.length > 0 && (
          <div>
            <h4 className="text-sm font-semibold text-slate-800">Steps</h4>
            <ol className="mt-2 space-y-2">{plan.steps.map((step, index) => <StepItem key={`${step.action}-${index}`} step={step} index={index} onOpenRobots={onOpenRobots} />)}</ol>
          </div>
        )}
      </div>

      {phase === "approving" && (
        <div className="mt-4" role="status" aria-live="polite" data-testid="plan-waiting">
          {description.passwordSteps > 0 ? (
            <Notice tone="amber">
              <p className="flex items-center gap-2 font-semibold"><KeyRound className="h-4 w-4" aria-hidden="true" />Waiting for your password in the system dialog</p>
              <p className="mt-1">The operating system asks you to confirm it's you. Type your password there; this screen carries on when you answer, or stops if you cancel the dialog.</p>
            </Notice>
          ) : (
            <Notice tone="sky"><p className="flex items-center gap-2"><LoaderCircle className="h-4 w-4 animate-spin" aria-hidden="true" />Running the approved steps and checking each one…</p></Notice>
          )}
        </div>
      )}
      {phase === "cancelled" && <div className="mt-4"><Notice role="status">Cancelled. Nothing was changed.</Notice></div>}
      {finished && (
        <div className="mt-4 space-y-2" data-testid="plan-report">
          <h4 className="text-sm font-semibold text-slate-800">Report</h4>
          <Notice tone={plan.status === "failed" ? "rose" : plan.status === "done" ? "emerald" : "slate"} role="status">
            <p className="whitespace-pre-wrap">{plan.report || (plan.status === "done" ? "Every approved step ran and was checked." : `The plan ended ${plan.status}.`)}</p>
          </Notice>
        </div>
      )}
      {phase === "planned" && !finished && (
        <div className="mt-4 flex flex-wrap items-center gap-2">
          {description.runnable > 0 && (
            <button type="button" className={primary} onClick={onApprove} data-testid="plan-approve">
              {description.passwordSteps > 0 ? <KeyRound className="h-4 w-4" aria-hidden="true" /> : <CircleCheck className="h-4 w-4" aria-hidden="true" />}
              Approve and run
            </button>
          )}
          <button type="button" className={button} onClick={onCancel} data-testid="plan-cancel">Cancel</button>
          {description.passwordSteps > 0 && <p className="text-xs text-slate-500">The system will ask for your administrator password.</p>}
        </div>
      )}
    </section>
  );
}

// ---------- panels ----------

export function useLoad<T>(load: () => Promise<T>) {
  const [state, setState] = useState<{ loading: boolean; data?: T; error?: string }>({ loading: true });
  const run = useCallback(async () => {
    setState((current) => ({ ...current, loading: true, error: undefined }));
    try {
      setState({ loading: false, data: await load() });
    } catch (error) {
      setState({ loading: false, error: errorText(error) });
    }
  }, [load]);
  useEffect(() => { void run(); }, [run]);
  return { ...state, reload: run };
}

export function Loading({ what }: { what: string }) {
  return <p className="flex items-center gap-2 text-sm text-slate-500" role="status"><LoaderCircle className="h-4 w-4 animate-spin" aria-hidden="true" />Asking HANNAH OS for {what}…</p>;
}

export function LoadError({ text, onRetry }: { text: string; onRetry: () => void }) {
  return (
    <div className="space-y-2" role="alert">
      <Notice tone="rose">{text}</Notice>
      <button type="button" className={button} onClick={onRetry}>Try again</button>
    </div>
  );
}

function AskPanel({ focusSignal, prefill = "", onOpenRobots }: { focusSignal: number; prefill?: string; onOpenRobots?: () => void }) {
  const [text, setText] = useState("");
  const [phase, setPhase] = useState<AskPhase>("idle");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [error, setError] = useState("");
  const box = useRef<HTMLTextAreaElement>(null);
  const boxId = useId();

  // A request handed over by a link fills the box; the person still reads it and presses Ask.
  useEffect(() => { if (prefill) setText(prefill); }, [prefill, focusSignal]);
  useEffect(() => { if (focusSignal > 0) box.current?.focus(); }, [focusSignal]);

  const ask = async (request: string) => {
    const value = request.trim();
    if (!value || phase === "asking" || phase === "approving") return;
    setText(value);
    setError("");
    setPlan(null);
    setPhase("asking");
    try {
      const next = await HannahOS.ask(value);
      setPlan(next);
      setPhase(["done", "failed", "cancelled"].includes(next.status) ? "finished" : "planned");
    } catch (reason) {
      setError(errorText(reason));
      setPhase("idle");
    }
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    void ask(text);
  };
  const approve = async () => {
    if (!plan) return;
    setError("");
    setPhase("approving");
    try {
      setPlan(await HannahOS.approve(plan));
      setPhase("finished");
    } catch (reason) {
      setError(errorText(reason));
      setPhase("planned");
    }
  };
  const cancel = async () => {
    if (!plan) return;
    setPhase("cancelled");
    try {
      await HannahOS.cancel(plan);
    } catch {
      // A plan that wasn't approved never runs; the service drops it on its own.
    }
  };

  return (
    <div className="space-y-4">
      <form className={card} onSubmit={submit} aria-label="Ask HANNAH OS">
        <label htmlFor={boxId} className="text-base font-semibold text-slate-900">Ask HANNAH to do something on this computer</label>
        <p className="mt-1 text-sm text-slate-600">HANNAH looks first, then shows you a plan. Nothing changes until you approve it.</p>
        <textarea
          id={boxId}
          ref={box}
          data-testid="system-ask"
          className={`${input} mt-3 min-h-[5rem] resize-y`}
          value={text}
          maxLength={4000}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => { if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) { event.preventDefault(); void ask(text); } }}
          placeholder="For example: is my computer overheating?"
        />
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <button type="submit" className={primary} disabled={!text.trim() || phase === "asking" || phase === "approving"}>
            {phase === "asking" ? <LoaderCircle className="h-4 w-4 animate-spin" aria-hidden="true" /> : <Sparkles className="h-4 w-4" aria-hidden="true" />}
            {phase === "asking" ? "Making a plan…" : "Make a plan"}
          </button>
        </div>
        <div className="mt-4">
          <p className="text-xs font-medium uppercase tracking-wide text-slate-500" id={`${boxId}-examples`}>Examples</p>
          <ul className="mt-2 flex flex-wrap gap-1.5" aria-labelledby={`${boxId}-examples`}>
            {SYSTEM_EXAMPLES.map((example) => (
              <li key={example}>
                <button type="button" className="rounded-full border border-slate-200 bg-slate-50 px-3 py-1 text-[13px] text-slate-700 hover:border-slate-300 hover:bg-white disabled:opacity-50" disabled={phase === "asking" || phase === "approving"} onClick={() => void ask(example)}>{example}</button>
              </li>
            ))}
          </ul>
        </div>
      </form>
      {error && <div role="alert"><Notice tone="rose">{error}</Notice></div>}
      {phase === "asking" && <Loading what="a plan" />}
      {plan && <PlanView plan={plan} phase={phase} onApprove={() => void approve()} onCancel={() => void cancel()} onOpenRobots={onOpenRobots} />}
    </div>
  );
}

const TILES: Array<{ key: string; label: string; Icon: typeof Cpu }> = [
  { key: "cpu", label: "CPU", Icon: Cpu },
  { key: "memory", label: "Memory", Icon: MemoryStick },
  { key: "storage", label: "Storage", Icon: HardDrive },
  { key: "temperature", label: "Temperature", Icon: Thermometer },
  { key: "battery", label: "Battery", Icon: BatteryMedium },
  { key: "network", label: "Network", Icon: Wifi },
];

/** A metric the service couldn't measure: null, or an object saying so. */
export function notMeasurable(value: unknown): string | null {
  if (value === null || value === undefined) return "";
  if (typeof value === "object" && !Array.isArray(value)) {
    const raw = value as Record<string, unknown>;
    if (raw.measurable === false || raw.available === false || raw.measured === false) return typeof raw.reason === "string" ? raw.reason : "";
  }
  return null;
}

function OverviewPanel() {
  const { loading, data, error, reload } = useLoad(HannahOS.summary);
  if (error) return <LoadError text={error} onRetry={() => void reload()} />;
  if (!data) return <Loading what="this computer's state" />;
  return (
    <div className="space-y-3">
      <div className="flex justify-end"><button type="button" className={button} onClick={() => void reload()} disabled={loading}>{loading ? "Measuring…" : "Measure again"}</button></div>
      <ul className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {TILES.map(({ key, label, Icon }) => {
          const value = data[key];
          const missing = notMeasurable(value);
          return (
            <li key={key} className={card} data-testid={`tile-${key}`}>
              <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-900"><Icon className="h-4 w-4 text-slate-500" aria-hidden="true" />{label}</h3>
              <div className="mt-2 text-sm">
                {missing !== null ? <p className="text-slate-500">Not measurable{missing ? `: ${missing}` : ""}</p> : <ValueView value={value} label={key} depth={1} />}
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

const BUS_LABEL: Record<string, string> = { usb: "USB", serial: "Serial", i2c: "I²C", spi: "SPI", gpio: "GPIO", can: "CAN", network: "Network", bluetooth: "Bluetooth", pci: "PCI", other: "Other" };
const asList = (value: unknown) => (Array.isArray(value) ? value.map((item) => (typeof item === "object" ? JSON.stringify(item) : String(item))) : typeof value === "string" && value ? [value] : []);

function DevicesPanel() {
  const { data, error, reload } = useLoad(HannahOS.devices);
  if (error) return <LoadError text={error} onRetry={() => void reload()} />;
  if (data === undefined) return <Loading what="the hardware it found" />;
  const devices = listFrom(data, "devices", "items");
  if (!devices.length) return <Notice>HANNAH OS found no devices through its hardware layer.</Notice>;
  return (
    <div className="space-y-4">
      {groupBy(devices, "bus", "kind").map(([bus, items]) => (
        <section key={bus} aria-labelledby={`bus-${bus}`} className={card}>
          <h3 id={`bus-${bus}`} className="flex items-center gap-2 text-base font-semibold text-slate-900"><Usb className="h-4 w-4 text-slate-500" aria-hidden="true" />{BUS_LABEL[bus.toLowerCase()] ?? bus} <span className="text-sm font-normal text-slate-500">({items.length})</span></h3>
          <ul className="mt-3 divide-y divide-slate-100">
            {items.map((device, index) => {
              const name = [device.name, device.label, device.product, device.model, device.id, device.path].find((item) => typeof item === "string" && item) as string | undefined;
              const capabilities = asList(device.capabilities);
              const permissions = asList(device.permissions ?? device.access);
              const limits = asList(device.limitations ?? device.limits);
              return (
                <li key={`${name}-${index}`} className="py-2.5" data-testid="device">
                  <p className="font-medium text-slate-900">{name ?? "Unnamed device"}</p>
                  {typeof device.path === "string" && device.path !== name && <p className="font-mono text-xs text-slate-500">{device.path}</p>}
                  {capabilities.length > 0 && <ul className="mt-1.5 flex flex-wrap gap-1" aria-label="Capabilities">{capabilities.map((item) => <li key={item} className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-700">{item}</li>)}</ul>}
                  {permissions.length > 0 && <p className="mt-1 text-xs text-slate-600"><span className="font-medium">Permissions:</span> {permissions.join(", ")}</p>}
                  {limits.length > 0 && <p className="mt-1 text-xs text-amber-900"><span className="font-medium">Limits:</span> {limits.join("; ")}</p>}
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </div>
  );
}

function AISettingsPanel() {
  const hello = useLoad<Hello>(HannahOS.hello);
  const models = useLoad(HannahOS.recommend);
  const list = models.data === undefined ? [] : listFrom(models.data, "models", "recommendations");
  return (
    <div className="space-y-4">
      <section className={card} aria-labelledby="system-ai">
        <h3 id="system-ai" className="flex items-center gap-2 text-base font-semibold text-slate-900"><Brain className="h-4 w-4 text-slate-500" aria-hidden="true" />The model HANNAH OS uses</h3>
        {hello.error ? <div className="mt-2"><LoadError text={hello.error} onRetry={() => void hello.reload()} /></div> : !hello.data ? <div className="mt-2"><Loading what="its model settings" /></div> : (
          <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm" data-testid="system-hello">
            <dt className="text-slate-500">Privacy mode</dt><dd className="font-medium capitalize text-slate-900">{hello.data.privacy ?? "not reported"}</dd>
            <dt className="text-slate-500">Model</dt><dd className="break-all text-slate-900">{hello.data.model ?? "none configured"}</dd>
            <dt className="text-slate-500">Reachable</dt><dd className={hello.data.modelReachable ? "text-emerald-700" : hello.data.modelReachable === false ? "text-rose-700" : "text-slate-600"}>{hello.data.modelReachable === null ? "not reported" : hello.data.modelReachable ? "yes" : "no — plans come from HANNAH OS's rules until it is"}</dd>
            <dt className="text-slate-500">Protocol</dt><dd className="text-slate-900">{hello.data.protocolVersion ?? "not reported"}</dd>
          </dl>
        )}
        <p className="mt-3 text-xs text-slate-500">Change the privacy mode and model with HANNAH OS's own settings; this screen only shows them.</p>
      </section>
      <section className={card} aria-labelledby="system-models">
        <h3 id="system-models" className="text-base font-semibold text-slate-900">Models that fit this computer</h3>
        {models.error ? <div className="mt-2"><LoadError text={models.error} onRetry={() => void models.reload()} /></div> : models.data === undefined ? <div className="mt-2"><Loading what="model recommendations" /></div> : !list.length ? <p className="mt-2 text-sm text-slate-500">HANNAH OS has no recommendation for this computer.</p> : (
          <ul className="mt-2 divide-y divide-slate-100">
            {list.map((model, index) => (
              <li key={`${String(model.id ?? model.name)}-${index}`} className="py-2 text-sm">
                <p className="font-medium text-slate-900">{String(model.name ?? model.id ?? model.model ?? "Model")}{model.fits === false ? <span className="ml-2 text-xs font-normal text-amber-800">doesn't fit now</span> : null}</p>
                {(model.reason || model.why) ? <p className="text-slate-600">{String(model.reason ?? model.why)}</p> : null}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function MemoryPanel() {
  const { data, error, reload } = useLoad(HannahOS.memories);
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const [problem, setProblem] = useState("");
  const noteId = useId();
  const memories = data === undefined ? [] : listFrom(data, "memories", "items");
  const forget = async (id: string | number) => {
    setBusy(String(id)); setProblem("");
    try { await HannahOS.forget(id); await reload(); } catch (reason) { setProblem(errorText(reason)); } finally { setBusy(""); }
  };
  const remember = async (event: FormEvent) => {
    event.preventDefault();
    if (!note.trim()) return;
    setBusy("remember"); setProblem("");
    try { await HannahOS.remember(note); setNote(""); await reload(); } catch (reason) { setProblem(errorText(reason)); } finally { setBusy(""); }
  };
  const exportAll = async () => {
    setBusy("export"); setProblem("");
    try {
      const everything = await HannahOS.exportMemory();
      const url = URL.createObjectURL(new Blob([JSON.stringify(everything, null, 2)], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = `hannah-os-memory-${new Date().toISOString().slice(0, 10)}.json`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (reason) { setProblem(errorText(reason)); } finally { setBusy(""); }
  };
  return (
    <div className="space-y-4">
      <section className={card} aria-labelledby="system-memory">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 id="system-memory" className="text-base font-semibold text-slate-900">What HANNAH OS remembers for you</h3>
          <button type="button" className={button} onClick={() => void exportAll()} disabled={busy === "export"}><Download className="h-4 w-4" aria-hidden="true" />Export everything</button>
        </div>
        <p className="mt-1 text-sm text-slate-600">Kept on this computer for your user only. Forget removes one memory for good.</p>
        <form className="mt-3 flex flex-col gap-2 sm:flex-row" onSubmit={(event) => void remember(event)}>
          <label htmlFor={noteId} className="sr-only">Something for HANNAH OS to remember</label>
          <input id={noteId} className={input} value={note} maxLength={4000} onChange={(event) => setNote(event.target.value)} placeholder="Something for HANNAH OS to remember" />
          <button type="submit" className={primary} disabled={!note.trim() || busy === "remember"}>Remember</button>
        </form>
        {problem && <div className="mt-3" role="alert"><Notice tone="rose">{problem}</Notice></div>}
        <div className="mt-3">
          {error ? <LoadError text={error} onRetry={() => void reload()} /> : data === undefined ? <Loading what="your memories" /> : !memories.length ? <p className="text-sm text-slate-500">Nothing is stored.</p> : (
            <ul className="divide-y divide-slate-100">
              {memories.map((memory, index) => {
                const id = (typeof memory.id === "string" || typeof memory.id === "number") ? memory.id : null;
                const text = String(memory.text ?? memory.content ?? "");
                return (
                  <li key={id ?? index} className="flex items-start justify-between gap-3 py-2" data-testid="memory">
                    <div className="min-w-0">
                      <p className="break-words text-sm text-slate-900">{text}</p>
                      <p className="text-xs text-slate-500">{[memory.kind, memory.workspace].filter((item) => typeof item === "string" && item).join(" · ")}</p>
                    </div>
                    {id !== null && <button type="button" className={button} onClick={() => void forget(id)} disabled={busy === String(id)} aria-label={`Forget: ${text.slice(0, 80)}`}><Trash2 className="h-4 w-4" aria-hidden="true" />Forget</button>}
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </section>
    </div>
  );
}

// ---------- the screen ----------

const TABS = [
  { id: "ask", label: "Ask", Icon: Sparkles },
  { id: "overview", label: "Overview", Icon: Monitor },
  { id: "devices", label: "Devices", Icon: Usb },
  { id: "apps", label: "Apps", Icon: AppWindow },
  { id: "ai", label: "AI settings", Icon: Cpu },
  { id: "memory", label: "Memory", Icon: Brain },
] as const;
type Tab = (typeof TABS)[number]["id"];

/** The deep link hannah://ask (Super+Space on HANNAH OS) opens /system?ask=1, with ?q= when the file manager sends a request to fill in. */
function takeAskRequest(): { question: string } | null {
  if (typeof window === "undefined") return null;
  const params = new URLSearchParams(window.location.search);
  if (!params.has("ask")) return null;
  const question = (params.get("q") ?? "").slice(0, 2000);
  params.delete("ask");
  params.delete("q");
  const query = params.toString();
  window.history.replaceState(window.history.state, "", `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`);
  return { question };
}

type Availability = "checking" | "yes" | "service-down" | "no";

export default function SystemPage({ onOpenRobots }: { onOpenRobots?: () => void }) {
  const [availability, setAvailability] = useState<Availability>(() => (hasHannahOSBridge() ? "checking" : "no"));
  const [tab, setTab] = useState<Tab>("ask");
  const [focusSignal, setFocusSignal] = useState(0);
  const [prefill, setPrefill] = useState("");
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);

  const check = useCallback(async () => {
    if (!hasHannahOSBridge()) { setAvailability("no"); return; }
    setAvailability("checking");
    setAvailability((await HannahOS.available()) ? "yes" : "service-down");
  }, []);
  useEffect(() => { void check(); }, [check]);

  useEffect(() => {
    const onLocation = () => {
      const request = takeAskRequest();
      if (!request) return;
      setTab("ask");
      if (request.question) setPrefill(request.question);
      setFocusSignal((value) => value + 1);
    };
    onLocation();
    window.addEventListener("popstate", onLocation);
    return () => window.removeEventListener("popstate", onLocation);
  }, []);

  const onTabKey = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const last = TABS.length - 1;
    const next = event.key === "ArrowRight" ? (index === last ? 0 : index + 1) : event.key === "ArrowLeft" ? (index === 0 ? last : index - 1) : event.key === "Home" ? 0 : event.key === "End" ? last : -1;
    if (next < 0) return;
    event.preventDefault();
    setTab(TABS[next].id);
    tabRefs.current[next]?.focus();
  };

  return (
    <div className="mx-auto max-w-6xl space-y-5 p-4 sm:p-6">
      <header className="max-w-2xl">
        <h1 className="flex items-center gap-2.5 text-2xl font-semibold tracking-tight text-slate-900"><span className="flex h-9 w-9 items-center justify-center rounded-xl bg-slate-900 text-white"><Monitor className="h-5 w-5" aria-hidden="true" /></span>This computer</h1>
        <p className="mt-2 text-[15px] leading-6 text-slate-600">Ask HANNAH OS to look at or change this computer. It shows what it understood, what it checked and each step's risk; you approve, the system asks for your password when a step needs one, and every step is checked afterwards.</p>
      </header>

      {availability === "no" && <UnavailableNotice />}
      {availability === "checking" && <Notice role="status">Looking for HANNAH OS on this computer…</Notice>}
      {availability === "service-down" && <ServiceDownNotice onRetry={() => void check()} />}
      {availability === "yes" && (
        <>
          <div role="tablist" aria-label="This computer" className="flex flex-wrap gap-1 rounded-2xl border border-slate-200 bg-white/70 p-1" data-testid="system-tabs">
            {TABS.map((item, index) => (
              <button
                key={item.id}
                ref={(element) => { tabRefs.current[index] = element; }}
                id={`system-tab-${item.id}`}
                type="button"
                role="tab"
                aria-selected={tab === item.id}
                aria-controls={`system-panel-${item.id}`}
                tabIndex={tab === item.id ? 0 : -1}
                onClick={() => setTab(item.id)}
                onKeyDown={(event) => onTabKey(event, index)}
                className={`inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-sm font-medium transition ${tab === item.id ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-slate-100"}`}
              >
                <item.Icon className="h-4 w-4" aria-hidden="true" />{item.label}
              </button>
            ))}
          </div>
          <div role="tabpanel" id={`system-panel-${tab}`} aria-labelledby={`system-tab-${tab}`} tabIndex={-1}>
            {tab === "ask" && <PanelBoundary name="Ask"><AskPanel focusSignal={focusSignal} prefill={prefill} onOpenRobots={onOpenRobots} /></PanelBoundary>}
            {tab === "overview" && <PanelBoundary name="Overview"><OverviewPanel /></PanelBoundary>}
            {tab === "devices" && <PanelBoundary name="Devices"><DevicesPanel /></PanelBoundary>}
            {tab === "apps" && <PanelBoundary name="Apps"><AppManager onOpenRobots={onOpenRobots} /></PanelBoundary>}
            {tab === "ai" && <PanelBoundary name="AI settings"><AISettingsPanel /></PanelBoundary>}
            {tab === "memory" && <PanelBoundary name="Memory"><MemoryPanel /></PanelBoundary>}
          </div>
        </>
      )}
    </div>
  );
}
