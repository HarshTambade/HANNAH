/**
 * HANNAH OS first run, in the desktop app: privacy, AI providers, a local
 * model, voice and the companion, then the desktop. GNOME's own setup has
 * already done language, network and the computer account.
 *
 * Shown once, only when the HANNAH OS bridge is there and the Intelligence
 * Service answers (HannahOS.available()). Every step can be skipped, and the
 * whole thing can be skipped. Settings → HANNAH OS setup runs it again.
 *
 * Mount it once near the app's root: <HannahOSFirstRun onCharacterChoice={…} />.
 * Until something mounts it, Settings → HANNAH OS setup says "Not in this
 * build" (services/firstRun isFirstRunMounted), so nothing promises a setup
 * that can't open.
 */
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { ArrowLeft, ArrowRight, Check, LoaderCircle, Sparkles } from "lucide-react";
import AccountPanel from "../AccountPanel";
import VoiceSettingsPanel from "../VoiceSettingsPanel";
import { OSPrivacyLine, useOSPrivacy } from "../settings/PrivacySection";
import { openInApp } from "../settings/navigation";
import { pathForScreen } from "../../routes";
import { setSessionGroqKey } from "../../services/api";
import { formatValue, HannahOS, hasHannahOSBridge } from "../../services/HannahOS";
import { ROUTING_MODES, saveRoutingPreferences } from "../../services/ModelRouting";
import {
  DONE_BY_GNOME, FIRST_RUN_STEPS, FIRST_RUN_TITLES, installModelRequest, isPrivacyMode, markFirstRunDone, nextStep, previousStep,
  PRIVACY_MODES, readModelAdvice, routingModeForPrivacy, saveStep, watchFirstRun, type FirstRunStep, type ModelAdvice, type PrivacyMode,
} from "../../services/firstRun";

const base = import.meta.env.BASE_URL;

/** What the companion step hands to the app (the lead wires it to the companion's preferences). */
export type CharacterChoice = { show: boolean };

export type HannahOSFirstRunProps = {
  /** The companion step's answer. Without it the step says the companion isn't in this build. */
  onCharacterChoice?: (choice: CharacterChoice) => void;
  /** After "Go to desktop" (or skipping setup). */
  onFinish?: () => void;
  /** A Groq key typed while signing in, for this tab (as Settings → Account does). */
  onGroqKeyChange?: (key: string) => void;
};

function StepFrame({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section aria-labelledby="first-run-step" className="space-y-3">
      <h2 id="first-run-step" className="text-lg font-semibold text-slate-900">{title}</h2>
      {children}
    </section>
  );
}

function PrivacyStep({ onApplied }: { onApplied: (mode: PrivacyMode) => void }) {
  const os = useOSPrivacy(true);
  const [choice, setChoice] = useState<PrivacyMode | null>(null);
  const selected = choice ?? (isPrivacyMode(os.hello?.privacy) ? os.hello.privacy : null);
  return (
    <StepFrame title="Where may AI requests go?">
      <OSPrivacyLine onHannahOS state={os} />
      <div role="radiogroup" aria-label="Privacy mode" className="grid gap-2 sm:grid-cols-2">
        {PRIVACY_MODES.map((mode) => {
          const routing = ROUTING_MODES.find((item) => item.id === routingModeForPrivacy(mode.id));
          return (
            <label key={mode.id} className={`flex cursor-pointer items-start gap-2 rounded-xl border p-3 text-sm ${selected === mode.id ? "border-sky-400 bg-sky-50" : "border-slate-200 bg-white"}`}>
              <input type="radio" name="first-run-privacy" checked={selected === mode.id} onChange={() => setChoice(mode.id)} className="mt-1" />
              <span>
                <span className="block font-medium text-slate-900">{mode.label}</span>
                <span className="block text-xs text-slate-600">{mode.meaning}</span>
                <span className="mt-1 block text-xs text-slate-500">In this app: {routing?.label} routing for the Auto model.</span>
              </span>
            </label>
          );
        })}
      </div>
      <button type="button" disabled={!selected} onClick={() => { if (selected) { saveRoutingPreferences({ mode: routingModeForPrivacy(selected) }); onApplied(selected); } }} className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white disabled:opacity-40">
        <Check className="h-4 w-4" aria-hidden="true" /> Use this in the app
      </button>
    </StepFrame>
  );
}

function ModelStep({ onLeave }: { onLeave: (href: string) => void }) {
  const [state, setState] = useState<{ loading: boolean; advice?: ModelAdvice; error?: string }>({ loading: true });
  const load = useCallback(() => {
    setState({ loading: true });
    HannahOS.recommend()
      .then((raw) => setState({ loading: false, advice: readModelAdvice(raw) }))
      .catch((error: unknown) => setState({ loading: false, error: error instanceof Error ? error.message : "HANNAH OS didn't answer." }));
  }, []);
  useEffect(() => { load(); }, [load]);
  const askHref = (name: string) => `${pathForScreen("system", base)}?ask=1&q=${encodeURIComponent(installModelRequest(name))}`;
  return (
    <StepFrame title="A model on this computer">
      <p className="text-sm text-slate-600">HANNAH OS measured this computer and suggests models that fit while leaving room for everything else. Sizes are approximate. Nothing is downloaded here: “Ask HANNAH OS to set it up” opens a plan you read and approve first; setup picks up at this step the next time HANNAH starts.</p>
      {state.loading && <p className="flex items-center gap-2 text-sm text-slate-500" role="status"><LoaderCircle className="h-4 w-4 animate-spin" aria-hidden="true" /> Asking HANNAH OS…</p>}
      {state.error && (
        <div role="alert" className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">
          {state.error} <button type="button" className="ml-2 underline" onClick={load}>Try again</button>
        </div>
      )}
      {state.advice && (
        state.advice.suggestions.length === 0 ? <p className="text-sm text-slate-600">No local model fits this computer without squeezing it. Hosted providers (the previous step) or a HANNAH server you run still work.</p> : (
          <ul className="divide-y divide-slate-100 rounded-xl border border-slate-200 bg-white" aria-label="Suggested local models">
            {state.advice.suggestions.map((model) => (
              <li key={model.name} className="p-3 text-sm">
                <p className="font-medium text-slate-900">{model.name}{model.installed && <span className="ml-2 text-xs font-normal text-emerald-700">already downloaded</span>}</p>
                <p className="text-xs text-slate-500">
                  {model.approxMemoryBytes !== null && `approx ${formatValue("bytes", model.approxMemoryBytes)} of memory`}
                  {model.approxDownloadBytes !== null && !model.installed && ` · approx ${formatValue("bytes", model.approxDownloadBytes)} download`}
                  {model.runsOn && ` · runs on ${model.runsOn}`}
                </p>
                {model.reasons.length > 0 && <p className="mt-0.5 text-xs text-slate-600">{model.reasons.join("; ")}.</p>}
                {!model.installed && (
                  <a href={askHref(model.name)} onClick={(event) => { if (event.button !== 0 || event.metaKey || event.ctrlKey) return; event.preventDefault(); onLeave(askHref(model.name)); }} className="mt-1.5 inline-flex items-center gap-1 text-xs font-medium text-sky-700 underline">
                    <Sparkles className="h-3 w-3" aria-hidden="true" /> Ask HANNAH OS to set it up
                  </a>
                )}
              </li>
            ))}
          </ul>
        )
      )}
      {state.advice?.notes.map((note) => <p key={note} className="text-xs text-slate-500">{note}</p>)}
    </StepFrame>
  );
}

function CharacterStep({ onCharacterChoice, onChosen }: { onCharacterChoice?: (choice: CharacterChoice) => void; onChosen: () => void }) {
  if (!onCharacterChoice) {
    return (
      <StepFrame title="Your companion">
        <p className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-600" data-testid="character-unavailable"><span className="font-semibold">Unavailable:</span> the companion character is not in this build. Skip this step.</p>
      </StepFrame>
    );
  }
  const choose = (show: boolean) => { onCharacterChoice({ show }); onChosen(); };
  return (
    <StepFrame title="Your companion">
      <p className="text-sm text-slate-600">HANNAH can appear as a 3D companion on the dashboard and in her own window. You can change this later in Settings → Companion Character.</p>
      <div className="flex flex-wrap gap-2">
        <button type="button" onClick={() => choose(true)} className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white">Show the companion</button>
        <button type="button" onClick={() => choose(false)} className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800">Keep it hidden</button>
      </div>
    </StepFrame>
  );
}

export type FirstRunWizardProps = HannahOSFirstRunProps & {
  step: FirstRunStep;
  onStep: (step: FirstRunStep) => void;
  /** Close and remember setup as done. */
  onDone: () => void;
  /** Close for now, to open an address in the app; setup resumes at this step next time. */
  onLeave: (href: string) => void;
};

/** The dialog itself, driven by its parent: exported for tests and for previews. */
export function FirstRunWizard({ step, onStep, onDone, onLeave, onCharacterChoice, onGroqKeyChange }: FirstRunWizardProps) {
  const forward = () => { const next = nextStep(step); if (next) onStep(next); };
  const back = previousStep(step);
  const index = FIRST_RUN_STEPS.indexOf(step);
  return (
    <div className="fixed inset-0 z-[80] flex items-start justify-center overflow-y-auto bg-slate-900/40 p-4 sm:items-center" data-testid="hannah-os-first-run">
      <div role="dialog" aria-modal="true" aria-labelledby="first-run-title" className="w-full max-w-2xl rounded-2xl bg-white p-5 shadow-xl sm:p-6">
        <header>
          <h1 id="first-run-title" className="text-xl font-semibold tracking-tight text-slate-900">Set up HANNAH on this computer</h1>
          <p className="mt-1 text-xs text-slate-500">{DONE_BY_GNOME.join(", ")} were set up by GNOME's setup before you signed in, so they aren't asked again. Every step here can be skipped.</p>
          <ol className="mt-3 flex flex-wrap gap-1 text-xs" aria-label="Setup steps">
            {FIRST_RUN_STEPS.map((item, position) => (
              <li key={item} aria-current={item === step ? "step" : undefined} className={`rounded-full px-2 py-0.5 ${item === step ? "bg-slate-900 text-white" : position < index ? "bg-slate-200 text-slate-700" : "bg-slate-100 text-slate-500"}`}>{position + 1}. {FIRST_RUN_TITLES[item]}</li>
            ))}
          </ol>
        </header>

        <div className="mt-5">
          {step === "privacy" && <PrivacyStep onApplied={forward} />}
          {step === "providers" && (
            <StepFrame title="AI providers">
              <p className="text-sm text-slate-600">Sign in to keep provider keys (encrypted on your HANNAH server) and use them on every device. Without an account, add a Groq key later in Settings → Connection, or use only local models.</p>
              <AccountPanel onSignedOut={() => undefined} onTabGroqKey={(key) => { setSessionGroqKey(key); onGroqKeyChange?.(key); }} />
            </StepFrame>
          )}
          {step === "model" && <ModelStep onLeave={onLeave} />}
          {step === "voice" && (
            <StepFrame title="Voice">
              <VoiceSettingsPanel />
            </StepFrame>
          )}
          {step === "character" && <CharacterStep onCharacterChoice={onCharacterChoice} onChosen={forward} />}
          {step === "desktop" && (
            <StepFrame title="You're set">
              <p className="text-sm text-slate-600">Change any of this later in Settings; Settings → HANNAH OS setup runs these steps again. Press Super+Space anywhere to ask HANNAH OS for something.</p>
            </StepFrame>
          )}
        </div>

        <footer className="mt-6 flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-4">
          <div className="flex gap-2">
            {back && <button type="button" onClick={() => onStep(back)} className="inline-flex items-center gap-1 rounded-lg px-2 py-1.5 text-sm text-slate-600 hover:bg-slate-100"><ArrowLeft className="h-4 w-4" aria-hidden="true" /> Back</button>}
            {step !== "desktop" && <button type="button" onClick={onDone} className="rounded-lg px-2 py-1.5 text-sm text-slate-500 hover:bg-slate-100">Skip setup</button>}
          </div>
          {step === "desktop" ? (
            <button type="button" onClick={onDone} className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white" data-testid="first-run-finish">Go to desktop</button>
          ) : (
            <button type="button" onClick={forward} className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 hover:bg-slate-50">
              {step === "privacy" || step === "character" ? "Skip this step" : "Next"} <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </button>
          )}
        </footer>
      </div>
    </div>
  );
}

/** Mounted once by the app: decides whether to show the first run, and remembers where it got to. */
export default function HannahOSFirstRun(props: HannahOSFirstRunProps) {
  const [open, setOpen] = useState(false);
  const [step, setStep] = useState<FirstRunStep>(FIRST_RUN_STEPS[0]);

  useEffect(() => watchFirstRun({
    target: window,
    available: async () => hasHannahOSBridge() && (await HannahOS.available()),
    open: (at) => { setStep(at); setOpen(true); },
  }), []);

  if (!open) return null;
  return (
    <FirstRunWizard
      {...props}
      step={step}
      onStep={(next) => { setStep(next); saveStep(next); }}
      onDone={() => {
        markFirstRunDone();
        // The desktop session keeps the app's window open at login until the service records this ($XDG_STATE_HOME/hannah/firstrun.done).
        void HannahOS.completeFirstRun().catch(() => undefined);
        setOpen(false);
        props.onFinish?.();
      }}
      onLeave={(href) => { saveStep(step); setOpen(false); openInApp(href); }}
    />
  );
}
