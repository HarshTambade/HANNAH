/**
 * HANNAH's URL routes.
 *
 * Every screen has a real path (/chat, /models, …), so the address bar never
 * shows internal "#/…" identifiers, refresh and direct links work, and the
 * browser's (and Android's) back button walks the app's history. The build
 * writes an index.html for each path (see scripts/appRoutesPlugin.ts) so
 * static hosts, Capacitor and Electron all serve the app at that URL.
 *
 * Old "#/chat"-style links still work: they're rewritten to the path on load.
 * Plain "#section" anchors open the website page that holds that section.
 *
 * The website itself is several pages (Home, Features, Agents, …), all served
 * by the landing screen: LANDING_TAB_PATHS maps each to its address.
 */
export type AppScreen =
  | "landing"
  | "conversation"
  | "companion"
  | "agents"
  | "models"
  | "accountability"
  | "automations"
  | "settings"
  | "integrations"
  | "marketplace"
  | "actions"
  | "robotics"
  | "robot-os"
  | "devices"
  | "system"
  | "workforce"
  | "computers"
  | "routines"
  | "skills"
  | "vault"
  | "teams"
  | "artifacts"
  | "activity"
  | "email-security"
  | "pilot"
  | "companion-window";

export type Screen = AppScreen | "not-found";

export const ROUTE_PATHS: Record<AppScreen, string> = {
  landing: "/",
  conversation: "/chat",
  companion: "/dashboard",
  agents: "/agents",
  models: "/models",
  accountability: "/memory",
  automations: "/automations",
  settings: "/settings",
  integrations: "/integrations",
  marketplace: "/marketplace",
  actions: "/actions",
  robotics: "/robotics",
  "robot-os": "/robot-os",
  devices: "/devices",
  // HANNAH OS: this computer, through its own services (desktop app on HANNAH OS only).
  system: "/system",
  workforce: "/bots",
  computers: "/computers",
  routines: "/routines",
  skills: "/skills",
  vault: "/vault",
  teams: "/teams",
  artifacts: "/artifacts",
  activity: "/activity",
  // Gmail and Outlook protection, through the email security service (email-security/).
  "email-security": "/email-security",
  // HANNAH Pilot: talk, and HANNAH acts on the screen (desktop app only; docs/PILOT.md).
  pilot: "/pilot",
  // HANNAH's character on her own: the desktop app's floating companion window, or a browser tab.
  "companion-window": "/companion",
};

export const ROUTE_TITLES: Record<Screen, string> = {
  landing: "HANNAH — Your Personal AI",
  conversation: "Chat · HANNAH",
  companion: "Dashboard · HANNAH",
  agents: "Agents · HANNAH",
  models: "Models · HANNAH",
  accountability: "Memory & style · HANNAH",
  automations: "Automations · HANNAH",
  settings: "Settings · HANNAH",
  integrations: "Integrations · HANNAH",
  marketplace: "Marketplace · HANNAH",
  actions: "Actions · HANNAH",
  robotics: "Robots · HANNAH",
  "robot-os": "Robot OS · HANNAH",
  devices: "Devices · HANNAH",
  system: "This computer · HANNAH",
  workforce: "AI Workforce · HANNAH",
  computers: "Computer Center · HANNAH",
  routines: "Routine Center · HANNAH",
  skills: "Skill Library · HANNAH",
  vault: "Secure Vault · HANNAH",
  teams: "Team Center · HANNAH",
  artifacts: "Artifact Library · HANNAH",
  activity: "Agent Activity · HANNAH",
  "email-security": "Email security · HANNAH",
  pilot: "Pilot · HANNAH",
  "companion-window": "Companion · HANNAH",
  "not-found": "Page not found · HANNAH",
};

/** The website's pages, each a tab of the landing screen with its own address. */
export type LandingTab = "home" | "features" | "agents" | "hardware" | "os" | "privacy" | "download" | "faq";

export const LANDING_TAB_PATHS: Record<LandingTab, string> = {
  home: "/",
  features: "/features",
  // /agents, /devices, /robots and /download are taken by app screens and the server.
  agents: "/ai-agents",
  hardware: "/robots-and-devices",
  os: "/hannah-os",
  privacy: "/privacy",
  download: "/downloads",
  faq: "/faq",
};

export const LANDING_TAB_TITLES: Record<LandingTab, string> = {
  home: "HANNAH — Your Personal AI",
  features: "Features · HANNAH",
  agents: "AI agents · HANNAH",
  hardware: "Robots and devices · HANNAH",
  os: "HANNAH OS · HANNAH",
  privacy: "Memory and privacy · HANNAH",
  download: "Download · HANNAH",
  faq: "FAQ and support · HANNAH",
};

/**
 * Paths the HANNAH server answers itself, never the web app. On Vercel they're
 * rewritten to the server (vercel.json), the self-hosted server keeps them
 * from the app (server/static-client.js), and Vite proxies them in
 * development. /s/<id> is a shared conversation's public read-only page,
 * rendered by the server with no scripts (server/shares.js), so the build
 * emits no page for it and no app route may start with one of these.
 */
export const SERVER_PATH_PREFIXES = ["/api/", "/v1/", "/mcp", "/download/", "/.well-known/", "/a2a", "/hooks/", "/s/"] as const;

/** Whether a path belongs to the server (see SERVER_PATH_PREFIXES). */
export function isServerPath(path: string) {
  return SERVER_PATH_PREFIXES.some((prefix) => (prefix.endsWith("/") ? path === prefix.slice(0, -1) || path.startsWith(prefix) : path === prefix || path.startsWith(`${prefix}/`)));
}

/** App paths other than "/", for the build to emit an index.html each. */
export const APP_ROUTE_PATHS = Object.values(ROUTE_PATHS).filter((path) => path !== "/");

/** Older names some links used; they open the current screen. */
const ALIASES: Record<string, AppScreen> = { "/conversation": "conversation", "/home": "landing", "/workflows": "automations", "/tasks": "agents", "/permissions": "actions", "/code": "actions", "/robots": "robotics", "/hardware": "devices", "/iot": "devices", "/connectors/callback": "marketplace" };

/** Extra pages the build emits (an index.html each) that open another screen: a connector's sign-in returns to /connectors/callback. */
export const EXTRA_PAGE_PATHS: Record<string, AppScreen> = { "/connectors/callback": "marketplace" };

function normalizePath(pathname: string, base = "/") {
  let path = pathname;
  const prefix = base.endsWith("/") ? base.slice(0, -1) : base;
  if (prefix && path.startsWith(prefix)) path = path.slice(prefix.length) || "/";
  path = path.replace(/\/index\.html$/, "/");
  if (path.length > 1) path = path.replace(/\/+$/, "");
  return path || "/";
}

/** The screen for a location. Legacy "#/route" hashes win over the path. */
export function screenForLocation(location: Pick<Location, "pathname" | "hash">, base = "/"): Screen {
  if (location.hash.startsWith("#/")) {
    const legacy = normalizePath(location.hash.slice(1));
    return screenForPath(legacy) ?? "not-found";
  }
  return screenForPath(normalizePath(location.pathname, base)) ?? "not-found";
}

/** Which website page a location shows ("home" for anything that isn't one). */
export function landingTabForLocation(location: Pick<Location, "pathname">, base = "/"): LandingTab {
  const path = normalizePath(location.pathname, base);
  const match = (Object.entries(LANDING_TAB_PATHS) as Array<[LandingTab, string]>).find(([, value]) => value === path);
  return match?.[0] ?? "home";
}

/** Full URL path for a website page, including the deployment base. */
export function pathForLandingTab(tab: LandingTab, base = "/") {
  const prefix = base.endsWith("/") ? base.slice(0, -1) : base;
  const path = LANDING_TAB_PATHS[tab];
  return path === "/" ? `${prefix}/` : `${prefix}${path}`;
}

function screenForPath(path: string): AppScreen | null {
  if (Object.values(LANDING_TAB_PATHS).includes(path)) return "landing";
  const match = (Object.entries(ROUTE_PATHS) as Array<[AppScreen, string]>).find(([, value]) => value === path);
  return match?.[0] ?? ALIASES[path] ?? null;
}

/** Full URL path for a screen, including the deployment base. */
export function pathForScreen(screen: AppScreen, base = "/") {
  const prefix = base.endsWith("/") ? base.slice(0, -1) : base;
  const path = ROUTE_PATHS[screen];
  return path === "/" ? `${prefix}/` : `${prefix}${path}`;
}

/**
 * If the URL uses a legacy "#/route", the path to replace it with (keeping the
 * query string); otherwise null.
 */
export function legacyHashRedirect(location: Pick<Location, "pathname" | "hash" | "search">, base = "/") {
  if (!location.hash.startsWith("#/")) return null;
  const screen = screenForLocation(location, base);
  return screen === "not-found" ? null : `${pathForScreen(screen, base)}${location.search}`;
}
