"""Desktop notifications for the signed-in user.

Sent through the freedesktop notification service on the session bus:

    gdbus call --session --dest org.freedesktop.Notifications
          --object-path /org/freedesktop/Notifications
          --method org.freedesktop.Notifications.Notify
          'HANNAH' 0 'dialog-information' '<summary>' '<body>' [] {'urgency': <byte 1>} 8000

and, when gdbus isn't installed, `notify-send`. Every command is an argument
vector (never a shell). When neither tool exists, nothing is sent and the
reason is logged and returned.

The text is cleaned before it leaves the process: anything that looks like a
credential (memory.find_secret) is cut out, system data (usernames, the
hostname, home paths, addresses, serial numbers) is replaced by the
Intelligence redactor, control characters are dropped and the length is
capped, because a notification can show on a lock screen.
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
from typing import Callable, List, Optional

log = logging.getLogger("hannah_os.notify")

APP_NAME = "HANNAH"
URGENCY = {"low": 0, "normal": 1, "critical": 2}
MAX_SUMMARY = 120
MAX_BODY = 600
TIMEOUT_MS = 8000
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _gvariant_string(text: str) -> str:
    """A GVariant text-format string literal, so gdbus never reinterprets the text as another value."""
    escaped = text.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n").replace("\t", " ")
    return f"'{escaped}'"


class Notifier:
    def __init__(self, redactor=None, which: Callable[[str], Optional[str]] = shutil.which, run=subprocess.run,
                 enabled: bool = True, timeout: float = 10.0):
        self.redactor = redactor
        self.which = which
        self.run = run
        self.enabled = enabled
        self.timeout = timeout
        self.sent: List[dict] = []   # what was sent (clean text), newest last; for status and tests

    def clean(self, text: str, limit: int) -> str:
        from .memory import SECRET_PATTERNS
        text = str(text or "")
        for _label, pattern in SECRET_PATTERNS:
            text = pattern.sub("•••", text)
        if self.redactor is not None:
            text = self.redactor.redact(text)[0]
        text = _CONTROL.sub("", text).strip()
        return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"

    def argv(self, summary: str, body: str, urgency: str = "normal") -> Optional[List[str]]:
        """The command that would be run, or None when there's no way to notify."""
        level = urgency if urgency in URGENCY else "normal"
        gdbus = self.which("gdbus")
        if gdbus:
            return [gdbus, "call", "--session", "--dest", "org.freedesktop.Notifications",
                    "--object-path", "/org/freedesktop/Notifications", "--method", "org.freedesktop.Notifications.Notify",
                    _gvariant_string(APP_NAME), "0", _gvariant_string("dialog-information"), _gvariant_string(summary),
                    _gvariant_string(body), "[]", "{'urgency': <byte %d>}" % URGENCY[level], str(TIMEOUT_MS)]
        notify_send = self.which("notify-send")
        if notify_send:
            return [notify_send, f"--app-name={APP_NAME}", f"--urgency={level}", f"--expire-time={TIMEOUT_MS}",
                    "--icon=dialog-information", "--", summary, body]
        return None

    def send(self, summary: str, body: str = "", urgency: str = "normal") -> dict:
        """Show a notification. Returns {"sent", "via", "reason"}; never raises."""
        if not self.enabled:
            return {"sent": False, "via": None, "reason": "Notifications are turned off (intelligence.notifications)."}
        summary, body = self.clean(summary, MAX_SUMMARY), self.clean(body, MAX_BODY)
        if not summary:
            return {"sent": False, "via": None, "reason": "There was nothing to say."}
        argv = self.argv(summary, body, urgency)
        if argv is None:
            reason = "Neither gdbus nor notify-send is installed, so no desktop notification was shown."
            log.info("notification not shown: %s (%s)", reason, summary)
            return {"sent": False, "via": None, "reason": reason}
        via = "gdbus" if argv[1:2] == ["call"] else "notify-send"
        try:
            done = self.run(argv, shell=False, capture_output=True, text=True, timeout=self.timeout, check=False)
        except (OSError, subprocess.SubprocessError) as error:
            log.info("notification not shown: %s couldn't run (%s)", via, error)
            return {"sent": False, "via": via, "reason": f"{via} couldn't run: {error}"}
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or "").strip().splitlines()[-1:] or [""]
            log.info("notification not shown: %s exited %s %s", via, done.returncode, detail[0])
            return {"sent": False, "via": via, "reason": f"{via} exited with status {done.returncode}: {detail[0]}".rstrip(": ")}
        self.sent.append({"summary": summary, "body": body, "urgency": urgency, "via": via})
        del self.sent[:-20]
        return {"sent": True, "via": via, "reason": None}


class RecordingNotifier(Notifier):
    """Keeps what would have been shown and runs nothing (tests, and a session without a desktop)."""

    def __init__(self, redactor=None):
        super().__init__(redactor=redactor, which=lambda name: None)
        self.shown: List[dict] = []

    def send(self, summary: str, body: str = "", urgency: str = "normal") -> dict:
        item = {"summary": self.clean(summary, MAX_SUMMARY), "body": self.clean(body, MAX_BODY), "urgency": urgency}
        self.shown.append(item)
        return {"sent": True, "via": "recording", "reason": None}
