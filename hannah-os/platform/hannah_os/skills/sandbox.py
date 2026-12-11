"""The bubblewrap sandbox a skill runs in. Without bwrap, a skill doesn't run at all.

What the skill sees:

    /usr (and the /bin, /lib, /sbin links of a merged-/usr system)   read-only
    a few files from /etc (dynamic linker cache, alternatives; DNS and
      certificates only with "network")                               read-only
    /skill            its own installed folder                        read-only
    /workspace        its workspace                                   writable only with "write-workspace"
    the user's home   only with "read-home", read-only, with ~/.ssh,
                      ~/.gnupg, keyrings and HANNAH's own files
                      (~/.config/hannah, ~/.local/share/hannah: memory,
                      the sync passphrase, the search index, other skills;
                      ~/.local/state/hannah) hidden
    /run/hannah-skill/broker.sock   the filtering proxy (proxy.py), the only way to the broker
    /proc, a minimal /dev, an empty /tmp
    device nodes      only for a granted devices:<bus>

and nothing else: no other part of /home, no /var, no /run, no other
processes (new PID namespace), no network unless granted (--unshare-all and
--share-net only for "network"), a new session (so it can't push keystrokes
into the terminal with TIOCSTI), killed with its parent, an empty
environment apart from the few variables set here, and no capabilities.

Ubuntu restricts unprivileged user namespaces with AppArmor; the distribution's
bwrap profile (bwrap-userns-restrict) is what allows bubblewrap to create them.
"""
from __future__ import annotations

import glob
import os
import shutil
from typing import Dict, List, Optional, Sequence

INSIDE_SKILL = "/skill"
INSIDE_WORKSPACE = "/workspace"
INSIDE_PROXY_DIR = "/run/hannah-skill"
INSIDE_PROXY = INSIDE_PROXY_DIR + "/broker.sock"

DEVICE_GLOBS: Dict[str, Sequence[str]] = {
    "usb": ("bus/usb",),
    "serial": ("ttyUSB*", "ttyACM*", "ttyS[0-9]*", "serial"),
    "i2c": ("i2c-*",),
    "spi": ("spidev*",),
    "gpio": ("gpiochip*",),
    "camera": ("video*", "media*"),
    "audio": ("snd",),
}
ETC_ALWAYS = ("/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d", "/etc/alternatives", "/etc/localtime",
              "/etc/passwd", "/etc/group")
ETC_NETWORK = ("/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf", "/etc/ssl", "/etc/ca-certificates",
               "/etc/gai.conf", "/run/systemd/resolve")
HOME_HIDDEN = (".ssh", ".gnupg", ".local/share/keyrings", ".config/hannah", ".local/share/hannah", ".local/state/hannah",
               ".password-store", ".pki", ".mozilla", ".config/google-chrome")


class SandboxUnavailable(RuntimeError):
    pass


def find_bwrap() -> str:
    path = shutil.which("bwrap")
    if not path:
        raise SandboxUnavailable("bubblewrap (bwrap) isn't installed, so skills can't run. HANNAH never runs a skill outside its sandbox.")
    return path


def device_nodes(bus: str, dev_root: str = "/dev") -> List[str]:
    found: List[str] = []
    for pattern in DEVICE_GLOBS.get(bus, ()):
        for path in sorted(glob.glob(os.path.join(dev_root, pattern))):
            if path not in found:
                found.append(path)
    return found


def build_argv(manifest: dict, skill_dir: str, workspace: str, proxy_dir: str, home: str,
               permissions: dict, bwrap: str, args: Sequence[str] = (), dev_root: str = "/dev",
               exists=os.path.exists) -> List[str]:
    """The bwrap command line for one run. `permissions` is package.parse_permissions(manifest["permissions"])."""
    argv = [bwrap, "--unshare-all"]
    if permissions["network"]:
        argv.append("--share-net")
    argv += ["--die-with-parent", "--new-session", "--cap-drop", "ALL", "--clearenv"]
    argv += ["--ro-bind", "/usr", "/usr"]
    # Ubuntu has a merged /usr: /bin, /sbin and /lib* are links into it.
    for name in ("bin", "sbin", "lib", "lib64", "lib32"):
        if name in ("bin", "sbin", "lib") or exists(f"/usr/{name}"):
            argv += ["--symlink", f"usr/{name}", f"/{name}"]
    for path in ETC_ALWAYS + (ETC_NETWORK if permissions["network"] else ()):
        argv += ["--ro-bind-try", path, path]
    argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--dir", "/run", "--dir", "/var/tmp"]
    for bus in permissions["devices"]:
        for node in device_nodes(bus, dev_root):
            argv += ["--dev-bind", node, node.replace(dev_root, "/dev", 1)]
    if permissions["read_home"]:
        argv += ["--ro-bind", home, home]
        for hidden in HOME_HIDDEN:
            target = os.path.join(home, hidden)
            if exists(target):
                argv += ["--tmpfs", target]
    argv += ["--ro-bind", skill_dir, INSIDE_SKILL]
    argv += ["--bind" if permissions["write_workspace"] else "--ro-bind", workspace, INSIDE_WORKSPACE]
    argv += ["--bind", proxy_dir, INSIDE_PROXY_DIR]
    env = {
        "PATH": "/usr/bin:/bin", "HOME": INSIDE_WORKSPACE, "LANG": "C.UTF-8", "TMPDIR": "/tmp",
        "HANNAH_SKILL_ID": manifest["id"], "HANNAH_SKILL_VERSION": manifest["version"],
        "HANNAH_OS_BROKER_SOCKET": INSIDE_PROXY, "HANNAH_SKILL_WORKSPACE": INSIDE_WORKSPACE,
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if permissions["read_home"]:
        env["HANNAH_USER_HOME"] = home
    for key in sorted(env):
        argv += ["--setenv", key, env[key]]
    argv += ["--chdir", INSIDE_WORKSPACE, "--"]
    entry = f"{INSIDE_SKILL}/payload/{manifest['entry']}"
    argv += (["/usr/bin/python3", "-I", "-B", entry] if entry.endswith(".py") else [entry])
    argv += [str(item) for item in args]
    return argv
