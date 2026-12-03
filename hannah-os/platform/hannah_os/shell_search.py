"""HANNAH in the GNOME Shell overview: an org.gnome.Shell.SearchProvider2 over search.query().

GNOME Shell finds the provider from
/usr/share/gnome-shell/search-providers/org.hannah.OS.SearchProvider.ini and starts it
over D-Bus activation (/usr/share/dbus-1/services/org.hannah.OS.SearchProvider.service,
which hands it to the systemd user unit hannah-search-provider.service). It runs as the
signed-in user, so it only ever sees that user's index, skills and apps.

The methods:

    GetInitialResultSet(as terms) -> as         result ids for new terms
    GetSubsearchResultSet(as previous, as terms) -> as   the previous ids that a fresh search for the
                                                         longer terms still finds (so hits matched on
                                                         keywords, desktop ids or categories are kept)
    GetResultMetas(as ids) -> aa{sv}            id, name, description, gicon for each id
    ActivateResult(s id, as terms, u time)      open that one result
    LaunchSearch(as terms, u time)              open HANNAH's ask box with the terms filled in

Activating a result only ever opens something, with a fixed argv and no shell. The
opener is never a child of this service: it is started as a transient unit of the
systemd user manager (LAUNCH_PREFIX: systemd-run --user ... --), so the app it opens
does not inherit this unit's sandbox (AF_UNIX only, the seccomp filter, NoNewPrivileges)
or its cgroup (MemoryMax, and being killed when the provider idle-exits).
ExitType=cgroup keeps that transient unit up until the opened app exits, so an app that
xdg-open hands off to isn't killed when xdg-open returns (systemd 250 or later).

    app                 gtk-launch <desktop id>       (the entry must still be installed and visible)
    file/folder/project xdg-open file://<path>        (checked again: still in the home and reachable;
                                                       a .desktop file or an executable opens its folder
                                                       instead, so a search result never runs a program)
    action              xdg-open hannah://ask?q=<title>  fills HANNAH's ask box, never sends or runs it
    skill / memory / setting   xdg-open hannah://marketplace | hannah://memory | hannah://settings

The file index is never refreshed inside a D-Bus call: the provider queries with
refresh="never" and refreshes a stale index (search.refresh_index) in a background
thread after it has replied, so a keystroke never waits for a walk of the home. Until
the first refresh finishes, file results come from whatever the index already holds.

Memory is left out of the overview by default (OVERVIEW_KINDS): the overview is a
shared, glanceable surface and memories are personal notes.

ShellSearch is the pure logic and is unit-tested with a fake search function. serve()
is the D-Bus glue; it imports PyGObject (gi, Gio, GLib) only when called and says
clearly when it's missing.

UNVERIFIED: the D-Bus glue and GNOME Shell's use of it have not been run on a real
Linux system with GNOME; only the pure logic is tested (on macOS, with fakes).
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from typing import Callable, Dict, Iterable, List, Optional, Sequence
from urllib.parse import quote

from . import search

BUS_NAME = "org.hannah.OS.SearchProvider"
OBJECT_PATH = "/org/hannah/OS/SearchProvider"
INTERFACE = "org.gnome.Shell.SearchProvider2"
OVERVIEW_KINDS = ("app", "setting", "project", "folder", "file", "skill", "action")
MAX_RESULTS = 20
MAX_CACHE = 2000
IDLE_EXIT_SECONDS = 300
DESKTOP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,254}\.desktop")
# Every opener runs as its own transient user unit, outside this service's sandbox and cgroup.
LAUNCH_PREFIX = ("systemd-run", "--user", "--collect", "--quiet", "--slice=app.slice",
                 "--property=ExitType=cgroup", "--")
SCREENS = {"skill": "hannah://marketplace", "memory": "hannah://memory", "setting": "hannah://settings"}

INTERFACE_XML = f"""
<node>
  <interface name="{INTERFACE}">
    <method name="GetInitialResultSet">
      <arg type="as" name="terms" direction="in"/>
      <arg type="as" name="results" direction="out"/>
    </method>
    <method name="GetSubsearchResultSet">
      <arg type="as" name="previous_results" direction="in"/>
      <arg type="as" name="terms" direction="in"/>
      <arg type="as" name="results" direction="out"/>
    </method>
    <method name="GetResultMetas">
      <arg type="as" name="identifiers" direction="in"/>
      <arg type="aa{{sv}}" name="metas" direction="out"/>
    </method>
    <method name="ActivateResult">
      <arg type="s" name="identifier" direction="in"/>
      <arg type="as" name="terms" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
    <method name="LaunchSearch">
      <arg type="as" name="terms" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
  </interface>
</node>
"""


class ShellSearchUnavailable(RuntimeError):
    """PyGObject (gi) or a session bus isn't there, so the provider can't serve."""


def launch_argv(argv: Sequence[str]) -> List[str]:
    """The command that runs argv as a transient unit of the systemd user manager."""
    return list(LAUNCH_PREFIX) + list(argv)


def _spawn(argv: List[str]) -> None:
    """Start argv outside this service: through the user manager, never as a direct child."""
    if shutil.which("systemd-run") is None:
        raise RuntimeError("systemd-run isn't installed, so HANNAH can't open this outside the search provider's "
                           "sandbox; nothing was opened.")
    subprocess.run(launch_argv(argv), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   close_fds=True, timeout=10, check=True)


def _default_search(text: str, kinds: Sequence[str], limit: int) -> List[dict]:
    # Never refresh inside a D-Bus call; ShellSearch.refresh_in_background does that.
    return search.query(text, kinds=kinds, limit=limit, refresh="never")


class ShellSearch:
    """SearchProvider2 behaviour without D-Bus.

    search_fn(text, kinds, limit) returns search.query()-shaped hits. launcher(argv) starts
    a program (a fixed argv, never a shell; the default wraps it in LAUNCH_PREFIX).
    is_reachable(path) and visible_apps() check a result again just before it is opened.
    refresh_fn() brings the file index up to date; it only runs in a background thread.
    """

    def __init__(self, search_fn: Optional[Callable[..., List[dict]]] = None, launcher: Callable[[List[str]], None] = _spawn,
                 kinds: Sequence[str] = OVERVIEW_KINDS, max_results: int = MAX_RESULTS,
                 is_reachable: Optional[Callable[[str], bool]] = None,
                 visible_apps: Optional[Callable[[], Iterable[str]]] = None,
                 action_title: Optional[Callable[[str], Optional[str]]] = None,
                 refresh_fn: Optional[Callable[[], object]] = None):
        self.search_fn = search_fn or _default_search
        self.refresh_fn = refresh_fn or search.refresh_index
        self._refresh_lock = threading.Lock()
        self._refresh_thread: Optional[threading.Thread] = None
        self.launcher = launcher
        self.kinds = tuple(kinds)
        self.max_results = max_results
        self.is_reachable = is_reachable or _reachable_now
        self.visible_apps = visible_apps or _visible_app_ids
        self.action_title = action_title or _action_title
        self.cache: Dict[str, dict] = {}
        self.last_used = time.monotonic()

    # --- the five methods -------------------------------------------------------

    def get_initial_result_set(self, terms: Sequence[str]) -> List[str]:
        self.last_used = time.monotonic()
        text = " ".join(term for term in terms if term).strip()
        if not text:
            return []
        hits = self.search_fn(text, self.kinds, self.max_results)
        self._remember(hits)
        return [hit["id"] for hit in hits][: self.max_results]

    def get_subsearch_result_set(self, previous: Sequence[str], terms: Sequence[str]) -> List[str]:
        """The previous results that a fresh search for the longer terms still finds, in its order.

        Hits are matched on more than their title (a setting's keywords, an app's desktop id and
        categories, an action's id and category, a skill's description), so narrowing by
        re-scoring the visible text would drop right answers. The search runs again instead.
        """
        self.last_used = time.monotonic()
        text = " ".join(term for term in terms if term).strip()
        if not text or not search.tokens(text):
            return []
        wanted = set(previous)
        hits = [hit for hit in self.search_fn(text, self.kinds, self.max_results) if hit["id"] in wanted]
        self._remember(hits)
        return [hit["id"] for hit in hits][: self.max_results]

    def _remember(self, hits: Sequence[dict]) -> None:
        if len(self.cache) > MAX_CACHE:
            self.cache.clear()
        for hit in hits:
            self.cache[hit["id"]] = hit

    # --- the file index, off the request path ------------------------------------

    def refresh_in_background(self) -> Optional[threading.Thread]:
        """Refresh a stale file index in a daemon thread; at most one at a time. Returns the thread started."""
        with self._refresh_lock:
            if self._refresh_thread is not None and self._refresh_thread.is_alive():
                return None
            thread = threading.Thread(target=self._refresh_quietly, name="hannah-search-refresh", daemon=True)
            self._refresh_thread = thread
        thread.start()
        return thread

    def _refresh_quietly(self) -> None:
        try:
            self.refresh_fn()
        except Exception as error:  # a failed refresh leaves the old index; it never stops the provider
            print(f"hannah-search-provider: the file index wasn't refreshed: {error}", file=sys.stderr)

    def get_result_metas(self, ids: Sequence[str]) -> List[Dict[str, str]]:
        self.last_used = time.monotonic()
        metas = []
        for result_id in ids:
            hit = self.cache.get(result_id)
            if hit is None:
                continue
            meta = {"id": result_id, "name": hit.get("title") or result_id,
                    "description": hit.get("subtitle") or "", "gicon": hit.get("icon") or "hannah"}
            metas.append(meta)
        return metas

    def activation_argv(self, result_id: str) -> List[str]:
        """The one program that opens this result, checked now. Raises ValueError when it can't be opened."""
        kind, _, ref = result_id.partition(":")
        if not ref:
            raise ValueError(f"Not a HANNAH search result: {result_id!r}")
        if kind == "app":
            if not DESKTOP_ID.fullmatch(ref) or ref not in set(self.visible_apps()):
                raise ValueError(f"{ref} isn't an installed, visible application.")
            return ["gtk-launch", ref[: -len(".desktop")]]
        if kind in ("file", "folder", "project"):
            if not ref.startswith("/") or "\x00" in ref or not self.is_reachable(ref):
                raise ValueError("That file can't be opened any more (it moved, or isn't reachable by this user).")
            target = ref
            try:
                info = os.lstat(ref)
                runnable = stat.S_ISREG(info.st_mode) and (ref.endswith(".desktop") or info.st_mode & 0o111)
            except OSError:
                runnable = False
            if runnable:
                target = os.path.dirname(ref)   # show it in its folder; never run it
            return ["xdg-open", "file://" + quote(target)]
        if kind == "action":
            title = self.action_title(ref)
            if title is None:
                raise ValueError(f"{ref} isn't a HANNAH action.")
            return ["xdg-open", "hannah://ask?q=" + quote(title, safe="")]
        if kind in SCREENS:
            return ["xdg-open", SCREENS[kind]]
        raise ValueError(f"Not a HANNAH search result: {result_id!r}")

    def activate_result(self, result_id: str, terms: Sequence[str] = (), timestamp: int = 0) -> List[str]:
        self.last_used = time.monotonic()
        argv = self.activation_argv(result_id)
        self.launcher(argv)
        return argv

    def launch_search(self, terms: Sequence[str], timestamp: int = 0) -> List[str]:
        """Open HANNAH's ask box with the terms filled in. It is never sent on its own."""
        self.last_used = time.monotonic()
        text = " ".join(term for term in terms if term).strip()[:2000]
        argv = ["xdg-open", "hannah://ask" + ("?q=" + quote(text, safe="") if text else "")]
        self.launcher(argv)
        return argv


# --- checks against the live system ---------------------------------------------

def _reachable_now(path: str) -> bool:
    try:
        who = search.caller()
        return search.reachable(path, search._home(None, who), who)
    except (search.SearchRefused, OSError):
        return False


def _visible_app_ids() -> List[str]:
    from .apps.desktop import desktop_entries
    return [entry.id for entry in desktop_entries(owners={}) if not entry.no_display and not entry.hidden]


def _action_title(action_id: str) -> Optional[str]:
    from . import catalog  # noqa: F401  registers every action
    from .actions import REGISTRY
    found = REGISTRY.get(action_id)
    return found.title if found is not None and found.runs_as != "never" else None


# --- D-Bus glue (UNVERIFIED on a real GNOME session) ----------------------------

def _gi():
    try:
        import gi
        gi.require_version("Gio", "2.0")
        gi.require_version("GLib", "2.0")
        from gi.repository import Gio, GLib
    except (ImportError, ValueError) as error:
        raise ShellSearchUnavailable("The GNOME Shell search provider needs PyGObject (the python3-gi package); "
                                     f"it isn't available here: {error}") from error
    return Gio, GLib


def serve(logic: Optional[ShellSearch] = None, idle_exit: Optional[float] = IDLE_EXIT_SECONDS) -> int:
    """Own BUS_NAME on the session bus and answer SearchProvider2 calls until idle or the name is lost."""
    Gio, GLib = _gi()
    search.caller()   # refuses root before anything is registered
    logic = logic or ShellSearch()
    node = Gio.DBusNodeInfo.new_for_xml(INTERFACE_XML)
    loop = GLib.MainLoop()

    def on_call(_connection, _sender, _path, _interface, method, parameters, invocation):
        args = parameters.unpack()
        try:
            if method == "GetInitialResultSet":
                reply = GLib.Variant("(as)", (logic.get_initial_result_set(args[0]),))
            elif method == "GetSubsearchResultSet":
                reply = GLib.Variant("(as)", (logic.get_subsearch_result_set(args[0], args[1]),))
            elif method == "GetResultMetas":
                metas = [{key: GLib.Variant("s", value) for key, value in meta.items()} for meta in logic.get_result_metas(args[0])]
                reply = GLib.Variant("(aa{sv})", (metas,))
            elif method == "ActivateResult":
                logic.activate_result(args[0], args[1], args[2])
                reply = None
            elif method == "LaunchSearch":
                logic.launch_search(args[0], args[1])
                reply = None
            else:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
                return
            invocation.return_value(reply)
            if method == "GetInitialResultSet":
                logic.refresh_in_background()   # after the reply: a stale index never delays a keystroke
        except Exception as error:  # every failure goes back to the Shell, never kills the provider
            invocation.return_dbus_error(f"{BUS_NAME}.Error", str(error))

    def on_bus_acquired(connection, _name):
        connection.register_object(OBJECT_PATH, node.interfaces[0], on_call, None, None)

    def on_name_lost(_connection, _name):
        loop.quit()

    logic.refresh_in_background()   # warm the index while the Shell waits for the name
    owner = Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.NONE, on_bus_acquired, None, on_name_lost)

    if idle_exit:
        def check_idle():
            if time.monotonic() - logic.last_used > idle_exit:
                loop.quit()
                return False
            return True
        GLib.timeout_add_seconds(30, check_idle)
    try:
        loop.run()
    finally:
        Gio.bus_unown_name(owner)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    try:
        return serve()
    except (ShellSearchUnavailable, search.SearchRefused) as error:
        print(f"hannah-search-provider: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
