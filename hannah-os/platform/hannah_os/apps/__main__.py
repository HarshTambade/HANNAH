"""python3 -m hannah_os.apps — everything installed, as JSON, for the user running it.

apps.list runs this as the caller, so desktop entries come from the caller's
own ~/.local/share and their skills are included; snaps are read from
snapd's socket when it answers.
"""
from __future__ import annotations

import json
import os
import pwd
import sys

from .desktop import data_dirs
from .sources import discover


def main() -> int:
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
