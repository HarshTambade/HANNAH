import { ArrowRight, Compass, Eye, Hand, Keyboard, LockKeyhole, Mic, MousePointer2, OctagonX, Plug, Radio, ShieldCheck, Zap, type LucideIcon } from "lucide-react";
import type { AnchorHTMLAttributes } from "react";
import { REPOSITORY_URL } from "../../config/project";

/**
 * HANNAH Pilot on the website. Everything here restates docs/PILOT.md; when the spec
 * changes, change this file with it. Live mode is labelled a preview.
 */

/** Where Pilot runs, said the same way everywhere on the site. */
export const PILOT_WHERE = "In the desktop app for Windows, macOS and Linux. Not in HANNAH Lite, the website or the phone apps.";

const STEPS: Array<{ icon: LucideIcon; title: string; text: string }> = [
  { icon: Zap, title: "Instant commands first", text: "“Scroll down”, “next tab”, “zoom in”, “press ctrl+t”, “open Notepad”, “again”: done in about a millisecond, with no model call." },
  { icon: ArrowRight, title: "A plan that streams", text: "Anything else goes to the planner, which sees your screen and the app's numbered elements and writes one step per line. Each step runs the moment its line is complete." },
  { icon: ShieldCheck, title: "The safety gate", text: "Every step, instant or planned, passes HANNAH's permission policy. Sending, deleting, paying and passwords ask first, with a countdown you can cancel. Captchas and 2FA screens are never touched." },
  { icon: Eye, title: "It looks again", text: "After acting, Pilot takes a fresh look and keeps going until the planner says it's done." },
];

const MODES: Array<{ name: string; icon: LucideIcon; text: string; pointer: string; badge?: string }> = [
  { name: "Dry-run", icon: Eye, text: "Plans and shows where it would act. Does nothing.", pointer: "Your pointer stays put" },
  { name: "Background", icon: Hand, badge: "Default", text: "Works through the app's accessibility controls, so another app can stay in front.", pointer: "Your pointer never moves" },
  { name: "Drive", icon: MousePointer2, text: "Real mouse and keyboard, after you allow Drive mode in Settings. Touch the mouse or keyboard and it stops.", pointer: "You can take over at any time" },
  { name: "Guide", icon: Compass, text: "Answers “how do I…?” by pointing, circling or highlighting the spot. Never clicks or types.", pointer: "Your pointer never moves" },
];

/** From docs/PILOT.md, “What leaves your computer”. */
const LEAVES: Array<[string, string, string]> = [
  ["Your screen", "Frames while Pilot runs", "To the provider you picked; the status line says “Screen → provider”"],
  ["Your voice", "Push-to-talk clips", "To your speech-to-text provider, or nowhere with local Whisper"],
  ["The app's text", "The target app's accessibility elements", "To the planner's provider, with the request"],
  ["Password fields", "Never read", "Never sent"],
  ["Timings", "Six clocks per action", "Stay on this device"],
];

/** The connect lines from docs/PILOT.md; Settings → Pilot → MCP shows them with your own token filled in. */
const MCP_SNIPPETS: Array<[string, string]> = [
  ["Claude Code", `claude mcp add --transport http hannah http://127.0.0.1:8766/mcp --header "Authorization: Bearer <token>"`],
  ["Codex (config.toml)", `[mcp_servers.hannah]\ncommand = "node"\nargs = ["<HANNAH>/client/scripts/hannah-pilot-mcp.mjs"]`],
  ["Cursor (mcp.json)", `{ "mcpServers": { "hannah": { "url": "http://127.0.0.1:8766/mcp", "headers": { "Authorization": "Bearer <token>" } } } }`],
];

const MCP_TOOLS = ["hannah_observe", "hannah_run_task", "hannah_task_status", "hannah_tasks", "hannah_act", "hannah_decide", "hannah_stop", "hannah_set_mode"];

export const PILOT_FAQS = [
  {
    q: "What is HANNAH Pilot?",
    a: "Pilot is HANNAH's screen agent in the desktop app for Windows, macOS and Linux. Say or type what you want and HANNAH does it in the app you're using: simple commands like “scroll down” run instantly, anything else is planned step by step while you watch. Every step passes the same safety gate as the rest of HANNAH, and pressing Esc twice stops everything. It isn't in HANNAH Lite, the website or the phone apps.",
  },
  {
    q: "Will Pilot take over my mouse?",
    a: "Not unless you ask it to. Background mode, the default, works through the app's accessibility controls and never moves your pointer. Dry-run only shows what it would do, and Guide only points. Drive mode uses the real mouse and keyboard, needs “Allow Drive mode” in Settings, and stops the moment you touch the mouse or keyboard.",
  },
  {
    q: "What does Pilot send, and to whom?",
    a: "While Pilot runs, your screen, your voice and the text of the app you're using go to the provider you picked, and HANNAH tells you so before the first frame is sent. Pilot's Private mode shares a single app: everything outside its windows is blacked out. Password fields are never read or sent, and timings stay on your device. With local Whisper, your voice doesn't leave the computer.",
  },
  {
    q: "Can Claude Code, Codex or Cursor use HANNAH Pilot?",
    a: "Yes. The desktop app is an MCP server, on 127.0.0.1:8766 with a token from Settings → Pilot → MCP, or over stdio through client/scripts/hannah-pilot-mcp.mjs. Other agents can look at the screen, run tasks, act, change the mode and stop, always through the same safety gate and mode as you.",
  },
] as const;

/** A row for the website's platform table (columns: Web, desktop, Android, iOS). */
export const PILOT_PLATFORM_ROW = ["HANNAH Pilot (screen agent)", "—", "Beta; not in HANNAH Lite", "—", "—"] as const;

type LinkProps = AnchorHTMLAttributes<HTMLAnchorElement>;

function PreviewChip() {
  return <span className="inline-flex shrink-0 items-center rounded-full bg-amber-50 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-900 ring-1 ring-amber-200">Preview</span>;
}

/** Home: a short introduction that links to the full section on the Features page. */
export function PilotTeaser({ link }: { link: LinkProps }) {
  return (
    <section id="pilot-intro" tabIndex={-1} aria-labelledby="pilot-intro-title" className="mx-auto max-w-7xl px-5 py-14 outline-none sm:px-8 sm:py-20 lg:px-12">
      <div className="landing-hero relative grid gap-8 overflow-hidden rounded-[2rem] px-6 py-10 text-white sm:px-10 lg:grid-cols-[1fr_1fr] lg:items-center lg:px-12">
        <div>
          <p className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.18em] text-sky-300"><span className="h-px w-6 bg-sky-300/70" aria-hidden="true" />New · HANNAH Pilot</p>
          <h2 id="pilot-intro-title" className="mt-4 font-display text-[clamp(1.9rem,3.6vw,2.9rem)] font-medium leading-[1.08] tracking-tight text-white">Say it. HANNAH does it on your screen.</h2>
          <p className="mt-4 text-[16px] leading-7 text-slate-300">Ask out loud or type, and HANNAH works in the app in front of you, step by step, through the same safety gate as everything else. Press Esc twice and it all stops.</p>
          <p className="mt-3 text-[13px] text-slate-400">{PILOT_WHERE}</p>
          <a {...link} className="group mt-6 inline-flex min-h-[3rem] items-center gap-2 rounded-2xl bg-white px-5 text-sm font-semibold text-ink transition hover:bg-sky-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-300">
            See how Pilot works <ArrowRight size={15} className="transition group-hover:translate-x-0.5" aria-hidden="true" />
          </a>
        </div>
        <ul className="grid grid-cols-2 gap-2" aria-label="Pilot's four modes">
          {MODES.map(({ name, icon: Icon, text }) => (
            <li key={name} className="rounded-2xl border border-white/10 bg-white/[0.05] p-4">
              <span className="flex items-center gap-2 text-[14px] font-semibold text-white"><Icon size={16} className="text-sky-200" aria-hidden="true" /> {name}</span>
              <span className="mt-1.5 block text-[12.5px] leading-5 text-slate-300">{text}</span>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

/** Features page: the whole story, from docs/PILOT.md. */
export function PilotSection({ providers }: { providers: readonly string[] }) {
  return (
    <>
      <div className="landing-hero relative overflow-hidden text-white">
        <div className="landing-hero-grid pointer-events-none absolute inset-0" aria-hidden="true" />
        <section id="pilot" tabIndex={-1} aria-labelledby="pilot-title" className="relative mx-auto max-w-7xl px-5 py-14 outline-none sm:px-8 sm:py-20 lg:px-12 lg:py-24">
          <div className="max-w-2xl">
            <p className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.18em] text-sky-300"><span className="h-px w-6 bg-sky-300/70" aria-hidden="true" />HANNAH Pilot</p>
            <h2 id="pilot-title" className="mt-4 font-display text-[clamp(1.9rem,3.6vw,2.9rem)] font-medium leading-[1.08] tracking-tight text-white">Say it. HANNAH does it on your screen.</h2>
            <p className="mt-4 text-[16px] leading-7 text-slate-300">Talk or type, and HANNAH works in the app you're using: clicking, typing, scrolling and opening things for you, while you watch each step. It starts before the whole plan is written, and nothing skips the safety gate.</p>
          </div>
          <p className="mt-5 flex flex-wrap items-center gap-2 text-[13px] text-slate-300">
            <span className="inline-flex items-center rounded-full bg-amber-50 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-900 ring-1 ring-amber-200">Beta</span> {PILOT_WHERE}
          </p>

          <h3 className="mt-12 text-[12px] font-semibold uppercase tracking-[0.16em] text-sky-300">How it works</h3>
          <ol className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {STEPS.map(({ icon: Icon, title, text }, index) => (
              <li key={title} className="rounded-2xl border border-white/10 bg-white/[0.05] p-5">
                <span className="flex items-center gap-2">
                  <span className="flex h-8 w-8 items-center justify-center rounded-full bg-sky-400/15 font-mono text-[12px] font-semibold text-sky-200">{index + 1}</span>
                  <Icon size={16} className="text-sky-200" aria-hidden="true" />
                </span>
                <p className="mt-3 text-[15px] font-semibold text-white">{title}</p>
                <p className="mt-1.5 text-[13px] leading-6 text-slate-300">{text}</p>
              </li>
            ))}
          </ol>
          <p className="mt-4 flex items-center gap-2 rounded-2xl border border-rose-300/30 bg-rose-400/10 px-4 py-3 text-[14px] text-rose-100">
            <OctagonX size={17} className="shrink-0 text-rose-200" aria-hidden="true" />
            <span><kbd className="rounded border border-white/25 px-1.5 font-mono text-[12px]">Esc</kbd> <kbd className="rounded border border-white/25 px-1.5 font-mono text-[12px]">Esc</kbd> within a second stops everything, in every mode.</span>
          </p>

          <h3 className="mt-12 text-[12px] font-semibold uppercase tracking-[0.16em] text-sky-300">Four modes</h3>
          <ul className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {MODES.map(({ name, icon: Icon, text, pointer, badge }) => (
              <li key={name} className="flex flex-col rounded-2xl border border-white/10 bg-white/[0.05] p-5">
                <span className="flex items-center gap-2">
                  <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-sky-400/15 text-sky-200"><Icon size={19} strokeWidth={1.8} aria-hidden="true" /></span>
                  {badge && <span className="rounded-full bg-sky-400/20 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-sky-100">{badge}</span>}
                </span>
                <p className="mt-4 text-[16px] font-semibold text-white">{name}</p>
                <p className="mt-1.5 flex-1 text-[13px] leading-6 text-slate-300">{text}</p>
                <p className="mt-3 text-[12px] font-medium text-sky-200">{pointer}</p>
              </li>
            ))}
          </ul>
        </section>
      </div>

      {/* Voice, Live, other agents, models */}
      <section id="pilot-voice" tabIndex={-1} aria-labelledby="pilot-voice-title" className="mx-auto max-w-7xl px-5 py-14 outline-none sm:px-8 sm:py-20 lg:px-12">
        <h2 id="pilot-voice-title" className="sr-only">Pilot: voice, Live mode, other agents and models</h2>
        <div className="grid gap-3 lg:grid-cols-2">
          <article className="rounded-2xl border border-slate-200/80 bg-white p-6">
            <h3 className="flex items-center gap-2 text-[17px] font-semibold text-ink"><Mic size={18} className="text-sky-700" aria-hidden="true" /> Press a key and talk</h3>
            <ul className="mt-3 space-y-2 text-[14px] leading-6 text-slate-600">
              <li className="flex gap-2"><Keyboard size={15} className="mt-1 shrink-0 text-slate-500" aria-hidden="true" /><span>Push to talk: press <kbd className="rounded border border-slate-300 bg-slate-50 px-1 font-mono text-[12px] text-ink">Ctrl+Space</kbd> (or <kbd className="rounded border border-slate-300 bg-slate-50 px-1 font-mono text-[12px] text-ink">Ctrl+Shift+Space</kbd> where that switches keyboard input), talk, and press it again to send. You can change it.</span></li>
              <li className="flex gap-2"><LockKeyhole size={15} className="mt-1 shrink-0 text-slate-500" aria-hidden="true" /><span>Speech-to-text through your provider, or a local Whisper on your own computer: only at 127.0.0.1 or [::1], no key, no proxy.</span></li>
              <li className="flex gap-2"><Radio size={15} className="mt-1 shrink-0 text-slate-500" aria-hidden="true" /><span>Spoken replies are off by default. Turned on, they use your device's own voice, and the talk key or Esc silences them at once.</span></li>
            </ul>
          </article>
          <article className="rounded-2xl border border-slate-200/80 bg-white p-6">
            <h3 className="flex flex-wrap items-center gap-2 text-[17px] font-semibold text-ink"><Radio size={18} className="text-violet-700" aria-hidden="true" /> Live mode <PreviewChip /></h3>
            <p className="mt-3 text-[14px] leading-6 text-slate-600">One realtime model, OpenAI Realtime or Gemini Live, listens continuously and sees your screen while you talk, then acts through the same tools: act, find, check, say, and hand longer work to the planner. It connects with short-lived tokens that HANNAH's server mints.</p>
            <p className="mt-3 text-[13px] leading-6 text-slate-500">Same safety gate, same four modes, same Esc twice. It's a preview: expect rough edges.</p>
          </article>
        </div>

        <div className="mt-3 grid gap-3 lg:grid-cols-[1.15fr_0.85fr]">
          <article className="min-w-0 rounded-2xl border border-slate-200/80 bg-white p-6">
            <h3 className="flex items-center gap-2 text-[17px] font-semibold text-ink"><Plug size={18} className="text-emerald-700" aria-hidden="true" /> Use HANNAH from Claude Code, Codex or Cursor</h3>
            <p className="mt-2 text-[14px] leading-6 text-slate-600">The desktop app is an MCP server, so your coding agent can ask HANNAH to look at the screen and act, through the same gate and mode as you. Connect over stdio with one line, or use the local address and token in Settings → Pilot → MCP.</p>
            <dl className="mt-4 space-y-2">
              {MCP_SNIPPETS.map(([client, command]) => (
                <div key={client} className="overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
                  <dt className="border-b border-slate-800 px-3 py-1.5 text-[11px] font-semibold text-slate-300">{client}</dt>
                  <dd><pre tabIndex={0} aria-label={`Connect ${client} to HANNAH Pilot`} className="overflow-x-auto px-3 py-2.5 font-mono text-[12px] leading-5 text-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-sky-400"><code>{command}</code></pre></dd>
                </div>
              ))}
            </dl>
            <p className="mt-3 text-[12px] leading-5 text-slate-500">Tools: {MCP_TOOLS.map((tool, index) => <span key={tool}><code className="font-mono text-slate-700">{tool}</code>{index < MCP_TOOLS.length - 1 ? ", " : ""}</span>)}.</p>
          </article>
          <article className="rounded-2xl border border-slate-200/80 bg-white p-6">
            <h3 className="text-[17px] font-semibold text-ink">Any model you've connected</h3>
            <p className="mt-2 text-[14px] leading-6 text-slate-600">Pilot's planner runs on the model you choose in HANNAH. It looks at the newest screen frame, so pick one that sees images. Quick yes-or-no checks use a small, fast call, or a heuristic that works offline.</p>
            <ul className="mt-4 flex flex-wrap gap-1.5" aria-label="Providers for Pilot's planner">
              {providers.map((name) => <li key={name} className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[12px] text-slate-700">{name}</li>)}
            </ul>
          </article>
        </div>
      </section>

      {/* What leaves your computer */}
      <section id="pilot-privacy" tabIndex={-1} aria-labelledby="pilot-privacy-title" className="border-y border-slate-200/70 bg-white/60 outline-none">
        <div className="mx-auto grid max-w-7xl gap-10 px-5 py-14 sm:px-8 sm:py-20 lg:grid-cols-[0.8fr_1.2fr] lg:items-start lg:px-12">
          <div>
            <p className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.18em] text-sky-700"><span className="h-px w-6 bg-sky-600/60" aria-hidden="true" />Pilot and your privacy</p>
            <h2 id="pilot-privacy-title" className="section-title mt-3">What leaves your computer.</h2>
            <p className="section-desc">Before the first frame goes out, HANNAH tells you once what it sends and to whom. While Pilot is connected, the status line keeps saying it.</p>
            <div className="mt-6 rounded-2xl border border-emerald-200 bg-emerald-50/70 p-5">
              <p className="flex items-center gap-2 text-[15px] font-semibold text-emerald-900"><LockKeyhole size={16} aria-hidden="true" /> Private mode: one app only</p>
              <p className="mt-1.5 text-[14px] leading-6 text-slate-700">Share a single app. Everything outside its windows is blacked out before it's sent, and Pilot reads that app's controls only.</p>
            </div>
            <a href={`${REPOSITORY_URL}/blob/main/docs/PILOT.md`} target="_blank" rel="noreferrer" className="mt-5 inline-flex items-center gap-1.5 text-[13px] font-semibold text-brand-700 hover:underline">Read the Pilot spec <ArrowRight size={13} aria-hidden="true" /></a>
          </div>
          <div tabIndex={0} role="region" aria-label="What Pilot sends (scrolls sideways)" className="overflow-x-auto rounded-2xl border border-slate-200 bg-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-300">
            <table className="w-full min-w-[36rem] text-left text-[13px]">
              <caption className="sr-only">What Pilot sends while it runs</caption>
              <thead className="bg-slate-50 text-[12px] text-slate-600">
                <tr><th scope="col" className="px-4 py-3 font-semibold">What</th><th scope="col" className="px-4 py-3 font-semibold">When</th><th scope="col" className="px-4 py-3 font-semibold">Where it goes</th></tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {LEAVES.map(([what, when, where]) => (
                  <tr key={what}>
                    <th scope="row" className="px-4 py-3 font-medium text-ink">{what}</th>
                    <td className="px-4 py-3 text-slate-600">{when}</td>
                    <td className="px-4 py-3 text-slate-600">{where}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>
    </>
  );
}
