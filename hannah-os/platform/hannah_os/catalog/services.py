"""systemd services: status, failures, logs, and starting/stopping/restarting them."""
from __future__ import annotations

from ..actions import Risk, action
from ..schema import obj
from ..state.systemd import SHOW_PROPERTIES, parse_journal, parse_list_units, unit_status
from .common import stdout, verified

UNIT = {"type": "string", "minLength": 3, "maxLength": 256, "pattern": r"[A-Za-z0-9@._-]+\.(service|timer|socket)"}

# Units whose restart or stop would cut HANNAH off from the system, or the system from its users.
PROTECTED_STEMS = ("hannah-broker", "dbus", "dbus-broker", "polkit", "systemd-journald", "systemd-logind")


def protected(unit: str) -> bool:
    stem = unit.rsplit(".", 1)[0].split("@", 1)[0]
    return stem in PROTECTED_STEMS or stem.startswith("systemd-journald-")


def _check_protected(params):
    if protected(params["unit"]):
        return [f"{params['unit']} keeps the system or HANNAH itself working, so HANNAH never starts, stops or restarts it."]
    return []


def _show(unit):
    return ["systemctl", "show", "--no-pager", "-p", ",".join(SHOW_PROPERTIES), "--", unit]


action(
    id="service.status", title="Check a service",
    description="Whether a systemd unit is loaded, enabled and running, since when, its main PID, restarts and memory.",
    risk=Risk.READ, params=obj({"unit": UNIT}, ("unit",)), build=lambda p: [_show(p["unit"])], needs=("systemctl",),
    category="services", parse=lambda p, results: unit_status(stdout(results)),
    examples=("Is the SSH server running?", "Check the status of nginx.service", "Is bluetooth.service enabled?"),
)

action(
    id="service.failed", title="List failed services",
    description="Every systemd unit currently in the failed state.",
    risk=Risk.READ, params=obj({}), category="services", needs=("systemctl",),
    build=lambda p: [["systemctl", "list-units", "--failed", "--plain", "--no-legend", "--no-pager"]],
    parse=lambda p, results: {"failed": parse_list_units(stdout(results))},
    examples=("Did any services fail?", "What's broken on my system?", "Show failed units"),
)


def _logs(params, results):
    entries = parse_journal(stdout(results))
    note = None
    if not entries:
        note = ("No entries you can read. System services' logs are readable by members of the 'adm' or "
                "'systemd-journal' groups; HANNAH reads the journal as you, so its own permissions decide.")
    return {"unit": params["unit"], "entries": entries, "note": note}


action(
    id="service.logs", title="Read a service's logs",
    description="The newest journal entries of a unit, read as you (the journal's own permissions decide what you see).",
    risk=Risk.READ, runs_as="caller",
    params=obj({"unit": UNIT, "lines": {"type": "integer", "minimum": 1, "maximum": 500}}, ("unit",)),
    build=lambda p: [["journalctl", "--no-pager", "-o", "json", "-n", str(p.get("lines", 50)), "-u", p["unit"]]],
    needs=("journalctl",), category="services", parse=_logs,
    examples=("Show me the logs for NetworkManager.service", "Why did cups.service fail?", "Last 100 lines of the docker logs"),
)


def _state_after(params, results):
    return unit_status(stdout(results))


def _control(verb: str, title: str, want: tuple, examples: tuple, reversible: bool = True):
    def verify(params, parsed):
        state = parsed.get("activeState")
        return verified(state in want, f"{params['unit']} is {state} ({parsed.get('subState')}).", parsed)

    action(
        id=f"service.{verb}", title=title,
        description=f"systemctl {verb} a unit as root, then read its ActiveState back to confirm.",
        risk=Risk.PRIVILEGED, params=obj({"unit": UNIT}, ("unit",)), needs=("systemctl",), category="services",
        build=lambda p: [["systemctl", verb, "--no-ask-password", "--", p["unit"]], _show(p["unit"])],
        extra_check=_check_protected, parse=_state_after, verify=verify, reversible=reversible, timeout=120.0,
        examples=examples,
    )


_control("restart", "Restart a service", ("active",),
         ("Restart the printer service", "Restart NetworkManager.service", "Bounce nginx"))
_control("start", "Start a service", ("active",), ("Start the SSH server", "Start docker.service"))
_control("stop", "Stop a service", ("inactive", "failed"), ("Stop the web server", "Stop cups.service"))
