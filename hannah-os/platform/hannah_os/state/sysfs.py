"""/sys: thermal zones, hwmon sensors, power supplies and network interfaces."""
from __future__ import annotations

import os
from typing import List, Optional

from . import link_name, listdir, read_int, read_line, under


def _celsius(millidegrees: Optional[int]) -> Optional[float]:
    """Degrees from millidegrees; None for a missing or impossible reading (a broken sensor reports e.g. -274000)."""
    if millidegrees is None or not -60000 <= millidegrees <= 250000:
        return None
    return round(millidegrees / 1000.0, 1)


def thermal_zones(root: str = "/") -> List[dict]:
    base = under(root, "/sys/class/thermal")
    out = []
    for name in listdir(base):
        if not name.startswith("thermal_zone"):
            continue
        zone = os.path.join(base, name)
        temp = _celsius(read_int(os.path.join(zone, "temp")))
        if temp is None:
            continue
        trips = []
        index = 0
        while True:
            trip_type = read_line(os.path.join(zone, f"trip_point_{index}_type"))
            if trip_type is None:
                break
            trips.append({"type": trip_type, "celsius": _celsius(read_int(os.path.join(zone, f"trip_point_{index}_temp")))})
            index += 1
        out.append({"source": "thermal", "id": name, "type": read_line(os.path.join(zone, "type")) or name,
                    "celsius": temp, "trips": trips})
    return out


def hwmon_temperatures(root: str = "/") -> List[dict]:
    base = under(root, "/sys/class/hwmon")
    out = []
    for name in listdir(base):
        mon = os.path.join(base, name)
        chip = read_line(os.path.join(mon, "name")) or name
        for entry in listdir(mon):
            if not (entry.startswith("temp") and entry.endswith("_input")):
                continue
            prefix = entry[: -len("_input")]
            temp = _celsius(read_int(os.path.join(mon, entry)))
            if temp is None:
                continue
            out.append({"source": "hwmon", "id": f"{name}/{prefix}", "chip": chip,
                        "label": read_line(os.path.join(mon, prefix + "_label")) or prefix, "celsius": temp,
                        "highCelsius": _celsius(read_int(os.path.join(mon, prefix + "_max"))),
                        "criticalCelsius": _celsius(read_int(os.path.join(mon, prefix + "_crit")))})
    return out


def temperatures(root: str = "/") -> List[dict]:
    return thermal_zones(root) + hwmon_temperatures(root)


def power_supplies(root: str = "/") -> List[dict]:
    """Batteries, mains adapters and USB supplies from /sys/class/power_supply."""
    base = under(root, "/sys/class/power_supply")
    out = []
    for name in listdir(base):
        supply = os.path.join(base, name)
        kind = read_line(os.path.join(supply, "type"))
        if kind is None:
            continue
        item = {"name": name, "type": kind}
        if kind == "Battery":
            if read_int(os.path.join(supply, "present")) == 0:
                item["present"] = False
                out.append(item)
                continue
            item["present"] = True
            item["status"] = read_line(os.path.join(supply, "status"))
            item["capacityPercent"] = read_int(os.path.join(supply, "capacity"))
            item["model"] = read_line(os.path.join(supply, "model_name"))
            item["technology"] = read_line(os.path.join(supply, "technology"))
            item["cycleCount"] = read_int(os.path.join(supply, "cycle_count"))
            energy_now, energy_full = read_int(os.path.join(supply, "energy_now")), read_int(os.path.join(supply, "energy_full"))
            energy_design = read_int(os.path.join(supply, "energy_full_design"))
            power_now = read_int(os.path.join(supply, "power_now"))
            charge_now, charge_full = read_int(os.path.join(supply, "charge_now")), read_int(os.path.join(supply, "charge_full"))
            charge_design = read_int(os.path.join(supply, "charge_full_design"))
            current_now, voltage_now = read_int(os.path.join(supply, "current_now")), read_int(os.path.join(supply, "voltage_now"))
            if power_now is None and current_now is not None and voltage_now is not None:
                power_now = current_now * voltage_now // 1_000_000  # µA * µV -> µW
            item["powerWatts"] = round(power_now / 1e6, 2) if power_now is not None else None
            if item["capacityPercent"] is None:
                if energy_now is not None and energy_full:
                    item["capacityPercent"] = round(100 * energy_now / energy_full)
                elif charge_now is not None and charge_full:
                    item["capacityPercent"] = round(100 * charge_now / charge_full)
            full, design = (energy_full, energy_design) if energy_full else (charge_full, charge_design)
            item["healthPercent"] = round(100 * full / design, 1) if full and design else None
            # Time estimate only when the kernel gives what's needed to compute it.
            remaining = None
            if power_now and energy_now is not None and item["status"] == "Discharging":
                remaining = int(3600 * energy_now / power_now)
            elif power_now and energy_now is not None and energy_full and item["status"] == "Charging":
                remaining = int(3600 * (energy_full - energy_now) / power_now)
            elif current_now and charge_now is not None and item["status"] == "Discharging":
                remaining = int(3600 * charge_now / current_now)
            item["secondsRemaining"] = remaining
        else:
            online = read_int(os.path.join(supply, "online"))
            item["online"] = None if online is None else bool(online)
        out.append(item)
    return out


ARPHRD = {1: "ether", 772: "loopback", 280: "can", 776: "sit", 65534: "none", 801: "wlan-monitor", 512: "ppp"}


def net_interfaces(root: str = "/") -> List[dict]:
    base = under(root, "/sys/class/net")
    out = []
    for name in listdir(base):
        iface = os.path.join(base, name)
        arp = read_int(os.path.join(iface, "type"))
        if arp is None:
            continue
        wireless = os.path.isdir(os.path.join(iface, "wireless")) or os.path.exists(os.path.join(iface, "phy80211"))
        physical = os.path.exists(os.path.join(iface, "device"))
        if arp == 772:
            kind = "loopback"
        elif arp == 280:
            kind = "can"
        elif arp == 1 and wireless:
            kind = "wifi"
        elif arp == 1 and physical:
            kind = "ethernet"
        elif arp == 1:
            kind = "virtual"
        else:
            kind = ARPHRD.get(arp, f"arphrd-{arp}")
        speed = read_int(os.path.join(iface, "speed"))
        out.append({
            "name": name, "kind": kind, "arpType": arp, "physical": physical,
            "mac": read_line(os.path.join(iface, "address")),
            "operstate": read_line(os.path.join(iface, "operstate")),
            "carrier": (read_int(os.path.join(iface, "carrier")) == 1) if read_line(os.path.join(iface, "operstate")) != "down" else False,
            "mtu": read_int(os.path.join(iface, "mtu")),
            "speedMbps": speed if speed is not None and speed > 0 else None,
            "driver": link_name(os.path.join(iface, "device", "driver")),
            "rxBytes": read_int(os.path.join(iface, "statistics", "rx_bytes")),
            "txBytes": read_int(os.path.join(iface, "statistics", "tx_bytes")),
        })
    return out
