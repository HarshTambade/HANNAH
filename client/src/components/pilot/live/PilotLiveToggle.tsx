import { useEffect, useRef, useState } from "react";
import { Loader2, Radio, Square } from "lucide-react";
import { liveSession, type LiveSession, type LiveStatus } from "../../../services/pilot/live";
import { LIVE_PROVIDER_LABELS, readPilotVoiceSettings } from "../../../services/pilot/voice";

/** Small dot + words for Live's state: listening (and whether you're speaking), connecting, reconnecting. */
export function PilotLiveIndicator({ status }: { status: LiveStatus }) {
  if (status.state === "off") return null;
  const tone = status.state === "listening" ? (status.speaking ? "bg-emerald-500 animate-pulse" : "bg-emerald-500") : status.state === "error" ? "bg-rose-500" : "bg-amber-400 animate-pulse";
  const words = status.state === "listening" ? (status.speaking ? "Listening: you're speaking" : "Listening") : status.state === "connecting" ? "Connecting" : status.state === "reconnecting" ? "Reconnecting" : "Live stopped";
  return (
    <span role="status" aria-live="polite" className="inline-flex items-center gap-1.5 text-xs text-slate-600">
      <span aria-hidden className={`h-2 w-2 rounded-full ${tone}`} />
      {words}
      {status.state === "listening" && status.provider && <span className="text-slate-400">· Voice and screen → {LIVE_PROVIDER_LABELS[status.provider]}</span>}
    </span>
  );
}

/**
 * The Live button: on starts a realtime session with the provider from Pilot
 * voice settings; off (or Esc twice) disconnects at once and closes the mic.
 */
export default function PilotLiveToggle({ session = liveSession(), className = "" }: { session?: LiveSession; className?: string }) {
  const [status, setStatus] = useState<LiveStatus>(() => session.current());
  const [said, setSaid] = useState("");
  const lastEsc = useRef(0);

  useEffect(() => {
    const offStatus = session.onStatus(setStatus);
    const offSay = session.onSay(setSaid);
    return () => { offStatus(); offSay(); };
  }, [session]);

  useEffect(() => {
    if (status.state === "off" || status.state === "error") return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      const now = Date.now();
      if (now - lastEsc.current < 1000) session.stop({ engine: true, reason: "Esc twice" });
      lastEsc.current = now;
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [session, status.state]);

  const on = status.state === "connecting" || status.state === "listening" || status.state === "reconnecting";
  const toggle = () => {
    if (on) {
      session.stop();
      return;
    }
    setSaid("");
    void session.connect(readPilotVoiceSettings().liveProvider).catch(() => undefined);
  };

  return (
    <div className={`flex flex-col gap-1 ${className}`}>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" onClick={toggle} aria-pressed={on} className={on ? "btn-outline !py-1.5 text-xs" : "btn-ghost !py-1.5 text-xs"}>
          {status.state === "connecting" || status.state === "reconnecting" ? <Loader2 size={13} className="animate-spin" /> : on ? <Square size={13} /> : <Radio size={13} />}
          {on ? "Stop Live" : "Live"}
        </button>
        <PilotLiveIndicator status={status} />
      </div>
      {status.state === "error" && status.message && <p role="alert" className="rounded-xl bg-rose-50 px-3 py-2 text-xs text-rose-800">{status.message}</p>}
      {on && said && <p className="text-xs text-slate-600">{said}</p>}
    </div>
  );
}
