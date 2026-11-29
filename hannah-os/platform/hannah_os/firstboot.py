"""First-boot setup: a library the desktop app calls, and a terminal wizard for headless editions.

    python3 -m hannah_os.firstboot          (hannah-firstboot.service runs it on tty1)

Steps, in order, each validated with its schema in STEPS before anything runs:

    locale      language, keyboard and time zone      localectl set-locale / set-keymap, timedatectl set-timezone
    user        the first account, an administrator   groupadd -f hannah-admin, useradd -G sudo,hannah-admin, chpasswd (password on stdin)
    hostname    the computer's name                   hostnamectl set-hostname
    network     wired, Wi-Fi, or skip                 a NetworkManager keyfile (0600, the passphrase never on a command line), nmcli
    enroll      link to a HANNAH server (optional)    POST <server>/api/hubs/enroll with the one-time code; the device
                                                      secret goes to /etc/hannah/enrollment.json, mode 0600
    privacy     where AI requests may go              intelligence.privacy in /etc/hannah/os.json
    finish      never run again                       /var/lib/hannah/firstboot.done, systemctl disable hannah-firstboot.service

The enrollment uses the server's existing hub protocol ("hannah-hub/1",
server/devices/router.js): to the server, a HANNAH OS device is a hub.
"""
from __future__ import annotations

import getpass
import json
import os
import platform
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Callable, Dict, List, Optional

from . import __version__, api, syscmd, updates
from .schema import obj, validate

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
PRIVACY_MODES = ["local", "private", "cloud", "hybrid"]
RESERVED_USERS = {"root", "daemon", "bin", "sys", "sync", "games", "man", "lp", "mail", "news", "uucp", "proxy", "www-data",
                  "backup", "list", "irc", "nobody", "systemd-network", "systemd-resolve", "messagebus", "syslog", "hannah",
                  "admin", "sudo", "polkitd", "gdm", "sshd"}

STEPS: Dict[str, dict] = {
    "locale": obj({
        "lang": {"type": "string", "pattern": r"[a-z]{2,3}(_[A-Z]{2})?\.UTF-8"},
        "keymap": {"type": "string", "pattern": r"[a-z][a-z0-9_-]{0,31}"},
        "timezone": {"type": "string", "pattern": r"(UTC|[A-Z][A-Za-z0-9_+-]{1,31}(/[A-Za-z0-9][A-Za-z0-9_+-]{0,31}){1,2})"},
    }, ("lang", "keymap", "timezone")),
    "user": obj({
        "username": {"type": "string", "pattern": r"[a-z_][a-z0-9_-]{0,31}"},
        "full_name": {"type": "string", "pattern": r"[^:,=\x00-\x1f]{0,64}"},
        "password": {"type": "string", "pattern": r"[^\x00-\x1f]{8,256}"},
    }, ("username", "password")),
    "hostname": obj({"hostname": {"type": "string", "pattern": r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"}}, ("hostname",)),
    "network": obj({
        "kind": {"type": "string", "enum": ["ethernet", "wifi", "skip"]},
        "ssid": {"type": "string", "pattern": r"[^\x00-\x1f;\\]{1,32}"},
        "password": {"type": "string", "pattern": r"[\x20-\x5b\x5d-\x7e]{8,63}"},
    }, ("kind",)),
    "enroll": obj({
        "server": {"type": "string", "pattern": r"https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?(/[A-Za-z0-9._~-]+)*/?"},
        "code": {"type": "string", "pattern": f"[{CODE_ALPHABET}]{{4}}-?[{CODE_ALPHABET}]{{4}}"},
    }, ("server", "code")),
    "privacy": obj({"mode": {"type": "string", "enum": PRIVACY_MODES}}, ("mode",)),
}
PRIVACY_MEANING = {
    "local": "Only models on this computer. Nothing leaves it.",
    "private": "This computer, plus models on servers you run yourself.",
    "cloud": "A cloud model provider answers requests.",
    "hybrid": "Local first; a cloud model only for what the local model can't do, and only after you approve.",
}


class SetupError(ValueError):
    pass


def check(step: str, values: dict) -> dict:
    errors = validate(STEPS[step], values, step)
    if errors:
        raise SetupError("; ".join(errors))
    return values


def _post_json(url: str, body: dict, timeout: float = 15.0) -> dict:
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": f"hannah-os/{__version__}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read(1024 * 1024).decode("utf-8") or "{}")
    except urllib.error.HTTPError as error:
        try:
            detail = json.loads(error.read().decode("utf-8") or "{}")
        except ValueError:
            detail = {}
        raise SetupError(detail.get("error") or f"The server answered {error.code}.") from None
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise SetupError(f"The server can't be reached ({type(error).__name__}).") from None


class FirstBoot:
    def __init__(self, runner: Optional[syscmd.Runner] = None, etc_dir: str = "/etc/hannah", state_dir: Optional[str] = None,
                 nm_dir: str = "/etc/NetworkManager/system-connections", zoneinfo: str = "/usr/share/zoneinfo",
                 config_path: Optional[str] = None, post: Callable[[str, dict], dict] = _post_json):
        self.runner = runner or syscmd.runner()
        self.etc_dir = etc_dir
        self.state_dir = state_dir or api.state_dir()
        self.nm_dir = nm_dir
        self.zoneinfo = zoneinfo
        self.config_path = config_path or api.config_path()
        self.post = post
        self.done: List[str] = []

    @property
    def marker(self) -> str:
        return os.path.join(self.state_dir, "firstboot.done")

    def needed(self) -> bool:
        return not os.path.exists(self.marker)

    def _run(self, argv: List[str], what: str, input: Optional[str] = None, timeout: float = 60) -> str:
        result = self.runner.run(argv, timeout=timeout, input=input)
        if result.returncode != 0:
            raise SetupError(f"{what} didn't work: {(result.stderr or result.stdout).strip()[:300]}")
        return result.stdout

    # ---- steps
    def set_locale(self, lang: str, keymap: str, timezone: str) -> dict:
        check("locale", {"lang": lang, "keymap": keymap, "timezone": timezone})
        if not os.path.isfile(os.path.join(self.zoneinfo, timezone)):
            raise SetupError(f"There is no time zone called {timezone}.")
        self._run(["localectl", "set-locale", f"LANG={lang}"], "Setting the language")
        self._run(["localectl", "set-keymap", keymap], "Setting the keyboard")
        self._run(["timedatectl", "set-timezone", timezone], "Setting the time zone")
        self.done.append("locale")
        return {"lang": lang, "keymap": keymap, "timezone": timezone}

    def create_user(self, username: str, password: str, full_name: str = "") -> dict:
        check("user", {"username": username, "password": password, "full_name": full_name})
        if username in RESERVED_USERS:
            raise SetupError(f"{username} is reserved for the system; choose another name.")
        if self.runner.run(["getent", "passwd", username], timeout=15).returncode == 0:
            raise SetupError(f"There is already an account called {username}.")
        self._run(["groupadd", "--force", "--system", "hannah-admin"], "Creating the hannah-admin group")
        self._run(["useradd", "--create-home", "--shell", "/bin/bash", "--groups", "sudo,hannah-admin", "--comment", full_name,
                   "--", username], "Creating the account")
        self._run(["chpasswd"], "Setting the password", input=f"{username}:{password}\n")
        self.done.append("user")
        return {"username": username, "groups": ["sudo", "hannah-admin"]}

    def set_hostname(self, hostname: str) -> dict:
        check("hostname", {"hostname": hostname})
        self._run(["hostnamectl", "set-hostname", hostname], "Setting the computer's name")
        self.done.append("hostname")
        return {"hostname": hostname}

    def set_network(self, kind: str, ssid: Optional[str] = None, password: Optional[str] = None) -> dict:
        values = {"kind": kind, **({"ssid": ssid} if ssid is not None else {}), **({"password": password} if password is not None else {})}
        check("network", values)
        if kind == "skip":
            self.done.append("network")
            return {"kind": "skip"}
        if kind == "ethernet":
            state = self._run(["nmcli", "-t", "-f", "STATE", "general"], "Checking the network").strip()
            self.done.append("network")
            return {"kind": "ethernet", "state": state, "connected": state.startswith("connected")}
        if not ssid:
            raise SetupError("A Wi-Fi network needs its name (SSID).")
        name = "hannah-" + re.sub(r"[^A-Za-z0-9_-]", "_", ssid)[:40]
        lines = ["[connection]", f"id={name}", f"uuid={uuid.uuid4()}", "type=wifi", "autoconnect=true", "",
                 "[wifi]", "mode=infrastructure", f"ssid={ssid}", ""]
        if password:
            lines += ["[wifi-security]", "key-mgmt=wpa-psk", f"psk={password}", ""]
        lines += ["[ipv4]", "method=auto", "", "[ipv6]", "method=auto", ""]
        self.runner.write_file(os.path.join(self.nm_dir, f"{name}.nmconnection"), "\n".join(lines), 0o600)
        self._run(["nmcli", "connection", "reload"], "Loading the Wi-Fi settings")
        self._run(["nmcli", "--wait", "45", "connection", "up", "id", name], f"Connecting to {ssid}", timeout=60)
        self.done.append("network")
        return {"kind": "wifi", "ssid": ssid, "connection": name}

    def enroll(self, server: str, code: str) -> dict:
        code = code.strip().upper() if isinstance(code, str) else code
        check("enroll", {"server": server, "code": code})
        code = code if "-" in code else f"{code[:4]}-{code[4:]}"
        edition = updates.read_edition()
        descriptor = {"protocol": "hannah-hub/1", "software": __version__, "python": platform.python_version(),
                      "system": f"HANNAH OS {edition.get('edition')} {edition.get('version') or ''}".strip(),
                      "machine": platform.machine(), "adapters": []}
        server = server.rstrip("/")
        answer = self.post(server + "/api/hubs/enroll", {"code": code, "descriptor": descriptor})
        if not isinstance(answer, dict) or not isinstance(answer.get("hubId"), str) or not isinstance(answer.get("secret"), str):
            raise SetupError("The server's answer didn't include this device's identity.")
        record = {"server": server, "hubId": answer["hubId"], "secret": answer["secret"], "fingerprint": answer.get("fingerprint"),
                  "name": answer.get("name"), "protocol": "hannah-hub/1", "enrolledAt": int(time.time())}
        self.runner.write_file(os.path.join(self.etc_dir, "enrollment.json"), json.dumps(record, indent=2) + "\n", 0o600)
        self.done.append("enroll")
        return {"hubId": record["hubId"], "name": record["name"], "fingerprint": record["fingerprint"]}

    def set_privacy(self, mode: str) -> dict:
        check("privacy", {"mode": mode})
        try:
            with open(self.config_path, encoding="utf-8") as handle:
                config = json.load(handle)
            if not isinstance(config, dict):
                config = {}
        except (OSError, ValueError):
            config = {}
        intelligence = config.get("intelligence") if isinstance(config.get("intelligence"), dict) else {}
        config["intelligence"] = {**intelligence, "privacy": mode}
        self.runner.write_file(self.config_path, json.dumps(config, indent=2, sort_keys=True) + "\n", 0o644)
        self.done.append("privacy")
        return {"privacy": mode, "meaning": PRIVACY_MEANING[mode]}

    def finish(self) -> dict:
        self.runner.write_file(self.marker, json.dumps({"time": int(time.time()), "steps": self.done}) + "\n", 0o644)
        self.runner.run(["systemctl", "disable", "hannah-firstboot.service"], timeout=30)
        return {"done": True, "marker": self.marker, "steps": self.done}


# ---------------------------------------------------------------- terminal wizard

def _ask_until(step: str, prompt: Callable[[], dict], apply: Callable[[dict], dict], say: Callable[[str], None]) -> dict:
    while True:
        values = prompt()
        try:
            return apply(values)
        except SetupError as error:
            say(f"  {error}")


def wizard(setup: FirstBoot, ask: Callable[[str], str] = input, secret: Callable[[str], str] = getpass.getpass,
           say: Callable[[str], None] = print) -> dict:
    say("Welcome to HANNAH OS. Let's set up this computer.\n")
    results = {}
    results["locale"] = _ask_until("locale", lambda: {
        "lang": ask("Language [en_US.UTF-8]: ").strip() or "en_US.UTF-8",
        "keymap": ask("Keyboard layout [us]: ").strip() or "us",
        "timezone": ask("Time zone, e.g. Europe/Berlin [UTC]: ").strip() or "UTC"},
        lambda v: setup.set_locale(v["lang"], v["keymap"], v["timezone"]), say)

    def user_prompt() -> dict:
        username = ask("Your user name (lower case): ").strip()
        full_name = ask("Your full name: ").strip()
        password = secret("Password (8 characters or more): ")
        if secret("Password again: ") != password:
            return {"username": username, "full_name": full_name, "password": ""}
        return {"username": username, "full_name": full_name, "password": password}
    results["user"] = _ask_until("user", user_prompt, lambda v: setup.create_user(v["username"], v["password"], v["full_name"]), say)
    results["hostname"] = _ask_until("hostname", lambda: {"hostname": ask("Computer name [hannah]: ").strip() or "hannah"},
                                     lambda v: setup.set_hostname(v["hostname"]), say)

    def network_prompt() -> dict:
        kind = (ask("Network: wired, wifi or skip [wired]: ").strip().lower() or "wired").replace("wired", "ethernet")
        if kind != "wifi":
            return {"kind": kind}
        ssid = ask("Wi-Fi network name: ").strip()
        password = secret("Wi-Fi password (empty for an open network): ")
        return {"kind": kind, "ssid": ssid, **({"password": password} if password else {})}
    results["network"] = _ask_until("network", network_prompt, lambda v: setup.set_network(**v), say)

    if ask("Link this computer to a HANNAH server? [y/N]: ").strip().lower().startswith("y"):
        def enroll_prompt() -> dict:
            return {"server": ask("Server address (https://...): ").strip(), "code": ask("One-time code: ").strip()}

        def enroll_apply(values: dict) -> dict:
            if not values["server"] and not values["code"]:
                return {"skipped": True}
            return setup.enroll(values["server"], values["code"])
        results["enroll"] = _ask_until("enroll", enroll_prompt, enroll_apply, say)
    for mode in PRIVACY_MODES:
        say(f"  {mode:<8} {PRIVACY_MEANING[mode]}")
    results["privacy"] = _ask_until("privacy", lambda: {"mode": ask("AI privacy mode [local]: ").strip().lower() or "local"},
                                    lambda v: setup.set_privacy(v["mode"]), say)
    results["finish"] = setup.finish()
    say("\nAll set. Sign in as " + results["user"]["username"] + ".")
    return results


def main(argv: Optional[List[str]] = None) -> int:
    setup = FirstBoot()
    if not setup.needed():
        print("First-boot setup has already been done.")
        return 0
    if os.geteuid() != 0:
        print("First-boot setup must run as root.", file=sys.stderr)
        return 1
    try:
        wizard(setup)
    except (EOFError, KeyboardInterrupt):
        print("\nSetup stopped; it will start again on the next boot.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
