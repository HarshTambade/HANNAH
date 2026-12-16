import { useCallback, useEffect, useState } from "react";
import { Copy, Eye, EyeOff, Network, RefreshCw, ShieldAlert } from "lucide-react";
import { copyText } from "../../services/clipboard";
import { installPilotMcpBridge, PILOT_MCP_LAUNCHER, pilotMcpPlugin, pilotMcpSnippets, type PilotMcpStatus } from "../../services/pilot/mcpBridge";

const DEFAULT_PORT = 8766;
const mask = (token: string) => (token ? `${token.slice(0, 4)}${"•".repeat(12)}${token.slice(-4)}` : "");

const STATE: Record<PilotMcpStatus["state"], { label: string; tone: string }> = {
  listening: { label: "Listening", tone: "bg-emerald-50 text-emerald-800 border-emerald-200" },
  off: { label: "Off", tone: "bg-slate-100 text-slate-600 border-slate-200" },
  error: { label: "Error", tone: "bg-rose-50 text-rose-800 border-rose-200" },
};

/**
 * Settings → Pilot → MCP: let other agents (Claude Code, Codex, Cursor) use
 * Pilot through a local MCP server. Off by default; 127.0.0.1 only; a token on
 * every request. Desktop app only (renders nothing elsewhere).
 */
export function PilotMcpSettings() {
  const plugin = pilotMcpPlugin();
  const [status, setStatus] = useState<PilotMcpStatus | null>(null);
  const [token, setToken] = useState("");
  const [shown, setShown] = useState(false);
  const [port, setPort] = useState(String(DEFAULT_PORT));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    if (!plugin) return;
    try {
      const next = await plugin.pilotMcpStatus();
      setStatus(next);
      setPort(String(next.port));
      setToken(next.tokenSet ? (await plugin.pilotMcpToken()).token : "");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    }
  }, [plugin]);

  useEffect(() => {
    if (!plugin) return;
    // The page answers MCP calls; make sure it's listening whenever this screen has been opened.
    installPilotMcpBridge();
    void refresh();
  }, [plugin, refresh]);

  if (!plugin) return null;

  const act = async (work: () => Promise<PilotMcpStatus>) => {
    setBusy(true);
    setError(null);
    try {
      const next = await work();
      setStatus(next);
      setPort(String(next.port));
      setToken(next.tokenSet ? (await plugin.pilotMcpToken()).token : "");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      setBusy(false);
    }
  };

  const copy = async (id: string, text: string) => {
    setCopied((await copyText(text)) ? id : null);
    window.setTimeout(() => setCopied((value) => (value === id ? null : value)), 1500);
  };

  const portNumber = Number(port);
  const portValid = Number.isInteger(portNumber) && portNumber >= 1024 && portNumber <= 65535;
  const url = status?.url ?? `http://127.0.0.1:${status?.port ?? DEFAULT_PORT}/mcp`;
  const snippets = pilotMcpSnippets({ url, token: shown ? token : mask(token) || "<token>" });
  const realSnippets = pilotMcpSnippets({ url, token: token || "<token>" });
  const state = status ? STATE[status.state] : null;

  return (
    <section className="rounded-2xl border border-slate-200 bg-white p-5" aria-label="Pilot MCP server">
      <div className="flex items-start gap-3">
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-violet-100 bg-violet-50 text-violet-600"><Network size={18} /></span>
        <div className="min-w-0 flex-1">
          <h3 className="flex flex-wrap items-center gap-2 font-semibold text-ink">
            Use Pilot from other agents (MCP)
            {state && <span className={`rounded-full border px-2 py-px text-[11px] font-semibold ${state.tone}`} role="status">{state.label}{status?.state === "listening" && status.listeningPort ? ` on ${status.listeningPort}` : ""}</span>}
          </h3>
          <p className="mt-1 text-[13px] leading-5 text-slate-500">Claude Code, Codex, Cursor and other MCP clients on this computer can look at the screen and ask Pilot to act. Every action goes through the same safety gate and mode, and calls from other agents always ask you first before anything risky.</p>
        </div>
      </div>

      <p className="mt-4 flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900" role="note">
        <ShieldAlert size={16} className="mt-0.5 shrink-0" /> Anyone with the token can see your screen and act through HANNAH. Keep it private; rotate it if it leaks.
      </p>

      <div className="mt-4 flex flex-wrap items-center gap-4">
        <label className="flex items-center gap-2 text-sm font-medium text-ink">
          <input type="checkbox" checked={status?.enabled ?? false} disabled={busy || !status} onChange={(event) => void act(() => plugin.pilotMcpConfigure({ enabled: event.target.checked }))} />
          Turn on the MCP server
        </label>
        <label className="flex items-center gap-2 text-sm text-slate-600">
          Port
          <input type="number" min={1024} max={65535} value={port} onChange={(event) => setPort(event.target.value)} className="w-24 rounded-lg border border-slate-200 px-2 py-1 text-sm" aria-invalid={!portValid} />
        </label>
        <button type="button" className="btn-outline !py-1.5 text-xs disabled:opacity-40" disabled={busy || !portValid || portNumber === status?.port} onClick={() => void act(() => plugin.pilotMcpConfigure({ port: portNumber }))}>Use this port</button>
      </div>
      {!portValid && <p className="mt-1 text-xs text-rose-700">Pick a port from 1024 to 65535.</p>}
      {status?.state === "listening" && <p className="mt-2 text-xs text-slate-500">Listening on <code>{status.url}</code>, this computer only. If the port was busy, HANNAH used the next free one.</p>}
      {status?.state === "error" && <p className="mt-2 text-sm text-rose-700" role="alert">{status.error}</p>}
      {status?.enabled && status.pageReady === false && <p className="mt-2 text-xs text-amber-800">Keep HANNAH's window open (it can be hidden): Pilot answers MCP calls from there.</p>}
      {error && <p className="mt-2 text-sm text-rose-700" role="alert">{error}</p>}

      {status?.tokenSet && (
        <div className="mt-4">
          <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Token</p>
          <div className="mt-1 flex flex-wrap items-center gap-2">
            <code className="min-w-0 break-all rounded-lg bg-slate-100 px-2 py-1 font-mono text-xs text-slate-800" aria-label="MCP token">{shown ? token : mask(token)}</code>
            <button type="button" className="btn-outline !py-1 text-xs" onClick={() => setShown((value) => !value)} aria-pressed={shown}>{shown ? <EyeOff size={12} /> : <Eye size={12} />} {shown ? "Hide" : "Show"}</button>
            <button type="button" className="btn-outline !py-1 text-xs" onClick={() => void copy("token", token)}><Copy size={12} /> {copied === "token" ? "Copied" : "Copy"}</button>
            <button type="button" className="btn-outline !py-1 text-xs disabled:opacity-40" disabled={busy} onClick={() => { if (window.confirm("Make a new token? Agents set up with the old one stop working until you paste the new one.")) void act(() => plugin.pilotMcpRotateToken()); }}><RefreshCw size={12} /> Rotate</button>
          </div>
          <p className="mt-1 text-xs text-slate-500">Stored only on this computer, readable by your user account: <code className="break-all">{status.configPath}</code></p>
        </div>
      )}

      {status?.tokenSet && (
        <div className="mt-4 space-y-3">
          <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Connect an agent</p>
          {snippets.map((snippet, index) => (
            <div key={snippet.id}>
              <div className="flex items-center justify-between gap-2">
                <p className="text-xs font-medium text-slate-700">{snippet.label}</p>
                <button type="button" className="btn-outline !py-0.5 text-[11px]" onClick={() => void copy(snippet.id, realSnippets[index].text)}><Copy size={11} /> {copied === snippet.id ? "Copied" : "Copy"}</button>
              </div>
              <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-all rounded-xl bg-slate-950 p-3 font-mono text-[11px] leading-5 text-slate-100">{snippet.text}</pre>
            </div>
          ))}
          <p className="text-xs text-slate-500">The stdio launcher is one file with no packages ({PILOT_MCP_LAUNCHER} in HANNAH's source); save it anywhere and point the agent at it. It reads the token from this computer's HANNAH settings, so rotating needs no change there.</p>
        </div>
      )}
    </section>
  );
}

export default PilotMcpSettings;
