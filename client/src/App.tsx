import { lazy, Suspense, useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import LandingPage from "./components/LandingPage";
import ChatUI from "./components/ChatUI";
import AvatarScene, { type AvatarActivity, type AvatarMotion } from "./components/AvatarScene";
import AppShell, { type AppSection } from "./components/AppShell";
import { Robotics } from "./services/Robotics";
import { Devices } from "./services/Devices";
import { REMINDER_FIRED_EVENT, startReminderScheduler, type Reminder } from "./services/ReminderService";
import { startAutomationRunner } from "./services/AutomationService";
import { Diagnostics } from "./services/Diagnostics";
import { startDeviceTaskSync } from "./services/DeviceTasks";
import { startMyDevices } from "./services/MyDevices";
import { startContinuity } from "./services/Continuity";
import { startDesktopWorkflowJobs } from "./services/DesktopWorkflowJobs";
import { startPhoneBridge } from "./services/PhoneBridge";
import { startSiriVoiceLaunch, startWakeWord, WAKE_EVENT } from "./services/WakeWord";
import { startNativeReminders } from "./services/NativeReminders";
import { clearApiSession, getAccountHint, getRememberedKeyHint, getSessionGroqKey, hasApiSession, setApiAccessToken, setSessionGroqKey, syncRememberedKey } from "./services/api";
import { Account } from "./services/Account";
import { resetSyncState, startAccountSync } from "./services/AccountSync";
import { refreshMcpTools } from "./services/McpTools";
import { installConnectorTools } from "./services/Connectors";
import { installUserMcpTools } from "./services/UserMcp";
import { startLocalChannelLoop } from "./services/LocalChannels";
import type { Emotion, InferenceMode } from "./types";
import { legacyHashRedirect, pathForScreen, ROUTE_TITLES, screenForLocation, type AppScreen, type Screen } from "./routes";
import AppWelcome from "./components/AppWelcome";
import { MarketplaceService } from "./services/MarketplaceService";
import { IS_WEBSITE } from "./config/site";
import { signalsFromActivity, useCompanionState, useLastInteraction, usePageHidden, useReportedSignals } from "./services/avatar/companionState";
import { useShareCompanionSignals } from "./services/companionWindow";
import { HannahOSFirstRun, type CharacterChoice } from "./components/firstrun";
import { hideCompanion, showCompanion } from "./services/avatar/companionPrefs";
import { threeDAvailableHere } from "./services/avatar/gpuSupport";
import { ApprovalCenter } from "./services/ApprovalCenter";
import { reportCompanionSignals } from "./services/avatar/companionState";
import { applyPerformanceTier } from "./services/performanceMode";
import { pilotAvailableHere } from "./components/pilot/availability";

// The performance tier (services/performanceMode) goes on <html data-perf> before the first render,
// so a low-end device never paints the expensive glass effects.
applyPerformanceTier();

// Screens other than the landing page, the apps' welcome and chat load when first opened,
// so startup parses only the code the first screen needs.
const IntegrationsPage = lazy(() => import("./components/IntegrationsPage"));
const MarketplacePage = lazy(() => import("./components/MarketplacePage"));
const ModelsPage = lazy(() => import("./components/ModelsPage"));
const AgentsPage = lazy(() => import("./components/AgentsPage"));
const WorkforcePage = lazy(() => import("./components/WorkforcePage"));
const ComputerCenterPage = lazy(() => import("./components/ComputerCenterPage"));
const RoutineCenterPage = lazy(() => import("./components/RoutineCenterPage"));
const SkillLibraryPage = lazy(() => import("./components/SkillLibraryPage"));
const VaultPage = lazy(() => import("./components/VaultPage"));
const TeamCenterPage = lazy(() => import("./components/TeamCenterPage"));
const ArtifactLibraryPage = lazy(() => import("./components/ArtifactLibraryPage"));
const AgentActivityPage = lazy(() => import("./components/AgentActivityPage"));
const AutomationsScreen = lazy(() => import("./components/AutomationsScreen"));
const AgentAccountabilityDashboard = lazy(() => import("./components/AgentAccountabilityDashboard"));
const Dashboard = lazy(() => import("./components/Dashboard"));
const SettingsPage = lazy(() => import("./components/SettingsPage"));
const OperatorPage = lazy(() => import("./components/OperatorPage"));
const RoboticsPage = lazy(() => import("./components/RoboticsPage"));
const EmailSecurityPage = lazy(() => import("./components/EmailSecurityPage"));
const RobotOSPage = lazy(() => import("./components/RobotOSPage"));
const DevicesPage = lazy(() => import("./components/DevicesPage"));
const SystemPage = lazy(() => import("./components/SystemPage"));
const CompanionWindow = lazy(() => import("./components/CompanionWindow"));
const NotFoundPage = lazy(() => import("./components/NotFoundPage"));
const CompanionSettingsSection = lazy(() => import("./components/CompanionSettings").then((module) => ({ default: module.CompanionSettingsSection })));
// HANNAH Pilot (desktop app only): its screen and its Settings section.
const PilotPanel = lazy(() => import("./components/pilot/PilotPanel"));
const PilotSettingsSection = lazy(() => import("./components/pilot/PilotSettings").then((module) => ({ default: module.PilotSettingsSection })));

/** Shown for the moment a screen's code takes to arrive (usually instant once cached). */
function ScreenLoading() {
  return <div className="min-h-[40vh]" role="status" aria-busy="true"><span className="sr-only">Loading…</span></div>;
}

function Lazy({ children }: { children: ReactNode }) {
  return <Suspense fallback={<ScreenLoading />}>{children}</Suspense>;
}

const appSections = new Set<Screen>(["conversation", "companion", "agents", "models", "accountability", "automations", "actions", "robotics", "robot-os", "devices", "settings", "workforce", "computers", "routines", "skills", "vault", "teams", "artifacts", "activity", "email-security", "pilot"]);
const base = import.meta.env.BASE_URL;

function currentScreen(): Screen {
  return screenForLocation(window.location, base);
}

export default function App() {
  // The companion window is a page of its own: none of the app's background work (reminders, sync, wake word) runs in it.
  const [companionOnly] = useState(() => screenForLocation(window.location, base) === "companion-window");
  if (companionOnly) return <Lazy><CompanionWindow /></Lazy>;
  return (
    <>
      <MainApp />
      {/* Opens only on HANNAH OS, once, when the Intelligence Service answers (components/firstrun). */}
      <HannahOSFirstRun onCharacterChoice={applyCharacterChoice} />
    </>
  );
}

/** The first run's companion step: show HANNAH (3D where this computer can draw it, 2D otherwise) or hide her. */
function applyCharacterChoice(choice: CharacterChoice) {
  if (choice.show) showCompanion(threeDAvailableHere());
  else hideCompanion();
}

function MainApp() {
  // Old "#/chat" links become "/chat" before anything renders.
  const [screen, setScreen] = useState<Screen>(() => {
    const redirect = legacyHashRedirect(window.location, base);
    if (redirect) window.history.replaceState(null, "", redirect);
    const initial = currentScreen();
    // The apps open straight on chat when they're already connected.
    if (!IS_WEBSITE && initial === "landing" && hasApiSession()) return "conversation";
    return appSections.has(initial) && !hasApiSession() ? "landing" : initial;
  });
  const screenRef = useRef(screen);
  screenRef.current = screen;
  // The apps may open on chat from "/"; keep the address in step with the screen.
  useEffect(() => {
    if (screen !== "not-found" && currentScreen() !== screen && screen === "conversation") {
      window.history.replaceState(null, "", `${pathForScreen(screen, base)}${window.location.search}`);
    }
    // Only on the first render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const [connectRequested, setConnectRequested] = useState(() => appSections.has(currentScreen()) && !hasApiSession());
  // Where a signed-out visitor was going; they land there after connecting.
  const [pendingScreen, setPendingScreen] = useState<AppScreen | null>(() => {
    const initial = currentScreen();
    return appSections.has(initial) && !hasApiSession() ? initial as AppScreen : null;
  });
  const [groqApiKey, setGroqApiKey] = useState(getSessionGroqKey);
  const [emotion, setEmotion] = useState<Emotion>("neutral");
  const [avatarMotion, setAvatarMotion] = useState<AvatarMotion>("loading");
  const [avatarActivity, setAvatarActivity] = useState<AvatarActivity>("idle");
  const [returnScreen, setReturnScreen] = useState<AppScreen>("landing");
  // The companion's state (services/avatar/companionState.ts): chat activity and emotion here;
  // agent tasks, long answers, approvals and errors from anywhere through COMPANION_SIGNAL_EVENT.
  const reportedSignals = useReportedSignals();
  const lastInteractionAt = useLastInteraction();
  const pageHidden = usePageHidden();
  const companionSignals = {
    ...signalsFromActivity(avatarActivity),
    agentTaskRunning: reportedSignals.agentTaskRunning === true,
    explaining: reportedSignals.explaining === true,
    waitingApproval: reportedSignals.waitingApproval === true,
    error: reportedSignals.error === true,
    emotion,
    windowHidden: pageHidden,
  };
  const companionState = useCompanionState(companionSignals, lastInteractionAt);
  useShareCompanionSignals(companionSignals, lastInteractionAt);
  // An action waiting for the user's approval: the companion shows it (watching never declines anything).
  useEffect(() => ApprovalCenter.watch((requests) => reportCompanionSignals({ waitingApproval: requests.length > 0 })), []);
  const preferredMode: InferenceMode = "cloud";

  const navigate = useCallback((next: AppScreen) => {
    // App screens need a connection; ask for one and come back afterwards.
    if (appSections.has(next) && !hasApiSession()) {
      setConnectRequested(true);
      setPendingScreen(next);
      next = "landing";
    }
    setScreen(next);
    const target = pathForScreen(next, base);
    if (window.location.pathname !== target || window.location.hash) {
      window.history.pushState(null, "", `${target}${window.location.search}`);
    }
    // A new screen starts at the top, like a page load.
    window.scrollTo?.(0, 0);
  }, []);

  useEffect(() => {
    // The website's pages (Home, Features, …) set their own titles.
    if (screen !== "landing" || !IS_WEBSITE) document.title = ROUTE_TITLES[screen];
  }, [screen]);

  // Reminders fire while the app is open, on any screen.
  useEffect(() => startReminderScheduler(), []);
  // Which robots the account has decides whether robot tools and the Robot Agent are offered.
  useEffect(() => {
    const load = () => { void Robotics.refresh(); void Devices.refresh(); };
    load();
    window.addEventListener("hannah:account", load);
    return () => window.removeEventListener("hannah:account", load);
  }, []);
  useEffect(() => startAutomationRunner(), []);
  // This start finished: the first screen is on. (Settings → Diagnostics reports starts that didn't.)
  useEffect(() => { Diagnostics.markReady(); }, []);
  // Tasks and approvals from your other signed-in devices.
  useEffect(() => startDeviceTaskSync(), []);
  // This device in your account's device list, and requests from your other devices (handoff, links, "call Mum").
  useEffect(() => startMyDevices(), []);
  useEffect(() => startContinuity(), []);
  // Desktop app: run tasks that server workflows send to this computer (when turned on in Settings → Desktop access).
  useEffect(() => startDesktopWorkflowJobs(), []);
  // Phone app: take call, SMS and contact requests from this account's computers (when paired and turned on).
  useEffect(() => startPhoneBridge(), []);
  // "Hey HANNAH" (if turned on): listen on this device and open a voice turn in chat.
  useEffect(() => startWakeWord(), []);
  useEffect(() => {
    const onWake = () => { if (screenRef.current !== "conversation") navigate("conversation"); };
    window.addEventListener(WAKE_EVENT, onWake);
    return () => window.removeEventListener(WAKE_EVENT, onWake);
  }, [navigate]);
  useEffect(() => startNativeReminders(), []);
  // Signed-in users can have reminders reach their own webhooks.
  useEffect(() => {
    const onFired = (event: Event) => {
      const reminder = (event as CustomEvent<Reminder>).detail;
      if (reminder) Account.emitEvent("reminder.fired", { id: reminder.id, text: reminder.text, dueAt: new Date(reminder.dueAt).toISOString() });
    };
    window.addEventListener(REMINDER_FIRED_EVENT, onFired);
    return () => window.removeEventListener(REMINDER_FIRED_EVENT, onFired);
  }, []);
  // Confirm a remembered account session is still valid, then keep data in sync.
  useEffect(() => {
    void Account.refresh();
    return startAccountSync();
  }, []);
  // Outside MCP tools (operator sessions only), refreshed when the screen changes.
  useEffect(() => {
    if (screen !== "landing") { void refreshMcpTools(); installConnectorTools(); }
  }, [screen]);
  // MCP servers the person added in the desktop app: started once here; Settings installs them again after a change.
  useEffect(() => { void installUserMcpTools(); }, []);
  // iMessage and Signal replies (desktop app, only while a channel is on).
  useEffect(() => startLocalChannelLoop(), []);
  useEffect(() => startSiriVoiceLaunch(), []);
  // HANNAH Pilot: the engine on this computer's host, once (desktop app only; loaded on demand).
  useEffect(() => {
    if (pilotAvailableHere()) void import("./services/pilot/host").then((module) => module.initPilotOnDesktop()).catch(() => undefined);
  }, []);

  useEffect(() => {
    const onPop = () => {
      const next = currentScreen();
      if (appSections.has(next) && !hasApiSession()) {
        // Like navigate(): connecting lands on the screen that was asked for (a menu item or hannah:// link).
        setConnectRequested(true);
        setPendingScreen(next as AppScreen);
        setScreen("landing");
      } else {
        setScreen(next);
      }
    };
    // Landing-page "#section" anchors change only the hash; they stay on the landing page.
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const disconnect = useCallback(() => {
    if (getAccountHint()) {
      void Account.logout().catch(() => {});
      resetSyncState();
    }
    clearApiSession();
    setGroqApiKey("");
    navigate("landing");
  }, [navigate]);

  const reconnect = useCallback(() => {
    clearApiSession();
    setConnectRequested(true);
    navigate("landing");
  }, [navigate]);

  // A key remembered on this browser: confirm once that the server still has the cookie (it expires after 30 days).
  useEffect(() => {
    if (!getRememberedKeyHint()) return;
    void syncRememberedKey().then((still) => {
      if (!still && !hasApiSession() && appSections.has(screenRef.current)) reconnect();
    });
    // Only on the first render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openSecondary = (target: "integrations" | "marketplace") => {
    setReturnScreen(screen === "not-found" ? "landing" : screen);
    navigate(target);
  };

  if (screen === "integrations") return <Lazy><IntegrationsPage onBack={() => navigate(returnScreen === "integrations" ? "landing" : returnScreen)} /></Lazy>;
  if (screen === "marketplace") return <Lazy><MarketplacePage onBack={() => navigate(returnScreen === "marketplace" ? "landing" : returnScreen)} onOpenChat={() => navigate("conversation")} /></Lazy>;

  if (screen === "companion-window") return <Lazy><CompanionWindow /></Lazy>;
  if (screen === "not-found") return <Lazy><NotFoundPage onHome={() => navigate("landing")} onChat={() => navigate("conversation")} /></Lazy>;

  if (screen === "landing" && !IS_WEBSITE) {
    // The apps start on their own welcome screen, not the website's landing page.
    return (
      <AppWelcome
        onStart={({ apiToken, groqApiKey: providerKey }) => {
          setApiAccessToken(apiToken);
          setSessionGroqKey(providerKey);
          setGroqApiKey(providerKey);
          navigate(pendingScreen ?? "conversation");
          setPendingScreen(null);
        }}
      />
    );
  }

  if (screen === "landing") {
    return (
      <LandingPage
        hasSession={hasApiSession()}
        openConnect={connectRequested}
        onConnectHandled={() => setConnectRequested(false)}
        onStart={({ apiToken, groqApiKey: providerKey }) => {
          setApiAccessToken(apiToken);
          setSessionGroqKey(providerKey);
          setGroqApiKey(providerKey);
          navigate(pendingScreen ?? "conversation");
          setPendingScreen(null);
        }}
        onResume={() => { navigate(pendingScreen ?? "conversation"); setPendingScreen(null); }}
        onIntegrations={() => openSecondary("integrations")}
        onMarketplace={() => openSecondary("marketplace")}
        onTry={(prompt, agentId) => {
          // The message waits for the chat; a visitor who isn't connected yet connects first and lands on it.
          if (agentId) { try { MarketplaceService.turnOn(agentId); } catch { /* the chat still opens with the message */ } }
          MarketplaceService.setChatDraft(prompt);
          navigate("conversation");
        }}
      />
    );
  }

  // In the apps "home" is the Dashboard; on the website it's the landing page.
  const shellProps = { active: screen as AppSection, onNavigate: navigate, onHome: () => navigate(IS_WEBSITE ? "landing" : "companion") };

  if (screen === "conversation") {
    return (
      <AppShell {...shellProps} fill>
        <div className="mx-auto flex min-h-0 w-full max-w-6xl flex-1 flex-col p-2 sm:p-4">
          <div className="grid min-h-0 flex-1 grid-cols-1 grid-rows-[auto_minmax(0,1fr)] gap-2 sm:gap-3 lg:grid-cols-[minmax(260px,0.7fr)_minmax(0,1.3fr)] lg:grid-rows-1">
            <section
              role="region"
              aria-label="HANNAH avatar"
              data-emotion={emotion}
              data-avatar-motion={avatarMotion}
              data-avatar-activity={companionState}
              className="tone-lavender relative h-36 overflow-hidden rounded-[1.75rem] border-[6px] border-white/90 shadow-[0_24px_60px_-30px_rgba(38,44,74,0.45)] sm:h-48 lg:h-auto lg:min-h-0"
            >
              <AvatarScene emotion={emotion} activity={companionState} onMotionChange={setAvatarMotion} />
            </section>
            <div className="min-h-0 min-w-0">
              <ChatUI onEmotionChange={setEmotion} onActivityChange={setAvatarActivity} panel groqApiKey={groqApiKey} initialMode={preferredMode} onSessionExpired={reconnect} onOpenMarketplace={() => openSecondary("marketplace")} />
            </div>
          </div>
        </div>
      </AppShell>
    );
  }

  if (screen === "accountability") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <div className="mx-auto max-w-6xl px-3 pb-12 pt-5 sm:px-6 sm:pt-8"><AgentAccountabilityDashboard /></div>
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "agents") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <AgentsPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "workforce") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <WorkforcePage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "computers") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <ComputerCenterPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "routines") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <RoutineCenterPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "skills") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <SkillLibraryPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "vault") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <VaultPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "teams") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <TeamCenterPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "artifacts") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <ArtifactLibraryPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "activity") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <AgentActivityPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "models") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <ModelsPage onOpenChat={() => navigate("conversation")} />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "automations") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <AutomationsScreen />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "actions") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <OperatorPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "email-security") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <EmailSecurityPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "robotics") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <RoboticsPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "robot-os") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <RobotOSPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "devices") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <DevicesPage />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "system") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <SystemPage onOpenRobots={() => navigate("robotics")} />
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "pilot") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          {pilotAvailableHere() ? <PilotPanel /> : (
            <p className="mx-auto max-w-xl px-4 pt-10 text-center text-sm text-slate-600" role="status">Pilot runs in the HANNAH desktop app for Windows, macOS and Linux.</p>
          )}
        </Lazy>
      </AppShell>
    );
  }

  if (screen === "settings") {
    return (
      <AppShell {...shellProps}>
        <Lazy>
          <SettingsPage onDisconnect={disconnect} onGroqKeyChange={setGroqApiKey} />
          <CompanionSettingsSection />
          <PilotSettingsSection />
        </Lazy>
      </AppShell>
    );
  }

  return (
    <AppShell {...shellProps}>
      <Lazy>
        <Dashboard
          onOpenChat={() => navigate("conversation")}
          onOpenMemory={() => navigate("accountability")}
          onOpenAutomations={() => navigate("automations")}
          onOpenMarketplace={() => openSecondary("marketplace")}
          onOpenIntegrations={() => openSecondary("integrations")}
          onOpenSettings={() => navigate("settings")}
        />
      </Lazy>
    </AppShell>
  );
}

