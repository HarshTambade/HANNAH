/**
 * The optional desktop home: companion, quick actions, running agents, open
 * tasks, resources, approvals and notifications, devices, and projects with
 * recent work. It sits on the dashboard and replaces nothing. The person can
 * hide the whole grid ("Hide home cards", remembered on this device); while
 * hidden, no card loads, polls or renders the 3D companion.
 *
 * Each card loads on its own (services/desktopHome.ts) and sits inside its
 * own error boundary, so a source that is down, slow or answers oddly only
 * changes that card to "unavailable" with the reason.
 */
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { ACCOUNT_EVENT, isAccountSession } from "../../services/api";
import { PROJECTS_EVENT } from "../../services/Projects";
import { hasHannahOSBridge } from "../../services/HannahOS";
import { loadDevices, loadNotifications, loadProjects, loadResources, loadWorkforce, quickActions, type QuickAction } from "../../services/desktopHome";
import { CardBoundary } from "./CardBoundary";
import { homeDeps } from "./homeDeps";
import { useHomeCard } from "./useHomeCard";
import { openTarget } from "./navigate";
import { CompanionCard } from "./CompanionCard";
import { QuickActionsCard } from "./QuickActionsCard";
import { AgentsCard, TasksCard } from "./WorkCards";
import { ResourcesCard } from "./ResourcesCard";
import { NotificationsCard } from "./NotificationsCard";
import { DevicesCard } from "./DevicesCard";
import { ProjectsCard } from "./ProjectsCard";

export type DesktopHomeProps = {
  companionStatus: string;
  companionTone: "green" | "amber" | "red" | "slate";
  hasHistory: boolean;
  onOpenChat: () => void;
};

export const HOME_HIDDEN_KEY = "hannah.home.cardsHidden.v1";

export function readHomeHidden() {
  try { return window.localStorage.getItem(HOME_HIDDEN_KEY) === "1"; } catch { return false; }
}

export default function DesktopHome(props: DesktopHomeProps) {
  const [hidden, setHidden] = useState(readHomeHidden);
  const toggle = () => {
    const next = !hidden;
    setHidden(next);
    try { window.localStorage.setItem(HOME_HIDDEN_KEY, next ? "1" : "0"); } catch { /* remembered for this page only */ }
  };
  return <HomeView hidden={hidden} onToggle={toggle}>{hidden ? null : <HomeGrid {...props} />}</HomeView>;
}

/** The home's heading and its show/hide control; the grid itself is the child. */
export function HomeView({ hidden, onToggle, children }: { hidden: boolean; onToggle: () => void; children: ReactNode }) {
  return (
    <section aria-labelledby="home-heading" className="mb-6">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h2 id="home-heading" className={hidden ? "text-sm font-semibold text-slate-700" : "sr-only"}>Home</h2>
        <button type="button" onClick={onToggle} className="btn-ghost ml-auto text-xs">{hidden ? "Show home cards" : "Hide home cards"}</button>
      </div>
      {hidden && <p className="text-xs text-slate-600">Home cards are hidden on this device, so none of them load.</p>}
      {children}
    </section>
  );
}

function HomeGrid({ companionStatus, companionTone, hasHistory, onOpenChat }: DesktopHomeProps) {
  const [signedIn, setSignedIn] = useState(isAccountSession);
  useEffect(() => {
    const sync = () => setSignedIn(isAccountSession());
    window.addEventListener(ACCOUNT_EVENT, sync);
    return () => window.removeEventListener(ACCOUNT_EVENT, sync);
  }, []);
  const key = signedIn ? "in" : "out";
  const onHannahOS = hasHannahOSBridge();

  const work = useHomeCard(() => loadWorkforce(homeDeps), { key, refreshMs: 30_000 });
  const notices = useHomeCard(() => loadNotifications(homeDeps), { key, refreshMs: 30_000 });
  const devices = useHomeCard(() => loadDevices(homeDeps), { key, refreshMs: 60_000 });
  const resources = useHomeCard(() => loadResources(homeDeps), { key, refreshMs: onHannahOS ? 15_000 : 0 });
  const projects = useHomeCard(() => loadProjects(homeDeps), { key, refreshMs: 0 });

  const reloadProjects = projects.reload;
  useEffect(() => {
    const refresh = () => void reloadProjects();
    window.addEventListener(PROJECTS_EVENT, refresh);
    return () => window.removeEventListener(PROJECTS_EVENT, refresh);
  }, [reloadProjects]);

  const pending = notices.result?.state === "ok" ? notices.result.data.approvals.length : null;
  const actions = useMemo(() => quickActions({ signedIn, onHannahOS, pendingApprovals: pending }), [signedIn, onHannahOS, pending]);
  const go = (action: QuickAction) => { if (action.available) openTarget(action.target, onOpenChat); };
  const goTo = (id: string) => { const action = actions.find((item) => item.id === id); if (action) go(action); };
  const openActivity = (hash: string) => openTarget({ kind: "screen", screen: "activity", hash }, onOpenChat);

  return (
    <div className="grid gap-3 sm:gap-4 md:grid-cols-2 xl:grid-cols-3">
      <CardBoundary name="The companion card"><CompanionCard status={companionStatus} statusTone={companionTone} hasHistory={hasHistory} onOpenChat={onOpenChat} /></CardBoundary>
      <CardBoundary name="Quick actions"><QuickActionsCard actions={actions} onRun={go} /></CardBoundary>
      <CardBoundary name="Approvals and notifications"><NotificationsCard result={notices.result} busy={notices.busy} onRefresh={() => void notices.reload()} onReview={() => goTo("approvals")} /></CardBoundary>
      <CardBoundary name="Running agents"><AgentsCard result={work.result} busy={work.busy} onRefresh={() => void work.reload()} onOpen={() => openActivity("#tasks")} /></CardBoundary>
      <CardBoundary name="Open tasks"><TasksCard result={work.result} busy={work.busy} onRefresh={() => void work.reload()} onOpen={() => openActivity("#tasks")} /></CardBoundary>
      <CardBoundary name="Resources"><ResourcesCard result={resources.result} busy={resources.busy} onRefresh={() => void resources.reload()} onOpenSystem={onHannahOS ? () => openTarget({ kind: "screen", screen: "system" }, onOpenChat) : undefined} /></CardBoundary>
      <CardBoundary name="Devices"><DevicesCard result={devices.result} busy={devices.busy} onRefresh={() => void devices.reload()} onOpen={() => openTarget({ kind: "screen", screen: "devices" }, onOpenChat)} /></CardBoundary>
      <CardBoundary name="Projects and recent work"><ProjectsCard result={projects.result} busy={projects.busy} onRefresh={() => void projects.reload()} onOpenChat={onOpenChat} /></CardBoundary>
    </div>
  );
}
