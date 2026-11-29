"""Sound through PipeWire and WirePlumber, in the caller's own session."""
from __future__ import annotations

from ..actions import Risk, action
from ..schema import obj
from ..state import wpctl
from .common import stdout, verified

SINK = "@DEFAULT_AUDIO_SINK@"


def _status(_params, results):
    status = wpctl.parse_status(stdout(results))
    sink = wpctl.default_sink(status)
    return {"server": status["server"], "defaultSink": sink,
            "sinks": status["audio"].get("sinks", []), "sources": status["audio"].get("sources", []),
            "streams": status["audio"].get("streams", []), "defaults": status["defaults"],
            "reason": None if status["server"] else "wpctl printed no PipeWire server; is PipeWire running in your session?"}


action(
    id="audio.status", title="Show sound devices and volume",
    description="Outputs, inputs, playing streams and the default device's volume from WirePlumber, in your session.",
    risk=Risk.READ, runs_as="caller", params=obj({}), needs=("wpctl",), category="audio",
    build=lambda p: [["wpctl", "status"]], parse=_status,
    examples=("What's my volume?", "Which speaker is sound going to?", "Why is there no sound?"),
)

action(
    id="audio.set_volume", title="Set the volume",
    description="Set the default output's volume (100 is full scale; up to 150 amplifies), as you, then read it back.",
    risk=Risk.USER, runs_as="caller",
    params=obj({"percent": {"type": "integer", "minimum": 0, "maximum": 150}}, ("percent",)),
    needs=("wpctl",), category="audio",
    build=lambda p: [["wpctl", "set-volume", SINK, f"{p['percent'] / 100:.2f}"], ["wpctl", "get-volume", SINK]],
    parse=lambda p, results: wpctl.parse_volume(stdout(results)) or {"volume": None, "percent": None, "muted": None},
    verify=lambda p, parsed: verified(parsed["percent"] == p["percent"],
                                      f"The volume is now {parsed['percent']}%{' (muted)' if parsed.get('muted') else ''}.", parsed),
    examples=("Set the volume to 40%", "Turn the sound down to 20", "Volume to max"),
)
