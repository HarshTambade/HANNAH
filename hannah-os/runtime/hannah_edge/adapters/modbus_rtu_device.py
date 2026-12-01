"""A device that speaks Modbus RTU on a serial line (RS-485 or RS-232) wired to the hub.

The points are bound exactly as for Modbus TCP (table, address, type, word
order, scale), so a profile moves between the two by changing the adapter and
the connection settings. It is polled; it never speaks first.
"""
from __future__ import annotations

from ..modbus_rtu import RtuClient
from .modbus_device import ModbusDevice


class ModbusRtuDevice(ModbusDevice):
    NAME = "modbus-rtu"
    ABOUT = {
        "protocol": "Modbus RTU (serial line)", "version": "Modbus over Serial Line V1.02; Application Protocol V1.1b3",
        "authentication": "None: the protocol has none",
        "encryption": "None: the protocol has none. The wire runs from the hub to the device; nothing leaves the hub's serial port",
        "reads": "The coils, inputs and registers a profile lists, as Modbus TCP reads them: bool, 16- or 32-bit integers or 32-bit floats, either word order, with a scale",
        "writes": "One listed coil or holding register (function 5, 6 or 16); never an address the profile doesn't name. No broadcasts",
        "rateLimit": "Polled no faster than once a second; one request at a time on the line, each after 3.5 characters of silence",
        "errors": "Exception answers are named; a wrong CRC is refused and counted; silence, a cut-short answer and another unit answering are each named; the port is reopened with a growing pause",
        "permissions": "serial-port",
        "security": "Anything else wired to the same RS-485 bus can write to the device. The port is locked so two HANNAH adapters can't share it by accident",
        "diagnostics": "Whether the port opened, the last exception, frames refused for a bad CRC, time since each point was read",
        "tested": "Against a simulated slave on a pseudo-terminal in HANNAH's tests only. Not against any physical device, RS-485 adapter or real line timing; needs hardware validation",
        "notSupported": "Broadcast (unit 0), Modbus ASCII, function codes other than 1-6 and 16, 64-bit values, strings, RS-485 direction control by the hub (the adapter must switch it itself)",
    }

    # A bad CRC or a stray frame spoils one answer; the line stays open.
    SOFT_ERRORS = ("exception", "crc", "protocol")

    def _make_client(self):
        settings = self.settings
        return RtuClient(str(settings.get("serialPort", "")), int(settings.get("baud") or 9600), str(settings.get("parity") or "none"),
                         int(settings.get("stopBits") or 1), int(settings.get("unit") or 1), timeout=float(settings.get("timeoutS") or 1.0))

    def poll(self) -> None:
        super().poll()
        if self._client and self._client.frames_refused and self._state["state"] == "online" and not self._state["reason"]:
            self._set_state("online", "", f"{self._client.frames_refused} answer(s) refused for a bad CRC since the port was opened.")
