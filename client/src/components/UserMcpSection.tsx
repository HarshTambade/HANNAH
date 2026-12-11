import { useCallback, useEffect, useState } from "react";
import { FileJson, Network, Plus, RefreshCw, Square, Trash2, Zap } from "lucide-react";
import { hannahDesktop, type McpOverview, type McpServerInput, type McpToolAsks, type UserMcpServer } from "../services/DesktopFiles";
import { installUserMcpTools, parseEnvLines, splitCommandLine } from "../services/UserMcp";

const errorText = (cause: unknown) => (cause instanceof Error ? cause.message : String(cause));
const time = (at: number | null) => (at ? new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "");

const statusText: Record<UserMcpServer["status"], string> = {
  off: "Off",
  "not-started": "Not started yet",
  connecting: "Starting…",
  connected: "Connected",
  error: "Not working",
};
const statusTone: Record<UserMcpServer["status"], string> = {
  off: "bg-slate-100 text-slate-600",
  "not-started": "bg-slate-100 text-slate-600",
  connecting: "bg-amber-50 text-amber-800",
  connected: "bg-emerald-50 text-emerald-800",
  error: "bg-rose-50 text-rose-800",
};
const asksText: Record<McpToolAsks, string> = {
  never: "read-only: runs without asking",
  once: "asks first",
  always: "always asks",
  refused: "never used (verification codes stay with you)",
};

type Draft = { type: "stdio" | "http"; name: string; commandLine: string; env: string; cwd: string; url: string; headerName: string; token: string };
const emptyDraft: Draft = { type: "stdio", name: "", commandLine: "", env: "", cwd: "", url: "", headerName: "Authorization", token: "" };

function toInput(draft: Draft): McpServerInput {
  if (draft.type === "http") return { type: "http", name: draft.name, url: draft.url.trim(), headerName: draft.headerName.trim() || "Authorization", token: draft.token.trim() || undefined };
  const { command, args } = splitCommandLine(draft.commandLine);
  if (!command) throw new Error("Type the command that starts the server, such as npx -y @modelcontextprotocol/server-filesystem ~/Projects.");
  return { type: "stdio", name: draft.name, command, args, env: parseEnvLines(draft.env), cwd: draft.cwd.trim() || undefined };
}

/**
 * MCP servers the person adds to the desktop app: local (a command this
 * computer runs) or remote (Streamable HTTP). Adding, each tool call that
 * changes something, and autopilot are confirmed in system dialogs.
 */
export function UserMcpSection() {
  const [overview, setOverview] = useState<McpOverview | null>(null);
  const [draft, setDraft] = useState<Draft>(emptyDraft);
  const [adding, setAdding] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importText, setImportText] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => setOverview(await hannahDesktop().mcpServers()), []);
  useEffect(() => {
    void refresh().catch(() => undefined);
    const timer = window.setInterval(() => void refresh().catch(() => undefined), 4000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const act = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    setNote("");
    try {
      await work();
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      // HANNAH's agent gets the new set of tools.
      await installUserMcpTools().catch(() => undefined);
      await refresh().catch(() => undefined);
      setBusy(false);
    }
  };

  if (!overview) return null;
  const { servers, autopilot, stopped, recentCalls } = overview;
  const field = "mt-1 w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs";

  return (
    <section className="rounded-xl border border-slate-200 bg-white px-4 py-3" aria-labelledby="mcp-heading">
      <h3 id="mcp-heading" className="flex items-center gap-2 text-sm font-semibold text-ink"><Network size={14} /> MCP servers</h3>
      <p className="mt-1 text-xs leading-5 text-slate-600">Add MCP servers, as in Claude Code or Claude Desktop, and HANNAH can use their tools. A local server is a command this computer runs as you; a remote one is an https address. Tools their server marks read-only run without asking. Others ask you in a system dialog, where you can allow a tool always. Tools that pay, delete, overwrite files, run commands, or touch system settings or a password manager ask every time.</p>

      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs" aria-live="polite">
        {stopped ? (
          <>
            <span className="rounded-full bg-rose-50 px-2.5 py-1 font-medium text-rose-800">Stopped: HANNAH won't use MCP tools</span>
            <button type="button" className="btn-outline" disabled={busy} onClick={() => void act(() => hannahDesktop().resumeMcpTools())}>Turn back on</button>
          </>
        ) : (
          <>
            {autopilot.on
              ? <span className="rounded-full bg-amber-50 px-2.5 py-1 font-medium text-amber-900">Autopilot until {time(autopilot.until)}: tools run without asking, except those that always ask</span>
              : <span className="text-slate-600">Autopilot off</span>}
            {autopilot.on
              ? <button type="button" className="btn-outline" disabled={busy} onClick={() => void act(() => hannahDesktop().setMcpAutopilot({ on: false }))}>Turn off autopilot</button>
              : <button type="button" className="btn-outline" disabled={busy || servers.length === 0} onClick={() => void act(() => hannahDesktop().setMcpAutopilot({ on: true, minutes: 30 }))}><Zap size={14} /> Autopilot for 30 minutes</button>}
            {/* Not disabled while busy: stopping has to work while a dialog or a call is in progress. */}
            <button type="button" className="btn-outline text-rose-700" onClick={() => void act(() => hannahDesktop().stopMcpTools())}><Square size={14} /> Stop MCP tools</button>
          </>
        )}
      </div>

      {servers.length > 0 && (
        <ul className="mt-3 space-y-2" aria-label="Your MCP servers">
          {servers.map((server) => (
            <li key={server.id} className="rounded-lg border border-slate-200 px-3 py-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0">
                  <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-ink">
                    {server.name}
                    <span className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${statusTone[server.status]}`}>{statusText[server.status]}{server.status === "connected" ? ` · ${server.tools.length} tools` : ""}</span>
                    <span className="text-[11px] font-normal text-slate-500">{server.type === "stdio" ? "on this computer" : "remote"}</span>
                  </p>
                  <p className="truncate font-mono text-[11px] text-slate-500" title={server.command ?? server.url}>{server.command ?? server.url}</p>
                  {(server.envNames?.length || server.headerNames?.length) ? <p className="text-[11px] text-slate-500">Stored encrypted: {(server.envNames ?? server.headerNames ?? []).join(", ")}</p> : null}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <label className="flex items-center gap-1.5 text-xs text-slate-700">
                    <input type="checkbox" checked={server.enabled} disabled={busy} onChange={(event) => void act(() => hannahDesktop().setMcpServerEnabled({ id: server.id, enabled: event.target.checked }))} />
                    On
                  </label>
                  {server.enabled && <button type="button" className="btn-ghost" disabled={busy} onClick={() => void act(() => hannahDesktop().reconnectMcpServer({ id: server.id }))} aria-label={`Restart ${server.name}`}><RefreshCw size={14} /></button>}
                  <button type="button" className="btn-ghost text-rose-700" disabled={busy} onClick={() => void act(() => hannahDesktop().removeMcpServer({ id: server.id }))} aria-label={`Remove ${server.name}`}><Trash2 size={14} /></button>
                </div>
              </div>
              {server.error && server.status === "error" && <p className="mt-1 break-words rounded-md bg-rose-50 px-2 py-1 text-[11px] text-rose-800">{server.error}</p>}
              {server.tools.length > 0 && (
                <details className="mt-1">
                  <summary className="cursor-pointer text-xs text-slate-600">Tools</summary>
                  <ul className="mt-1 space-y-1">
                    {server.tools.map((tool) => (
                      <li key={tool.name} className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-700">
                        <span className="min-w-0"><span className="font-mono">{tool.name}</span> <span className="text-slate-500">· {tool.alwaysAllowed && tool.asks === "once" ? "always allowed" : asksText[tool.asks]}</span></span>
                        {tool.alwaysAllowed && <button type="button" className="btn-ghost text-rose-700" disabled={busy} onClick={() => void act(() => hannahDesktop().forgetMcpToolApproval({ id: server.id, tool: tool.name }))}>Ask again</button>}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </li>
          ))}
        </ul>
      )}

      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className="btn-outline" disabled={busy} onClick={() => { setAdding((open) => !open); setImporting(false); }}><Plus size={14} /> Add a server</button>
        <button type="button" className="btn-outline" disabled={busy} onClick={() => { setImporting((open) => !open); setAdding(false); }}><FileJson size={14} /> Import mcpServers JSON</button>
      </div>

      {adding && (
        <form
          className="mt-3 space-y-2 rounded-lg border border-slate-200 p-3"
          aria-label="Add an MCP server"
          onSubmit={(event) => {
            event.preventDefault();
            void act(async () => {
              await hannahDesktop().addMcpServer(toInput(draft));
              setDraft(emptyDraft);
              setAdding(false);
            });
          }}
        >
          <div className="flex gap-3 text-xs">
            <label className="flex items-center gap-1.5"><input type="radio" name="mcp-type" checked={draft.type === "stdio"} onChange={() => setDraft({ ...draft, type: "stdio" })} /> On this computer (command)</label>
            <label className="flex items-center gap-1.5"><input type="radio" name="mcp-type" checked={draft.type === "http"} onChange={() => setDraft({ ...draft, type: "http" })} /> Remote (Streamable HTTP)</label>
          </div>
          <label className="block text-xs text-slate-700">Name
            <input className={field} required maxLength={40} value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} placeholder="GitHub" />
          </label>
          {draft.type === "stdio" ? (
            <>
              <label className="block text-xs text-slate-700">Command
                <input className={`${field} font-mono`} required value={draft.commandLine} onChange={(event) => setDraft({ ...draft, commandLine: event.target.value })} placeholder="npx -y @modelcontextprotocol/server-filesystem /Users/me/Projects" />
              </label>
              <label className="block text-xs text-slate-700">Environment variables (NAME=value, one per line; stored encrypted)
                <textarea className={`${field} font-mono`} rows={2} value={draft.env} onChange={(event) => setDraft({ ...draft, env: event.target.value })} placeholder="GITHUB_TOKEN=…" />
              </label>
              <label className="block text-xs text-slate-700">Working folder (optional, a full path)
                <input className={`${field} font-mono`} value={draft.cwd} onChange={(event) => setDraft({ ...draft, cwd: event.target.value })} />
              </label>
              <p className="text-[11px] text-slate-500">It runs directly, without a shell. A system dialog shows the exact command before anything starts.</p>
            </>
          ) : (
            <>
              <label className="block text-xs text-slate-700">Address
                <input className={`${field} font-mono`} required type="url" value={draft.url} onChange={(event) => setDraft({ ...draft, url: event.target.value })} placeholder="https://mcp.example.com/mcp" />
              </label>
              <div className="grid gap-2 sm:grid-cols-[10rem_1fr]">
                <label className="block text-xs text-slate-700">Header
                  <input className={`${field} font-mono`} value={draft.headerName} onChange={(event) => setDraft({ ...draft, headerName: event.target.value })} />
                </label>
                <label className="block text-xs text-slate-700">Token (optional; stored encrypted)
                  <input className={`${field} font-mono`} type="password" autoComplete="off" value={draft.token} onChange={(event) => setDraft({ ...draft, token: event.target.value })} />
                </label>
              </div>
              {!overview.secureStorage && <p className="text-[11px] text-amber-800">This computer's secure storage isn't available, so tokens can't be saved.</p>}
            </>
          )}
          <div className="flex gap-2">
            <button type="submit" className="btn-outline" disabled={busy}>Add</button>
            <button type="button" className="btn-ghost" onClick={() => { setAdding(false); setDraft(emptyDraft); }}>Cancel</button>
          </div>
        </form>
      )}

      {importing && (
        <form
          className="mt-3 space-y-2 rounded-lg border border-slate-200 p-3"
          aria-label="Import MCP servers"
          onSubmit={(event) => {
            event.preventDefault();
            void act(async () => {
              const result = await hannahDesktop().importMcpServers({ json: importText });
              setImportText("");
              setImporting(false);
              const added = result.added.map((server) => server.name);
              setNote([added.length ? `Added ${added.join(", ")}.` : "Nothing was added.", ...result.skipped.map((item) => `${item.name}: ${item.reason}`)].join(" "));
            });
          }}
        >
          <label className="block text-xs text-slate-700">Paste a Claude Desktop or Claude Code configuration (the "mcpServers" object). Each server asks you in a system dialog.
            <textarea className={`${field} font-mono`} rows={6} value={importText} onChange={(event) => setImportText(event.target.value)} placeholder={'{\n  "mcpServers": {\n    "filesystem": { "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/Users/me/Projects"] }\n  }\n}'} />
          </label>
          <div className="flex gap-2">
            <button type="submit" className="btn-outline" disabled={busy || !importText.trim()}>Import</button>
            <button type="button" className="btn-ghost" onClick={() => { setImporting(false); setImportText(""); }}>Cancel</button>
          </div>
        </form>
      )}

      {recentCalls.length > 0 && (
        <details className="mt-3">
          <summary className="cursor-pointer text-xs font-medium text-slate-700">Recent MCP tool calls</summary>
          <ul className="mt-1 space-y-0.5 text-[11px] text-slate-700" aria-label="Recent MCP tool calls">
            {recentCalls.map((call, index) => (
              <li key={`${call.at}-${index}`} className="flex justify-between gap-3">
                <span className="min-w-0 truncate">{call.server} · <span className="font-mono">{call.tool}</span> · {call.decision}{call.ok ? "" : call.decision === "declined" || call.decision === "refused" ? "" : " · failed"}</span>
                <span className="shrink-0 text-slate-500">{time(call.at)}</span>
              </li>
            ))}
          </ul>
        </details>
      )}

      {note && <p role="status" className="mt-2 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-700">{note}</p>}
      {error && <p role="alert" className="mt-2 rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-800">{error}</p>}
    </section>
  );
}
