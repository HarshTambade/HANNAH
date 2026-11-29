"""Removing system data from text before it leaves this computer.

Removed: usernames (the current user and every local account with a home
directory), the hostname, home directory paths, IPv4 and IPv6 addresses, MAC
addresses and serial numbers (labelled ones, and this machine's own DMI
serials). Each is replaced by a placeholder like <user> or <ip>, so the model
can still tell that something was there.
"""
from __future__ import annotations

import getpass
import ipaddress
import os
import re
import socket
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Tuple

_IPV4 = re.compile(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![\d.])")
_IPV6_CANDIDATE = re.compile(r"(?<![\w:.])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?:%[\w.-]+)?(?![\w:])")
_MAC = re.compile(r"(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])")
_SERIAL = re.compile(r"(?i)\b(serial(?:\s*(?:number|no\.?|#))?|s/n|sn)\s*[:=#]?\s*([A-Za-z0-9][A-Za-z0-9-]{3,})")
_HOME = re.compile(r"(?:/home|/Users|/var/home)/[^/\s'\"]+")


def _local_accounts() -> List[str]:
    names = []
    try:
        import pwd
        for entry in pwd.getpwall():
            if entry.pw_uid >= 1000 and entry.pw_dir.startswith(("/home/", "/Users/", "/var/home/")):
                names.append(entry.pw_name)
    except (ImportError, KeyError, OSError):
        pass
    return names


def _machine_serials() -> List[str]:
    serials = []
    for name in ("product_serial", "board_serial", "chassis_serial", "product_uuid"):
        try:
            with open(os.path.join("/sys/class/dmi/id", name)) as handle:
                value = handle.read().strip()
        except OSError:
            continue
        if len(value) >= 4 and value.lower() not in ("none", "default string", "to be filled by o.e.m."):
            serials.append(value)
    return serials


@dataclass
class Redactor:
    usernames: List[str] = field(default_factory=list)
    hostnames: List[str] = field(default_factory=list)
    homes: List[str] = field(default_factory=list)
    serials: List[str] = field(default_factory=list)

    @classmethod
    def for_this_machine(cls, extra_usernames: Iterable[str] = ()) -> "Redactor":
        users = set(extra_usernames)
        for getter in (getpass.getuser, lambda: os.environ.get("USER") or "", lambda: os.environ.get("LOGNAME") or ""):
            try:
                value = getter()
            except Exception:  # getpass raises several kinds when there's no user
                value = ""
            if value:
                users.add(value)
        users.update(_local_accounts())
        host = socket.gethostname()
        hosts = {host, host.split(".")[0]} if host else set()
        try:
            hosts.add(socket.getfqdn())
        except OSError:
            pass
        homes = {os.path.expanduser("~")}
        return cls(sorted(u for u in users if len(u) >= 2), sorted(h for h in hosts if h and h != "localhost"),
                   sorted(h for h in homes if h and h != "/"), _machine_serials())

    def redact(self, text: str) -> Tuple[str, List[str]]:
        """The text with system data replaced, and what kinds were removed."""
        if not text:
            return text, []
        removed: List[str] = []

        def sub(pattern, repl, value, kind):
            new, count = pattern.subn(repl, value)
            if count and kind not in removed:
                removed.append(kind)
            return new

        out = text
        for home in sorted(self.homes, key=len, reverse=True):
            out = sub(re.compile(re.escape(home)), "~", out, "home path")
        out = sub(_HOME, "<home>", out, "home path")
        for serial in self.serials:
            out = sub(re.compile(re.escape(serial)), "<serial>", out, "serial number")
        out = sub(_SERIAL, lambda m: f"{m.group(1)} <serial>", out, "serial number")
        out = sub(_MAC, "<mac>", out, "MAC address")
        out = sub(_IPV4, "<ip>", out, "IP address")
        def ipv6(match):
            try:
                ipaddress.IPv6Address(match.group(0).split("%")[0])
                return "<ip>"
            except ValueError:
                return match.group(0)
        out = sub(_IPV6_CANDIDATE, ipv6, out, "IP address") if any(ipv6(m) == "<ip>" for m in _IPV6_CANDIDATE.finditer(out)) else out
        for host in sorted(self.hostnames, key=len, reverse=True):
            out = sub(re.compile(r"(?i)(?<![\w-])" + re.escape(host) + r"(?![\w-])"), "<hostname>", out, "hostname")
        for user in sorted(self.usernames, key=len, reverse=True):
            out = sub(re.compile(r"(?<![\w-])" + re.escape(user) + r"(?![\w-])"), "<user>", out, "username")
        return out, removed

    def contains_system_data(self, text: str) -> bool:
        return bool(self.redact(text)[1])


def redact(text: str, redactor: Optional[Redactor] = None) -> str:
    return (redactor or Redactor.for_this_machine()).redact(text)[0]
