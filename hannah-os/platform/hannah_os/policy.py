"""Who may run what: one rule per risk class, decided by the broker.

The caller's identity is the kernel's (rpc.PeerCredentials). The rule never
depends on what a model said, and there is no setting that turns it off.

    read             any local user; no prompt
    user             the caller's own session; runs as the caller; must be confirmed
    privileged       confirmed, then polkit org.hannah.os.privileged (admin password, remembered briefly)
    hardware         confirmed, then polkit org.hannah.os.hardware (admin password, remembered briefly)
    destructive      confirmed, then polkit org.hannah.os.destructive (admin password every time)
    safety-critical  refused: robot and machine motion goes through the robot's own safety chain

polkit shows the password dialog in the caller's desktop session (or asks on
the terminal through pkttyagent), so the approval is the operating system's,
not HANNAH's.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from typing import Optional, Protocol

from .actions import Action, Risk
from .rpc import PeerCredentials

POLKIT_ACTION = {
    Risk.PRIVILEGED: "org.hannah.os.privileged",
    Risk.HARDWARE: "org.hannah.os.hardware",
    Risk.DESTRUCTIVE: "org.hannah.os.destructive",
}


@dataclass
class Decision:
    allowed: bool
    needs_confirmation: bool
    polkit_action: Optional[str]
    reason: str

    def to_json(self) -> dict:
        return {"allowed": self.allowed, "needsConfirmation": self.needs_confirmation, "polkitAction": self.polkit_action, "reason": self.reason}


def decide(action: Action) -> Decision:
    """The rule for an action, before asking anyone."""
    risk = action.risk
    if risk is Risk.SAFETY_CRITICAL:
        return Decision(False, False, None, "Robot and machine motion is never run by the broker; it goes through the robot's safety chain and approval.")
    if risk is Risk.READ:
        return Decision(True, False, None, "Reading the system's state is allowed for every local user.")
    if risk is Risk.USER:
        return Decision(True, True, None, "Changes only your own files or session; confirm it first.")
    return Decision(True, True, POLKIT_ACTION[risk], f"Needs an administrator ({POLKIT_ACTION[risk]}) after you confirm it.")


class Authorizer(Protocol):
    def authorize(self, polkit_action: str, peer: PeerCredentials, details: dict) -> tuple[bool, str]:
        ...


class PolkitAuthorizer:
    """Ask polkit through pkcheck, for the caller's process, allowing the password dialog."""

    def __init__(self, pkcheck: str = "pkcheck", timeout: float = 300.0):
        self.pkcheck = pkcheck
        self.timeout = timeout

    def available(self) -> bool:
        return shutil.which(self.pkcheck) is not None

    def authorize(self, polkit_action: str, peer: PeerCredentials, details: dict) -> tuple[bool, str]:
        if peer.uid == 0:
            return True, "The caller is root."
        if peer.pid is None:
            return False, "The caller's process isn't known, so polkit can't be asked."
        if not self.available():
            return False, "polkit (pkcheck) isn't installed, so nothing privileged can be authorized."
        argv = [self.pkcheck, "--action-id", polkit_action, "--process", f"{peer.pid},0,{peer.uid}", "--allow-user-interaction"]
        for key, value in list(details.items())[:8]:
            argv += ["--detail", str(key), str(value)[:200]]
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout, env={"LC_ALL": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
        except subprocess.TimeoutExpired:
            return False, "Nobody answered the password prompt in time."
        if done.returncode == 0:
            return True, "Authorized by polkit."
        if done.returncode == 2:
            return False, "The password prompt was dismissed."
        return False, "polkit didn't authorize it."


class DenyAll:
    def authorize(self, polkit_action: str, peer: PeerCredentials, details: dict) -> tuple[bool, str]:
        return False, "No authorizer is configured."
