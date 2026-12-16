import { useEffect, useState } from "react";
import { DEFAULT_WHISPER_URL, LIVE_PROVIDER_LABELS, PILOT_VOICE_EVENT, readPilotVoiceSettings, savePilotVoiceSettings, validateLoopbackUrl, validateSttLanguage, type PilotLiveProvider, type PilotVoiceSettings as Settings } from "../../../services/pilot/voice";

/**
 * Settings → Pilot → Voice: speech-to-text provider (the HANNAH server, or
 * local Whisper on a loopback address), language, spoken replies and the
 * Live provider. Stored in localStorage (hannah.pilot.voice.*).
 */
export default function PilotVoiceSettings() {
  const [settings, setSettings] = useState<Settings>(() => readPilotVoiceSettings());
  const [url, setUrl] = useState(settings.whisperUrl || DEFAULT_WHISPER_URL);
  const [language, setLanguage] = useState(settings.language);
  const [error, setError] = useState("");

  useEffect(() => {
    const refresh = () => setSettings(readPilotVoiceSettings());
    window.addEventListener(PILOT_VOICE_EVENT, refresh);
    return () => window.removeEventListener(PILOT_VOICE_EVENT, refresh);
  }, []);

  const save = (change: Partial<Settings>) => {
    try {
      setSettings(savePilotVoiceSettings(change));
      setError("");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "That setting couldn't be saved.");
    }
  };

  const urlCheck = validateLoopbackUrl(url);
  const languageOk = validateSttLanguage(language) !== null;
  const provider = LIVE_PROVIDER_LABELS[settings.liveProvider];

  return (
    <div className="space-y-4 text-sm text-ink">
      <fieldset className="space-y-2">
        <legend className="font-semibold">Speech to text</legend>
        <label className="flex items-start gap-2">
          <input type="radio" name="pilot-stt" checked={settings.stt === "hannah"} onChange={() => save({ stt: "hannah" })} className="mt-1" />
          <span>HANNAH server<span className="block text-xs text-slate-500">Your recording goes to the HANNAH server and its speech provider.</span></span>
        </label>
        <label className="flex items-start gap-2">
          <input type="radio" name="pilot-stt" checked={settings.stt === "local-whisper"} onChange={() => { if (urlCheck.ok) save({ stt: "local-whisper", whisperUrl: url }); else setError(urlCheck.error); }} className="mt-1" />
          <span>Local Whisper (voice stays on this device)<span className="block text-xs text-slate-500">An OpenAI-compatible Whisper server on this computer, at 127.0.0.1 or [::1] only. No key, no redirects. Live mode is off while this is on.</span></span>
        </label>
        <div className="flex flex-wrap items-center gap-2 pl-6">
          <input value={url} onChange={(event) => setUrl(event.target.value)} onBlur={() => { if (urlCheck.ok && settings.stt === "local-whisper") save({ whisperUrl: url }); }} aria-label="Local Whisper address" aria-invalid={!urlCheck.ok} placeholder={DEFAULT_WHISPER_URL} className="min-w-0 flex-1 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-sm outline-none focus:border-amber-400" />
        </div>
        {!urlCheck.ok && url && <p className="pl-6 text-xs text-rose-700">{urlCheck.error}</p>}
      </fieldset>

      <label className="block">
        <span className="font-semibold">Language</span>
        <span className="block text-xs text-slate-500">Two-letter code (en, hi, mr…). Empty means automatic; a code helps short clips.</span>
        <input value={language} onChange={(event) => setLanguage(event.target.value)} onBlur={() => { if (languageOk) save({ language }); }} aria-label="Speech language" aria-invalid={!languageOk} placeholder="auto" maxLength={5} className="mt-1 w-24 rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-sm outline-none focus:border-amber-400" />
        {!languageOk && <span className="mt-1 block text-xs text-rose-700">Use a two-letter language code, or leave it empty.</span>}
      </label>

      <label className="flex items-start gap-2">
        <input type="checkbox" checked={settings.speakReplies} onChange={(event) => save({ speakReplies: event.target.checked })} className="mt-1" />
        <span>Speak replies<span className="block text-xs text-slate-500">With this device's own voice. The talk shortcut or Esc stops it at once.</span></span>
      </label>

      <label className="block">
        <span className="font-semibold">Live mode provider</span>
        <select value={settings.liveProvider} onChange={(event) => save({ liveProvider: event.target.value as PilotLiveProvider })} aria-label="Live mode provider" className="mt-1 block rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-sm">
          <option value="openai">{LIVE_PROVIDER_LABELS.openai} Realtime</option>
          <option value="gemini">{LIVE_PROVIDER_LABELS.gemini} Live</option>
        </select>
        <span className="mt-1 block text-xs text-slate-500">Live streams your voice and screen to {provider} while it's on.</span>
      </label>

      {error && <p role="alert" className="rounded-xl bg-rose-50 px-3 py-2 text-xs text-rose-800">{error}</p>}
    </div>
  );
}
