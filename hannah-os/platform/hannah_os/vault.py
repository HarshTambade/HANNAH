"""Secrets in the OS keyring, never in a config file or in memory.

HANNAH OS keeps tokens (a private or cloud model endpoint's key, the HANNAH
account key memory sync uses) in the user's Secret Service keyring (GNOME
Keyring, KWallet's Secret Service, KeePassXC) through libsecret's command-line
tool `secret-tool` (package libsecret-tools):

    store    secret-tool store --label "HANNAH OS: <label>" service hannah-os label <label>
             the secret is written to the tool's standard input, never on its
             command line (where other users could read it in /proc)
    lookup   secret-tool lookup service hannah-os label <label>
    delete   secret-tool clear service hannah-os label <label>

A label is a short name (letters, digits, dots, dashes, underscores), not a
secret. Configuration refers to a stored secret as {"keyring": "<label>"}
(intelligence/config.py), and `hannah-os secret set|delete <label>` manages
them from the terminal.

Commands go through syscmd's runner (argv, shell=False), which tests replace
with a recorder. When secret-tool isn't installed, or there is no Secret
Service on the session bus (no desktop session, a locked or missing keyring),
every call raises KeyringUnavailable with a message that says so; there is no
fallback to a plaintext file.

Unverified here: this was written and tested on macOS with a fake runner;
talking to a real GNOME Keyring has not been run. In particular, how a failure
is classified is a guess until it is checked on a GNOME session (locked keyring,
no D-Bus session, missing item): _NO_SERVICE matches secret-tool's stderr by
words, including "prompt" and "locked", so a locked keyring is reported as
"unavailable"; and lookup() treats a non-zero exit with nothing printed as
"not found", which is what secret-tool is expected to do for a missing item.
"""
from __future__ import annotations

import os
import re
from typing import Dict, Optional

from . import syscmd

SERVICE = "hannah-os"
TOOL = "secret-tool"
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")   # never starting with "-": secret-tool would read an option
MAX_SECRET = 16384
# Unverified guesses at secret-tool/libsecret error text (see the module docstring).
# What secret-tool needs to find the session's Secret Service; syscmd's runner passes nothing else through.
SESSION_ENV = ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "HOME", "USER", "LOGNAME", "DISPLAY", "WAYLAND_DISPLAY")
_NO_SERVICE = re.compile(r"(?i)(org\.freedesktop\.secrets|secret service|dbus|d-bus|no such interface|"
                         r"cannot autolaunch|not provided by any \.service|prompt|locked)")


class VaultError(Exception):
    pass


class KeyringUnavailable(VaultError):
    """There is no OS keyring to use (secret-tool missing, or no Secret Service in this session)."""


def check_label(label: str) -> str:
    if not isinstance(label, str) or not LABEL.fullmatch(label):
        raise VaultError("A keyring label is 1-64 letters, digits, dots, dashes or underscores, starting with a letter or digit.")
    return label


class Vault:
    def __init__(self, runner: Optional[syscmd.Runner] = None, timeout: float = 20.0):
        self._runner = runner
        self.timeout = timeout

    @property
    def runner(self) -> syscmd.Runner:
        return self._runner or syscmd.runner()

    @staticmethod
    def _env() -> Dict[str, str]:
        return {name: os.environ[name] for name in SESSION_ENV if os.environ.get(name)}

    def available(self) -> bool:
        return self.runner.which(TOOL) is not None

    def _need_tool(self) -> None:
        if not self.available():
            raise KeyringUnavailable("The OS keyring isn't available: secret-tool (libsecret-tools) isn't installed, "
                                     "so HANNAH can't store or read secrets there.")

    @staticmethod
    def _failed(result, what: str) -> VaultError:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        detail = detail[0][:200] if detail else f"exit status {result.returncode}"
        if result.returncode == 127 or _NO_SERVICE.search(detail):
            return KeyringUnavailable(f"The OS keyring isn't available in this session ({detail}); "
                                      "unlock it, or sign in to a desktop session, and try again.")
        return VaultError(f"The OS keyring couldn't {what} ({detail}).")

    def store(self, label: str, secret: str) -> None:
        check_label(label)
        if not isinstance(secret, str) or not secret:
            raise VaultError("There's no secret to store.")
        if len(secret) > MAX_SECRET:
            raise VaultError(f"A secret can be at most {MAX_SECRET} characters.")
        if "\n" in secret or "\r" in secret or "\0" in secret:
            raise VaultError("A secret must be one line.")
        self._need_tool()
        argv = [TOOL, "store", "--label", f"HANNAH OS: {label}", "service", SERVICE, "label", label]
        result = self.runner.run(argv, timeout=self.timeout, input=secret, env=self._env())
        if result.returncode != 0:
            raise self._failed(result, "store the secret")

    def lookup(self, label: str) -> Optional[str]:
        """The secret stored under the label, or None when there isn't one."""
        check_label(label)
        self._need_tool()
        result = self.runner.run([TOOL, "lookup", "service", SERVICE, "label", label], timeout=self.timeout, env=self._env())
        if result.returncode != 0:
            if not (result.stderr or "").strip() and not (result.stdout or "").strip():
                return None          # secret-tool says "not found" with status 1 and nothing printed
            raise self._failed(result, "look up the secret")
        secret = (result.stdout or "").rstrip("\r\n")
        return secret or None

    def delete(self, label: str) -> bool:
        """Remove the secret; False when there was none."""
        check_label(label)
        self._need_tool()
        if self.lookup(label) is None:
            return False
        result = self.runner.run([TOOL, "clear", "service", SERVICE, "label", label], timeout=self.timeout, env=self._env())
        if result.returncode != 0:
            raise self._failed(result, "delete the secret")
        return True
