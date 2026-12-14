/**
 * HANNAH's companion in a page: the 3D character, the 2D portrait or the
 * "Show HANNAH" button, decided from the user's choice, the device and the
 * performance tier. This module stays light: the three.js stage
 * (Avatar3DStage, with vendor-three) is fetched only when 3D is shown.
 */
import { Component, lazy, Suspense, useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import type { Emotion } from "../types";
import type { AvatarActivity } from "../services/avatar/AvatarRig";
import { showCompanion, threeDChosenExplicitly, useCompanionPrefs } from "../services/avatar/companionPrefs";
import { cachedGpuProbe, decideCompanionMode, FALLBACK_REASON_TEXT, threeDAvailableHere, type RuntimeFailure } from "../services/avatar/gpuSupport";
import { rememberSlowFrames, useLiteMode } from "../services/performanceMode";
import CompanionFallback from "./CompanionFallback";

export type { AvatarActivity } from "../services/avatar/AvatarRig";

const Avatar3DStage = lazy(() => import("./Avatar3DStage"));

export type AvatarMotion = "loading" | "animation" | "procedural" | "error" | "fallback-2d" | "hidden";

export class AvatarLoadBoundary extends Component<{
  children: ReactNode;
  fallback: ReactNode;
  onError?: () => void;
}, { hasError: boolean }> {
  state = { hasError: false };

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  componentDidCatch() {
    this.props.onError?.();
  }

  render() {
    return this.state.hasError ? this.props.fallback : this.props.children;
  }
}

/** While the 3D stage's code downloads. */
function StageLoading() {
  return (
    <div className="pointer-events-none grid h-full w-full place-items-center" role="status" aria-live="polite">
      <p className="text-[10px] font-medium uppercase tracking-[0.2em] text-slate-400">Preparing your space</p>
    </div>
  );
}

function usePrefersReducedMotion() {
  const query = "(prefers-reduced-motion: reduce)";
  const [reduced, setReduced] = useState(() => typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(query).matches);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const media = window.matchMedia(query);
    const update = () => setReduced(media.matches);
    media.addEventListener?.("change", update);
    return () => media.removeEventListener?.("change", update);
  }, []);
  return reduced;
}

function HiddenCompanion() {
  return (
    <div className="grid h-full w-full place-items-center p-3">
      <button
        type="button"
        onClick={() => showCompanion(threeDAvailableHere())}
        className="rounded-full border border-white/60 bg-white/70 px-3 py-1.5 text-xs font-medium text-slate-700 shadow-sm hover:bg-white focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
      >
        Show HANNAH
      </button>
    </div>
  );
}

export default function AvatarScene({ emotion, activity = "idle", onMotionChange, compact = false }: {
  emotion: Emotion;
  /** What HANNAH is doing right now: one of the ten companion states (services/avatar/companionState.ts). */
  activity?: AvatarActivity;
  onMotionChange?: (motion: AvatarMotion) => void;
  /** A small space (the companion window): shorter labels. */
  compact?: boolean;
}) {
  const prefs = useCompanionPrefs();
  const lite = useLiteMode();
  const systemReducedMotion = usePrefersReducedMotion();
  const [runtimeFailure, setRuntimeFailure] = useState<RuntimeFailure | null>(null);
  const markModelFailed = useCallback(() => setRuntimeFailure("model-failed"), []);
  const markTooSlow = useCallback(() => {
    setRuntimeFailure((current) => current ?? "too-slow");
    // Remembered: auto performance mode picks lite on this device from now on.
    rememberSlowFrames();
  }, []);
  // Probed when the first AvatarScene renders, not when the module is imported (pages that never show her pay nothing).
  const decision = useMemo(
    () => decideCompanionMode({ ...cachedGpuProbe(), reducedMotion: systemReducedMotion }, prefs, runtimeFailure ?? false, lite && !threeDChosenExplicitly()),
    [prefs, systemReducedMotion, runtimeFailure, lite],
  );
  const hidden = prefs.display === "hidden";
  const fallbackMotion: AvatarMotion | null = hidden ? "hidden" : decision.mode === "3d" ? null : "fallback-2d";
  useEffect(() => {
    if (fallbackMotion) onMotionChange?.(fallbackMotion);
  }, [fallbackMotion, onMotionChange]);

  if (hidden) return <HiddenCompanion />;
  if (decision.mode !== "3d") {
    const why = decision.reasons.filter((reason) => reason !== "user-choice").map((reason) => FALLBACK_REASON_TEXT[reason]);
    const note = why.length ? `2D companion: ${why.join("; ")}.` : undefined;
    return <CompanionFallback state={activity} still={decision.mode === "static"} followSystemMotion={prefs.motion === "system"} note={compact ? undefined : note} />;
  }
  // three.js loads only now, when the 3D character is really shown. A chunk that fails to load shows the 2D portrait.
  return (
    <AvatarLoadBoundary fallback={null} onError={markModelFailed}>
      <Suspense fallback={<StageLoading />}>
        <Avatar3DStage
          emotion={emotion}
          activity={activity}
          onMotionChange={onMotionChange}
          reducedMotion={decision.reducedMotion}
          compact={compact}
          lite={lite}
          onModelFailed={markModelFailed}
          onTooSlow={markTooSlow}
        />
      </Suspense>
    </AvatarLoadBoundary>
  );
}
