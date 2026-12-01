"""Displays: connected outputs and their modes from DRM, and the backlight.

display.list reads /sys only: each DRM connector's status, enabled state and
mode list (/sys/class/drm/cardN-CONNECTOR/), and each backlight's level
(/sys/class/backlight/NAME/). display.brightness sets a backlight through
brightnessctl and reads the level back from /sys.

There is no action that changes resolution or scaling. Under GNOME that is the
compositor's job (Mutter's DisplayConfig D-Bus API, used by gnome-monitor-config),
and it has to run in the person's own session with a mode the compositor
offers; that path hasn't been run on a real session here, so it isn't offered.
"""
from __future__ import annotations

import os
import re
from typing import List, Optional

from ..actions import Risk, action
from ..schema import obj
from ..state import listdir, read_int, read_line, read_text, under
from .common import sysroot, verified

BACKLIGHT_NAME = {"type": "string", "minLength": 1, "maxLength": 64, "pattern": r"[A-Za-z0-9_][A-Za-z0-9_.:-]*"}
_CONNECTOR = re.compile(r"^card(\d+)-(.+)$")
# The kernel's own preference when several backlights exist (as systemd-backlight and brightnessctl see them).
_BACKLIGHT_ORDER = {"firmware": 0, "platform": 1, "raw": 2}


def connectors(root: str) -> List[dict]:
    out = []
    base = under(root, "/sys/class/drm")
    for entry in listdir(base):
        match = _CONNECTOR.match(entry)
        if not match:
            continue  # card0, renderD128, version: not connectors
        folder = os.path.join(base, entry)
        status = read_line(os.path.join(folder, "status"))
        if status is None:
            continue
        modes = []
        for line in (read_text(os.path.join(folder, "modes")) or "").splitlines():
            line = line.strip()
            if line and line not in modes:
                modes.append(line)
        enabled = read_line(os.path.join(folder, "enabled"))
        out.append({"connector": match.group(2), "card": f"card{match.group(1)}", "status": status,
                    "connected": status == "connected", "enabled": None if enabled is None else enabled == "enabled",
                    "preferredMode": modes[0] if modes else None, "modes": modes,
                    "internal": match.group(2).split("-")[0] in ("eDP", "LVDS", "DSI")})
    return out


def backlights(root: str) -> List[dict]:
    out = []
    base = under(root, "/sys/class/backlight")
    for name in listdir(base):
        folder = os.path.join(base, name)
        maximum = read_int(os.path.join(folder, "max_brightness"))
        level = read_int(os.path.join(folder, "actual_brightness"))
        if level is None:
            level = read_int(os.path.join(folder, "brightness"))
        percent = round(level * 100 / maximum) if level is not None and maximum else None
        out.append({"name": name, "type": read_line(os.path.join(folder, "type")), "brightness": level,
                    "maxBrightness": maximum, "percent": percent})
    out.sort(key=lambda item: (_BACKLIGHT_ORDER.get(item["type"] or "", 3), item["name"]))
    return out


def _list(_params, _results):
    root = sysroot()
    outputs = connectors(root)
    lights = backlights(root)
    reason = None
    if not outputs:
        reason = ("No display connectors were found in /sys/class/drm (no GPU driver loaded, or not Linux)."
                  if not os.path.isdir(under(root, "/sys/class/drm")) or not listdir(under(root, "/sys/class/drm"))
                  else "The GPU driver lists no connectors.")
    return {"displays": [o for o in outputs if o["connected"]], "connectors": outputs, "backlights": lights,
            "reason": reason}


action(
    id="display.list", title="List displays and brightness",
    description="Every display connector the GPU driver reports, whether a screen is connected and enabled, the modes "
                "it offers (preferred first), and each backlight's brightness, all read from /sys.",
    risk=Risk.READ, params=obj({}), build=lambda p: [], category="display", parse=_list,
    examples=("Which monitors are connected?", "What resolutions does my screen support?", "How bright is the screen?"),
)


def _target(params) -> Optional[dict]:
    lights = backlights(sysroot())
    if params.get("device"):
        return next((light for light in lights if light["name"] == params["device"]), None)
    return lights[0] if lights else None


def _brightness_check(params):
    if _target(params) is None:
        if params.get("device"):
            return [f"There is no backlight called {params['device']!r} in /sys/class/backlight."]
        return ["This computer has no backlight it can control (an external monitor's brightness is set on the monitor)."]
    return []


def _brightness_parse(params, _results):
    light = _target(params)
    return light or {"name": params.get("device"), "percent": None}


def _brightness_verify(params, parsed):
    percent = parsed.get("percent")
    ok = percent is not None and abs(percent - params["percent"]) <= 2  # the hardware's steps round the level
    return verified(ok, f"{parsed.get('name')} is at {percent if percent is not None else '?'}% "
                        f"(level {parsed.get('brightness')} of {parsed.get('maxBrightness')}).", parsed)


action(
    id="display.brightness", title="Set the screen brightness",
    description="Set a backlight (the built-in screen's, unless another is named) to a percentage with brightnessctl, "
                "then read the level back from /sys.",
    risk=Risk.HARDWARE,
    params=obj({"percent": {"type": "integer", "minimum": 1, "maximum": 100}, "device": BACKLIGHT_NAME}, ("percent",)),
    needs=("brightnessctl",), category="display", extra_check=_brightness_check,
    build=lambda p: [["brightnessctl", "--class=backlight", f"--device={_target(p)['name']}", "set", f"{p['percent']}%"]],
    parse=_brightness_parse, verify=_brightness_verify,
    examples=("Set the screen brightness to 40%", "Make the screen brighter", "Dim the display"),
)
