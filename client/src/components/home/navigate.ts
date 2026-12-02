import { pathForScreen } from "../../routes";
import { MarketplaceService } from "../../services/MarketplaceService";
import { targetHref, type QuickTarget } from "../../services/desktopHome";

/**
 * Open a quick action's target. Screens go through the address bar and a
 * popstate, the same way the browser's back button moves between screens
 * (App.tsx listens for it; the HANNAH OS screen reads ?ask=1&q= from it).
 * The chat opens through the dashboard's own callback, with the message box
 * prefilled when there is a draft. Nothing is sent or run.
 */
export function openTarget(target: QuickTarget, onOpenChat: () => void) {
  if (target.kind === "chat") {
    if (target.draft) MarketplaceService.setChatDraft(target.draft);
    onOpenChat();
    return;
  }
  const href = targetHref(target, (screen) => pathForScreen(screen, import.meta.env.BASE_URL));
  window.history.pushState(null, "", href);
  window.dispatchEvent(new PopStateEvent("popstate"));
  window.scrollTo?.(0, 0);
}
