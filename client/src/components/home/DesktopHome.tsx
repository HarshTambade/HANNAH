/**
 * The optional desktop home: companion, quick actions, running agents, open
 * tasks, resources, approvals and notifications, devices, and projects with
 * recent work. It sits on the dashboard and replaces nothing.
 *
 * Each card loads on its own (services/desktopHome.ts) and sits inside its
 * own error boundary, so a source that is down, slow or answers oddly only
 * changes that card to "unavailable" with the reason.
 */
import { useEffect, useMemo, useState } from "react";
import { ACCOUNT_EVENT, isAccountSession } from "../../services/api";
import { PROJECTS_EVENT } from "../../services/Projects";
import { hasHannahOSBridge } from "../../services/HannahOS";
import { loadDevices, loadNotifications, loadProjects, loadResources, loadWorkforce, quickActions, type QuickAction } from "../../services/desktopHome";
import { PanelBoundary } from "../robotops/PanelBoundary";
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

export default function DesktopHome({ companionStatus, companionTone, hasHistory, onOpenChat }: DesktopHomeProps) {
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
    <section aria-labelledby="home-heading" className="mb-6">
      <h2 id="home-heading" className="sr-only">Home</h2>
      <div className="grid gap-3 sm:gap-4 md:grid-cols-2 xl:grid-cols-3">
        <PanelBoundary name="The companion card"><CompanionCard status={companionStatus} statusTone={companionTone} hasHistory={hasHistory} onOpenChat={onOpenChat} /></PanelBoundary>
        <PanelBoundary name="Quick actions"><QuickActionsCard actions={actions} onRun={go} /></PanelBoundary>
        <PanelBoundary name="Approvals and notifications"><NotificationsCard result={notices.result} busy={notices.busy} onRefresh={() => void notices.reload()} onReview={() => goTo("approvals")} /></PanelBoundary>
        <PanelBoundary name="Running agents"><AgentsCard result={work.result} busy={work.busy} onRefresh={() => void work.reload()} onOpen={() => openActivity("#tasks")} /></PanelBoundary>
        <PanelBoundary name="Open tasks"><TasksCard result={work.result} busy={work.busy} onRefresh={() => void work.reload()} onOpen={() => openActivity("#tasks")} /></PanelBoundary>
        <PanelBoundary name="Resources"><ResourcesCard result={resources.result} busy={resources.busy} onRefresh={() => void resources.reload()} onOpenSystem={onHannahOS ? () => openTarget({ kind: "screen", screen: "system" }, onOpenChat) : undefined} /></PanelBoundary>
        <PanelBoundary name="Devices"><DevicesCard result={devices.result} busy={devices.busy} onRefresh={() => void devices.reload()} onOpen={() => openTarget({ kind: "screen", screen: "devices" }, onOpenChat)} /></PanelBoundary>
        <PanelBoundary name="Projects and recent work"><ProjectsCard result={projects.result} busy={projects.busy} onRefresh={() => void projects.reload()} onOpenChat={onOpenChat} /></PanelBoundary>
      </div>
    </section>
  );
}
