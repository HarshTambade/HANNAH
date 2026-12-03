/**
 * Opening a settings target from inside the app.
 *
 * Settings has no navigate callback from App, so another screen opens the way
 * the browser's back button does: push the address, then tell App with a
 * popstate event (App.tsx listens and renders the screen for the new path).
 * A section of the Settings page scrolls into view and takes focus.
 */
import type { MouseEvent } from "react";
import { pathForScreen } from "../../routes";
import { targetHref, type SettingsTarget } from "../../services/settingsMap";

const base = import.meta.env.BASE_URL;

export const hrefFor = (target: SettingsTarget) => targetHref(target, { screen: (name) => pathForScreen(name, base) });

/** Focus a section of the Settings page by id. Returns false when it isn't on the page. */
export function focusSection(anchor: string): boolean {
  const element = document.getElementById(anchor);
  if (!element) return false;
  element.scrollIntoView?.({ behavior: "smooth", block: "start" });
  if (!element.hasAttribute("tabindex")) element.setAttribute("tabindex", "-1");
  element.focus({ preventScroll: true });
  return true;
}

/** Open an address inside the app without reloading it. */
export function openInApp(href: string) {
  window.history.pushState(null, "", href);
  window.dispatchEvent(new PopStateEvent("popstate"));
  window.scrollTo?.(0, 0);
}

/** A plain left click on a target's link stays in the app; modified clicks keep the browser's behaviour. */
export function onTargetClick(event: MouseEvent<HTMLAnchorElement>, target: SettingsTarget, before?: () => void) {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  if (target.kind === "section" && window.location.pathname === pathForScreen("settings", base) && focusSection(target.anchor)) {
    event.preventDefault();
    window.history.replaceState(window.history.state, "", `#${target.anchor}`);
    return;
  }
  event.preventDefault();
  before?.();
  openInApp(hrefFor(target));
}
