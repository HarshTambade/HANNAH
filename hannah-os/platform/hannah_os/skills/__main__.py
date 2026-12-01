"""python3 -m hannah_os.skills {list,install,update,remove,assign,unassign,allow-unattended,run} — runs as the user; prints JSON.

The skills.* broker actions run this as the caller. Exit status: 0 done,
1 refused or failed (the JSON says why), 2 usage, or the skill's own exit
status for `run`.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from typing import List, Optional

from .. import api
from . import assign, package, sandbox, workspaces_root
from .proxy import SkillProxy


def run_skill(skill_id: str, version: Optional[str] = None, args: List[str] = (), home: Optional[str] = None,
              upstream: Optional[str] = None, bwrap: Optional[str] = None, popen=subprocess.run) -> int:
    bwrap = bwrap or sandbox.find_bwrap()           # refuses before anything else when bwrap is missing
    manifest, folder = package.load_installed(skill_id, version, home)
    permissions = package.parse_permissions(manifest["permissions"])
    settings_home = home                            # None: the person's own XDG config, as skills.allow_unattended wrote it
    home = home or os.path.expanduser("~")
    workspace = os.path.join(workspaces_root(home), manifest["id"])
    os.makedirs(workspace, mode=0o700, exist_ok=True)
    base = os.path.join(api.user_runtime_dir(), "skills")
    os.makedirs(base, mode=0o700, exist_ok=True)
    proxy_dir = tempfile.mkdtemp(prefix=f"{manifest['id']}.", dir=base)
    try:
        with SkillProxy(os.path.join(proxy_dir, "broker.sock"), permissions["actions"], manifest["id"], upstream, home=settings_home):
            argv = sandbox.build_argv(manifest, folder, workspace, proxy_dir, home, permissions, bwrap, args)
            return popen(argv, shell=False, check=False).returncode
    finally:
        try:
            os.rmdir(proxy_dir)
        except OSError:
            pass


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m hannah_os.skills")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    p_install = sub.add_parser("install")
    p_install.add_argument("path")
    p_update = sub.add_parser("update")
    p_update.add_argument("path")
    for name in ("assign", "unassign"):
        p_assign = sub.add_parser(name)
        p_assign.add_argument("id")
        target = p_assign.add_mutually_exclusive_group(required=True)
        target.add_argument("--agent")
        target.add_argument("--workflow")
    p_unattended = sub.add_parser("allow-unattended")
    p_unattended.add_argument("id")
    p_unattended.add_argument("allowed", choices=("yes", "no"))
    p_remove = sub.add_parser("remove")
    p_remove.add_argument("id")
    p_remove.add_argument("--version")
    p_remove.add_argument("--purge", action="store_true")
    p_run = sub.add_parser("run")
    p_run.add_argument("id")
    p_run.add_argument("--version")
    p_run.add_argument("args", nargs=argparse.REMAINDER)
    options = parser.parse_args(argv)
    try:
        if options.command == "list":
            result = {"skills": package.installed()}
        elif options.command == "install":
            result = package.install(options.path)
        elif options.command == "update":
            result = package.update(options.path)
        elif options.command == "assign":
            result = assign.assign(options.id, options.agent, options.workflow)
        elif options.command == "unassign":
            result = assign.unassign(options.id, options.agent, options.workflow)
        elif options.command == "allow-unattended":
            result = assign.allow_unattended(options.id, options.allowed == "yes")
        elif options.command == "remove":
            result = package.remove(options.id, options.version, purge=options.purge)
        else:
            args = options.args[1:] if options.args[:1] == ["--"] else options.args
            return run_skill(options.id, options.version, args)
    except (package.SkillError, assign.AssignError, sandbox.SandboxUnavailable) as error:
        print(json.dumps({"ok": False, "reason": getattr(error, "reason", "sandbox-unavailable"), "error": str(error)}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
