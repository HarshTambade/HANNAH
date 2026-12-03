import { useEffect, useState } from "react";
import RoutingSettings from "../RoutingSettings";
import { apiFetch, apiUrl } from "../../services/api";
import { HannahOS, type Hello } from "../../services/HannahOS";
import { PRIVACY_MODES } from "../../services/firstRun";

type Provider = { id: string; label: string };

/** Hosted providers this server offers, as the chat's model menu lists them (ChatUI). Empty when the server can't be reached. */
export function useHostedProviders() {
  const [providers, setProviders] = useState<Provider[]>([]);
  useEffect(() => {
    let active = true;
    apiFetch(apiUrl("/api/providers"), { signal: AbortSignal.timeout(5_000) })
      .then((response) => (response.ok ? response.json() : null))
      .then((data) => {
        if (!active || !Array.isArray(data?.providers)) return;
        setProviders((data.providers as unknown[]).flatMap((item) => {
          const raw = item as { id?: unknown; label?: unknown; local?: unknown; configured?: unknown };
          return typeof raw.id === "string" && typeof raw.label === "string" && !raw.local && (raw.configured || raw.id === "groq") ? [{ id: raw.id, label: raw.label }] : [];
        }));
      })
      .catch(() => undefined);
    return () => { active = false; };
  }, []);
  return providers;
}

export type OSPrivacyState = { hello: Hello | null; error: string };

/** HANNAH OS's own privacy mode, read through the bridge. null while asking or when it isn't there. Call it once per screen and pass the state down. */
export function useOSPrivacy(onHannahOS: boolean) {
  const [state, setState] = useState<OSPrivacyState>({ hello: null, error: "" });
  useEffect(() => {
    if (!onHannahOS) return;
    let active = true;
    HannahOS.hello()
      .then((hello) => { if (active) setState({ hello, error: "" }); })
      .catch((error: unknown) => { if (active) setState({ hello: null, error: error instanceof Error ? error.message : "HANNAH OS didn't answer." }); });
    return () => { active = false; };
  }, [onHannahOS]);
  return state;
}

/** Shows the state its parent read with useOSPrivacy (one bridge call per screen, one answer shown). */
export function OSPrivacyLine({ onHannahOS, state }: { onHannahOS: boolean; state: OSPrivacyState }) {
  const { hello, error } = state;
  if (!onHannahOS) return null;
  const mode = PRIVACY_MODES.find((item) => item.id === hello?.privacy);
  return (
    <div className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm" data-testid="os-privacy">
      <p className="font-medium text-ink">HANNAH OS privacy mode: {error ? "not reported" : !hello ? "checking…" : mode ? mode.label : hello.privacy ?? "not reported"}</p>
      {mode && <p className="text-xs text-slate-500">{mode.meaning}</p>}
      {error && <p className="text-xs text-rose-700">{error}</p>}
      <p className="mt-1 text-xs text-slate-500">HANNAH OS sets this for the whole computer during its own setup. This app shows it but can't change it; the app's routing below applies to chat in this app.</p>
    </div>
  );
}

/** Settings → Privacy: HANNAH OS's mode (on HANNAH OS) and how the app's Auto model chooses. */
export default function PrivacySection({ onHannahOS }: { onHannahOS: boolean }) {
  const providers = useHostedProviders();
  const os = useOSPrivacy(onHannahOS);
  return (
    <div className="space-y-3">
      <OSPrivacyLine onHannahOS={onHannahOS} state={os} />
      <RoutingSettings providers={providers} />
    </div>
  );
}
