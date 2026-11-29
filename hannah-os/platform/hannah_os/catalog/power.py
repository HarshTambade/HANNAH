"""Power: battery and adapters, suspend, reboot and power off."""
from __future__ import annotations

import os

from ..actions import Risk, action
from ..schema import obj
from ..state import read_line, sysfs, under
from .common import sysroot


def _status(_params, _results):
    root = sysroot()
    supplies = sysfs.power_supplies(root)
    batteries = [s for s in supplies if s["type"] == "Battery"]
    adapters = [s for s in supplies if s["type"] != "Battery"]
    profile = read_line(under(root, "/sys/firmware/acpi/platform_profile"))
    reason = None
    if not supplies:
        reason = ("No power supplies are listed in /sys/class/power_supply (a desktop without a battery reports none)."
                  if os.path.isdir(under(root, "/sys/class/power_supply"))
                  else "/sys/class/power_supply doesn't exist here (not Linux), so power isn't measurable.")
    return {"batteries": batteries, "adapters": adapters,
            "onExternalPower": any(a.get("online") for a in adapters) if adapters else None,
            "platformProfile": profile, "reason": reason}


action(
    id="power.status", title="Show battery and power",
    description="Battery charge, health, power draw and time remaining, and whether the charger is connected, from /sys.",
    risk=Risk.READ, params=obj({}), build=lambda p: [], category="power", parse=_status,
    examples=("How much battery do I have left?", "Is my laptop charging?", "How healthy is my battery?"),
)

action(
    id="power.suspend", title="Suspend the computer",
    description="Suspend to RAM through systemd-logind, as you (logind allows it for the active session).",
    risk=Risk.USER, runs_as="caller", params=obj({}), needs=("systemctl",), category="power",
    build=lambda p: [["systemctl", "suspend", "--no-ask-password"]],
    examples=("Put the computer to sleep", "Suspend now"),
)

action(
    id="power.reboot", title="Restart the computer",
    description="Reboot the computer through systemd. Unsaved work in every session is lost.",
    risk=Risk.PRIVILEGED, params=obj({}), needs=("systemctl",), category="power", reversible=False,
    build=lambda p: [["systemctl", "reboot", "--no-ask-password"]],
    examples=("Restart the computer", "Reboot now"),
)

action(
    id="power.poweroff", title="Shut down the computer",
    description="Power the computer off through systemd. Unsaved work in every session is lost.",
    risk=Risk.PRIVILEGED, params=obj({}), needs=("systemctl",), category="power", reversible=False,
    build=lambda p: [["systemctl", "poweroff", "--no-ask-password"]],
    examples=("Shut down the computer", "Turn off the PC"),
)
