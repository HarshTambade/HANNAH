"""WirePlumber's `wpctl status` tree and `wpctl get-volume`."""
from __future__ import annotations

import re
from typing import Optional

_TREE = re.compile(r"^[\s│├└─]*")
_ENTRY = re.compile(r"^(\*)?\s*(\d+)\.\s+(.*?)\s*(?:\[([^\]]*)\])?$")
_VOLUME = re.compile(r"vol:\s*([0-9.]+)(\s+MUTED)?")
_GET_VOLUME = re.compile(r"^Volume:\s*([0-9.]+)(\s*\[MUTED\])?")
_SECTIONS = ("Audio", "Video", "Settings")


def parse_status(text: str) -> dict:
    """{server, audio: {devices, sinks, sources, filters, streams}, video: {...}, defaults: {...}}.

    Each entry: {id, name, default, volume (0.0-1.5 scale, None if not shown), muted, detail}.
    Streams' port lines (deeper indentation, no '[vol:') are kept as `ports` of the stream above.
    """
    out = {"server": None, "audio": {}, "video": {}, "defaults": {}}
    section = None
    group = None
    last_stream = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if line.startswith("PipeWire "):
            match = re.match(r"PipeWire '([^']*)' \[([^,\]]*)", line)
            out["server"] = {"name": match.group(1), "version": match.group(2).strip()} if match else {"name": line}
            section = "server"
            continue
        if line in _SECTIONS:
            section = line.lower()
            group = None
            continue
        body = _TREE.sub("", line)
        indent = len(_TREE.match(line).group(0))
        if body.endswith(":") and not re.match(r"^\*?\s*\d+\.", body):
            group = body[:-1].strip().lower().replace(" ", "_")
            last_stream = None
            continue
        if section in ("audio", "video") and group:
            match = _ENTRY.match(body)
            if not match:
                continue
            star, ident, name, detail = match.groups()
            if group == "streams" and last_stream is not None and indent > last_stream["_indent"]:
                last_stream["ports"].append({"id": int(ident), "link": name, "state": detail})
                continue
            entry = {"id": int(ident), "name": name, "default": bool(star), "volume": None, "muted": False, "detail": detail}
            if detail:
                volume = _VOLUME.search(detail)
                if volume:
                    entry["volume"] = float(volume.group(1))
                    entry["muted"] = bool(volume.group(2))
            if group == "streams":
                entry["ports"] = []
                entry["_indent"] = indent
                last_stream = entry
            out[section].setdefault(group, []).append(entry)
        elif section == "settings":
            match = re.match(r"^\d+\.\s+(\S+)\s+(\S+)$", body)
            if match:
                out["defaults"][match.group(1)] = match.group(2)
    for section_name in ("audio", "video"):
        for entries in out[section_name].values():
            for entry in entries:
                entry.pop("_indent", None)
    return out


def default_sink(status: dict) -> Optional[dict]:
    for sink in status.get("audio", {}).get("sinks", []):
        if sink["default"]:
            return sink
    return None


def parse_volume(text: str) -> Optional[dict]:
    """`wpctl get-volume @DEFAULT_AUDIO_SINK@` -> {volume: 0.4, percent: 40, muted}."""
    match = _GET_VOLUME.match(text.strip())
    if not match:
        return None
    volume = float(match.group(1))
    return {"volume": volume, "percent": round(volume * 100), "muted": bool(match.group(2))}
