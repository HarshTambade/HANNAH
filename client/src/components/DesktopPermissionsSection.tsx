import { useCallback, useEffect, useState } from "react";
import { ChevronDown, ChevronUp, Plane, ShieldCheck, Square, Terminal, Trash2 } from "lucide-react";
import { hannahDesktop, type AutopilotState, type PermissionMode, type PermissionStatus, type SharedFolder } from "../services/DesktopFiles";

const errorText = (cause: unknown) => (cause instanceof Error ? cause.message : String(cause));
const clock = (at: number) => new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

const modeHelp: Record<PermissionMode, string> = {
  ask: "Every file write, command, app action and send asks you in a system dialog. Your always-allow rules below still apply.",
  "risky-only": "Reading shared files, looking at the screen and browsing don't ask. Writing, commands, app actions and sends ask unless a rule below allows them.",
};

/**
 * Settings → Desktop access → Permissions: the mode, the person's
 * always-allow rules, and autopilot while it runs. The plugin asks in a
 * system dialog before anything here loosens what HANNAH may do.
 */
export function PermissionsSection({ folders }: { folders: SharedFolder[] }) {
  const [status, setStatus] = useState<PermissionStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [kind, setKind] = useState<"command" | "write">("command");
  const [folderId, setFolderId] = useState("");
  const [pattern, setPattern] = useState("");

  const refresh = useCallback(async () => setStatus(await hannahDesktop().permissionStatus()), []);
  useEffect(() => { void refresh().catch((cause) => setError(errorText(cause))); }, [refresh]);
  useEffect(() => { if (!folderId && folders[0]) setFolderId(folders[0].id); }, [folders, folderId]);

  const act = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      await refresh().catch(() => undefined);
      setBusy(false);
    }
  };

  if (!status) return null;
  return (
    <section className="rounded-xl border border-slate-200 bg-white px-4 py-3" aria-labelledby="permissions-heading">
      <h3 id="permissions-heading" className="flex items-center gap-2 text-sm font-semibold text-ink"><ShieldCheck size={14} /> Permissions</h3>
      <fieldset className="mt-2 space-y-1.5" disabled={busy}>
        <legend className="sr-only">When HANNAH asks</legend>
        {(Object.keys(status.modes) as PermissionMode[]).map((mode) => (
          <label key={mode} className="flex items-start gap-2 text-sm text-ink">
            <input type="radio" name="permission-mode" className="mt-1" checked={status.mode === mode} onChange={() => void act(() => hannahDesktop().setPermissionMode({ mode }))} />
            <span>
              <span className="font-medium">{status.modes[mode]}</span>
              <span className="block text-xs leading-5 text-slate-600">{modeHelp[mode]}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <p className="mt-2 text-xs leading-5 text-slate-600">
        Session autopilot is per task: ask HANNAH to take care of something “without asking”, and she asks you once, in a system dialog that shows the task, the folders, the apps, the MCP servers and the time limit (30 minutes unless you agree to another). Paying, deleting outside the shared folders, destructive commands (rm -rf, sudo, git push --force, curl | sh, disk tools), MCP tools that always ask, 2FA codes, CAPTCHAs, passkeys, password managers and System Settings always ask, in every mode. Autopilot ends when the task is done, the time is up, you press Stop or {status.stopShortcut}, the screen locks, the computer sleeps or HANNAH quits.
      </p>

      <h4 className="mt-3 text-xs font-semibold uppercase tracking-wide text-slate-500">Always allowed</h4>
      {status.rules.length === 0 ? (
        <p className="mt-1 text-xs text-slate-600">No rules yet.</p>
      ) : (
        <ul className="mt-1 space-y-1.5" aria-label="Always-allow rules">
          {status.rules.map((rule) => (
            <li key={rule.id} className="flex items-center justify-between gap-3 rounded-xl border border-slate-200 px-3 py-2">
              <span className="min-w-0 truncate text-xs text-slate-800">
                {rule.kind === "mcp-tool"
                  ? <><span className="font-mono">{rule.tool}</span><span className="text-slate-500"> from the MCP server {rule.server}</span></>
                  : <>
                    {rule.kind === "command"
                      ? <><Terminal size={12} className="mr-1.5 inline" /><span className="font-mono">{rule.command}{rule.match === "prefix" ? "*" : ""}</span></>
                      : "Write files"}
                    <span className="text-slate-500"> in {rule.folder}</span>
                  </>}
              </span>
              <button type="button" className="btn-ghost text-rose-700" disabled={busy} onClick={() => void act(() => hannahDesktop().removePermissionRule({ id: rule.id }))} aria-label={rule.kind === "mcp-tool" ? `Remove the rule for ${rule.tool} from ${rule.server}` : `Remove the rule for ${rule.command ?? "writing files"} in ${rule.folder}`}><Trash2 size={14} /></button>
            </li>
          ))}
        </ul>
      )}
      {folders.length > 0 && (
        <form
          className="mt-2 flex flex-wrap items-end gap-2 text-xs"
          onSubmit={(event) => {
            event.preventDefault();
            void act(async () => {
              await hannahDesktop().addPermissionRule({ kind, folderId, pattern: kind === "command" ? pattern : undefined });
              setPattern("");
            });
          }}
        >
          <label className="flex flex-col gap-1 text-slate-600">Rule
            <select value={kind} disabled={busy} onChange={(event) => setKind(event.target.value as "command" | "write")} className="rounded-lg border border-slate-200 bg-white px-2 py-1.5">
              <option value="command">Run a command</option>
              <option value="write">Write files</option>
            </select>
          </label>
          {kind === "command" && (
            <label className="flex flex-col gap-1 text-slate-600">Command
              <input value={pattern} disabled={busy} onChange={(event) => setPattern(event.target.value)} placeholder="npm test*  or  git status" className="w-52 rounded-lg border border-slate-200 bg-white px-2 py-1.5 font-mono" />
            </label>
          )}
          <label className="flex flex-col gap-1 text-slate-600">In
            <select value={folderId} disabled={busy} onChange={(event) => setFolderId(event.target.value)} className="rounded-lg border border-slate-200 bg-white px-2 py-1.5">
              {folders.map((folder) => <option key={folder.id} value={folder.id}>{folder.name}</option>)}
            </select>
          </label>
          <button type="submit" className="btn-outline" disabled={busy || (kind === "command" && !pattern.trim())}>Add rule</button>
        </form>
      )}
      <p className="mt-1 text-[11px] text-slate-500">A command ending in * matches it and anything after it, from the next word on: “npm test*” covers “npm test -- --watch”, not “npm testify”. Each rule is confirmed in a system dialog.</p>

      {status.autopilot && <p className="mt-3 text-xs font-medium text-amber-900">Autopilot is on: “{status.autopilot.task}”, until {clock(status.autopilot.expiresAt)}.</p>}
      {error && <p role="alert" className="mt-2 rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-800">{error}</p>}
    </section>
  );
}

/**
 * Always visible while autopilot runs, on every screen of the desktop app:
 * the task, the time left, a Stop button that ends it before the next action,
 * and the live log of what HANNAH did and what still asked.
 */
export function AutopilotBanner() {
  const [autopilot, setAutopilot] = useState<AutopilotState | null>(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    let alive = true;
    const check = () => hannahDesktop().permissionStatus().then((next) => { if (alive) setAutopilot(next.autopilot); }, () => undefined);
    void check();
    const timer = window.setInterval(check, 1500);
    return () => { alive = false; window.clearInterval(timer); };
  }, []);
  if (!autopilot) return null;
  return (
    <div role="status" aria-live="polite" className="fixed left-1/2 top-3 z-50 w-[min(36rem,calc(100vw-2rem))] -translate-x-1/2 rounded-2xl border border-amber-300 bg-amber-50 px-4 py-2 text-xs text-amber-950 shadow-lg">
      <div className="flex items-center gap-3">
        <Plane size={14} className="shrink-0" />
        <span className="min-w-0 flex-1 truncate font-medium">Autopilot: {autopilot.task}</span>
        <span className="shrink-0 text-amber-800">until {clock(autopilot.expiresAt)} · {autopilot.actions} done</span>
        <button type="button" className="shrink-0 rounded-full p-1 hover:bg-amber-100" onClick={() => setOpen((value) => !value)} aria-expanded={open} aria-label={open ? "Hide what HANNAH did" : "Show what HANNAH did"}>{open ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</button>
        <button type="button" className="inline-flex shrink-0 items-center gap-1 rounded-full bg-rose-600 px-3 py-1 font-semibold text-white hover:bg-rose-700" onClick={() => void hannahDesktop().stopAutopilot({ reason: "stopped" }).then(() => setAutopilot(null))}><Square size={12} /> Stop</button>
      </div>
      {open && (
        <ol className="mt-2 max-h-48 space-y-0.5 overflow-y-auto border-t border-amber-200 pt-2" aria-label="What HANNAH did on autopilot">
          {autopilot.log.length === 0 && <li className="text-amber-800">Nothing yet.</li>}
          {autopilot.log.map((entry, index) => (
            <li key={`${entry.at}-${index}`} className="flex gap-2">
              <span className="shrink-0 tabular-nums text-amber-700">{new Date(entry.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</span>
              <span className="min-w-0 truncate"><span className="font-medium">{entry.decision}</span> · {entry.detail}</span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
