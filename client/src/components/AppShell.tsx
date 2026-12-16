import type { MouseEvent, ReactNode } from "react";
import { BellRing, BookOpen, Bot, Brain, Cpu, LayoutDashboard, Laptop, Lock, MailWarning, MessageSquare, Monitor, MousePointerClick, Plug, Settings2, ShieldCheck, Users, Workflow } from "lucide-react";
import { ReminderToasts } from "./Reminders";
import { AutomationToasts } from "./AutomationToasts";
import { RemoteApprovalToasts } from "./DeviceTasksPanel";
import { ContinuityInbox } from "./ContinuityPanel";
import SecurityAlerts from "./SecurityAlerts";
import WorkforceAlerts from "./WorkforceAlerts";
import { ScreenWatchIndicator } from "./DesktopControlSections";
import { AutopilotBanner } from "./DesktopPermissionsSection";
import { desktopFilesAvailable } from "../services/DesktopFiles";
import { pathForScreen } from "../routes";
import { pilotAvailableHere } from "./pilot/availability";

export type AppSection = "conversation" | "companion" | "agents" | "models" | "accountability" | "automations" | "actions" | "robotics" | "robot-os" | "devices" | "system" | "settings" | "workforce" | "computers" | "routines" | "skills" | "vault" | "email-security" | "pilot";

const allNavItems: Array<{ id: AppSection; label: string; shortLabel: string; Icon: typeof MessageSquare; shown?: () => boolean }> = [
  { id: "conversation", label: "Chat", shortLabel: "Chat", Icon: MessageSquare },
  // HANNAH Pilot: the desktop app only (not the web, phones or HANNAH Lite).
  { id: "pilot", label: "Pilot", shortLabel: "Pilot", Icon: MousePointerClick, shown: pilotAvailableHere },
  { id: "companion", label: "Dashboard", shortLabel: "Home", Icon: LayoutDashboard },
  { id: "agents", label: "Agents", shortLabel: "Agents", Icon: Users },
  { id: "workforce", label: "Workforce", shortLabel: "Teammates", Icon: Bot },
  { id: "computers", label: "Computers", shortLabel: "Computers", Icon: Laptop },
  { id: "routines", label: "Routines", shortLabel: "Routines", Icon: BellRing },
  { id: "skills", label: "Skills", shortLabel: "Skills", Icon: BookOpen },
  { id: "vault", label: "Vault", shortLabel: "Vault", Icon: Lock },
  { id: "email-security", label: "Email security", shortLabel: "Email", Icon: MailWarning },
  { id: "models", label: "Models", shortLabel: "Models", Icon: Cpu },
  { id: "accountability", label: "Memory & style", shortLabel: "Memory", Icon: Brain },
  { id: "automations", label: "Automations", shortLabel: "Flows", Icon: Workflow },
  { id: "actions", label: "Actions", shortLabel: "Actions", Icon: ShieldCheck },
  { id: "robotics", label: "Robots", shortLabel: "Robots", Icon: Bot },
  { id: "robot-os", label: "Robot OS", shortLabel: "Robot OS", Icon: Bot },
  { id: "devices", label: "Devices", shortLabel: "Devices", Icon: Plug },
  { id: "system", label: "This computer", shortLabel: "This PC", Icon: Monitor },
  { id: "settings", label: "Settings", shortLabel: "Settings", Icon: Settings2 },
];

type AppShellProps = {
  active: AppSection;
  onNavigate: (section: AppSection) => void;
  onHome: () => void;
  children: ReactNode;
  /** Chat fills the viewport; other screens scroll. */
  fill?: boolean;
};

/** Open the link in the app unless the user asked for a new tab or window. */
function handleLink(event: MouseEvent<HTMLAnchorElement>, go: () => void) {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  go();
}

const base = import.meta.env.BASE_URL;

export default function AppShell({ active, onNavigate, onHome, children, fill = false }: AppShellProps) {
  const navItems = allNavItems.filter((item) => !item.shown || item.shown());
  const current = navItems.find((item) => item.id === active);
  return (
    <div className={`deck-shell-bg relative flex flex-col ${fill ? "h-[100dvh]" : "h-[100dvh] overflow-y-auto"}`}>
      <header className="sticky top-0 z-30 shrink-0 bg-gradient-to-b from-[#eef0f4] via-[#eef0f4]/95 to-[#eef0f4]/0 px-3 pb-2 pt-[max(0.75rem,env(safe-area-inset-top))] sm:px-6">
        <div className="mx-auto flex h-14 max-w-6xl items-center gap-3 rounded-2xl 2xl:max-w-7xl border border-white/70 bg-white/75 px-3 shadow-[0_12px_30px_-20px_rgba(38,44,74,0.45)] backdrop-blur-xl sm:px-4">
          <a href={pathForScreen("landing", base)} onClick={(event) => handleLink(event, onHome)} className="flex shrink-0 items-center gap-2 rounded-xl px-1.5 py-1 transition hover:bg-white" aria-label="HANNAH home page">
            <span className="logo-ring" aria-hidden="true" />
            <span className="hidden text-sm font-medium text-ink sm:inline">HANNAH</span>
          </a>
          {/* Phones: the current section's name; the tabs live at the bottom. */}
          <span className="min-w-0 flex-1 truncate text-[15px] font-semibold text-ink md:hidden">{current?.label}</span>
          <nav aria-label="App navigation" className="hidden min-w-0 flex-1 items-center justify-center gap-0.5 md:flex">
            {navItems.map(({ id, label, Icon }) => {
              const selected = id === active;
              return (
                <a
                  key={id}
                  href={pathForScreen(id, base)}
                  onClick={(event) => handleLink(event, () => onNavigate(id))}
                  aria-current={selected ? "page" : undefined}
                  title={label}
                  aria-label={label}
                  className={`flex shrink-0 items-center gap-1.5 rounded-xl px-2 py-2 text-[13px] font-medium transition ${selected ? "bg-ink text-white shadow-sm" : "text-slate-500 hover:bg-white hover:text-ink"}`}
                >
                  <Icon size={16} aria-hidden="true" />
                  {/* Icon-only navigation: eighteen sections never fit alongside their names in the bar. */}
                  <span className="hidden">{label}</span>
                </a>
              );
            })}
          </nav>
          <span className="hidden shrink-0 text-xs text-slate-500 2xl:inline">{new Date().toLocaleDateString(undefined, { month: "long", year: "numeric" })}</span>
        </div>
      </header>
      <div className={`relative z-10 ${fill ? "flex min-h-0 flex-1 flex-col" : "flex-1"}`}>{children}</div>
      {/* Phones and small tablets: a bottom tab bar, as on iOS and Android. */}
      <nav aria-label="App navigation" className="sticky bottom-0 z-30 shrink-0 border-t border-slate-200/80 bg-white/90 pb-[env(safe-area-inset-bottom)] backdrop-blur-xl md:hidden">
        <div className="mx-auto grid max-w-2xl grid-cols-10">
          {navItems.map(({ id, label, shortLabel, Icon }) => {
            const selected = id === active;
            return (
              <a
                key={id}
                href={pathForScreen(id, base)}
                onClick={(event) => handleLink(event, () => onNavigate(id))}
                aria-current={selected ? "page" : undefined}
                // The accessible name keeps the short visible text, so screen readers and the label agree.
                aria-label={shortLabel === label ? undefined : `${shortLabel} (${label})`}
                className={`flex min-h-[3.25rem] flex-col items-center justify-center gap-0.5 text-[10px] font-medium tracking-tighter transition ${selected ? "text-brand-700" : "text-slate-600 active:text-ink"}`}
              >
                <Icon size={20} strokeWidth={selected ? 2.4 : 2} aria-hidden="true" />
                <span className="max-w-full truncate">{shortLabel}</span>
              </a>
            );
          })}
        </div>
      </nav>
      <ReminderToasts />
      <AutomationToasts onOpen={() => onNavigate("automations")} onAutomationsScreen={active === "automations"} />
      <RemoteApprovalToasts />
      <ContinuityInbox onNavigate={onNavigate} />
      <WorkforceAlerts />
      <SecurityAlerts />
      {desktopFilesAvailable() && <ScreenWatchIndicator />}
      {desktopFilesAvailable() && <AutopilotBanner />}
    </div>
  );
}
