/**
 * What `open` may open: an app or folder name (the host resolves it), an
 * http(s) address, or a mailto draft with only a subject and a body. No DNS,
 * network or app lookup here.
 */

import { hasControl } from "./parser";

// Two letters at least: "C:\\Users" is a Windows folder, not a scheme.
const SCHEME = /^[a-zA-Z][a-zA-Z0-9+.-]+:/;
const DOMAIN = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/i;
const LOCAL_SUFFIX = /\.(app|exe|txt|md|pdf|docx|xlsx|pptx|csv|json|png|jpe?g)$/i;

/** A bare domain ("example.com/path") as an https address; an explicit scheme as is; else null (an app or folder). */
export function instantLink(name: string): string | null {
  const text = String(name ?? "").trim();
  if (!text || /\s/.test(text)) return null;
  if (SCHEME.test(text) && !/^[a-z0-9.-]+:\d+(\/|$)/i.test(text)) return text;
  const host = text.split(/[/#?]/, 1)[0];
  const [domain, port] = host.split(":");
  const bundleId = /^(com|org|net|io)\./i.test(domain) && domain.split(".").length >= 3;
  if (!bundleId && !LOCAL_SUFFIX.test(domain) && DOMAIN.test(domain) && (port === undefined || /^\d{1,5}$/.test(port))) return `https://${text}`;
  return null;
}

/** Why `open` can't open this target, or null when it can. */
export function linkError(target: string): string | null {
  const text = String(target ?? "").trim();
  if (!text) return "Say what to open.";
  if (hasControl(text)) return "That address has control characters.";
  if (!SCHEME.test(text)) return null;
  const scheme = text.slice(0, text.indexOf(":")).toLowerCase();
  if (!["http", "https", "mailto"].includes(scheme)) return "Pilot opens only web addresses (http or https) and email drafts (mailto).";
  if (/[\s\\"<>]|%(?![0-9a-fA-F]{2})/.test(text)) return "That address isn't valid: encode spaces as %20.";
  if (scheme === "mailto") {
    const rest = text.slice(7);
    if (rest.startsWith("//") || rest.includes("#")) return "That email draft isn't valid.";
    const [address, query = ""] = rest.split(/\?(.*)/s, 2);
    if (!/^[^@/:,;?&%\s]+@[\w.-]+$/.test(address)) return "An email draft needs one address.";
    if (query && query.split("&").some((field) => !field.includes("=") || !["subject", "body"].includes(field.split("=")[0].toLowerCase()))) {
      return "An email draft may set only a subject and a body.";
    }
    return null;
  }
  try {
    const url = new URL(text);
    if (!url.hostname || url.username || url.password || url.port === "0") return "That web address isn't valid.";
  } catch {
    return "That web address isn't valid.";
  }
  return null;
}
