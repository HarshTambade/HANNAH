#!/usr/bin/env python3
"""The HANNAH OS implementation tracker.

hannah-os/PROGRESS.json is the record: one entry per requirement of the
HANNAH OS specification, with its real state. This tool checks it and writes
the pages people read: hannah-os/HANNAH_OS_IMPLEMENTATION_TRACKER.md (every
requirement), hannah-os/HANNAH_IMPLEMENTATION_STATUS.md (the Desktop Alpha
acceptance criteria, stage DA) and hannah-os/HANNAH_CONTINUATION_CHECKPOINT.md
(the record's "checkpoint").

    python3 hannah-os/tools/progress.py            write the pages
    python3 hannah-os/tools/progress.py --check    exit 1 if the record breaks a rule or a page is out of date

The rules are the robotics tracker's (robotics/tools/progress.py), so the two
can't drift apart: VERIFIED needs a test file that exists and says at which
level (unit, server, sim, browser); a hardware level needs an evidence file;
a blocked entry names a listed blocker; every file named has to exist.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
RECORD = os.path.join(REPO, "hannah-os", "PROGRESS.json")
PAGE = os.path.join(REPO, "hannah-os", "HANNAH_OS_IMPLEMENTATION_TRACKER.md")
STATUS_PAGE = os.path.join(REPO, "hannah-os", "HANNAH_IMPLEMENTATION_STATUS.md")
CHECKPOINT_PAGE = os.path.join(REPO, "hannah-os", "HANNAH_CONTINUATION_CHECKPOINT.md")
DESKTOP_ALPHA = "DA"
spec = importlib.util.spec_from_file_location("robotics_progress", os.path.join(REPO, "robotics", "tools", "progress.py"))
rules = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rules)


def load() -> dict:
    with open(RECORD, encoding="utf-8") as handle:
        return json.load(handle)


def render(record: dict) -> str:
    items = record["items"]
    count = {status: sum(1 for item in items if item["status"] == status) for status in rules.STATUSES}
    lines = [
        "# HANNAH OS — implementation tracker",
        "",
        "Generated from `PROGRESS.json` by `hannah-os/tools/progress.py`. Edit the JSON, not this page.",
        "",
        f"Updated {record['updated']}. **No physical device, robot, board or image is behind anything on this page.** \"sim\" means HANNAH's own simulated devices and simulators. HANNAH is not safety-certified and is not a safety system.",
        "",
        "| Status | Count | Meaning |",
        "|---|---|---|",
    ]
    lines += [f"| {status} | {count[status]} | {rules.MEANING[status]} |" for status in rules.STATUSES]
    stage = None
    for item in items:
        if item["stage"] != stage:
            stage = item["stage"]
            lines += ["", f"## {record['stages'][stage]}", "", "| # | Requirement | Status | Verified at | Tests | Note |", "|---|---|---|---|---|---|"]
        tests = ", ".join(f"`{os.path.basename(path)}`" for path in item.get("tests", [])) or "—"
        note = item.get("note", "")
        if item.get("blockedBy"):
            note = (note + " " if note else "") + "Blocked by " + ", ".join(item["blockedBy"]) + "."
        lines.append(f"| {item['id']} | {item['feature']} | {item['status']} | {', '.join(item.get('where', [])) or '—'} | {tests} | {note} |")
    lines += ["", "## External blockers", "", "See `HANNAH_OS_BLOCKERS.md` for what each needs from the owner.", "", "| Id | What is missing | What it holds up |", "|---|---|---|"]
    lines += [f"| {entry['id']} | {entry['what']} | {entry['unblocks']} |" for entry in record["blockers"]]
    lines += ["", "## Next unblocked tasks", ""]
    lines += [f"{index}. {task}" for index, task in enumerate(record["next"], 1)] or ["None."]
    lines += ["", "## Verification record", ""]
    lines += [f"- {key}: {value}" for key, value in record["lastVerified"].items()]
    lines += ["", "## To resume", "", "```sh"] + record["resume"] + ["```", ""]
    return "\n".join(lines)


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_status(record: dict) -> str:
    """The Desktop Alpha acceptance criteria, one row per requirement, from the same record."""
    items = [item for item in record["items"] if item["stage"] == DESKTOP_ALPHA]
    count = {status: sum(1 for item in items if item["status"] == status) for status in rules.STATUSES}
    lines = [
        "# HANNAH OS Desktop Alpha — implementation status",
        "",
        "Generated from `PROGRESS.json` (stage DA) by `hannah-os/tools/progress.py`. Edit the JSON, not this page. "
        "Every other requirement is in `HANNAH_OS_IMPLEMENTATION_TRACKER.md`.",
        "",
        f"Updated {record['updated']}. VERIFIED means the named tests pass at the level given (unit, server, sim, browser); "
        "none of it is a hardware result. \"sim\" is a simulator or a QEMU virtual machine, never a physical device.",
        "",
        "| Status | Count |",
        "|---|---|",
    ]
    lines += [f"| {status} | {count[status]} |" for status in rules.STATUSES]
    section = None
    for item in items:
        if item.get("section") != section:
            section = item.get("section")
            lines += ["", f"## {section}", "", "| # | Feature | Status | Where it is | Tests | Depends on | Acceptance | Remaining | Blocked by |", "|---|---|---|---|---|---|---|---|---|"]
        where = ", ".join(f"`{path}`" for path in item.get("files", [])) or "—"
        tests = ", ".join(f"`{os.path.basename(path)}`" for path in item.get("tests", [])) or "—"
        if item.get("where"):
            tests += f" ({', '.join(item['where'])})"
        remaining = item.get("remaining", "")
        if item.get("note"):
            remaining = (remaining + " " if remaining else "") + item["note"]
        lines.append("| " + " | ".join(_cell(value) for value in [
            item["id"], item["feature"], item["status"], where, tests, ", ".join(item.get("dependsOn", [])) or "—",
            item.get("acceptance", ""), remaining or "—", ", ".join(item.get("blockedBy", [])) or "—"]) + " |")
    used = sorted({blocker for item in items for blocker in item.get("blockedBy", [])})
    if used:
        lines += ["", "## Blockers", "", "| Id | What is missing | What the owner provides |", "|---|---|---|"]
        lines += [f"| {entry['id']} | {_cell(entry['what'])} | {_cell(entry.get('needs', ''))} |" for entry in record["blockers"] if entry["id"] in used]
    lines.append("")
    return "\n".join(lines)


def render_checkpoint(record: dict) -> str:
    point = record.get("checkpoint") or {}
    lines = [
        "# HANNAH OS — continuation checkpoint",
        "",
        "Generated from `PROGRESS.json` (\"checkpoint\") by `hannah-os/tools/progress.py`. Edit the JSON, not this page.",
        "",
        f"Checkpoint of {point.get('date', record['updated'])}.",
    ]
    for key, title in [("completed", "Completed"), ("inProgress", "In progress"), ("blocked", "Blocked"),
                       ("next", "Exact next actions"), ("files", "Relevant files"), ("tests", "Relevant tests"),
                       ("knownErrors", "Known errors")]:
        values = point.get(key) or []
        lines += ["", f"## {title}", ""]
        if key == "tests":
            lines += ["```sh"] + values + ["```"] if values else ["None."]
        elif key == "next":
            lines += [f"{index}. {value}" for index, value in enumerate(values, 1)] or ["None."]
        else:
            lines += [f"- {value}" for value in values] or ["None."]
    lines += ["", "## To resume", "", "```sh"] + record["resume"] + ["```", ""]
    return "\n".join(lines)


def main() -> int:
    record = load()
    found = rules.problems(record)
    stages = set(record["stages"])
    found += [f"{item['id']}: unknown stage {item['stage']}" for item in record["items"] if item["stage"] not in stages]
    if found:
        print("\n".join(found), file=sys.stderr)
        return 1
    pages = {PAGE: render(record), STATUS_PAGE: render_status(record), CHECKPOINT_PAGE: render_checkpoint(record)}
    if "--check" in sys.argv:
        stale = [path for path, page in pages.items()
                 if (open(path, encoding="utf-8").read() if os.path.exists(path) else "") != page]
        for path in stale:
            print(f"{os.path.relpath(path, REPO)} is out of date. Run: python3 hannah-os/tools/progress.py", file=sys.stderr)
        return 1 if stale else 0
    for path, page in pages.items():
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(page)
    return 0


if __name__ == "__main__":
    sys.exit(main())
