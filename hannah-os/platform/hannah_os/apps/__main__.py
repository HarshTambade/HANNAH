"""python3 -m hannah_os.apps — everything installed, as JSON, for the user running it.

apps.list runs this as the caller, so desktop entries come from the caller's
own ~/.local/share and their skills are included; snaps are read from
snapd's socket when it answers.

python3 -m hannah_os.apps info SOURCE -- ID   (apps.info) prints one package's
details (info.py): version, origin, size, licence, permissions. The id is
checked again here, so nothing but a valid package id reaches a tool.
"""
from __future__ import annotations

import json
import os
import pwd
import sys

from .desktop import data_dirs
from .sources import discover


def info_main(args) -> int:
    from .info import package_info
    if len(args) != 3 or args[1] != "--":
        print(json.dumps({"error": "usage: python3 -m hannah_os.apps info SOURCE -- ID"}))
        return 2
    home = pwd.getpwuid(os.getuid()).pw_dir
    environ = {k: v for k, v in os.environ.items() if k.startswith("XDG_")} if os.environ.get("HOME") == home else {}
    try:
        found = package_info(args[0], args[2], desktop_dirs=data_dirs(environ, home=home), home=home)
    except ValueError as error:
        print(json.dumps({"error": str(error)}))
        return 2
    print(json.dumps(found))
    return 0


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["info"]:
        return info_main(args[1:])
    home = pwd.getpwuid(os.getuid()).pw_dir
    environ = {k: v for k, v in os.environ.items() if k.startswith("XDG_")} if os.environ.get("HOME") == home else {}
    found = discover(desktop_dirs=data_dirs(environ, home=home), home=home)
    try:
        from ..skills import package
        found["skills"] = package.installed(home)
    except (OSError, ValueError) as error:
        found["skills"] = []
        found["unavailable"]["skills"] = str(error)
    found["counts"] = {key: len(found[key]) for key in ("deb", "snap", "flatpak", "desktop", "skills")}
    print(json.dumps(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
