"""Your own containers through rootless Podman: list, create a toolbox, start, stop, remove.

Every action runs as the caller (runs_as="caller"), so it only ever sees and
changes that person's rootless containers; a caller who is root is refused, so
these never manage root's containers. Toolboxes are made with toolbox or
distrobox from an image on the administrator's allowlist: the "containers" ->
"images" list in the system config (api.config_path(), /etc/hannah/os.json).
With no list there, no image is allowed.
"""
from __future__ import annotations

import json
from typing import List, Optional

from .. import api, syscmd
from ..actions import Risk, action
from ..schema import obj
from .common import caller, stdout, verified

NAME = {"type": "string", "minLength": 1, "maxLength": 128, "pattern": r"[A-Za-z0-9][A-Za-z0-9_.-]*"}
IMAGE = {"type": "string", "minLength": 3, "maxLength": 255, "pattern": r"[a-z0-9][a-z0-9._/:@-]*"}
TOOLS = ("toolbox", "distrobox")
PS = ["podman", "ps", "--all", "--format", "json"]


def allowed_images(path: Optional[str] = None) -> List[str]:
    try:
        with open(path or api.config_path(), encoding="utf-8") as handle:
            config = json.load(handle)
    except (OSError, ValueError):
        return []
    images = (config.get("containers") or {}).get("images") if isinstance(config, dict) else None
    return [image for image in images if isinstance(image, str)] if isinstance(images, list) else []


def parse_ps(text: str) -> List[dict]:
    """`podman ps --all --format json`."""
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return []
    out = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        names = item.get("Names") or []
        labels = item.get("Labels") or {}
        kind = ("toolbox" if labels.get("com.github.containers.toolbox") == "true"
                else "distrobox" if labels.get("manager") == "distrobox" else "container")
        out.append({"name": names[0] if names else None, "id": str(item.get("Id") or "")[:12], "image": item.get("Image"),
                    "state": item.get("State"), "status": item.get("Status"), "kind": kind,
                    "created": item.get("CreatedAt") or item.get("Created")})
    return out


def _find(params, results) -> dict:
    containers = parse_ps(stdout(results))
    found = next((c for c in containers if c["name"] == params["name"]), None)
    return {"name": params["name"], "present": found is not None, "state": found["state"] if found else None,
            "container": found}


def _not_root(params) -> List[str]:
    if caller(params).get("uid") == 0:
        return ["Containers are managed as yourself, not as root; ask from your own account."]
    return []


action(
    id="containers.list", title="List your containers",
    description="Your rootless Podman containers (toolboxes and distroboxes included), with image and state.",
    risk=Risk.READ, runs_as="caller", params=obj({}), needs=("podman",), category="containers",
    build=lambda p: [PS],
    parse=lambda p, results: {"containers": parse_ps(stdout(results))},
    examples=("What containers do I have?", "List my toolboxes", "Is my dev container running?"),
)


def _tool(params) -> Optional[str]:
    run = syscmd.runner()
    if params.get("tool"):
        return params["tool"] if run.which(params["tool"]) else None
    return next((tool for tool in TOOLS if run.which(tool)), None)


def _create_check(params):
    errors = _not_root(params)
    allowed = allowed_images()
    if not allowed:
        errors.append(f"No container images are allowed yet; an administrator lists them under containers.images in {api.config_path()}.")
    elif params["image"] not in allowed:
        errors.append(f"{params['image']} isn't on the allowed list: {', '.join(allowed)}.")
    if _tool(params) is None:
        errors.append(f"{params['tool']} isn't installed." if params.get("tool") else "Neither toolbox nor distrobox is installed.")
    return errors


def _create_argv(params):
    tool = _tool(params)
    if tool == "toolbox":
        create = ["toolbox", "--assumeyes", "create", "--image", params["image"], params["name"]]
    else:
        create = ["distrobox", "create", "--yes", "--name", params["name"], "--image", params["image"]]
    return [create, PS]


action(
    id="containers.create_toolbox", title="Create a toolbox container",
    description="Make a toolbox (or distrobox) container for you from an image on the administrator's allowlist, then "
                "check Podman lists it. It shares your home folder; nothing is installed on the system itself.",
    risk=Risk.USER, runs_as="caller",
    params=obj({"name": NAME, "image": IMAGE, "tool": {"type": "string", "enum": list(TOOLS)}}, ("name", "image")),
    needs=("podman",), category="containers", timeout=900.0, extra_check=_create_check,
    build=_create_argv, parse=_find,
    verify=lambda p, parsed: verified(parsed["present"], f"{p['name']} {'exists' if parsed['present'] else 'was not created'}.", parsed),
    examples=("Create a toolbox called dev from the Fedora image", "Make me a distrobox for Ubuntu builds"),
)


def _control(verb: str, title: str, want: tuple, examples: tuple):
    action(
        id=f"containers.{verb}", title=title,
        description=f"podman {verb} one of your containers, then read its state back.",
        risk=Risk.USER, runs_as="caller", params=obj({"name": NAME}, ("name",)), needs=("podman",),
        category="containers", timeout=90.0, extra_check=_not_root,
        build=lambda p: [["podman", verb, p["name"]], PS], parse=_find,
        verify=lambda p, parsed: verified(parsed["state"] in want,
                                          f"{p['name']} is {parsed['state'] or 'not one of your containers'}.", parsed),
        examples=examples,
    )


_control("start", "Start a container", ("running",), ("Start my dev toolbox", "Start the container called builder"))
_control("stop", "Stop a container", ("exited", "stopped", "created"), ("Stop my dev toolbox", "Stop the container builder"))


action(
    id="containers.remove", title="Remove a container",
    description="Delete one of your containers and everything changed inside it (your home folder, which it shares, is "
                "untouched). A running one is refused unless force stops it first. Podman is checked afterwards.",
    risk=Risk.DESTRUCTIVE, runs_as="caller", params=obj({"name": NAME, "force": {"type": "boolean"}}, ("name",)),
    needs=("podman",), category="containers", reversible=False, timeout=90.0, extra_check=_not_root,
    build=lambda p: [["podman", "rm"] + (["--force"] if p.get("force") else []) + [p["name"]], PS], parse=_find,
    verify=lambda p, parsed: verified(not parsed["present"], f"{p['name']} is {'still there' if parsed['present'] else 'gone'}.", parsed),
    examples=("Delete my old toolbox", "Remove the container called builder"),
)
