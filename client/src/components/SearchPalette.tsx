/**
 * The search palette: Ctrl+K (Cmd+K on a Mac) opens it from anywhere in the
 * app. One query searches screens, settings, this device and, when signed in,
 * the account (services/UniversalSearch.ts), with results grouped by kind.
 *
 * It's a combobox over a listbox: arrows and Page keys move the active result,
 * Home/End do too when the box is empty or with Ctrl held (otherwise they move
 * the text caret), Enter opens it, Escape closes and puts focus back. Tab and
 * Shift+Tab cycle between the search box and the Close button and never leave
 * the dialog. Opening a
 * result only navigates; a HANNAH action is handed to the Ask flow prefilled,
 * where its plan is shown and approved. The palette never runs anything.
 *
 * Mount it once (AppShell/App) with the navigation and Ask handlers.
 */
import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type RefObject } from "react";
import { Search, X } from "lucide-react";
import type { AppScreen } from "../routes";
import { UniversalSearch, type HannahActionSearch, type SearchOutcome, type SearchResult, type SettingsEntry } from "../services/UniversalSearch";

export type SearchPaletteProps = {
  /** Open a screen, optionally at a record (id) or a settings section. */
  onNavigate: (target: { screen: AppScreen; id?: string; section?: string }) => void;
  /** Open the Ask flow with this text in the box. It must not send or run it. */
  onAsk: (prompt: string) => void;
  /** Settings sections to search (the app's settings map). */
  settings?: SettingsEntry[];
  /** HANNAH OS action search, when the desktop bridge is available. */
  hannahOS?: HannahActionSearch | null;
  /** Controlled open state; leave out to let Ctrl/Cmd+K manage it. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
};

const DEBOUNCE_MS = 150;
const EMPTY: SearchOutcome = { query: "", groups: [] };

/** Ctrl+K, or Cmd+K on a Mac; never with Shift or Alt so other shortcuts keep working. */
export function isPaletteShortcut(event: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey" | "shiftKey" | "altKey">) {
  return event.key.toLowerCase() === "k" && (event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey;
}

export type PaletteKeyState = { key: string; ctrlKey?: boolean; activeIndex: number; count: number; query: string };
/**
 * What a key in the search box does: move the active result to an index,
 * open the active result, close, or nothing (let the input handle it).
 */
export type PaletteKeyAction = { type: "move"; to: number } | { type: "choose"; index: number } | { type: "close" } | { type: "none" } | null;

export function paletteKeyAction({ key, ctrlKey = false, activeIndex, count, query }: PaletteKeyState): PaletteKeyAction {
  const last = count - 1;
  const move = (to: number): PaletteKeyAction => (last >= 0 ? { type: "move", to: Math.max(0, Math.min(last, to)) } : { type: "none" });
  switch (key) {
    case "ArrowDown": return move(activeIndex >= last ? 0 : activeIndex + 1);
    case "ArrowUp": return move(activeIndex <= 0 ? last : activeIndex - 1);
    case "Home": return ctrlKey || !query ? move(0) : null;
    case "End": return ctrlKey || !query ? move(last) : null;
    case "PageDown": return move(activeIndex + 5);
    case "PageUp": return move(activeIndex - 5);
    case "Enter": return activeIndex >= 0 && activeIndex <= last ? { type: "choose", index: activeIndex } : { type: "none" };
    case "Escape": return { type: "close" };
    default: return null;
  }
}

/** The focus trap: the next of `count` focusable controls for Tab (or Shift+Tab), wrapping; -1 (not inside) goes to the first or last. */
export function trapTabIndex(current: number, count: number, shift: boolean) {
  if (count <= 0) return -1;
  if (current < 0) return shift ? count - 1 : 0;
  return (current + (shift ? count - 1 : 1)) % count;
}

/** The live-region line under the results. */
export function paletteStatus(text: string, searching: boolean, outcome: SearchOutcome) {
  const count = UniversalSearch.flatten(outcome).length;
  const unavailable = outcome.groups.filter((group) => group.status === "unavailable").map((group) => group.label).join(", ");
  if (!text) return "Type to search. ↑↓ to move, Enter to open, Esc to close.";
  if (searching) return "Searching…";
  if (count) return `${count} result${count === 1 ? "" : "s"}${unavailable ? `; ${unavailable} unavailable` : ""}.`;
  return unavailable ? `No results. ${unavailable} unavailable.` : "No results.";
}

export function SearchPalette({ onNavigate, onAsk, settings, hannahOS, open: controlledOpen, onOpenChange }: SearchPaletteProps) {
  const [ownOpen, setOwnOpen] = useState(false);
  const open = controlledOpen ?? ownOpen;
  const setOpen = useCallback((next: boolean) => {
    if (controlledOpen === undefined) setOwnOpen(next);
    onOpenChange?.(next);
  }, [controlledOpen, onOpenChange]);

  const [query, setQuery] = useState("");
  const [outcome, setOutcome] = useState<SearchOutcome>(EMPTY);
  const [searching, setSearching] = useState(false);
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  const baseId = useId();

  // Ctrl/Cmd+K toggles the palette from anywhere.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!isPaletteShortcut(event)) return;
      event.preventDefault();
      if (!open) returnFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      setOpen(!open);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, setOpen]);

  // Focus the box on open; give focus back and clear on close.
  useEffect(() => {
    if (open) {
      if (!returnFocus.current && document.activeElement instanceof HTMLElement) returnFocus.current = document.activeElement;
      requestAnimationFrame(() => inputRef.current?.focus());
      return;
    }
    setQuery("");
    setOutcome(EMPTY);
    setActive(0);
    const target = returnFocus.current;
    returnFocus.current = null;
    target?.focus?.();
  }, [open]);

  // Search as the person types, dropping answers to older queries.
  useEffect(() => {
    if (!open) return;
    const text = query.trim();
    if (!text) {
      setOutcome(EMPTY);
      setSearching(false);
      return;
    }
    const controller = new AbortController();
    setSearching(true);
    const timer = setTimeout(() => {
      UniversalSearch.search(text, { settings, hannahOS, signal: controller.signal })
        .then((next) => {
          if (controller.signal.aborted) return;
          setOutcome(next);
          setActive(0);
        })
        .catch(() => {
          if (!controller.signal.aborted) setOutcome({ query: text, groups: [] });
        })
        .finally(() => {
          if (!controller.signal.aborted) setSearching(false);
        });
    }, DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [open, query, settings, hannahOS]);

  const flat = useMemo(() => UniversalSearch.flatten(outcome), [outcome]);
  const activeIndex = flat.length ? Math.min(active, flat.length - 1) : -1;

  useEffect(() => {
    if (activeIndex < 0) return;
    document.getElementById(`${baseId}-opt-${activeIndex}`)?.scrollIntoView?.({ block: "nearest" });
  }, [activeIndex, baseId]);

  const choose = useCallback((result: SearchResult) => {
    setOpen(false);
    if (result.target.type === "ask") onAsk(result.target.prompt);
    else onNavigate({ screen: result.target.screen, ...(result.target.id ? { id: result.target.id } : {}), ...(result.target.section ? { section: result.target.section } : {}) });
  }, [onAsk, onNavigate, setOpen]);

  const onKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    const action = paletteKeyAction({ key: event.key, ctrlKey: event.ctrlKey, activeIndex, count: flat.length, query });
    if (!action) return;
    event.preventDefault();
    if (action.type === "move") setActive(action.to);
    else if (action.type === "choose") choose(flat[action.index]);
    else if (action.type === "close") setOpen(false);
  };

  // Tab and Shift+Tab cycle between the box and Close; Escape closes from either.
  const onDialogKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape" && event.target !== inputRef.current) {
      event.preventDefault();
      setOpen(false);
      return;
    }
    if (event.key !== "Tab") return;
    const order = [inputRef.current, closeRef.current].filter((element): element is HTMLInputElement | HTMLButtonElement => !!element);
    const next = trapTabIndex(order.indexOf(document.activeElement as HTMLInputElement | HTMLButtonElement), order.length, event.shiftKey);
    event.preventDefault();
    if (next >= 0) order[next].focus();
  };

  if (!open) return null;

  const text = query.trim();

  return (
    <SearchPaletteView
      baseId={baseId}
      query={query}
      outcome={outcome}
      activeIndex={activeIndex}
      status={paletteStatus(text, searching, outcome)}
      inputRef={inputRef}
      closeRef={closeRef}
      onQueryChange={setQuery}
      onInputKeyDown={onKeyDown}
      onDialogKeyDown={onDialogKeyDown}
      onActivate={(index) => { if (activeIndex !== index) setActive(index); }}
      onChoose={choose}
      onClose={() => setOpen(false)}
    />
  );
}

export type SearchPaletteViewProps = {
  baseId: string;
  query: string;
  outcome: SearchOutcome;
  activeIndex: number;
  status: string;
  inputRef?: RefObject<HTMLInputElement | null>;
  closeRef?: RefObject<HTMLButtonElement | null>;
  onQueryChange: (query: string) => void;
  onInputKeyDown?: (event: ReactKeyboardEvent<HTMLInputElement>) => void;
  onDialogKeyDown?: (event: ReactKeyboardEvent<HTMLDivElement>) => void;
  onActivate: (index: number) => void;
  onChoose: (result: SearchResult) => void;
  onClose: () => void;
};

/** The open palette's markup: a modal dialog with a combobox and a grouped listbox. No state of its own. */
export function SearchPaletteView({ baseId, query, outcome, activeIndex, status, inputRef, closeRef, onQueryChange, onInputKeyDown, onDialogKeyDown, onActivate, onChoose, onClose }: SearchPaletteViewProps) {
  const listId = `${baseId}-list`;
  const optionId = (index: number) => `${baseId}-opt-${index}`;
  const count = UniversalSearch.flatten(outcome).length;
  let index = -1;
  return (
    <div className="fixed inset-0 z-[80] flex items-start justify-center bg-slate-900/40 px-4 pt-[12vh]" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <div role="dialog" aria-modal="true" aria-label="Search HANNAH" onKeyDown={onDialogKeyDown} className="w-full max-w-xl overflow-hidden rounded-2xl border border-slate-200 bg-white text-slate-900 shadow-2xl dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100">
        <div className="flex items-center gap-2 border-b border-slate-200 px-4 dark:border-slate-700">
          <Search size={16} aria-hidden="true" className="shrink-0 text-slate-400" />
          <input
            ref={inputRef}
            type="text"
            role="combobox"
            aria-expanded={count > 0}
            aria-controls={listId}
            aria-autocomplete="list"
            aria-activedescendant={activeIndex >= 0 ? optionId(activeIndex) : undefined}
            aria-label="Search screens, settings, projects, tasks, skills, devices and more"
            placeholder="Search HANNAH…"
            value={query}
            onChange={(event) => onQueryChange(event.target.value)}
            onKeyDown={onInputKeyDown}
            autoComplete="off"
            spellCheck={false}
            maxLength={100}
            className="min-w-0 flex-1 bg-transparent py-3.5 text-[15px] outline-none placeholder:text-slate-400"
          />
          <button ref={closeRef} type="button" onClick={onClose} aria-label="Close search" className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700 dark:hover:bg-slate-800">
            <X size={16} aria-hidden="true" />
          </button>
        </div>

        <ul id={listId} role="listbox" aria-label="Search results" className="max-h-[60vh] overflow-y-auto py-1">
          {outcome.groups.map((group) => {
            const headingId = `${baseId}-group-${group.kind}`;
            return (
              <li key={group.kind} role="presentation">
                <ul role="group" aria-labelledby={headingId}>
                  <li role="presentation" id={headingId} className="flex items-center justify-between px-4 pb-1 pt-3 text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                    <span>{group.label}</span>
                    {group.status === "unavailable" ? <span className="font-normal normal-case tracking-normal text-amber-700 dark:text-amber-400">unavailable</span> : null}
                  </li>
                  {group.results.map((result) => {
                    index += 1;
                    const mine = index;
                    const selected = mine === activeIndex;
                    return (
                      <li
                        key={`${result.kind}:${result.id}`}
                        id={optionId(mine)}
                        role="option"
                        aria-selected={selected}
                        onMouseMove={() => onActivate(mine)}
                        onMouseDown={(event) => event.preventDefault()}
                        onClick={() => onChoose(result)}
                        className={`mx-1 cursor-pointer rounded-lg px-3 py-2 ${selected ? "bg-indigo-50 text-indigo-900 dark:bg-indigo-500/20 dark:text-indigo-100" : ""}`}
                      >
                        <div className="truncate text-[14px]">{result.title}</div>
                        {result.snippet ? <div className="truncate text-[12px] text-slate-500 dark:text-slate-400">{result.snippet}</div> : null}
                        {result.target.type === "ask" ? <div className="text-[11px] text-slate-500">Opens Ask with this filled in; nothing runs until you approve.</div> : null}
                      </li>
                    );
                  })}
                </ul>
              </li>
            );
          })}
        </ul>

        <div aria-live="polite" className="border-t border-slate-200 px-4 py-2 text-[12px] text-slate-500 dark:border-slate-700">
          {status}
        </div>
      </div>
    </div>
  );
}

export default SearchPalette;
