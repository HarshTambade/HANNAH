"""A Bluetooth Low Energy device's GATT characteristics, through BlueZ on a Linux hub.

A profile binds each point to one characteristic by UUID (optionally inside one
service), with how its bytes read: uint8/16/32, int8/16/32, float32/64 or
UTF-8 text, little-endian unless it says big, from a byte position. Points
marked notify are followed through BlueZ's notifications; the others are read
on a timer. A write goes only to a listed characteristic that BlueZ says can
be written, encoded in the same format.

Connecting waits for BlueZ to resolve the device's services without holding
the hub: each poll checks once. Pairing is never done here.
"""
from __future__ import annotations

import queue

from .. import ble
from ..ble import BleError
from .base import AdapterError, DeviceAdapter

RETRY_S = (2, 5, 15, 30)
RESOLVE_S = 30.0


class BleDevice(DeviceAdapter):
    NAME = "ble"
    ABOUT = {
        "protocol": "Bluetooth Low Energy GATT, through BlueZ", "version": "Bluetooth Core 4.0+ GATT via BlueZ 5's D-Bus API (org.bluez.Device1, GattCharacteristic1), driven by gdbus and bluetoothctl",
        "authentication": "None from HANNAH. A device that needs pairing or bonding must be paired with bluetoothctl by a person first; BlueZ keeps the keys",
        "encryption": "The link's encryption is BlueZ's and the device's (after pairing). Nothing leaves the hub's radio",
        "reads": "The characteristics a profile lists by UUID, as uint8/16/32, int8/16/32, float32/64 or UTF-8, from a byte position, either byte order, with a scale; read on a timer or by notification",
        "writes": "One listed characteristic that BlueZ reports writable, encoded in the profile's format; never a UUID the profile doesn't name",
        "rateLimit": "Read no faster than every 2 seconds; one BlueZ call at a time, each with a time limit",
        "errors": "Not Linux, BlueZ or gdbus missing, an unknown device, refused or unauthorised operations, a missing characteristic, a dropped link and timeouts are each named; it reconnects with a growing pause",
        "permissions": "bluetooth",
        "security": "Commands run as argument lists, never through a shell. Values that don't fit a point are dropped. Pairing is never offered here",
        "diagnostics": "Whether the platform and tools are present, the link state, characteristics found and missing, notification state, time since each point was heard",
        "tested": "Against fake gdbus and bluetoothctl programs in HANNAH's tests only. Not against any physical device, BlueZ or a radio; needs hardware validation",
        "notSupported": "Anything other than Linux with BlueZ, pairing and bonding, descriptors, indications as distinct from notifications, write-without-response selection, long (queued) writes, Bluetooth Classic, advertising data as readings",
    }

    def __init__(self, device: dict, clock=None, client_id: str = ""):
        super().__init__(device, **({"clock": clock} if clock else {}))
        self._bluez = None
        self._address = str(self.settings.get("address") or "").upper()
        self._linked = False
        self._resolved = False
        self._was_connected = None
        self._chars: dict = {}       # point id -> characteristic object path
        self._by_path: dict = {}     # path -> [point ids]
        self._missing: list = []
        self._monitor = None
        self._notified: list = []
        self._events: queue.Queue = queue.Queue(maxsize=1000)
        self._attempts = 0
        self._next_try = 0.0
        self._next_read = 0.0
        self._resolve_until = 0.0
        self._permanent = None
        self._poll_s = max(2.0, float(self.settings.get("pollS") or 10))

    @staticmethod
    def _spec(point: dict) -> dict:
        return (point.get("binding") or {}).get("characteristic") or {}

    # ---------- connecting ----------
    def start(self) -> None:
        self._connect()
        if self._resolved:
            self.poll()

    def _connect(self) -> None:
        self._set_state("connecting")
        try:
            self._bluez = ble.Bluez(str(self.settings.get("adapter") or "hci0"))
            self._bluez.device_path(self._address)
        except BleError as error:
            if error.reason in ("unsupported-platform", "missing-tool", "bad-setting"):
                self._permanent = error  # retrying won't change these
            self._fail(error)
            return
        path = self._bluez.device_path(self._address)
        try:
            if self._was_connected is None:
                self._was_connected = bool(self._bluez.get(path, "org.bluez.Device1", "Connected"))
            self._bluez.connect(self._address, timeout=8)
        except BleError as error:
            self._fail(error)
            return
        self._linked = True
        self._resolved = False
        self._resolve_until = self.clock() + RESOLVE_S
        self._set_state("connecting", "resolving", "Connected; waiting for BlueZ to list the device's services.")
        self._check_resolved()

    def _check_resolved(self) -> None:
        path = self._bluez.device_path(self._address)
        try:
            resolved = bool(self._bluez.get(path, "org.bluez.Device1", "ServicesResolved"))
        except BleError as error:
            self._fail(error)
            return
        if not resolved:
            if self.clock() > self._resolve_until:
                self._fail(BleError("BlueZ connected but never listed the device's services.", "timeout"))
            return
        try:
            self._map(self._bluez.characteristics(self._address))
            self._start_notifications()
        except BleError as error:
            self._fail(error)
            return
        self._resolved = True
        self._attempts = 0
        self._next_read = 0.0

    def _map(self, found: dict) -> None:
        self._chars, self._by_path, self._missing = {}, {}, []
        for point in self.points.values():
            spec = self._spec(point)
            try:
                wanted = ble.uuid(spec.get("uuid"))
                service = ble.uuid(spec["service"]) if spec.get("service") else None
            except BleError:
                self._missing.append(point.get("name") or point["id"])
                continue
            choices = [item for item in found.get(wanted, []) if service is None or item["service"] == service]
            if len(choices) != 1:
                self._missing.append(point.get("name") or point["id"])  # absent, or ambiguous without a service
                continue
            self._chars[point["id"]] = choices[0]
            self._by_path.setdefault(choices[0]["path"], []).append(point["id"])

    def _start_notifications(self) -> None:
        wanted = [(point_id, item) for point_id, item in self._chars.items() if self._spec(self.points[point_id]).get("notify") and ("notify" in item["flags"] or "indicate" in item["flags"])]
        if not wanted:
            return
        if not self._monitor or not self._monitor.running:
            self._monitor = self._bluez.monitor(self._address, self._on_value, self._on_connected)
        for _point_id, item in wanted:
            if item["path"] not in self._notified:
                self._bluez.start_notify(item["path"])
                self._notified.append(item["path"])

    def _on_value(self, path: str, data: bytes) -> None:
        try:
            self._events.put_nowait(("value", path, data))
        except queue.Full:
            self.rejected += 1

    def _on_connected(self, connected: bool) -> None:
        try:
            self._events.put_nowait(("link", connected, None))
        except queue.Full:
            pass

    def _fail(self, error: BleError) -> None:
        self._drop()
        self._attempts += 1
        self._next_try = self.clock() + RETRY_S[min(self._attempts, len(RETRY_S)) - 1]
        self._set_state("error", error.reason, str(error))

    def _drop(self) -> None:
        if self._monitor:
            self._monitor.close()
            self._monitor = None
        self._notified = []
        self._linked = False
        self._resolved = False

    # ---------- reading ----------
    def _take(self, point_id: str, data: bytes) -> None:
        point = self.points[point_id]
        spec = self._spec(point)
        try:
            raw = ble.decode_value(data, spec.get("format") or "uint8", spec.get("endian") or "little", int(spec.get("at") or 0))
        except BleError:
            self.rejected += 1
            return
        self._record(point_id, raw, spec)

    def _read(self, point_id: str) -> None:
        self._take(point_id, self._bluez.read(self._chars[point_id]["path"]))

    def poll(self) -> None:
        if self._permanent:
            return
        if not self._linked:
            if self.clock() >= self._next_try:
                self._connect()
            return
        if not self._resolved:
            self._check_resolved()
            if not self._resolved:
                return
        while True:
            try:
                kind, first, data = self._events.get_nowait()
            except queue.Empty:
                break
            if kind == "link" and first is False:
                self._fail(BleError("The device disconnected.", "disconnected"))
                return
            if kind == "value":
                for point_id in self._by_path.get(first, []):
                    self._take(point_id, data)
        if self._monitor and not self._monitor.running and self._notified:
            self._fail(BleError("BlueZ's notifications stopped (gdbus monitor ended).", "disconnected"))
            return
        now = self.clock()
        if now >= self._next_read:
            self._next_read = now + self._poll_s
            problems = []
            for point_id, item in self._chars.items():
                if self._spec(self.points[point_id]).get("notify") and item["path"] in self._notified and point_id in self._readings:
                    continue  # notifications keep it fresh
                if "read" not in item["flags"]:
                    continue
                try:
                    self._read(point_id)
                except BleError as error:
                    if error.reason in ("disconnected", "unknown-device", "no-bluez", "timeout"):
                        self._fail(error)
                        return
                    problems.append(f"{self.points[point_id].get('name') or point_id}: {error}")
            self._settle(problems)

    def _settle(self, problems: list) -> None:
        missing = f"Not found on the device: {', '.join(self._missing)}." if self._missing else ""
        message = " ".join([missing, *problems]).strip()[:300]
        if not self._readings:
            self._set_state("no-data" if not message else "error", "nothing-heard" if not message else "partial", message or "Connected. Nothing has been read yet.")
        elif message:
            self._set_state("online", "partial", message)
        else:
            self._set_state("online")

    # ---------- writing ----------
    def has_feedback(self, point_id: str) -> bool:
        item = self._chars.get(point_id)
        return bool(self._spec(self.points.get(point_id, {})).get("uuid")) and (item is None or "read" in item["flags"] or "notify" in item["flags"])

    def refresh(self, point_id: str) -> None:
        item = self._chars.get(point_id)
        if self._resolved and item and "read" in item["flags"]:
            try:
                self._read(point_id)
            except BleError:
                pass

    def write(self, point_id: str, value) -> None:
        point, value = self.point_for_write(point_id, value)
        spec = self._spec(point)
        if not spec.get("uuid"):
            raise AdapterError(f"The profile has no characteristic for {point.get('name') or point_id}.", "not-writable")
        if not self._resolved:
            raise AdapterError("The device isn't connected.", "offline")
        item = self._chars.get(point_id)
        if not item:
            raise AdapterError(f"The device has no characteristic {spec['uuid']} for {point.get('name') or point_id}.", "not-found")
        if not {"write", "write-without-response", "authenticated-signed-writes"} & set(item["flags"]):
            raise AdapterError(f"BlueZ says {point.get('name') or point_id} can't be written on this device.", "not-writable")
        fmt = spec.get("format") or "uint8"
        if fmt == "utf8":
            raise AdapterError("Text can't be written to a device.", "not-writable")
        if point["type"] == "boolean":
            raw = spec.get("on", 1) if value else spec.get("off", 0)
        elif point["type"] == "enum":
            raw = (spec.get("values") or {}).get(value, value)
        else:
            raw = (value - spec.get("offset", 0)) / (spec.get("scale", 1) or 1)
            raw = raw if fmt.startswith("float") else round(raw)
        try:
            data = ble.encode_value(raw, fmt, spec.get("endian") or "little")
            self._bluez.write(item["path"], data)
        except BleError as error:
            if error.reason in ("disconnected", "unknown-device", "no-bluez"):
                self._fail(error)
            raise AdapterError(str(error), error.reason) from None

    def stop(self) -> None:
        if self._bluez and self._linked:
            for path in list(self._notified):
                try:
                    self._bluez.stop_notify(path)
                except BleError:
                    pass
            if self._was_connected is False:
                try:
                    self._bluez.disconnect(self._address)  # only a link HANNAH opened is closed
                except BleError:
                    pass
        self._drop()
        self._set_state("stopped")
