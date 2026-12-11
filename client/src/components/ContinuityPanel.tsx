/**
 * One HANNAH across your devices, on screen:
 * - ContinuityInbox: requests from your other devices (a chat to continue, a
 *   link or note, something to do here), on every app screen.
 * - ContinueOnDeviceDialog: "Continue on another device" and "Send to device"
 *   from the chat.
 * - YourDevicesPanel: every device signed in to your account; rename one or
 *   sign it out.
 */
import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { Check, Copy, ExternalLink, FileText, Laptop, LogOut, MonitorSmartphone, Pencil, Send, Smartphone, X } from "lucide-react";
import { ACCOUNT_EVENT, isAccountSession } from "../services/api";
import { CONTINUITY_EVENT, Continuity, type DeviceRequest, type HandoffPayload, type SendPayload, type ActionPayload } from "../services/Continuity";
import { CAPABILITY_LABELS, MY_DEVICES_EVENT, MyDevices, type AccountDevice } from "../services/MyDevices";
import { copyText } from "../services/clipboard";
import type { ChatMessage } from "../types";
import type { AppSection } from "./AppShell";

const errorText = (error: unknown) => (error instanceof Error ? error.message : "Something went wrong.");

function useMyDevices() {
  const [state, setState] = useState(() => ({ ...MyDevices.snapshot(), signedIn: isAccountSession() }));
  useEffect(() => {
    const update = () => setState({ ...MyDevices.snapshot(), signedIn: isAccountSession() });
    window.addEventListener(MY_DEVICES_EVENT, update);
    window.addEventListener(ACCOUNT_EVENT, update);
    return () => {
      window.removeEventListener(MY_DEVICES_EVENT, update);
      window.removeEventListener(ACCOUNT_EVENT, update);
    };
  }, []);
  return state;
}

function useContinuity() {
  const [state, setState] = useState(Continuity.snapshot);
  useEffect(() => {
    const update = () => setState(Continuity.snapshot());
    window.addEventListener(CONTINUITY_EVENT, update);
    return () => window.removeEventListener(CONTINUITY_EVENT, update);
  }, []);
  return state;
}

function KindIcon({ kind, size = 14 }: { kind: string; size?: number }) {
  const Icon = kind === "android" || kind === "ios" ? Smartphone : kind === "desktop" || kind === "os" ? Laptop : MonitorSmartphone;
  return <Icon size={size} className="shrink-0 text-slate-500" aria-hidden="true" />;
}

const lastSeen = (at: number) => {
  const minutes = Math.round((Date.now() - at) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 24 ? `${hours} h ago` : new Date(at).toLocaleDateString([], { month: "short", day: "numeric" });
};

// ——— Requests waiting on this device ———

function requestHeading(request: DeviceRequest) {
  if (request.type === "handoff") return `Continue on this device`;
  if (request.type === "action") return `${request.from.name} asks this device`;
  const payload = request.payload as SendPayload;
  return payload.kind === "link" ? `${request.from.name} sent a link` : payload.kind === "file" ? `${request.from.name} sent a file` : `${request.from.name} sent a note`;
}

/** A link, note or file reference after you opened it here: stays until you close it. */
function OpenedCard({ request, onClose }: { request: DeviceRequest; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  const opened = request.payload as SendPayload;
  return (
    <div className="min-w-0">
      <p className="text-xs font-semibold text-slate-600">From {request.from.name}</p>
      {opened.kind === "link" && <a href={opened.url} target="_blank" rel="noopener noreferrer" className="mt-1 block break-all text-sm text-brand-700 underline">{opened.url}</a>}
      {opened.kind === "text" && <p className="mt-1 max-h-40 overflow-y-auto whitespace-pre-wrap break-words text-sm text-ink">{opened.text}</p>}
      {opened.kind === "file" && (
        <p className="mt-1 text-sm text-ink">
          <FileText size={13} className="mr-1 inline" />{opened.name}
          <span className="block text-xs text-slate-600">{opened.path || `It's in your files on ${request.from.name}${opened.documentId ? " and in your account's documents" : ""}.`}</span>
        </p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        {(opened.kind === "text" || opened.kind === "link") && <button type="button" className="btn-outline !py-1.5" onClick={() => void copyText(opened.kind === "text" ? opened.text ?? "" : opened.url ?? "").then(setCopied)}>{copied ? <Check size={14} /> : <Copy size={14} />} {copied ? "Copied" : "Copy"}</button>}
        <button type="button" className="btn-ghost !py-1.5" onClick={onClose}>Done</button>
      </div>
    </div>
  );
}

function RequestCard({ request, onNavigate, onOpened }: { request: DeviceRequest; onNavigate: (section: AppSection) => void; onOpened: (request: DeviceRequest) => void }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");

  const act = async (work: () => Promise<void>) => {
    setBusy(true);
    setNote("");
    try {
      await work();
    } catch (error) {
      setNote(errorText(error));
    } finally {
      setBusy(false);
    }
  };
  const accept = () => act(async () => {
    const taken = await Continuity.claim(request.id);
    if (request.type === "handoff") {
      Continuity.queueForChat({ kind: "open", request: taken, payload: request.payload as HandoffPayload });
      onNavigate("conversation");
    } else if (request.type === "action") {
      Continuity.queueForChat({ kind: "run", request: taken, instruction: (request.payload as ActionPayload).instruction });
      onNavigate("conversation");
    } else {
      const payload = request.payload as SendPayload;
      if (payload.kind === "link" && payload.url) window.open(payload.url, "_blank", "noopener,noreferrer");
      onOpened(request);
    }
  });

  const payload = request.payload;
  return (
    <div className="min-w-0">
      <p className="flex items-center gap-2 text-xs font-semibold text-slate-700"><MonitorSmartphone size={14} /> {requestHeading(request)}</p>
      {request.type === "handoff" && <p className="mt-1 text-sm font-semibold text-ink">“{(payload as HandoffPayload).title || request.title}” from {request.from.name}</p>}
      {request.type === "action" && (
        <>
          {/* The whole request, never cut off: you run exactly what you can read. */}
          <p className="mt-1 whitespace-pre-wrap break-words text-sm font-semibold text-ink">{(payload as ActionPayload).instruction}</p>
          <p className="mt-1 text-xs text-slate-600">HANNAH does it here with this device's own tools, and asks first wherever she normally would.</p>
        </>
      )}
      {request.type === "send" && <p className="mt-1 break-words text-sm text-ink">{request.title}</p>}
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className="btn-primary !py-1.5" disabled={busy} onClick={() => void accept()}>
          {request.type === "handoff" ? "Open here" : request.type === "action" ? "Do it here" : (payload as SendPayload).kind === "link" ? <><ExternalLink size={14} /> Open</> : "Show"}
        </button>
        <button type="button" className="btn-outline !py-1.5" disabled={busy} onClick={() => void act(() => Continuity.decline(request.id))}><X size={14} /> {request.type === "action" ? "Decline" : "Dismiss"}</button>
      </div>
      {note && <p role="alert" className="mt-2 text-xs text-rose-700">{note}</p>}
    </div>
  );
}

/** Requests from your other devices, on every app screen. */
export function ContinuityInbox({ onNavigate }: { onNavigate: (section: AppSection) => void }) {
  const { incoming } = useContinuity();
  const [hidden, setHidden] = useState<string[]>([]);
  // Opened here: no longer waiting on the server, but still on screen until you close it.
  const [opened, setOpened] = useState<DeviceRequest[]>([]);
  const waiting = incoming.filter((request) => !hidden.includes(request.id) && !opened.some((item) => item.id === request.id));
  const shown = [...opened.map((request) => ({ request, opened: true })), ...waiting.map((request) => ({ request, opened: false }))].slice(0, 3);
  if (!shown.length) return null;
  return (
    <div className="pointer-events-none fixed inset-x-3 bottom-24 z-[74] flex flex-col items-center gap-2 sm:inset-x-auto sm:bottom-6 sm:right-5 sm:items-end">
      {shown.map(({ request, opened: isOpen }) => (
        <section key={request.id} role={isOpen ? "status" : "alertdialog"} aria-label={requestHeading(request)} className="pointer-events-auto relative w-full max-w-sm rounded-2xl border border-brand-100 bg-white/95 p-4 pr-10 shadow-[0_24px_60px_-30px_rgba(38,44,74,0.55)] backdrop-blur">
          {!isOpen && <button type="button" aria-label="Hide for now" onClick={() => setHidden((current) => [...current, request.id])} className="absolute right-2 top-2 rounded-lg p-1.5 text-slate-400 hover:bg-slate-100"><X size={13} /></button>}
          {isOpen
            ? <OpenedCard request={request} onClose={() => setOpened((current) => current.filter((item) => item.id !== request.id))} />
            : <RequestCard request={request} onNavigate={onNavigate} onOpened={(item) => setOpened((current) => [...current, item])} />}
        </section>
      ))}
    </div>
  );
}

// ——— From the chat: continue elsewhere, or send something ———

type ChatToHand = { chatId: string; projectId: string | null; messages: ChatMessage[]; title: string; researchId?: string | null };

export function ContinueOnDeviceDialog({ open, onClose, chat }: { open: boolean; onClose: () => void; chat: ChatToHand }) {
  const { devices, signedIn } = useMyDevices();
  const { sent } = useContinuity();
  const [mode, setMode] = useState<"continue" | "send">("continue");
  const [target, setTarget] = useState("");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [sentId, setSentId] = useState<string | null>(null);
  const others = devices.filter((device) => device.signedIn && device.id !== MyDevices.thisId());

  useEffect(() => {
    if (!open) return;
    setError("");
    setSentId(null);
    setText("");
    void MyDevices.refresh();
  }, [open]);
  useEffect(() => {
    if (!others.some((device) => device.id === target)) setTarget(others.find((device) => device.online)?.id ?? others[0]?.id ?? "");
  }, [others, target]);

  if (!open) return null;
  const status = sentId ? sent.find((item) => item.id === sentId) : null;
  const chosen = others.find((device) => device.id === target);

  const submit = async () => {
    if (!chosen) return;
    setBusy(true);
    setError("");
    try {
      if (mode === "continue") {
        const { request } = await Continuity.handoffChat(chosen.id, chat);
        setSentId(request.id);
      } else {
        const value = text.trim();
        if (!value) throw new Error("Type a link or a note to send.");
        const isLink = /^https?:\/\/\S+$/i.test(value);
        const { request } = await Continuity.sendToDevice(chosen.id, isLink ? { kind: "link", url: value } : { kind: "text", text: value });
        setSentId(request.id);
      }
    } catch (sendError) {
      setError(errorText(sendError));
    } finally {
      setBusy(false);
    }
  };

  const statusLine = !status ? "" : status.status === "done" ? `Opened on ${status.claimedBy?.name ?? chosen?.name}.` : status.status === "pending" ? `Sent. Open HANNAH on ${chosen?.name ?? "that device"} and tap the card there.` : status.status === "declined" ? `Dismissed on ${status.claimedBy?.name ?? chosen?.name}.` : status.status === "expired" ? "Nobody opened it in time." : `It's ${status.status}.`;

  return createPortal(
    <div className="fixed inset-0 z-[80] flex items-center justify-center overflow-y-auto bg-ink/60 p-4 backdrop-blur-md" onMouseDown={(event) => { if (event.target === event.currentTarget && !busy) onClose(); }}>
      <section role="dialog" aria-modal="true" aria-labelledby="continue-title" className="relative my-auto w-full max-w-md rounded-3xl border border-slate-200 bg-white shadow-soft-lg" data-testid="continue-dialog">
        <div className="p-5 sm:p-7">
          <button type="button" aria-label="Close" onClick={onClose} disabled={busy} className="absolute right-4 top-4 flex h-9 w-9 items-center justify-center rounded-xl border border-slate-200 text-slate-500 hover:bg-slate-50 disabled:opacity-40"><X size={15} /></button>
          <span className="flex h-11 w-11 items-center justify-center rounded-2xl border border-brand-100 bg-brand-50 text-brand-600"><MonitorSmartphone size={18} /></span>
          <h2 id="continue-title" className="mt-4 font-['Manrope'] text-xl font-semibold text-ink">Your other devices</h2>

          {!signedIn ? (
            <p className="mt-4 rounded-xl border border-amber-200 bg-amber-50 p-3 text-[13px] text-amber-900">Sign in with the same account on each device (Settings → Account) to continue chats on them.</p>
          ) : others.length === 0 ? (
            <p className="mt-4 text-[13px] leading-6 text-slate-600">No other device is signed in to your account yet. Open HANNAH on your phone or computer and sign in with the same account; it shows up here.</p>
          ) : (
            <div className="mt-4 space-y-4">
              <div role="tablist" aria-label="What to do" className="flex gap-1 rounded-xl bg-slate-100 p-1 text-[13px] font-medium">
                {([["continue", "Continue this chat"], ["send", "Send a link or note"]] as const).map(([value, label]) => (
                  <button key={value} type="button" role="tab" aria-selected={mode === value} onClick={() => { setMode(value); setSentId(null); }} className={`flex-1 rounded-lg px-3 py-1.5 ${mode === value ? "bg-white text-ink shadow-sm" : "text-slate-600"}`}>{label}</button>
                ))}
              </div>
              <fieldset>
                <legend className="text-[13px] font-medium text-ink">On</legend>
                <ul className="mt-2 space-y-1.5">
                  {others.map((device) => (
                    <li key={device.id}>
                      <label className={`flex items-center gap-2.5 rounded-xl border px-3 py-2 text-[13px] ${target === device.id ? "border-brand-300 bg-brand-50" : "border-slate-200"}`}>
                        <input type="radio" name="continue-target" checked={target === device.id} onChange={() => setTarget(device.id)} />
                        <KindIcon kind={device.kind} />
                        <span className="min-w-0 flex-1 truncate font-medium text-ink">{device.name}</span>
                        <span className={`shrink-0 text-xs ${device.online ? "text-emerald-700" : "text-slate-500"}`}>{device.online ? "Online" : `Seen ${lastSeen(device.lastSeenAt)}`}</span>
                      </label>
                    </li>
                  ))}
                </ul>
              </fieldset>
              {mode === "continue" ? (
                <p className="text-[12.5px] leading-5 text-slate-600">This chat syncs first, then {chosen?.name ?? "the device"} shows a card; tap it there to pick up at the same message.</p>
              ) : (
                <label className="block text-[13px] font-medium text-ink">
                  Link or note
                  <textarea value={text} onChange={(event) => setText(event.target.value)} rows={3} maxLength={4000} className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-[13px]" placeholder="https://… or a note" />
                </label>
              )}
              <button type="button" onClick={() => void submit()} disabled={busy || !chosen} className="inline-flex min-h-11 w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-brand-600 to-violet-600 px-5 text-[13px] font-bold text-white disabled:opacity-50">
                <Send size={14} /> {busy ? (mode === "continue" ? "Syncing…" : "Sending…") : mode === "continue" ? `Continue on ${chosen?.name ?? "device"}` : `Send to ${chosen?.name ?? "device"}`}
              </button>
              {statusLine && <p role="status" className="text-[13px] text-emerald-800">{statusLine}</p>}
            </div>
          )}
          {error && <p role="alert" className="mt-3 text-[13px] text-rose-700">{error}</p>}
        </div>
      </section>
    </div>,
    document.body,
  );
}

// ——— Settings: your devices ———

function DeviceRow({ device }: { device: AccountDevice }) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(device.name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async (work: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setBusy(false);
    }
  };
  const signOut = () => {
    const question = device.current ? "Sign out of HANNAH on this device?" : `Sign out ${device.name}? It stops syncing at once and needs to sign in again.`;
    if (!window.confirm(question)) return;
    void run(async () => {
      await MyDevices.signOut(device.id);
      if (device.current) window.location.reload();
    });
  };
  return (
    <li className="py-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          {editing ? (
            <form className="flex items-center gap-1.5" onSubmit={(event) => { event.preventDefault(); void run(async () => { await MyDevices.rename(device.id, name); setEditing(false); }); }}>
              <input aria-label={`New name for ${device.name}`} value={name} maxLength={60} onChange={(event) => setName(event.target.value)} className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-sm text-ink" autoFocus />
              <button type="submit" className="btn-ghost !px-2 !py-1 text-xs" disabled={busy}>Save</button>
              <button type="button" className="btn-ghost !px-2 !py-1 text-xs" onClick={() => setEditing(false)}>Cancel</button>
            </form>
          ) : (
            <p className="flex items-center gap-2 text-sm font-semibold text-ink">
              <KindIcon kind={device.kind} /> <span className="truncate">{device.name}</span>
              {device.current && <span className="rounded-full bg-brand-50 px-2 py-0.5 text-[11px] font-semibold text-brand-700">This device</span>}
            </p>
          )}
          <p className="mt-0.5 text-xs text-slate-600">
            <span className={device.online ? "font-medium text-emerald-700" : ""}>{!device.signedIn ? "Signed out" : device.online ? "Online" : `Last seen ${lastSeen(device.lastSeenAt)}`}</span>
            {device.platform ? ` · ${device.platform}` : ""}{device.appVersion ? ` · HANNAH ${device.appVersion}` : ""}
          </p>
          {device.capabilities.length > 0 && <p className="mt-0.5 text-xs text-slate-500">Can do: {device.capabilities.map((item) => CAPABILITY_LABELS[item] ?? item).join(", ")}</p>}
        </div>
        {!editing && (
          <div className="flex shrink-0 gap-1.5">
            <button type="button" className="btn-ghost !px-2 !py-1 text-xs" onClick={() => { setName(device.name); setEditing(true); }} aria-label={`Rename ${device.name}`}><Pencil size={12} /> Rename</button>
            <button type="button" className="btn-ghost !px-2 !py-1 text-xs text-rose-700" disabled={busy} onClick={signOut} aria-label={device.signedIn ? `Sign out ${device.name}` : `Remove ${device.name}`}><LogOut size={12} /> {device.signedIn ? "Sign out" : "Remove"}</button>
          </div>
        )}
      </div>
      {error && <p role="alert" className="mt-1 text-xs text-rose-700">{error}</p>}
    </li>
  );
}

/** Every device signed in to your account: online or when last seen, what it can do; rename it or sign it out. */
export function YourDevicesPanel() {
  const { devices, signedIn, error } = useMyDevices();
  useEffect(() => {
    if (signedIn) void MyDevices.register().then(() => MyDevices.refresh());
  }, [signedIn]);
  if (!signedIn) return <p className="text-sm text-slate-600">Sign in above on each of your devices to see them here.</p>;
  return (
    <div>
      {devices.length === 0 ? (
        <p className="text-sm text-slate-600">Loading your devices…</p>
      ) : (
        <ul className="divide-y divide-slate-100" aria-label="Your devices">
          {devices.map((device) => <DeviceRow key={device.id} device={device} />)}
        </ul>
      )}
      {error && <p className="mt-2 text-xs text-rose-700">{error}</p>}
    </div>
  );
}
