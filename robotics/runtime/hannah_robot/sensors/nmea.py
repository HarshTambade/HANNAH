"""GPS/GNSS over NMEA 0183: the GGA, RMC and GSA sentences, with their checksums verified.

A sentence is `$` + talker (GP, GN, GL, GA, GB, BD ...) + type + comma-separated
fields + `*` + two hex digits, the XOR of every character between `$` and `*`.
A sentence without a checksum, with a wrong one, or with fields that don't
parse is rejected whole: a position is never built from half a sentence.

What is read:
  GGA  time, position, fix quality, satellites in use, HDOP, altitude
  RMC  time, date, status (A valid, V void), position, speed, course
  GSA  fix type (none, 2-D, 3-D), PDOP, HDOP, VDOP

Stale-fix detection, on top of the base sensor's "no reading for too long":
a receiver that keeps sending a fix whose UTC time doesn't advance is
repeating an old fix (some do when they lose the sky), and that is reported
as stale, not fresh.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .base import SensorChannel, finite
from .serial_line import LineFed, LineSplitter, SerialLine

FIX_QUALITY = {0: "no fix", 1: "GPS", 2: "DGPS", 3: "PPS", 4: "RTK fixed", 5: "RTK float", 6: "estimated (dead reckoning)", 7: "manual", 8: "simulation"}
FIX_TYPE = {"1": "none", "2": "2d", "3": "3d"}
KNOT = 0.514444


class NmeaError(ValueError):
    pass


@dataclass
class Sentence:
    talker: str
    kind: str
    fields: list[str] = field(default_factory=list)


def checksum(body: str) -> int:
    value = 0
    for char in body:
        value ^= ord(char)
    return value


def with_checksum(body: str) -> str:
    """`body` (without `$` and `*`) as a complete sentence. For simulators and tests."""
    return f"${body}*{checksum(body):02X}"


def split(line) -> Sentence:
    """Check one line's framing and checksum. Raises NmeaError with the reason."""
    if isinstance(line, (bytes, bytearray)):
        try:
            line = bytes(line).decode("ascii")
        except UnicodeDecodeError:
            raise NmeaError("not ASCII") from None
    line = line.strip()
    if not line.startswith("$"):
        raise NmeaError("doesn't start with $")
    if len(line) > 100:
        raise NmeaError("longer than an NMEA sentence can be")
    star = line.rfind("*")
    if star < 0:
        raise NmeaError("no checksum")
    body, given = line[1:star], line[star + 1:]
    if len(given) != 2:
        raise NmeaError("the checksum isn't two hex digits")
    try:
        expected = int(given, 16)
    except ValueError:
        raise NmeaError("the checksum isn't two hex digits") from None
    if any(ord(char) < 0x20 or ord(char) > 0x7E or char in "$*" for char in body):
        raise NmeaError("a character that can't be in a sentence")
    if checksum(body) != expected:
        raise NmeaError("bad checksum")
    parts = body.split(",")
    address = parts[0]
    if len(address) != 5 or not address.isalnum():
        raise NmeaError("not a talker and sentence type")
    return Sentence(address[:2], address[2:], parts[1:])


def _coordinate(value: str, hemisphere: str, degree_digits: int) -> float | None:
    if not value and not hemisphere:
        return None
    if hemisphere not in (("N", "S") if degree_digits == 2 else ("E", "W")):
        raise NmeaError("a hemisphere that isn't N/S or E/W")
    try:
        degrees = int(value[:degree_digits])
        minutes = float(value[degree_digits:])
    except ValueError:
        raise NmeaError("a coordinate that isn't a number") from None
    if not 0 <= minutes < 60 or degrees > (90 if degree_digits == 2 else 180):
        raise NmeaError("a coordinate out of range")
    result = degrees + minutes / 60.0
    if result > (90 if degree_digits == 2 else 180):
        raise NmeaError("a coordinate out of range")
    return -result if hemisphere in ("S", "W") else result


def _number(value: str, kind=float):
    if value == "":
        return None
    try:
        number = kind(value)
    except ValueError:
        raise NmeaError(f"a field that isn't a number: {value[:12]!r}") from None
    if not finite(float(number)):
        raise NmeaError("a field that isn't a finite number")
    return number


def _utc(value: str) -> str | None:
    if not value:
        return None
    if len(value) < 6 or not value[:6].isdigit():
        raise NmeaError("a time that isn't hhmmss")
    hours, minutes, seconds = int(value[:2]), int(value[2:4]), float(value[4:])
    if hours > 23 or minutes > 59 or seconds >= 61:
        raise NmeaError("a time out of range")
    return f"{value[:2]}:{value[2:4]}:{value[4:]}"


def parse_gga(fields: list[str]) -> dict:
    if len(fields) < 14:
        raise NmeaError("GGA with too few fields")
    quality = _number(fields[5], int)
    if quality is None or quality not in FIX_QUALITY:
        raise NmeaError("GGA with an unknown fix quality")
    altitude = _number(fields[8])
    if fields[8] and fields[9] not in ("M", ""):
        raise NmeaError("GGA altitude not in metres")
    out = {
        "utc": _utc(fields[0]),
        "latitude": _coordinate(fields[1], fields[2], 2),
        "longitude": _coordinate(fields[3], fields[4], 3),
        "fixQuality": quality,
        "fixQualityName": FIX_QUALITY[quality],
        "satellites": _number(fields[6], int),
        "hdop": _number(fields[7]),
        "altitudeM": altitude,
    }
    if quality > 0 and (out["latitude"] is None or out["longitude"] is None):
        raise NmeaError("GGA says there is a fix but gives no position")
    return out


def parse_rmc(fields: list[str]) -> dict:
    if len(fields) < 11:
        raise NmeaError("RMC with too few fields")
    status = fields[1]
    if status not in ("A", "V"):
        raise NmeaError("RMC status isn't A or V")
    date = fields[8]
    if date and (len(date) != 6 or not date.isdigit()):
        raise NmeaError("RMC date isn't ddmmyy")
    speed = _number(fields[6])
    out = {
        "utc": _utc(fields[0]),
        "valid": status == "A",
        "latitude": _coordinate(fields[2], fields[3], 2),
        "longitude": _coordinate(fields[4], fields[5], 3),
        "speedMps": None if speed is None else round(speed * KNOT, 3),
        "courseDeg": _number(fields[7]),
        # Two-digit years: 80-99 are 1980-1999 (GPS began in 1980), 00-79 are 2000-2079.
        "date": f"{'19' if int(date[4:6]) >= 80 else '20'}{date[4:6]}-{date[2:4]}-{date[0:2]}" if date else None,
    }
    if out["valid"] and (out["latitude"] is None or out["longitude"] is None):
        raise NmeaError("RMC says the fix is valid but gives no position")
    return out


def parse_gsa(fields: list[str]) -> dict:
    if len(fields) < 17:
        raise NmeaError("GSA with too few fields")
    if fields[0] not in ("A", "M"):
        raise NmeaError("GSA mode isn't A or M")
    if fields[1] not in FIX_TYPE:
        raise NmeaError("GSA fix type isn't 1, 2 or 3")
    used = [_number(value, int) for value in fields[2:14] if value]
    return {"fixType": FIX_TYPE[fields[1]], "satellitesUsed": used, "pdop": _number(fields[14]), "hdop": _number(fields[15]), "vdop": _number(fields[16])}


PARSERS = {"GGA": parse_gga, "RMC": parse_rmc, "GSA": parse_gsa}


def parse(line) -> tuple[str, dict] | None:
    """One line as (sentence type, fields). None for a well-formed sentence of a type not read here. Raises NmeaError."""
    sentence = split(line)
    parser = PARSERS.get(sentence.kind)
    if parser is None:
        return None
    return sentence.kind, parser(sentence.fields)


class GnssReceiver(LineFed, SensorChannel):
    """A GNSS receiver on a serial line (or fed lines directly), as a sensor with health.

    `ok` needs a fresh fix: a position sentence within stale_after_s, a fix
    quality above zero (RMC status A), a UTC time that is still advancing,
    and an HDOP no worse than max_hdop when that is set.
    """

    kind = "gnss"

    def __init__(self, sensor_id: str = "gnss", line: SerialLine | None = None, *, stale_after_s: float = 2.0, max_hdop: float | None = None, clock=time.time, source: str = "hardware", frame: str = "gps_link"):
        super().__init__(sensor_id, stale_after_s=stale_after_s, clock=clock, frame=frame, source=source, description="GNSS receiver, NMEA 0183 (GGA, RMC, GSA)")
        self.line = line
        self.splitter = LineSplitter(b"\r\n", max_length=100)
        self.max_hdop = max_hdop
        self.counters.update({"badChecksum": 0, "garbage": 0, "ignored": 0})
        self._merged: dict = {}
        self._utc: str | None = None
        self._utc_changed_at: float | None = None

    def on_line(self, text) -> None:
        try:
            parsed = parse(text)
        except NmeaError as error:
            self.counters["badChecksum" if str(error) == "bad checksum" else "garbage"] += 1
            self.reject(str(error))
            return
        if parsed is None:
            self.counters["ignored"] += 1
            return
        kind, values = parsed
        now = self.clock()
        if kind == "GSA":
            self._merged.update({key: values[key] for key in ("fixType", "pdop", "vdop") if values[key] is not None})
            if values["hdop"] is not None:
                self._merged["hdop"] = values["hdop"]
            self._merged["satellitesUsed"] = len(values["satellitesUsed"])
            if self._values is not None:
                self._values.update({key: self._merged[key] for key in ("fixType", "pdop", "vdop", "hdop", "satellitesUsed") if key in self._merged})
            return
        if values.get("utc") and values["utc"] != self._utc:
            self._utc, self._utc_changed_at = values["utc"], now
        if kind == "GGA":
            fix = values["fixQuality"] > 0
            self._merged.update({key: value for key, value in values.items() if value is not None})
            self._merged["fix"] = fix
        else:
            self._merged.update({key: value for key, value in values.items() if value is not None and key != "valid"})
            self._merged["fix"] = values["valid"] and self._merged.get("fixQuality", 1) != 0
            if not values["valid"]:
                self._merged["fixQuality"], self._merged["fixQualityName"] = 0, FIX_QUALITY[0]
        if not self._merged.get("fix"):
            # No fix: the position fields describe an old one, and are not passed on.
            for key in ("latitude", "longitude", "altitudeM", "speedMps", "courseDeg"):
                self._merged.pop(key, None)
        self.accept(dict(self._merged), now)

    def extra_ok(self, values: dict) -> str:
        if not values.get("fix"):
            return "no satellite fix"
        now = self.clock()
        if self._utc_changed_at is not None and now - self._utc_changed_at > self.stale_after_s:
            values["staleFix"] = True
            return f"stale fix: the receiver's fix time hasn't advanced for {now - self._utc_changed_at:.1f} s"
        if self.max_hdop is not None and finite(values.get("hdop")) and values["hdop"] > self.max_hdop:
            return f"HDOP {values['hdop']:.1f} is worse than the {self.max_hdop:.1f} allowed"
        return ""

    def describe(self) -> dict:
        return {**super().describe(), "messageType": "sensor_msgs/msg/NavSatFix", "resolution": "NMEA 0183 GGA, RMC, GSA"}
