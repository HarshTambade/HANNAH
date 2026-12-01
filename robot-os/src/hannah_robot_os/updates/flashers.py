"""How a firmware image reaches a motor controller or microcontroller.

The signed device update path (device_update.py) never talks to hardware
itself: it hands a verified image to a Flasher. Three are here.

- NoFlasher: the default. Every call fails with "no flasher configured", so a
  robot without a configured flasher refuses firmware rather than pretending.
- FakeFlasher: for tests. Keeps images in memory and can be told to fail a
  flash, a readback or a revert.
- DfuUtilFlasher: runs the `dfu-util` command-line tool (USB DFU, including
  ST's DfuSe extension) with argv built from its documented options:
  `-d VID:PID`, `-S SERIAL`, `-a ALT`, `-s ADDRESS[:LENGTH]`, `-D FILE`
  (download to the device) and `-U FILE` (upload from the device, used to read
  the image back and compare it byte for byte). It has been checked only
  against a fake runner that records the argv; it has never been run against a
  real device here.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol


class FlashError(RuntimeError):
    pass


class Flasher(Protocol):
    name: str

    def flash(self, component: str, image: Path) -> None: ...

    def verify(self, component: str, image: Path) -> bool: ...


class NoFlasher:
    name = "none"

    def flash(self, component: str, image: Path) -> None:
        raise FlashError("no flasher configured on this robot; firmware can't be applied")

    def verify(self, component: str, image: Path) -> bool:
        raise FlashError("no flasher configured on this robot; firmware can't be applied")


@dataclass
class FakeFlasher:
    """An in-memory controller memory per component. Not hardware."""

    name: str = "fake"
    memory: dict = field(default_factory=dict)
    fail_flash: bool = False
    fail_verify: bool = False
    # Fail only this many readbacks, then read back truthfully.
    fail_verify_count: int = 0
    # Fail every flash after this many have succeeded (None: never). Lets a test break the revert.
    fail_after: int | None = None
    flashed: list = field(default_factory=list)

    def flash(self, component: str, image: Path) -> None:
        if self.fail_flash or (self.fail_after is not None and len(self.flashed) >= self.fail_after):
            raise FlashError("fake flasher: write failed")
        data = Path(image).read_bytes()
        self.memory[component] = data
        self.flashed.append((component, data))

    def verify(self, component: str, image: Path) -> bool:
        if self.fail_verify:
            return False
        if self.fail_verify_count > 0:
            self.fail_verify_count -= 1
            return False
        return self.memory.get(component) == Path(image).read_bytes()


_USB_ID = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{4}$")
_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{1,8}$")


@dataclass
class DfuTarget:
    usb_id: str            # "0483:df11"
    alt: int = 0           # DFU alternate setting
    serial: str = ""       # pick one device when several are attached
    address: str = ""      # DfuSe start address, e.g. "0x08000000"; needed for readback

    def check(self) -> None:
        if not _USB_ID.match(self.usb_id):
            raise FlashError(f"bad USB id {self.usb_id!r}; expected VID:PID in hex")
        if not isinstance(self.alt, int) or isinstance(self.alt, bool) or not 0 <= self.alt <= 255:
            raise FlashError("bad DFU alternate setting")
        if self.serial and not re.match(r"^[0-9A-Za-z._-]{1,64}$", self.serial):
            raise FlashError("bad device serial")
        if self.address and not _ADDRESS.match(self.address):
            raise FlashError("bad DfuSe address")


def _run(argv: list[str]) -> tuple[int, str]:
    done = subprocess.run(argv, capture_output=True, text=True, timeout=600, check=False)
    return done.returncode, (done.stdout + done.stderr)[-2000:]


@dataclass
class DfuUtilFlasher:
    """Flash through `dfu-util`. Each component the robot may flash is named in `targets`."""

    targets: dict
    binary: str = "dfu-util"
    run: Callable[[list[str]], tuple[int, str]] = _run
    which: Callable[[str], str | None] = shutil.which
    name: str = "dfu-util"

    def _base(self, component: str) -> list[str]:
        target = self.targets.get(component)
        if not isinstance(target, DfuTarget):
            raise FlashError(f"no dfu-util target configured for {component!r}")
        target.check()
        tool = self.which(self.binary)
        if not tool:
            raise FlashError(f"{self.binary} isn't installed on this robot")
        argv = [tool, "-d", target.usb_id, "-a", str(target.alt)]
        if target.serial:
            argv += ["-S", target.serial]
        return argv

    def download_argv(self, component: str, image: Path) -> list[str]:
        argv = self._base(component)
        address = self.targets[component].address
        if address:
            argv += ["-s", address]
        return argv + ["-D", str(image)]

    def upload_argv(self, component: str, out: Path, length: int) -> list[str]:
        address = self.targets[component].address
        if not address:
            raise FlashError(f"reading {component!r} back needs a DfuSe address in its target")
        return self._base(component) + ["-s", f"{address}:{int(length)}", "-U", str(out)]

    def flash(self, component: str, image: Path) -> None:
        code, output = self.run(self.download_argv(component, Path(image)))
        if code != 0:
            raise FlashError(f"dfu-util download failed (exit {code}): {output.strip()[-300:]}")

    def verify(self, component: str, image: Path) -> bool:
        expected = Path(image).read_bytes()
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "readback.bin"
            code, _ = self.run(self.upload_argv(component, out, len(expected)))
            if code != 0 or not out.is_file():
                return False
            return out.read_bytes()[: len(expected)] == expected
