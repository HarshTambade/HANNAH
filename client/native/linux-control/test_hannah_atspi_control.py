"""Unit tests for the Linux AT-SPI control helper, with a fake Atspi module.

The fake mirrors the libatspi 2.x calls the helper makes (get_role,
get_state_set().contains, get_child_at_index, get_*_iface, do_action,
set_text_contents, grab_focus ...). Passing here shows the helper's mapping and
rules are right; it does NOT show the helper works against a real GNOME
session, which is unverified.

    python3 -m unittest discover -s client/native/linux-control -p 'test_*.py'
"""

import io
import json
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hannah_atspi_control as helper  # noqa: E402

# ----- the fake Atspi -----

ROLE_NAMES = {
    "APPLICATION": "application", "FRAME": "frame", "DIALOG": "dialog", "PUSH_BUTTON": "push button",
    "TEXT": "text", "ENTRY": "entry", "PASSWORD_TEXT": "password text", "LABEL": "label", "PANEL": "panel",
    "SLIDER": "slider", "CHECK_BOX": "check box", "DESKTOP_FRAME": "desktop frame",
}
Role = types.SimpleNamespace(**{name: f"role:{name}" for name in list(ROLE_NAMES) + [
    "WINDOW", "FILE_CHOOSER", "ALERT", "COLOR_CHOOSER", "COMBO_BOX", "RADIO_BUTTON", "TOGGLE_BUTTON", "SPIN_BUTTON",
    "DATE_EDITOR", "SWITCH", "EDITBAR", "DOCUMENT_TEXT", "STATIC", "HEADING", "PARAGRAPH", "TABLE_CELL", "CAPTION",
    "TABLE", "DOCUMENT_WEB", "DOCUMENT_FRAME", "BUTTON",
]})
StateType = types.SimpleNamespace(**{name: f"state:{name}" for name in [
    "ACTIVE", "ICONIFIED", "SHOWING", "ENABLED", "SENSITIVE", "FOCUSED", "SELECTED", "CHECKED", "EDITABLE",
]})


class StateSet:
    def __init__(self, states):
        self.states = states

    def contains(self, state):
        return state in self.states


class Rect:
    def __init__(self, x, y, width, height):
        self.x, self.y, self.width, self.height = x, y, width, height


class Node:
    """An accessible: role, name, states, children and the interfaces it implements."""

    def __init__(self, role, name="", states=("SHOWING", "ENABLED", "SENSITIVE"), children=(), actions=None,
                 text=None, editable=False, value=None, pid=0, rect=(0, 0, 10, 10), focusable=True,
                 description="", attributes=None):
        self.description, self.attributes = description, attributes or {}
        self.role, self.name, self.states, self.kids = role, name, set(states), list(children)
        self.actions, self.text, self.editable, self.value = actions, text, editable, value
        self.pid, self.rect, self.focusable = pid, rect, focusable
        self.done = []
        self.selection = None

    # Accessible
    def get_role(self):
        return getattr(Role, self.role)

    def get_role_name(self):
        return ROLE_NAMES.get(self.role, self.role.lower())

    def get_name(self):
        return self.name

    def get_description(self):
        return self.description

    def get_attributes(self):
        return dict(self.attributes)

    def get_relation_set(self):
        return []

    def get_state_set(self):
        return StateSet({getattr(StateType, state) for state in self.states})

    def get_child_count(self):
        return len(self.kids)

    def get_child_at_index(self, index):
        return self.kids[index]

    def get_process_id(self):
        return self.pid

    # Interfaces
    def get_action_iface(self):
        return self if self.actions is not None else None

    def get_text_iface(self):
        return self if self.text is not None else None

    def get_editable_text_iface(self):
        return self if self.editable else None

    def get_value_iface(self):
        return self if self.value is not None else None

    def get_component_iface(self):
        return self

    # Action
    def get_n_actions(self):
        return len(self.actions)

    def get_action_name(self, index):
        return self.actions[index]

    def do_action(self, index):
        self.done.append(self.actions[index])
        return True

    # Text / EditableText
    def get_character_count(self):
        return len(self.text)

    def get_text(self, start, end):
        return self.text[start:end if end >= 0 else None]

    def set_text_contents(self, value):
        self.text = value
        return True

    def get_n_selections(self):
        return 0

    def add_selection(self, start, end):
        self.selection = (start, end)
        return True

    # Value
    def get_current_value(self):
        return self.value

    def get_minimum_increment(self):
        return 5.0

    def get_minimum_value(self):
        return 0.0

    def get_maximum_value(self):
        return 100.0

    def set_current_value(self, value):
        self.value = value
        return True

    # Component
    def get_extents(self, _coords):
        return Rect(*self.rect)

    def grab_focus(self):
        if not self.focusable:
            return False
        self.states.add("FOCUSED")
        return True


def fake_atspi(root):
    return types.SimpleNamespace(
        Role=Role, StateType=StateType, CoordType=types.SimpleNamespace(SCREEN=0),
        RelationType=types.SimpleNamespace(LABELLED_BY="labelled-by"),
        get_desktop=lambda _index: root, set_timeout=mock.Mock(), init=lambda: 0,
    )


def world():
    """A text editor in front (pid 42) and a background app (pid 7)."""
    nodes = types.SimpleNamespace()
    nodes.send = Node("PUSH_BUTTON", "Send", actions=["click"])
    nodes.bold = Node("PUSH_BUTTON", "Bold", actions=["press", "activate"])
    nodes.greyed = Node("PUSH_BUTTON", "Undo", states=("SHOWING",), actions=["click"])
    nodes.field = Node("TEXT", "Subject", states=("SHOWING", "ENABLED", "SENSITIVE", "EDITABLE", "FOCUSED"), text="draft", editable=True)
    nodes.password = Node("PASSWORD_TEXT", "Password", states=("SHOWING", "ENABLED", "SENSITIVE", "EDITABLE"), text="hunter2", editable=True,
                          children=[Node("LABEL", "inner secret")])
    nodes.volume = Node("SLIDER", "Volume", value=50.0)
    nodes.hidden = Node("PUSH_BUTTON", "Hidden", states=("ENABLED",), actions=["click"])
    nodes.close = Node("PUSH_BUTTON", "Close", actions=["click"])
    nodes.message = Node("LABEL", "Couldn't save the file", text="Couldn't save the file")
    nodes.toolbar = Node("PANEL", children=[nodes.send, nodes.bold, nodes.greyed])
    nodes.header = Node("PANEL", children=[nodes.close])
    nodes.window = Node("FRAME", "Notes — draft", states=("SHOWING", "ENABLED", "ACTIVE"), rect=(0, 0, 800, 600),
                        children=[nodes.header, nodes.toolbar, nodes.field, nodes.password, nodes.volume, nodes.hidden, nodes.message])
    nodes.other_window = Node("FRAME", "Second", states=("SHOWING", "ENABLED", "ICONIFIED"))
    nodes.editor = Node("APPLICATION", "gnome-text-editor", pid=42, children=[Node("PANEL"), nodes.window, nodes.other_window])
    nodes.background = Node("APPLICATION", "files", pid=7, children=[Node("FRAME", "Home", states=("SHOWING", "ENABLED"))])
    nodes.daemon = Node("APPLICATION", "agent", pid=9, children=[])
    nodes.desktop = Node("DESKTOP_FRAME", "main", children=[nodes.background, nodes.editor, nodes.daemon])
    return nodes


WAYLAND = {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0"}


class HelperTest(unittest.TestCase):
    def setUp(self):
        self.nodes = world()
        self.fake = fake_atspi(self.nodes.desktop)
        patcher = mock.patch.object(helper, "_atspi", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep = mock.patch.object(helper.time, "sleep", lambda _s: None)
        sleep.start()
        self.addCleanup(sleep.stop)

    def call(self, command, options=None, env=None):
        return helper.answer(command, json.dumps(options or {}), env=env if env is not None else WAYLAND)

    def by_label(self, observation, name):
        return next(node for node in observation["elements"] if node.get("label") == name)

    # ----- observing -----

    def test_observe_maps_roles_names_states_and_paths(self):
        seen = self.call("observe")
        self.assertTrue(seen["ok"], seen)
        self.assertEqual(seen["app"]["name"], "gnome-text-editor")
        self.assertEqual(seen["app"]["pid"], 42)
        self.assertTrue(seen["app"]["active"])
        # Paths start at the window's index in the application (the panel at 0 isn't a window).
        self.assertEqual(seen["window"], {**seen["window"], "index": 1, "title": "Notes — draft", "active": True})
        self.assertEqual([window["index"] for window in seen["windows"]], [1, 2])
        self.assertTrue(seen["windows"][1]["minimized"])
        send = self.by_label(seen, "Send")
        self.assertEqual(send["path"], "1.1.0")
        self.assertEqual(send["role"], "push button")
        self.assertEqual(send["actions"], ["click"])
        self.assertEqual(self.by_label(seen, "Undo")["enabled"], False)
        field = self.by_label(seen, "Subject")
        self.assertEqual((field["value"], field["focused"]), ("draft", True))
        self.assertEqual(seen["focused"], {"role": "text", "label": "Subject"})
        self.assertEqual(self.by_label(seen, "Volume")["value"], "50")
        self.assertNotIn("Hidden", [node.get("label") for node in seen["elements"]], "elements that aren't showing are left out")
        self.assertIn("Couldn't save the file", seen["errors"])
        self.assertIn("Couldn't save the file", seen["text"])
        self.assertRegex(seen["fingerprint"], r"^[0-9a-f]+$")

    def test_password_fields_are_secure_without_value_or_children(self):
        seen = self.call("observe")
        password = self.by_label(seen, "Password")
        self.assertTrue(password["secure"])
        self.assertNotIn("value", password)
        self.assertNotIn("hunter2", json.dumps(seen))
        self.assertNotIn("inner secret", json.dumps(seen), "nothing under a password field is read")

    def test_frontmost_and_pid_targeting(self):
        front = self.call("frontmost")
        self.assertEqual(front["app"]["pid"], 42)
        self.assertNotIn("elements", front)
        background = self.call("observe", {"pid": 7})
        self.assertEqual(background["app"]["name"], "files")
        self.assertEqual(self.call("observe", {"pid": 999})["code"], "APP_GONE")

    def test_fingerprint_changes_with_contents_and_matches_fnv1a(self):
        first = self.call("observe")["fingerprint"]
        self.nodes.field.text = "draft 2"
        self.assertNotEqual(first, self.call("observe")["fingerprint"])
        self.assertEqual(helper.fingerprint([]), "cbf29ce484222325")

    def test_running_lists_apps_with_windows(self):
        running = self.call("running")
        self.assertEqual(sorted(app["pid"] for app in running["apps"]), [7, 42])

    # ----- acting -----

    def test_press_dispatches_the_preferred_action(self):
        result = self.call("press", {"pid": 42, "path": "1.1.1", "expect": {"role": "push button", "label": "Bold"}})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["action"], "press")
        self.assertEqual(self.nodes.bold.done, ["press"])

    def test_actions_check_the_observed_element_first(self):
        moved = self.call("press", {"pid": 42, "path": "1.1.0", "expect": {"role": "push button", "label": "Bold"}})
        self.assertEqual(moved["code"], "CHANGED")
        self.assertEqual(self.nodes.send.done, [], "nothing was pressed")
        self.assertEqual(self.call("press", {"pid": 42, "path": "1.1.0"})["code"], "BAD_INPUT", "an expectation is required")
        self.assertEqual(self.call("press", {"pid": 42, "path": "1.9.9", "expect": {"role": "push button"}})["code"], "CHANGED")
        self.assertEqual(self.call("press", {"pid": 42, "path": "9", "expect": {}})["code"], "CHANGED")
        self.assertEqual(self.call("press", {"pid": 42, "path": "1.x", "expect": {}})["code"], "BAD_INPUT")
        disabled = self.call("press", {"pid": 42, "path": "1.1.2", "expect": {"role": "push button", "label": "Undo"}})
        self.assertEqual(disabled["code"], "DISABLED")

    def test_set_value_uses_editable_text_and_refuses_password_fields(self):
        result = self.call("set-value", {"pid": 42, "path": "1.2", "expect": {"role": "text", "label": "Subject"}, "value": "hello"})
        self.assertEqual(result["value"], "hello")
        self.assertEqual(self.nodes.field.text, "hello")
        refused = self.call("set-value", {"pid": 42, "path": "1.3", "expect": {"role": "password text", "label": "Password"}, "value": "x"})
        self.assertEqual(refused["code"], "SECURE_FIELD")
        self.assertEqual(self.nodes.password.text, "hunter2")
        selected = self.call("select-text", {"pid": 42, "path": "1.3", "expect": {"role": "password text", "label": "Password"}, "location": 0, "length": 3})
        self.assertEqual(selected["code"], "SECURE_FIELD")
        not_text = self.call("set-value", {"pid": 42, "path": "1.1.0", "expect": {"role": "push button", "label": "Send"}, "value": "x"})
        self.assertEqual(not_text["code"], "NOT_SETTABLE")

    def test_focus_select_and_value_steps(self):
        focus = self.call("focus", {"pid": 42, "path": "1.1.1", "expect": {"role": "push button", "label": "Bold"}})
        self.assertTrue(focus["focused"])
        self.nodes.field.text = "hello world"
        selected = self.call("select-text", {"pid": 42, "path": "1.2", "expect": {"role": "text", "label": "Subject"}, "location": 6, "length": 5})
        self.assertEqual(selected["selected"], "world")
        up = self.call("increment", {"pid": 42, "path": "1.4", "expect": {"role": "slider", "label": "Volume"}})
        self.assertEqual(up["value"], "55")
        self.nodes.volume.value = 2.0
        down = self.call("decrement", {"pid": 42, "path": "1.4", "expect": {"role": "slider", "label": "Volume"}})
        self.assertEqual(down["value"], "0", "clamped to the minimum")
        no_menu = self.call("show-menu", {"pid": 42, "path": "1.1.0", "expect": {"role": "push button", "label": "Send"}})
        self.assertEqual(no_menu["code"], "NO_ACTION")

    def test_clicks_and_keys_are_refused_with_the_reason(self):
        for command in ("click", "scroll", "drag", "type", "key"):
            wayland = self.call(command, {"x": 1, "y": 1, "text": "hi", "key": "a"}, env=WAYLAND)
            self.assertEqual(wayland["code"], "INPUT_UNAVAILABLE")
            self.assertIn("RemoteDesktop portal", wayland["error"])
        x11 = self.call("type", {"text": "hi"}, env={"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"})
        self.assertEqual(x11["code"], "INPUT_UNAVAILABLE")
        self.assertNotIn("Wayland", x11["error"])
        self.assertEqual(self.call("quit", {"pid": 42})["code"], "UNSUPPORTED")

    def test_windows_raise_close_and_unsupported_moves(self):
        closed = self.call("window", {"pid": 42, "index": 1, "expectTitle": "Notes — draft", "action": "close"})
        self.assertTrue(closed["ok"], closed)
        self.assertEqual(self.nodes.close.done, ["click"])
        self.assertEqual(self.call("window", {"pid": 42, "index": 1, "expectTitle": "Other", "action": "raise"})["code"], "CHANGED")
        self.assertEqual(self.call("window", {"pid": 42, "index": 1, "action": "move", "x": 1, "y": 1})["code"], "UNSUPPORTED")
        self.assertEqual(self.call("window", {"pid": 42, "index": 0, "action": "raise"})["code"], "CHANGED", "index 0 isn't a window")
        self.assertEqual(self.call("window", {"pid": 42, "index": 2, "action": "minimize"})["code"], "ACTION_FAILED")

    def test_activate_reports_whether_the_window_came_forward(self):
        result = self.call("activate", {"pid": 7})
        self.assertFalse(result["frontmost"], "GNOME may refuse; the helper says so instead of claiming it")
        self.assertTrue(self.call("activate", {"pid": 42})["frontmost"])

    # ----- status, timeouts, input -----

    def test_status_reports_session_and_input(self):
        result = self.call("status")
        self.assertEqual((result["platform"], result["accessibility"], result["sessionType"], result["input"]), ("linux", True, "wayland", False))
        self.assertEqual(result["frontmost"]["pid"], 42)
        self.assertEqual(self.call("request-access")["accessibility"], True)

    def test_unnamed_fields_carry_their_description_and_placeholder(self):
        otp = Node("ENTRY", "", states=("SHOWING", "ENABLED", "SENSITIVE", "EDITABLE"), text="", editable=True,
                   attributes={"placeholder-text": "Enter the 6-digit code"})
        hinted = Node("PUSH_BUTTON", "Continue", actions=["click"], description="Two-factor authentication")
        self.nodes.window.kids.extend([otp, hinted])
        seen = self.call("observe")
        unnamed = next(node for node in seen["elements"] if node.get("placeholder"))
        self.assertEqual(unnamed["placeholder"], "Enter the 6-digit code")
        self.assertNotIn("label", unnamed)
        self.assertEqual(self.by_label(seen, "Continue")["description"], "Two-factor authentication")
        self.assertNotIn("description", self.by_label(seen, "Send"))

    def test_timeout_is_capped_per_call_and_walks_stop_at_the_deadline(self):
        self.call("observe")
        self.fake.set_timeout.assert_called()
        method_ms, startup_ms = self.fake.set_timeout.call_args[0]
        self.assertLessEqual(method_ms, 1500)
        self.assertLessEqual(startup_ms, 3000)
        seen = helper.run("observe", {}, WAYLAND, deadline=helper.time.monotonic() - 1)
        self.assertTrue(seen["truncated"])
        self.assertEqual(seen["elements"], [])

    def test_bad_input_and_unknown_commands(self):
        self.assertEqual(helper.answer("observe", "[1]")["code"], "BAD_INPUT")
        self.assertEqual(helper.answer("observe", "{nope")["code"], "BAD_INPUT")
        self.assertEqual(self.call("dance")["code"], "USAGE")

    def test_main_writes_one_json_line(self):
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("{}")), mock.patch.object(sys, "stdout", out):
            code = helper.main(["hannah_atspi_control.py", "status"])
        self.assertEqual(code, 0)
        lines = out.getvalue().strip().split("\n")
        self.assertEqual(len(lines), 1)
        self.assertTrue(json.loads(lines[0])["ok"])


@unittest.skipUnless(hasattr(helper.signal, "setitimer"), "needs SIGALRM")
class TimeoutBackstopTest(unittest.TestCase):
    """The SIGALRM backstop must get through safe()/has_state(), which swallow Exception."""

    def fire_soon(self, _seconds):
        helper.signal.setitimer(helper.signal.ITIMER_REAL, 0.2 if _seconds else 0)

    def test_safe_and_has_state_let_the_timeout_through(self):
        def boom():
            raise helper.HelperTimeout()

        with self.assertRaises(helper.HelperTimeout):
            helper.safe(boom, fallback="swallowed")
        self.assertEqual(helper.safe(lambda: 1 / 0, fallback="fallback"), "fallback")

    def test_alarm_inside_a_safe_call_answers_timeout(self):
        calls = []

        def hung_run(command, options, env=None, deadline=None):
            # A hung AT-SPI call inside safe(), then more work that must not happen.
            helper.safe(lambda: helper.time.sleep(5), fallback=None)
            calls.append("went on after the deadline")
            return {}

        out = io.StringIO()
        with mock.patch.object(helper, "run", hung_run), mock.patch.object(helper.signal, "alarm", self.fire_soon), \
                mock.patch.object(sys, "stdin", io.StringIO("{}")), mock.patch.object(sys, "stdout", out):
            started = helper.time.monotonic()
            code = helper.main(["hannah_atspi_control.py", "observe"])
        self.assertLess(helper.time.monotonic() - started, 2)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())["code"], "TIMEOUT")
        self.assertEqual(calls, [])


class MissingLibrariesTest(unittest.TestCase):
    def test_without_gi_status_says_what_is_missing(self):
        with mock.patch.object(helper, "_atspi", None), mock.patch.object(helper, "_missing", None), \
                mock.patch.dict(sys.modules, {"gi": None}):
            status = helper.answer("status", "{}", env=WAYLAND)
            self.assertTrue(status["ok"])
            self.assertFalse(status["accessibility"])
            self.assertIn("gir1.2-atspi-2.0", status["reason"])
            self.assertEqual(helper.answer("observe", "{}", env=WAYLAND)["code"], "ACCESSIBILITY_UNAVAILABLE")
            # Input is refused before the libraries are needed.
            self.assertEqual(helper.answer("click", "{}", env=WAYLAND)["code"], "INPUT_UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
