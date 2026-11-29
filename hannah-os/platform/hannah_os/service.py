"""Running as a systemd service: readiness, status, the watchdog and a clean stop.

Every HANNAH OS service is Type=notify. It says READY=1 only once its socket
is listening, keeps STATUS= current for `systemctl status`, and pings the
watchdog at half of WatchdogSec= so systemd restarts it if it hangs. Outside
systemd (no NOTIFY_SOCKET) all of this is silently skipped.
"""
from __future__ import annotations

import logging
import os
import signal
import socket
import threading
from typing import Callable, Optional

log = logging.getLogger("hannah_os")


def sd_notify(state: str) -> bool:
    """Send one notification to systemd. Returns False when not running under systemd."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return False
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(address)
            sock.sendall(state.encode())
        return True
    except OSError:
        return False


def watchdog_interval() -> Optional[float]:
    """Seconds between pings, half the WatchdogSec systemd gave this process, or None."""
    usec = os.environ.get("WATCHDOG_USEC")
    pid = os.environ.get("WATCHDOG_PID")
    if not usec or (pid and pid != str(os.getpid())):
        return None
    try:
        return max(int(usec) / 2_000_000, 0.5)
    except ValueError:
        return None


def configure_logging(level: str = "INFO") -> None:
    # journald adds the time and unit; keep lines short and parseable.
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO), format="%(levelname)s %(name)s: %(message)s")


def run(name: str, start: Callable[[], None], stop: Callable[[], None], healthy: Callable[[], bool] = lambda: True) -> None:
    """Start the service, tell systemd it's ready, ping the watchdog while healthy, stop on SIGTERM or SIGINT."""
    done = threading.Event()

    def on_signal(signum, _frame):
        log.info("%s stopping (signal %s)", name, signum)
        done.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    start()
    sd_notify(f"READY=1\nSTATUS={name} is running")
    interval = watchdog_interval()
    try:
        while not done.wait(interval or 3600):
            if interval and healthy():
                sd_notify("WATCHDOG=1")
    finally:
        sd_notify("STOPPING=1")
        stop()
