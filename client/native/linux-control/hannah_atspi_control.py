#!/usr/bin/env python3
"""HANNAH's Linux control helper: AT-SPI accessibility.

One request per process, the same protocol as the macOS helper
(client/native/macos-control/HannahControl.swift):

    python3 -I hannah_atspi_control.py <command>

with a JSON object on stdin, answers one JSON object on stdout
({"ok": true, ...} or {"ok": false, "code": "...", "error": "..."}).

It runs as a child of HANNAH's desktop app (electron/dist/control.mjs,
createLinuxAdapter). The rules -- when HANNAH may act, what needs your approval,
which apps are off limits -- live in the app; this helper only observes and acts
as told, and refuses password fields itself.

Semantic only: `observe` returns the active window's accessibility tree (roles,
labels, values, states, actions) with a path for each element (window index in
the application, then child indexes); `press`, `show-menu`, `focus`,
`set-value`, `select-text`, `increment`, `decrement` act on an element by path
through the AT-SPI Action, EditableText, Text, Value and Component interfaces,
after checking it's still the element that was observed (role and label).

Clicks, scrolling, drags, typing and keys are refused. On Wayland there's no
synthetic input without the desktop's RemoteDesktop portal (which needs the
person's consent in a GNOME dialog and isn't built here); X11 input isn't built
either. Quitting another app isn't offered: a signal can't let it ask to save.

Status: unit-tested against a fake Atspi module (test_hannah_atspi_control.py).
UNVERIFIED on a real GNOME session: the GObject-introspection calls follow the
libatspi 2.x API, but nobody has run this against live apps yet. The image
needs python3-gi and gir1.2-atspi-2.0 (HANNAH OS image package P09).
"""

import json
import os
import re
import signal
import sys
import time

# ----- errors and output -----


class HelperError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def fail(code, message):
    raise HelperError(code, message)


class HelperTimeout(BaseException):
    """Raised by the SIGALRM backstop. A BaseException on purpose: safe(), has_state() and
    role_is() swallow Exception from a misbehaving app, and a timeout must get past them so
    the helper stops at its deadline instead of walking or acting on."""

    code = "TIMEOUT"
    message = "The app didn't answer in time."


INPUT_COMMANDS = ("click", "double-click", "right-click", "scroll", "drag", "type", "key")
ELEMENT_COMMANDS = ("press", "show-menu", "focus", "set-value", "select-text", "increment", "decrement")
DEFAULT_TIMEOUT_MS = 12_000  # the app kills the helper at 15 s; answer before that
WINDOW_ROLES = ("FRAME", "WINDOW", "DIALOG", "FILE_CHOOSER", "ALERT", "COLOR_CHOOSER")
DIALOG_ROLES = ("DIALOG", "ALERT", "FILE_CHOOSER", "COLOR_CHOOSER")
INPUT_ROLES = (
    "TEXT", "ENTRY", "PASSWORD_TEXT", "COMBO_BOX", "CHECK_BOX", "RADIO_BUTTON", "TOGGLE_BUTTON",
    "SLIDER", "SPIN_BUTTON", "DATE_EDITOR", "COLOR_CHOOSER", "SWITCH", "EDITBAR", "DOCUMENT_TEXT",
)
TEXT_ROLES = ("LABEL", "STATIC", "HEADING", "PARAGRAPH", "TEXT", "DOCUMENT_TEXT", "TABLE_CELL", "CAPTION")
INTERESTING_ROLES = ("DIALOG", "ALERT", "TABLE", "HEADING", "DOCUMENT_WEB", "DOCUMENT_FRAME")
PRESS_ACTIONS = ("click", "press", "activate", "jump", "toggle", "open", "select")
ERROR_WORDS = re.compile(
    r"\b(error|errors|failed|failure|exception|fatal|cannot|can't|couldn't|unable|denied|invalid|not found|warning)\b",
    re.IGNORECASE,
)

# ----- session type -----


def session_type(env):
    kind = (env.get("XDG_SESSION_TYPE") or "").lower()
    if kind in ("wayland", "x11"):
        return kind
    if env.get("WAYLAND_DISPLAY"):
        return "wayland"
    if env.get("DISPLAY"):
        return "x11"
    return kind or "unknown"


def input_refusal(env):
    if session_type(env) == "wayland":
        return (
            "On Wayland, HANNAH can't send clicks or keystrokes: the desktop allows synthetic input only "
            "through its RemoteDesktop portal, which this helper doesn't use. She uses the app's accessibility "
            "actions instead (press, focus, set-value)."
        )
    return (
        "Clicks and keystrokes aren't built for Linux in HANNAH yet. She uses the app's accessibility actions "
        "instead (press, focus, set-value)."
    )


# ----- Atspi, loaded lazily so the module imports on any system -----

_atspi = None
_missing = None


def atspi():
    """The gi Atspi module, or a HelperError saying what's missing."""
    global _atspi, _missing
    if _atspi is not None:
        return _atspi
    if _missing:
        fail("ACCESSIBILITY_UNAVAILABLE", _missing)
    try:
        import gi  # noqa: WPS433 (lazy on purpose)

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi  # noqa: WPS433
    except (ImportError, ValueError) as error:
        _missing = (
            "The AT-SPI accessibility libraries for Python (python3-gi and gir1.2-atspi-2.0) aren't installed, "
            f"so HANNAH can't read app windows here ({error})."
        )
        fail("ACCESSIBILITY_UNAVAILABLE", _missing)
    if hasattr(Atspi, "init"):
        Atspi.init()
    _atspi = Atspi
    return Atspi


def role_is(element, *names):
    Atspi = atspi()
    try:
        role = element.get_role()
    except Exception:  # an element that went away mid-walk
        return False
    return any(role == getattr(Atspi.Role, name, object()) for name in names)


def has_state(element, name):
    Atspi = atspi()
    try:
        return bool(element.get_state_set().contains(getattr(Atspi.StateType, name)))
    except Exception:
        return False


def safe(call, fallback=None):
    try:
        value = call()
    except Exception:
        return fallback
    return fallback if value is None else value


def clip(value, limit):
    if value is None:
        return None
    text = str(value).replace("\x00", "").strip()
    if not text:
        return None
    return text[:limit] + "…" if len(text) > limit else text


def role_name(element):
    return safe(element.get_role_name, "") or ""


def is_secure(element):
    return role_is(element, "PASSWORD_TEXT")


def children(element):
    count = safe(element.get_child_count, 0)
    result = []
    for index in range(max(0, int(count))):
        result.append(safe(lambda index=index: element.get_child_at_index(index)))
    return result


def label(element):
    """What a person would call it. Never a password field's text."""
    for read in (element.get_name, element.get_description):
        value = clip(safe(read), 200)
        if value:
            return value
    Atspi = atspi()
    labelled_by = getattr(getattr(Atspi, "RelationType", None), "LABELLED_BY", None)
    for relation in safe(element.get_relation_set, []) or []:
        if labelled_by is not None and safe(relation.get_relation_type) == labelled_by:
            for index in range(safe(relation.get_n_targets, 0)):
                target = safe(lambda index=index: relation.get_target(index))
                value = clip(safe(target.get_name) if target else None, 200)
                if value:
                    return value
    return None


def hints(element, name):
    """The description and placeholder text, when they say more than the label. Web views often leave
    a CAPTCHA or one-time-code field unnamed and put what it is only here."""
    found = {}
    description = clip(safe(element.get_description), 200)
    if description and description != name:
        found["description"] = description
    attributes = safe(element.get_attributes, {}) if hasattr(element, "get_attributes") else {}
    placeholder = clip(attributes.get("placeholder-text") if isinstance(attributes, dict) else None, 200)
    if placeholder and placeholder != name:
        found["placeholder"] = placeholder
    return found


def text_of(element, limit):
    iface = safe(element.get_text_iface)
    if not iface:
        return None
    count = safe(iface.get_character_count, 0)
    return clip(safe(lambda: iface.get_text(0, min(int(count), 20_000))), limit)


def value_of(element, limit):
    if is_secure(element):
        return None
    text = text_of(element, limit)
    if text is not None:
        return text
    iface = safe(element.get_value_iface)
    if iface:
        current = safe(iface.get_current_value)
        if current is not None:
            return clip(("%g" % current), limit)
    return None


def action_names(element):
    iface = safe(element.get_action_iface)
    if not iface:
        return []
    names = []
    for index in range(max(0, int(safe(iface.get_n_actions, 0)))):
        name = safe(lambda index=index: iface.get_action_name(index))
        if name:
            names.append(str(name))
    return names


def frame(element):
    Atspi = atspi()
    iface = safe(element.get_component_iface)
    if not iface:
        return None
    rect = safe(lambda: iface.get_extents(Atspi.CoordType.SCREEN))
    if rect is None or rect.width <= 0 or rect.height <= 0:
        return None
    return {"x": int(rect.x), "y": int(rect.y), "width": int(rect.width), "height": int(rect.height)}


def fingerprint(parts):
    """FNV-1a 64, the same as the macOS helper's."""
    value = 0xCBF29CE484222325
    prime = 0x100000001B3
    mask = (1 << 64) - 1
    for part in parts:
        for byte in part.encode("utf-8"):
            value ^= byte
            value = (value * prime) & mask
        value ^= 0x1F
        value = (value * prime) & mask
    return format(value, "x")


# ----- apps and windows -----


def desktop():
    Atspi = atspi()
    root = safe(lambda: Atspi.get_desktop(0))
    if root is None:
        fail("ACCESSIBILITY_UNAVAILABLE", "The AT-SPI accessibility bus isn't reachable, so HANNAH can't read app windows.")
    return root


def applications():
    return [app for app in children(desktop()) if app is not None]


def app_windows(app):
    """(index in the application, window) for each window-like child."""
    return [(index, child) for index, child in enumerate(children(app)) if child is not None and role_is(child, *WINDOW_ROLES)]


def process_name(pid):
    try:
        return os.path.basename(os.readlink(f"/proc/{int(pid)}/exe"))
    except (OSError, ValueError):
        return ""


def app_object(app):
    pid = int(safe(app.get_process_id, 0) or 0)
    name = clip(safe(app.get_name), 200) or ""
    active = any(has_state(window, "ACTIVE") for _, window in app_windows(app))
    return {"name": name, "bundleId": process_name(pid) or name, "pid": pid, "active": active, "hidden": False}


def window_object(window, index):
    result = {
        "index": index,
        "title": clip(safe(window.get_name), 300) or "",
        "role": role_name(window),
        "minimized": has_state(window, "ICONIFIED"),
        "main": has_state(window, "ACTIVE"),
        "active": has_state(window, "ACTIVE"),
    }
    rect = frame(window)
    if rect:
        result["frame"] = rect
    return result


def target_app(options):
    pid = options.get("pid")
    apps = applications()
    if pid is not None:
        for app in apps:
            if int(safe(app.get_process_id, -1) or -1) == int(pid):
                return app
        fail("APP_GONE", "That app isn't running any more (or it doesn't expose accessibility).")
    for app in apps:
        if any(has_state(window, "ACTIVE") for _, window in app_windows(app)):
            return app
    fail("NO_APP", "No app is in front, or the app in front doesn't expose accessibility.")


def focused_window(app):
    listed = app_windows(app)
    for index, window in listed:
        if has_state(window, "ACTIVE"):
            return index, window
    for index, window in listed:
        if not has_state(window, "ICONIFIED"):
            return index, window
    return listed[0] if listed else (None, None)


# ----- observing -----


def observe_window(window, window_index, max_nodes, max_depth, deadline):
    nodes, parts, lines, dialogs, errors = [], [], [], [], []
    focused = None
    visited = 0
    truncated = False
    stack = [(window, [window_index], 0)]
    while stack:
        element, path, depth = stack.pop()
        if element is None:
            continue
        visited += 1
        if visited > max_nodes * 6 or len(nodes) >= max_nodes or time.monotonic() > deadline:
            truncated = True
            break
        secure = is_secure(element)
        role = role_name(element)
        name = label(element)
        value = value_of(element, 600 if role_is(element, *TEXT_ROLES) else 200)
        actions = action_names(element)
        showing = has_state(element, "SHOWING")
        enabled = has_state(element, "ENABLED") or has_state(element, "SENSITIVE")
        is_focused = has_state(element, "FOCUSED")
        dialog = role_is(element, *DIALOG_ROLES)
        interesting = depth > 0 and showing and (
            bool(actions) or role_is(element, *INPUT_ROLES) or name is not None or value is not None or role_is(element, *INTERESTING_ROLES)
        )
        if is_focused and focused is None:
            focused = {"role": role, **({"label": name} if name else {}), **({"secure": True} if secure else {})}
        if interesting:
            node = {"path": ".".join(str(item) for item in path), "role": role}
            if name:
                node["label"] = name
            if value is not None:
                node["value"] = value
            node.update(hints(element, name))
            if secure:
                node["secure"] = True
            if actions:
                node["actions"] = actions
            if not enabled:
                node["enabled"] = False
            if is_focused:
                node["focused"] = True
            if has_state(element, "SELECTED") or has_state(element, "CHECKED"):
                node["selected"] = True
            rect = frame(element)
            if rect:
                node["frame"] = rect
            nodes.append(node)
            parts.append(f"{node['path']}|{role}|{name or ''}|{value or ''}|{enabled}")
            if dialog:
                dialogs.append(name or role)
            for candidate in (name, value):
                if not candidate:
                    continue
                if role_is(element, *TEXT_ROLES):
                    lines.append(candidate)
                if len(errors) < 20 and ERROR_WORDS.search(candidate):
                    errors.append(candidate[:300])
        if depth < max_depth and not secure:
            kids = children(element)
            for index in range(len(kids) - 1, -1, -1):
                stack.append((kids[index], path + [index], depth + 1))
    text = ""
    for line in lines:
        if len(text) + len(line) > 8000:
            break
        text += line + "\n"
    return {"nodes": nodes, "text": text, "parts": parts, "dialogs": dialogs, "errors": errors, "focused": focused, "truncated": truncated}


def look(command, options, deadline):
    app = target_app(options)
    listed = app_windows(app)
    index, window = focused_window(app)
    result = {"app": app_object(app), "windows": [window_object(item, position) for position, item in listed]}
    if window is not None:
        result["window"] = window_object(window, index)
    if command == "observe" and window is not None:
        max_nodes = max(20, min(int(options.get("maxNodes") or 300), 800))
        max_depth = max(3, min(int(options.get("maxDepth") or 30), 60))
        seen = observe_window(window, index, max_nodes, max_depth, deadline)
        result.update({"elements": seen["nodes"], "text": seen["text"], "dialogs": seen["dialogs"], "errors": seen["errors"]})
        if seen["focused"]:
            result["focused"] = seen["focused"]
        if seen["truncated"]:
            result["truncated"] = True
        result["fingerprint"] = fingerprint(seen["parts"] + [json.dumps(result.get("window"), sort_keys=True)])
    return result


# ----- acting on an element -----


def resolve(app, path_text):
    try:
        indexes = [int(part) for part in str(path_text).split(".")]
    except ValueError:
        fail("BAD_INPUT", "An element path looks like 0.3.1.")
    if not indexes:
        fail("BAD_INPUT", "An element path looks like 0.3.1.")
    element = app
    for depth, index in enumerate(indexes):
        kids = children(element)
        if index < 0 or index >= len(kids) or kids[index] is None:
            fail("CHANGED", "That window isn't there any more. Look at the screen again." if depth == 0 else "The interface changed: that element isn't there any more. Look again before acting.")
        element = kids[index]
    return element


def check_expected(element, options):
    expected = options.get("expect")
    if not isinstance(expected, dict):
        fail("BAD_INPUT", "Say which element you expect (role and label), so HANNAH doesn't act on the wrong one.")
    role = role_name(element)
    wanted_role = expected.get("role")
    if isinstance(wanted_role, str) and wanted_role != role:
        fail("CHANGED", f"The interface changed: expected a {wanted_role} but found a {role or 'different element'}. Look again before acting.")
    found = label(element) or ""
    wanted_label = expected.get("label")
    if isinstance(wanted_label, str) and wanted_label and wanted_label != found:
        fail("CHANGED", f"The interface changed: expected “{wanted_label}” but found “{found}”. Look again before acting.")
    if not (has_state(element, "ENABLED") or has_state(element, "SENSITIVE")):
        fail("DISABLED", "That element is disabled right now.")


def do_named_action(element, preferred, missing_message):
    iface = safe(element.get_action_iface)
    names = action_names(element)
    chosen = None
    for wanted in preferred:
        for index, name in enumerate(names):
            if name.lower() == wanted or (wanted == "menu" and "menu" in name.lower()):
                chosen = (index, name)
                break
        if chosen:
            break
    if not iface or not chosen:
        fail("NO_ACTION", missing_message)
    if not safe(lambda: iface.do_action(chosen[0]), False):
        fail("ACTION_FAILED", f"The app refused the “{chosen[1]}” action.")
    return chosen[1]


def act_on_element(command, options):
    app = target_app(options)
    path_text = options.get("path")
    if not isinstance(path_text, str) or not path_text:
        fail("BAD_INPUT", "Give the element's path from the last observation.")
    element = resolve(app, path_text)
    check_expected(element, options)
    role = role_name(element) or "element"
    if command == "press":
        return {"action": do_named_action(element, PRESS_ACTIONS, f"That {role} can't be pressed through accessibility.")}
    if command == "show-menu":
        return {"action": do_named_action(element, ("showmenu", "show menu", "popup", "menu"), "That element has no context menu.")}
    if command in ("increment", "decrement"):
        iface = safe(element.get_value_iface)
        if not iface:
            fail("ACTION_FAILED", "That element can't be changed that way.")
        current = float(safe(iface.get_current_value, 0.0))
        step = float(safe(iface.get_minimum_increment, 0.0) or 1.0)
        target = current + step if command == "increment" else current - step
        low, high = safe(iface.get_minimum_value), safe(iface.get_maximum_value)
        if low is not None and high is not None and high > low:
            target = max(float(low), min(float(high), target))
        if not safe(lambda: iface.set_current_value(target), False):
            fail("ACTION_FAILED", "The app refused to change the value.")
        return {"value": "%g" % float(safe(iface.get_current_value, target))}
    if command == "focus":
        iface = safe(element.get_component_iface)
        if not iface or not safe(iface.grab_focus, False):
            fail("ACTION_FAILED", "That element can't take focus.")
        return {"focused": has_state(element, "FOCUSED")}
    if command == "set-value":
        if is_secure(element):
            fail("SECURE_FIELD", "HANNAH never types into password fields.")
        value = options.get("value")
        if not isinstance(value, str):
            fail("BAD_INPUT", "Give the text to put in the field.")
        iface = safe(element.get_editable_text_iface)
        if not iface or not has_state(element, "EDITABLE"):
            fail("NOT_SETTABLE", f"That {role} doesn't accept text through accessibility.")
        if not safe(lambda: iface.set_text_contents(value), False):
            fail("ACTION_FAILED", "The app refused to set the text.")
        return {"value": text_of(element, 400) or ""}
    # select-text
    if is_secure(element):
        fail("SECURE_FIELD", "HANNAH never touches password fields.")
    iface = safe(element.get_text_iface)
    if not iface:
        fail("ACTION_FAILED", "That element's text can't be selected.")
    start = max(0, int(options.get("location") or 0))
    end = start + max(0, int(options.get("length") or 0))
    ok = safe(lambda: iface.set_selection(0, start, end), False) if safe(iface.get_n_selections, 0) else safe(lambda: iface.add_selection(start, end), False)
    if not ok:
        fail("ACTION_FAILED", "That element's text can't be selected.")
    return {"selected": clip(safe(lambda: iface.get_text(start, end)), 400) or ""}


# ----- apps and windows -----


def find_button(root, names, depth=0):
    """A titlebar button such as Close or Minimize (GTK header bars expose them by name)."""
    if root is None or depth > 5:
        return None
    for child in children(root):
        if child is None:
            continue
        if role_is(child, "PUSH_BUTTON", "BUTTON") and (clip(safe(child.get_name), 80) or "").lower() in names:
            return child
        found = find_button(child, names, depth + 1)
        if found is not None:
            return found
    return None


def activate(options):
    app = target_app(options)
    index, window = focused_window(app)
    if window is not None:
        iface = safe(window.get_component_iface)
        if iface:
            safe(iface.grab_focus, False)
        time.sleep(0.25)
    # GNOME may refuse to raise another app's window (focus stealing prevention): say what happened.
    return {"app": app_object(app), "frontmost": bool(window is not None and has_state(window, "ACTIVE"))}


def window_command(options):
    app = target_app(options)
    listed = dict(app_windows(app))
    default_index, _ = focused_window(app)
    index = options.get("index", default_index)
    try:
        index = int(index)
    except (TypeError, ValueError):
        fail("BAD_INPUT", "Give the window's index.")
    window = listed.get(index)
    if window is None:
        fail("CHANGED", "That window isn't there any more.")
    expect_title = options.get("expectTitle")
    if isinstance(expect_title, str) and expect_title != (clip(safe(window.get_name), 300) or ""):
        fail("CHANGED", "That window's title changed. Look again before acting.")
    action = options.get("action") or ""
    if action == "raise":
        iface = safe(window.get_component_iface)
        if not iface or not safe(iface.grab_focus, False):
            fail("ACTION_FAILED", "The desktop didn't let HANNAH raise that window.")
    elif action in ("close", "minimize"):
        names = ("close",) if action == "close" else ("minimize", "minimise")
        button = find_button(window, names)
        if button is None:
            fail("ACTION_FAILED", f"That window has no {action} button HANNAH can press.")
        do_named_action(button, PRESS_ACTIONS, f"That window's {action} button can't be pressed.")
    elif action in ("restore", "fullscreen", "move", "resize"):
        fail("UNSUPPORTED", "On Linux, accessibility can't restore, move, resize or fullscreen another app's window; the window manager keeps that to you.")
    else:
        fail("BAD_INPUT", "A window action is raise, minimize, restore, fullscreen, close, move or resize.")
    time.sleep(0.3)
    return {"windows": [window_object(item, position) for position, item in app_windows(app)]}


# ----- commands -----


def status(env):
    kind = session_type(env)
    base = {"platform": "linux", "sessionType": kind, "input": False, "inputReason": input_refusal(env), "screenRecording": None}
    try:
        apps = applications()
    except HelperError as error:
        return {**base, "accessibility": False, "reason": error.message}
    front = None
    for app in apps:
        if any(has_state(window, "ACTIVE") for _, window in app_windows(app)):
            front = app_object(app)
            break
    return {**base, "accessibility": True, "frontmost": front}


def run(command, options, env=None, deadline=None):
    env = os.environ if env is None else env
    deadline = deadline if deadline is not None else time.monotonic() + DEFAULT_TIMEOUT_MS / 1000
    if command == "status":
        return status(env)
    if command == "request-access":
        # Linux has no per-app accessibility permission to ask for: report what's there.
        result = status(env)
        return {"accessibility": result["accessibility"], **({"reason": result["reason"]} if "reason" in result else {})}
    if command in INPUT_COMMANDS:
        fail("INPUT_UNAVAILABLE", input_refusal(env))
    if command == "quit":
        fail("UNSUPPORTED", "Quitting another app isn't built on Linux (it couldn't ask you to save). Close its window instead.")
    Atspi = atspi()
    if hasattr(Atspi, "set_timeout"):
        # Cap each accessibility call, so an app that hangs can't hang HANNAH.
        remaining = max(200, int((deadline - time.monotonic()) * 1000))
        safe(lambda: Atspi.set_timeout(min(1500, remaining), min(3000, remaining)))
    if command == "running":
        apps = [app_object(app) for app in applications() if app_windows(app)]
        return {"apps": [app for app in apps if app["pid"]]}
    if command in ("observe", "frontmost"):
        return look(command, options, deadline)
    if command in ELEMENT_COMMANDS:
        return act_on_element(command, options)
    if command == "activate":
        return activate(options)
    if command == "window":
        return window_command(options)
    fail("USAGE", f"Unknown command “{command}”.")


def answer(command, raw_input, env=None, timeout_ms=None):
    """Run one request and return the answer object (never raises)."""
    try:
        options = json.loads(raw_input) if raw_input.strip() else {}
        if not isinstance(options, dict):
            raise ValueError
    except ValueError:
        return {"ok": False, "code": "BAD_INPUT", "error": "The options aren't a JSON object."}
    limit = timeout_ms or int(options.get("timeoutMs") or DEFAULT_TIMEOUT_MS)
    try:
        result = run(command, options, env, time.monotonic() + limit / 1000)
    except (HelperError, HelperTimeout) as error:
        return {"ok": False, "code": error.code, "error": error.message}
    except Exception as error:  # an app or the bus misbehaved: say so, don't crash silently
        return {"ok": False, "code": "INTERNAL", "error": f"The accessibility call failed: {error}"}
    return {**result, "ok": True}


def main(argv=None):
    argv = sys.argv if argv is None else argv
    if len(argv) < 2:
        reply = {"ok": False, "code": "USAGE", "error": "Usage: hannah_atspi_control.py <command> (JSON options on stdin)"}
    else:
        raw = sys.stdin.read()

        def timed_out(*_):
            raise HelperTimeout()

        if hasattr(signal, "SIGALRM"):
            signal.signal(signal.SIGALRM, timed_out)
            signal.alarm(int(DEFAULT_TIMEOUT_MS / 1000) + 1)
        try:
            reply = answer(argv[1], raw)
        except HelperTimeout as error:  # the alarm fired outside answer's own handler
            reply = {"ok": False, "code": error.code, "error": error.message}
        finally:
            if hasattr(signal, "SIGALRM"):
                signal.alarm(0)
    sys.stdout.write(json.dumps(reply, sort_keys=True) + "\n")
    sys.stdout.flush()
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
