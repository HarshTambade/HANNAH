import { lazy, Suspense, useState } from "react";
import { MessageSquare } from "lucide-react";
import { CardBoundary, COMPANION_SCENE_FAILED } from "./CardBoundary";
import { CARD_FRAME } from "./HomeCard";

// The 3D scene loads only when the companion is shown, so the rest of the home never waits for it.
const AvatarScene = lazy(() => import("../AvatarScene"));

const HIDE_KEY = "hannah.home.companionHidden.v1";

function readHidden() {
  try { return window.localStorage.getItem(HIDE_KEY) === "1"; } catch { return false; }
}

/**
 * HANNAH herself, from AvatarScene (with its own loading, error and
 * reduced-motion handling). If the 3D scene can't load or crashes, only this
 * card says so. The person can hide the scene to save resources; the card's
 * status and chat button stay.
 */
export function CompanionCard({ status, statusTone, hasHistory, onOpenChat }: { status: string; statusTone: "green" | "amber" | "red" | "slate"; hasHistory: boolean; onOpenChat: () => void }) {
  const [hidden, setHidden] = useState(readHidden);
  const toggle = () => {
    const next = !hidden;
    setHidden(next);
    try { window.localStorage.setItem(HIDE_KEY, next ? "1" : "0"); } catch { /* remembered for this page only */ }
  };
  const dot = { green: "bg-emerald-500", amber: "bg-amber-500", red: "bg-rose-500", slate: "bg-slate-400" }[statusTone];
  return (
    <section className={`${CARD_FRAME} tone-lavender`} aria-labelledby="home-companion-title" data-card="companion">
      <div className="flex items-start justify-between gap-2">
        <h2 id="home-companion-title" className="text-sm font-semibold text-ink">HANNAH</h2>
        <button type="button" onClick={toggle} className="btn-ghost text-xs">{hidden ? "Show companion" : "Hide companion"}</button>
      </div>
      <p className="mt-1 flex items-center gap-2 text-xs text-slate-700" role="status"><span className={`h-2 w-2 rounded-full ${dot}`} aria-hidden="true" />{status}</p>
      {!hidden && (
        <div className="relative mt-2 h-48 overflow-hidden rounded-2xl sm:h-56">
          <CardBoundary name="The 3D companion" message={COMPANION_SCENE_FAILED}>
            <Suspense fallback={<p className="flex h-full items-center justify-center text-xs text-slate-600">Loading HANNAH…</p>}>
              <AvatarScene emotion="neutral" activity="idle" />
            </Suspense>
          </CardBoundary>
        </div>
      )}
      <button type="button" onClick={onOpenChat} className="mt-3 inline-flex min-h-11 items-center justify-center gap-2 rounded-xl bg-ink px-5 text-sm font-semibold text-white transition hover:bg-slate-800">
        <MessageSquare size={16} aria-hidden="true" /> {hasHistory ? "Continue conversation" : "Start a conversation"}
      </button>
    </section>
  );
}
