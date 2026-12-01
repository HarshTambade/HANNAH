"""Bluetooth Low Energy (GATT) through BlueZ on Linux, driven by its own command-line tools.

The hub carries no Bluetooth stack. On Linux, BlueZ owns the radio; HANNAH
talks to it over D-Bus by running `gdbus` (GLib) and, for a scan,
`bluetoothctl`. Every call is an argument list run without a shell, with a
time limit. Nothing here works on another system: it is refused with the reason.

  scan            bluetoothctl --timeout N scan on (1 to 15 seconds), on the default controller
  connect         org.bluez.Device1.Connect, then wait for ServicesResolved
  characteristics org.freedesktop.DBus.ObjectManager.GetManagedObjects, filtered to one device
  read / write    org.bluez.GattCharacteristic1.ReadValue / WriteValue, by object path found from the UUID
  notifications   StartNotify, and `gdbus monitor` for the PropertiesChanged signals that carry the values

gdbus prints D-Bus values in GVariant text format; parse() reads that format.
Pairing and bonding are not offered: a device that needs them must be paired
with bluetoothctl by a person first.
"""
from __future__ import annotations

import platform
import re
import shutil
import struct
import subprocess
import threading

ADDRESS = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
CONTROLLER = re.compile(r"^hci\d{1,2}$")
UUID_FULL = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
BASE_UUID = "-0000-1000-8000-00805f9b34fb"
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\x01|\x02")
MAX_OUTPUT = 8 * 1024 * 1024
MAX_VALUE = 512  # the largest attribute value GATT allows
FORMATS = {"uint8": "B", "int8": "b", "uint16": "H", "int16": "h", "uint32": "I", "int32": "i", "float32": "f", "float64": "d", "utf8": None}

ERRORS = {
    "org.freedesktop.DBus.Error.UnknownObject": "unknown-device", "org.freedesktop.DBus.Error.UnknownMethod": "unknown-device",
    "org.freedesktop.DBus.Error.ServiceUnknown": "no-bluez", "org.freedesktop.DBus.Error.AccessDenied": "permission",
    "org.freedesktop.DBus.Error.NoReply": "timeout", "org.freedesktop.DBus.Error.Timeout": "timeout", "org.freedesktop.DBus.Error.TimedOut": "timeout",
    "org.bluez.Error.NotConnected": "disconnected", "org.bluez.Error.NotAuthorized": "refused", "org.bluez.Error.NotPermitted": "refused",
    "org.bluez.Error.AuthenticationFailed": "refused", "org.bluez.Error.NotSupported": "refused", "org.bluez.Error.InvalidValueLength": "refused",
    "org.bluez.Error.InProgress": "busy", "org.bluez.Error.NotReady": "no-radio", "org.bluez.Error.Failed": "failed",
}


class BleError(Exception):
    def __init__(self, message: str, reason: str = "error"):
        super().__init__(message)
        self.reason = reason


def system() -> str:
    return platform.system()


def require_linux() -> None:
    if system() != "Linux":
        raise BleError(f"Bluetooth LE works only on a Linux hub with BlueZ. This hub runs {system() or 'an unknown system'}.", "unsupported-platform")


def tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise BleError(f"`{name}` isn't installed on this hub. Install BlueZ{' and GLib (libglib2.0-bin)' if name == 'gdbus' else ''}.", "missing-tool")
    return path


def uuid(value) -> str:
    """A UUID in its full lower-case form. A 16- or 32-bit short form is put on the Bluetooth base UUID."""
    text = str(value or "").strip().lower()
    if text.startswith("0x"):
        text = text[2:]
    if re.fullmatch(r"[0-9a-f]{4}", text):
        return f"0000{text}{BASE_UUID}"
    if re.fullmatch(r"[0-9a-f]{8}", text):
        return f"{text}{BASE_UUID}"
    if UUID_FULL.match(text):
        return text
    raise BleError(f"{value!r} isn't a Bluetooth UUID.", "bad-uuid")


def decode_value(data: bytes, fmt: str, endian: str = "little", at: int = 0):
    """A characteristic's bytes as a number or text. Raises when they don't fit the format."""
    if fmt not in FORMATS:
        raise BleError(f"{fmt!r} isn't a value format.", "bad-format")
    if not isinstance(at, int) or at < 0 or at >= MAX_VALUE:
        raise BleError("The byte position is outside a GATT value.", "bad-format")
    data = bytes(data)[at:]
    if fmt == "utf8":
        try:
            return data.split(b"\x00", 1)[0].decode("utf-8")
        except UnicodeDecodeError:
            raise BleError("The value isn't UTF-8 text.", "bad-value") from None
    code = (">" if endian == "big" else "<") + FORMATS[fmt]
    size = struct.calcsize(code)
    if len(data) < size:
        raise BleError(f"The value has {len(data)} byte(s); {fmt} needs {size}.", "bad-value")
    return struct.unpack(code, data[:size])[0]


def encode_value(value, fmt: str, endian: str = "little") -> bytes:
    if fmt not in FORMATS:
        raise BleError(f"{fmt!r} isn't a value format.", "bad-format")
    if fmt == "utf8":
        data = str(value).encode("utf-8")
        if len(data) > MAX_VALUE:
            raise BleError("The text is longer than a GATT value can be.", "bad-value")
        return data
    code = (">" if endian == "big" else "<") + FORMATS[fmt]
    try:
        return struct.pack(code, value if fmt.startswith("float") else int(value))
    except (struct.error, OverflowError, ValueError):
        raise BleError(f"{value} doesn't fit in {fmt}.", "bad-value") from None


# ---------- GVariant text format, as gdbus prints it ----------

class _Parser:
    KEYWORDS = {"byte", "int16", "uint16", "int32", "uint32", "int64", "uint64", "handle", "double", "objectpath", "signature", "boolean", "string"}

    def __init__(self, text: str):
        self.text, self.at, self.depth = text, 0, 0

    def fail(self, what: str):
        raise BleError(f"BlueZ's answer couldn't be read ({what} at {self.at}).", "protocol")

    def ws(self) -> None:
        while self.at < len(self.text) and self.text[self.at] in " \t\r\n":
            self.at += 1

    def peek(self) -> str:
        self.ws()
        return self.text[self.at] if self.at < len(self.text) else ""

    def expect(self, char: str) -> None:
        if self.peek() != char:
            self.fail(f"expected {char!r}")
        self.at += 1

    def value(self):
        self.depth += 1
        if self.depth > 64:
            self.fail("too deeply nested")
        try:
            return self._value()
        finally:
            self.depth -= 1

    def _value(self):
        char = self.peek()
        if char == "@":
            end = self.at
            while end < len(self.text) and self.text[end] not in " \t\r\n":
                end += 1
            self.at = end
            return self.value()
        if char == "<":
            self.at += 1
            inner = self.value()
            self.expect(">")
            return inner
        if char in "([":
            close = ")" if char == "(" else "]"
            self.at += 1
            items = []
            while self.peek() != close:
                items.append(self.value())
                if self.peek() == ",":
                    self.at += 1
                elif self.peek() != close:
                    self.fail("expected , or a closing bracket")
            self.at += 1
            return tuple(items) if char == "(" else items
        if char == "{":
            self.at += 1
            out = {}
            while self.peek() != "}":
                key = self.value()
                self.expect(":")
                out[key if not isinstance(key, list) else tuple(key)] = self.value()
                if self.peek() == ",":
                    self.at += 1
                elif self.peek() != "}":
                    self.fail("expected , or }")
            self.at += 1
            return out
        if char in "'\"":
            return self.string()
        if char == "b" and self.text[self.at + 1:self.at + 2] in ("'", '"'):
            self.at += 1
            return self.string().encode("latin-1", "replace")
        word = re.match(r"[A-Za-z_][A-Za-z0-9_]*", self.text[self.at:])
        if word:
            name = word.group(0)
            self.at += len(name)
            if name == "true":
                return True
            if name == "false":
                return False
            if name == "nothing":
                return None
            if name == "just":
                return self.value()
            if name in ("inf", "nan"):
                return float(name)
            if name in self.KEYWORDS:
                return self.value()
            self.fail(f"unknown word {name!r}")
        number = re.match(r"[-+]?(0x[0-9a-fA-F]+|(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?|inf|nan)", self.text[self.at:])
        if number:
            self.at += len(number.group(0))
            literal = number.group(0)
            if "x" in literal.lower():
                return int(literal, 16)
            if any(mark in literal for mark in ".eEn"):
                return float(literal)
            return int(literal)
        self.fail("unexpected character")

    def string(self) -> str:
        quote = self.text[self.at]
        self.at += 1
        out = []
        while True:
            if self.at >= len(self.text):
                self.fail("unterminated text")
            char = self.text[self.at]
            self.at += 1
            if char == quote:
                return "".join(out)
            if char != "\\":
                out.append(char)
                continue
            escape = self.text[self.at:self.at + 1]
            self.at += 1
            simple = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "\\": "\\", "'": "'", '"': '"'}
            if escape in simple:
                out.append(simple[escape])
            elif escape in ("u", "U", "x"):
                size = {"u": 4, "U": 8, "x": 2}[escape]
                digits = self.text[self.at:self.at + size]
                if not re.fullmatch(r"[0-9a-fA-F]+", digits or "") or len(digits) != size:
                    self.fail("bad escape")
                out.append(chr(int(digits, 16)))
                self.at += size
            else:
                out.append(escape)


def parse(text: str):
    """One GVariant in text format (what `gdbus call` prints) as Python values."""
    if len(text) > MAX_OUTPUT:
        raise BleError("BlueZ's answer was too large.", "protocol")
    parser = _Parser(text)
    value = parser.value()
    if parser.peek():
        parser.fail("trailing text")
    return value


def as_bytes(value) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, list) and all(isinstance(item, int) and 0 <= item <= 255 for item in value):
        return bytes(value)
    raise BleError("BlueZ's value wasn't a list of bytes.", "protocol")


def byte_array(data: bytes) -> str:
    """Bytes as a GVariant byte array for a gdbus argument."""
    return "[" + ", ".join(f"byte 0x{byte:02x}" for byte in data) + "]" if data else "@ay []"


# ---------- BlueZ over gdbus ----------

class Bluez:
    def __init__(self, controller: str = "hci0", timeout: float = 8.0):
        require_linux()
        if not CONTROLLER.match(str(controller)):
            raise BleError("The Bluetooth controller must be named like hci0.", "bad-setting")
        self.controller = controller
        self.timeout = float(timeout)
        self.gdbus = tool("gdbus")

    def device_path(self, address: str) -> str:
        if not ADDRESS.match(str(address)):
            raise BleError(f"{address!r} isn't a Bluetooth address such as AA:BB:CC:DD:EE:FF.", "bad-setting")
        return f"/org/bluez/{self.controller}/dev_{address.upper().replace(':', '_')}"

    def call(self, path: str, method: str, *args: str, timeout: float | None = None):
        limit = max(1, int(round(timeout or self.timeout)))
        argv = [self.gdbus, "call", "--system", "--dest", "org.bluez", "--object-path", path, "--timeout", str(limit), "--method", method, *args]
        try:
            done = subprocess.run(argv, capture_output=True, timeout=limit + 3, check=False)
        except subprocess.TimeoutExpired:
            raise BleError(f"BlueZ didn't answer {method.rsplit('.', 1)[-1]} in time.", "timeout") from None
        except OSError as error:
            raise BleError(f"gdbus couldn't run ({type(error).__name__}).", "missing-tool") from None
        if done.returncode != 0:
            raise self._error(done.stderr.decode("utf-8", "replace"), method)
        return parse(done.stdout.decode("utf-8", "replace").strip())

    @staticmethod
    def _error(text: str, method: str) -> BleError:
        found = re.search(r"GDBus\.Error:([A-Za-z0-9_.]+):?\s*(.*)", text)
        name, detail = (found.group(1), found.group(2).strip()[:200]) if found else ("", text.strip()[:200])
        reason = ERRORS.get(name, "timeout" if "Timeout" in text or "timed out" in text.lower() else "failed")
        what = method.rsplit(".", 1)[-1]
        messages = {
            "unknown-device": "BlueZ doesn't know this device. Scan for it first, or check the address.",
            "no-bluez": "BlueZ isn't running on this hub (bluetoothd).",
            "permission": "The hub's user may not use Bluetooth over D-Bus. Add it to the bluetooth group or allow it in BlueZ's D-Bus policy.",
            "disconnected": "The device isn't connected.",
            "refused": f"The device or BlueZ refused {what}{': ' + detail if detail else ''}. A device that needs pairing must be paired with bluetoothctl first.",
            "busy": f"BlueZ is already doing {what}.",
            "no-radio": "The Bluetooth controller isn't ready. Is it powered on?",
            "timeout": f"BlueZ didn't finish {what} in time.",
        }
        return BleError(messages.get(reason, f"BlueZ couldn't {what}{': ' + detail if detail else ''}."), reason)

    def get(self, path: str, interface: str, name: str):
        answer = self.call(path, "org.freedesktop.DBus.Properties.Get", interface, name)
        return answer[0] if isinstance(answer, tuple) and answer else None

    def connect(self, address: str, timeout: float | None = None) -> None:
        self.call(self.device_path(address), "org.bluez.Device1.Connect", timeout=timeout)

    def disconnect(self, address: str) -> None:
        self.call(self.device_path(address), "org.bluez.Device1.Disconnect")

    def characteristics(self, address: str) -> dict:
        """{uuid: [{"path", "flags", "service"}]} for one device."""
        prefix = self.device_path(address) + "/"
        objects = self.call("/", "org.freedesktop.DBus.ObjectManager.GetManagedObjects", timeout=self.timeout)
        objects = objects[0] if isinstance(objects, tuple) and objects else {}
        if not isinstance(objects, dict):
            raise BleError("BlueZ's object list couldn't be read.", "protocol")
        services = {path: (interfaces.get("org.bluez.GattService1") or {}).get("UUID") for path, interfaces in objects.items()
                    if isinstance(path, str) and path.startswith(prefix) and isinstance(interfaces, dict) and "org.bluez.GattService1" in interfaces}
        out: dict = {}
        for path, interfaces in objects.items():
            if not (isinstance(path, str) and path.startswith(prefix) and isinstance(interfaces, dict)):
                continue
            props = interfaces.get("org.bluez.GattCharacteristic1")
            if not isinstance(props, dict) or not isinstance(props.get("UUID"), str):
                continue
            service = props.get("Service") if isinstance(props.get("Service"), str) else path.rsplit("/", 1)[0]
            try:
                key = uuid(props["UUID"])
            except BleError:
                continue
            out.setdefault(key, []).append({"path": path, "flags": [str(flag) for flag in props.get("Flags") or []], "service": str(services.get(service) or "").lower()})
        return out

    def read(self, path: str) -> bytes:
        answer = self.call(path, "org.bluez.GattCharacteristic1.ReadValue", "{}")
        value = answer[0] if isinstance(answer, tuple) and answer else None
        data = as_bytes(value)
        if len(data) > MAX_VALUE:
            raise BleError("The value is longer than GATT allows.", "protocol")
        return data

    def write(self, path: str, data: bytes) -> None:
        if not data or len(data) > MAX_VALUE:
            raise BleError("A write must be 1 to 512 bytes.", "bad-value")
        self.call(path, "org.bluez.GattCharacteristic1.WriteValue", byte_array(data), "{}")

    def start_notify(self, path: str) -> None:
        self.call(path, "org.bluez.GattCharacteristic1.StartNotify")

    def stop_notify(self, path: str) -> None:
        self.call(path, "org.bluez.GattCharacteristic1.StopNotify")

    def monitor(self, address: str, on_value, on_connected) -> "Monitor":
        return Monitor([self.gdbus, "monitor", "--system", "--dest", "org.bluez"], self.device_path(address), on_value, on_connected)


SIGNAL = re.compile(r"^(/[A-Za-z0-9_/]+): org\.freedesktop\.DBus\.Properties\.PropertiesChanged (\(.*\))\s*$")


class Monitor:
    """`gdbus monitor` in the background: GATT values and the device's Connected flag, for one device only."""

    def __init__(self, argv: list, device_path: str, on_value, on_connected):
        self._device = device_path
        self._on_value, self._on_connected = on_value, on_connected
        try:
            self._process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as error:
            raise BleError(f"gdbus monitor couldn't run ({type(error).__name__}).", "missing-tool") from None
        self._thread = threading.Thread(target=self._read, name="ble-monitor", daemon=True)
        self._thread.start()

    @property
    def running(self) -> bool:
        return self._process.poll() is None

    def _read(self) -> None:
        stream = self._process.stdout
        while True:
            line = stream.readline(64 * 1024)
            if not line:
                return
            match = SIGNAL.match(line.decode("utf-8", "replace").rstrip("\n"))
            if not match or not (match.group(1) == self._device or match.group(1).startswith(self._device + "/")):
                continue
            try:
                interface, changed, _gone = parse(match.group(2))
            except (BleError, ValueError, TypeError):
                continue
            if not isinstance(changed, dict):
                continue
            try:
                if interface == "org.bluez.GattCharacteristic1" and "Value" in changed:
                    self._on_value(match.group(1), as_bytes(changed["Value"]))
                elif interface == "org.bluez.Device1" and match.group(1) == self._device and isinstance(changed.get("Connected"), bool):
                    self._on_connected(changed["Connected"])
            except BleError:
                continue

    def close(self) -> None:
        if self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=2)
        if self._process.stdout:
            self._process.stdout.close()
        self._thread.join(timeout=1)


def scan(seconds: float) -> list:
    """Listen for advertising devices for a limited time (1 to 15 s) on the default controller. Nothing is connected or paired."""
    require_linux()
    seconds = int(max(1, min(15, round(float(seconds)))))
    argv = [tool("bluetoothctl"), "--timeout", str(seconds), "scan", "on"]
    try:
        done = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=seconds + 5, check=False)
    except subprocess.TimeoutExpired:
        raise BleError("bluetoothctl didn't stop when its time was up.", "timeout") from None
    except OSError as error:
        raise BleError(f"bluetoothctl couldn't run ({type(error).__name__}).", "missing-tool") from None
    found: dict = {}
    for raw in done.stdout.decode("utf-8", "replace").splitlines()[:5000]:
        line = ANSI.sub("", raw).strip()
        match = re.match(r"^\[(NEW|CHG)\] Device ((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}) ?(.*)$", line)
        if not match:
            continue
        kind, address, rest = match.group(1), match.group(2).upper(), match.group(3)
        entry = found.setdefault(address, {"address": address, "name": None, "rssi": None})
        if kind == "NEW" and rest and not ADDRESS.match(rest.replace("-", ":")):
            entry["name"] = rest[:80]
        rssi = re.match(r"^RSSI: (?:0x[0-9a-fA-F]+ )?\(?(-?\d+)\)?", rest)
        if kind == "CHG" and rssi:
            entry["rssi"] = int(rssi.group(1))
        name = re.match(r"^(?:Name|Alias): (.+)$", rest)
        if kind == "CHG" and name:
            entry["name"] = name.group(1)[:80]
    if done.returncode != 0 and not found:
        text = done.stderr.decode("utf-8", "replace").strip()[:200]
        raise BleError(f"bluetoothctl couldn't scan{': ' + text if text else ''}. Is the controller powered on?", "failed")
    return sorted(found.values(), key=lambda item: (item["rssi"] is None, -(item["rssi"] or 0), item["address"]))[:100]


__all__ = ["BleError", "Bluez", "Monitor", "decode_value", "encode_value", "parse", "scan", "uuid"]
