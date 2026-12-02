import { useCallback, useEffect, useRef, useState } from "react";
import { failureReason, unavailable, type CardResult } from "../../services/desktopHome";

/**
 * Loads one card's result and keeps it fresh: on mount, when `key` changes
 * (signing in or out), every `refreshMs` while the window is visible, and
 * when the window regains focus. A loader that throws becomes "unavailable"
 * for this card only.
 */
export function useHomeCard<T>(load: () => Promise<CardResult<T>> | CardResult<T>, { key = "", refreshMs = 60_000 }: { key?: string; refreshMs?: number } = {}) {
  const [result, setResult] = useState<CardResult<T> | null>(null);
  const [busy, setBusy] = useState(false);
  const loader = useRef(load);
  loader.current = load;
  const generation = useRef(0);

  const reload = useCallback(async () => {
    const mine = ++generation.current;
    setBusy(true);
    let next: CardResult<T>;
    try {
      next = await loader.current();
    } catch (error) {
      next = unavailable(failureReason("This card's source", error));
    }
    if (mine !== generation.current) return;
    setResult(next);
    setBusy(false);
  }, []);

  useEffect(() => {
    setResult(null);
    void reload();
    const tick = () => { if (typeof document === "undefined" || document.visibilityState !== "hidden") void reload(); };
    const timer = refreshMs > 0 ? window.setInterval(tick, refreshMs) : undefined;
    window.addEventListener("focus", tick);
    return () => {
      generation.current += 1;
      if (timer !== undefined) window.clearInterval(timer);
      window.removeEventListener("focus", tick);
    };
  }, [key, refreshMs, reload]);

  return { result, busy, reload };
}
