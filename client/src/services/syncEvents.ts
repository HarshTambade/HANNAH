/**
 * Events between account sync (AccountSync.ts) and the services whose data it
 * writes. Kept apart from AccountSync so a service can listen without loading
 * the account client.
 */

/** Sync wrote data from another device into this one. `detail.keys`: the localStorage keys it wrote. */
export const SYNC_APPLIED_EVENT = "hannah:sync-applied";

/** The account reported changes from the live feed. `detail.namespaces`: what changed (including "deviceTasks"). */
export const ACCOUNT_CHANGES_EVENT = "hannah:account-changes";

export type SyncAppliedDetail = { namespace: string; keys: string[] };

/** Run `fn` when sync writes any of `keys` here. Returns the unsubscribe function. */
export function onSyncApplied(keys: string[], fn: () => void): () => void {
  if (typeof window === "undefined" || typeof window.addEventListener !== "function") return () => undefined;
  const listener = (event: Event) => {
    const detail = (event as CustomEvent<SyncAppliedDetail>).detail;
    if (!detail || detail.keys.some((key) => keys.includes(key))) fn();
  };
  window.addEventListener(SYNC_APPLIED_EVENT, listener);
  return () => window.removeEventListener(SYNC_APPLIED_EVENT, listener);
}

/** Tell sync that a namespace's data changed here, for services without an event of their own. */
export function announceChange(event: string) {
  try {
    window.dispatchEvent(new Event(event));
  } catch {
    // No window events (tests, workers).
  }
}
