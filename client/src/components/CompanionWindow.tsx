import { useCallback, useEffect, useState, type CSSProperties } from "react";
import { Minus, X, Maximize2 } from "lucide-react";
import AvatarScene from "./AvatarScene";
import CompanionFallback from "./CompanionFallback";
import { STATE_LABELS, useCompanionState, usePageHidden } from "../services/avatar/companionState";
import {
  desktopHideHash, desktopWindowHandles, inDesktopCompanionWindow, nextCompanionView, openCompanionChannel, readCompanionView, saveCompanionView,
  signalsFromShared, type CompanionMessage, type CompanionView, type CompanionViewAction,
} from "../services/companionWindow";

type Shared = Extract<CompanionMessage, { type: "signals" }>["signals"];

/** Electron's frameless-window drag regions (ignored by browsers). */
const drag = { WebkitAppRegion: "drag" } as CSSProperties;
const noDrag = { WebkitAppRegion: "no-drag" } as CSSProperties;

/**
 * /companion: HANNAH on her own. The desktop app shows it in a small
 * frameless, always-on-top window (tray menu → Companion Window); in a browser
 * it can be opened in its own tab. What she's doing comes from the main HANNAH
 * window over a BroadcastChannel.
 */
export default function CompanionWindow() {
  const desktop = inDesktopCompanionWindow(window.location.search);
  const [view, setView] = useState<CompanionView>(() => (desktop ? "open" : readCompanionView()));
  const [shared, setShared] = useState<Shared | null>(null);
  const [connected, setConnected] = useState<boolean | null>(null);
  const pageHidden = usePageHidden();

  useEffect(() => {
    const channel = openCompanionChannel((message) => {
      if (message.type !== "signals") return;
      setShared(message.signals);
      setConnected(true);
    });
    if (!channel) {
      setConnected(false);
      return;
    }
    // Ask the main window for its current signals; it answers within a moment if it is open.
    channel.post({ type: "hello" });
    const timer = window.setTimeout(() => setConnected((value) => value ?? false), 2000);
    return () => {
      window.clearTimeout(timer);
      channel.close();
    };
  }, []);

  const [openedAt] = useState(() => Date.now());
  // Minimized or in a hidden window she sleeps; idle time is the main window's.
  const signals = signalsFromShared(shared, pageHidden || view !== "open");
  const state = useCompanionState(signals, shared?.idleSince ?? openedAt);

  const act = useCallback((action: CompanionViewAction) => {
    // In the desktop app, hide closes the window (electron-main.ts watches for this one hash). Minimize stays
    // in the page as the bubble below: the window has no taskbar entry to restore an OS-minimized window from.
    if (desktop && desktopWindowHandles(action)) {
      // Clear any earlier hash first, then set a new one: each click is a fresh in-page navigation.
      history.replaceState(null, "", window.location.pathname + window.location.search);
      window.location.hash = desktopHideHash();
      return;
    }
    setView((current) => {
      const next = nextCompanionView(current, action);
      saveCompanionView(next);
      return next;
    });
  }, [desktop]);

  useEffect(() => {
    document.title = "HANNAH companion";
    // The app's pages keep a 320 px minimum width; this window may be as narrow as 160 px.
    const elements = [document.documentElement, document.body, document.getElementById("root")].filter((element): element is HTMLElement => element !== null);
    const previous = elements.map((element) => element.style.minWidth);
    for (const element of elements) element.style.minWidth = "0";
    return () => elements.forEach((element, index) => { element.style.minWidth = previous[index]; });
  }, []);

  if (view === "hidden") {
    return (
      <main className="grid h-[100dvh] place-items-center bg-[#0d1b3d] p-4 text-slate-100">
        <div className="text-center">
          <p className="text-sm">The companion is hidden.</p>
          <button type="button" onClick={() => act("show")} className="mt-3 rounded-full bg-white px-4 py-1.5 text-sm font-medium text-[#0d1b3d] focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-400">
            Show HANNAH
          </button>
        </div>
      </main>
    );
  }

  if (view === "minimized") {
    return (
      <main className="grid h-[100dvh] place-items-center bg-[#0d1b3d] p-2">
        <button
          type="button"
          onClick={() => act("restore")}
          className="h-28 w-28 overflow-hidden rounded-full border-2 border-violet-400/60 bg-[#0d1b3d] focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-400"
          aria-label="Restore the companion"
        >
          <CompanionFallback state="sleeping" still />
        </button>
      </main>
    );
  }

  const button = "grid h-7 w-7 place-items-center rounded-full bg-white/10 text-slate-100 hover:bg-white/20 focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-400";
  return (
    <main className="flex h-[100dvh] flex-col overflow-hidden bg-gradient-to-b from-[#0d1b3d] to-[#1a1f4a] text-slate-100">
      <header className="flex h-9 shrink-0 items-center gap-2 px-2" style={drag}>
        <span className="logo-ring" aria-hidden="true" />
        <span className="min-w-0 flex-1 truncate text-xs font-medium" aria-live="polite">
          HANNAH · {STATE_LABELS[state]}
        </span>
        <div className="flex gap-1" style={noDrag}>
          <button type="button" className={button} onClick={() => act("minimize")} aria-label="Minimize the companion" title="Minimize">
            <Minus size={14} aria-hidden="true" />
          </button>
          {!desktop && (
            <button type="button" className={button} onClick={() => window.open(window.location.href, "_blank", "popup,width=280,height=360")} aria-label="Open in a separate small window" title="Pop out">
              <Maximize2 size={13} aria-hidden="true" />
            </button>
          )}
          <button type="button" className={button} onClick={() => act("hide")} aria-label="Hide the companion" title="Hide">
            <X size={14} aria-hidden="true" />
          </button>
        </div>
      </header>
      <div className="relative min-h-0 flex-1" data-companion-window-state={state}>
        <AvatarScene emotion={shared?.emotion ?? "neutral"} activity={state} compact />
      </div>
      {connected === false ? (
        <p role="status" className="shrink-0 px-2 pb-2 text-center text-[10px] leading-snug text-slate-300">
          Not connected to a HANNAH window, so she stays idle. Open HANNAH to see her react.
        </p>
      ) : null}
    </main>
  );
}
