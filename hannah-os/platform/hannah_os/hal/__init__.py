"""Hardware abstraction: what is connected, what HANNAH can do with it, and what's in the way.

Enumeration only reads sysfs, /dev and /proc, plus CUPS's `lpstat` for print
queues; it never opens a device. Every function takes `root` (default "/") so
tests run against a recorded tree.

Each device record:
    id             stable within one boot: "<bus>:<kernel name>"
    bus            usb | serial | i2c | spi | gpio | can | ethernet | wifi | bluetooth | camera | audio
                   | keyboard | mouse | touchpad | touchscreen | tablet | printer
    name           what the kernel or the device says it is
    path           the device node (or interface name) HANNAH would use
    sysfs          the sysfs directory it was read from, if any
    driver         the kernel driver bound to it, or None
    details        bus-specific facts (vendor/product ids, ...)
    capabilities   {"reads": [...], "actions": [action ids that apply]}
    permissions    {node, owner, group, mode, callerCanOpen} for device nodes
    configuration  what has to be set up before it's usable
    dependencies   kernel modules and tools it needs
    limitations    what HANNAH can't (or won't) do with it
"""
from __future__ import annotations

import json
import os
import re
import stat as stat_module
from typing import Dict, Iterable, List, Optional, Tuple

from ..state import link_name, listdir, read_int, read_line, read_text, under
from ..state import inputs, procfs
from ..state import printers as printer_state
from ..state.gpu import Runner, ToolBudget, run_tool

CLAIMS_PATH = "/etc/hannah/hardware-claims.json"
SERIAL_NODE = re.compile(r"/dev/tty(USB|ACM|S|AMA)\d+")

USB_CLASSES = {
    "00": "per-interface", "01": "audio", "02": "communications", "03": "human interface", "05": "physical",
    "06": "image", "07": "printer", "08": "mass storage", "09": "hub", "0a": "CDC data", "0b": "smart card",
    "0e": "video", "0f": "personal healthcare", "10": "audio/video", "dc": "diagnostic", "e0": "wireless controller",
    "ef": "miscellaneous", "fe": "application specific", "ff": "vendor specific",
}


class Caller:
    """Who is asking, to say whether they could open a device node themselves."""

    def __init__(self, uid: int, groups: Iterable[int]):
        self.uid = uid
        self.groups = set(groups)

    @classmethod
    def current(cls) -> "Caller":
        return cls(os.getuid(), set(os.getgroups()) | {os.getgid()})


def claims(root: str = "/") -> List[dict]:
    """Devices HANNAH Robot OS has claimed (its motor controllers and the like): [{path, owner, reason}]."""
    path = os.environ.get("HANNAH_OS_HARDWARE_CLAIMS") or under(root, CLAIMS_PATH)
    text = read_text(path)
    if not text:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    items = data.get("claims", []) if isinstance(data, dict) else data
    out = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            out.append({"path": item, "owner": "HANNAH Robot OS", "reason": "claimed", "lines": None})
        elif isinstance(item, dict) and isinstance(item.get("path"), str):
            lines = item.get("lines")
            out.append({"path": item["path"], "owner": str(item.get("owner", "HANNAH Robot OS")),
                        "reason": str(item.get("reason", "claimed")),
                        # For a GPIO chip: only these line offsets are claimed; absent means the whole device.
                        "lines": [n for n in lines if isinstance(n, int)] if isinstance(lines, list) else None})
    return out


def claimed_by(port: str, root: str = "/") -> Optional[dict]:
    """The claim on `port`, comparing resolved paths so a by-id link and its tty are the same device."""
    resolved = os.path.realpath(under(root, port))
    for claim in claims(root):
        if os.path.realpath(under(root, claim["path"])) == resolved or claim["path"] == port:
            return claim
    return None


def permissions(node: str, root: str = "/", caller: Optional[Caller] = None) -> Optional[dict]:
    real = under(root, node)
    try:
        st = os.stat(real)
    except OSError:
        return None
    users = {entry["uid"]: entry["name"] for entry in procfs.passwd(root)}
    group_names = {entry["gid"]: entry["name"] for entry in procfs.groups(root)}
    caller = caller or Caller.current()
    mode = stat_module.S_IMODE(st.st_mode)
    if caller.uid == 0:
        can = True
    elif st.st_uid == caller.uid:
        can = bool(mode & 0o600 == 0o600)
    elif st.st_gid in caller.groups:
        can = bool(mode & 0o060 == 0o060)
    else:
        can = bool(mode & 0o006 == 0o006)
    return {"node": node, "owner": users.get(st.st_uid, str(st.st_uid)), "group": group_names.get(st.st_gid, str(st.st_gid)),
            "mode": f"{mode:04o}", "callerCanOpen": can,
            "characterDevice": stat_module.S_ISCHR(st.st_mode)}


def _record(bus: str, kernel_name: str, name: str, path: str, **extra) -> dict:
    record = {"id": f"{bus}:{kernel_name}", "bus": bus, "name": name, "path": path, "sysfs": None, "driver": None,
              "details": {}, "capabilities": {"reads": ["devices.list"], "actions": []}, "permissions": None,
              "configuration": [], "dependencies": [], "limitations": []}
    record.update(extra)
    return record


def _access_note(record: dict, group_hint: str) -> None:
    perms = record["permissions"]
    if perms and not perms["callerCanOpen"]:
        record["configuration"].append(f"You can't open {perms['node']} ({perms['owner']}:{perms['group']} {perms['mode']}); "
                                       f"add yourself to the '{group_hint}' group or ask HANNAH to do it through the broker.")


def usb(root: str = "/", caller: Optional[Caller] = None) -> List[dict]:
    base = under(root, "/sys/bus/usb/devices")
    out = []
    for name in listdir(base):
        if ":" in name:
            continue  # an interface, read below with its device
        device = os.path.join(base, name)
        vendor, product = read_line(os.path.join(device, "idVendor")), read_line(os.path.join(device, "idProduct"))
        if not vendor or not product:
            continue
        device_class = (read_line(os.path.join(device, "bDeviceClass")) or "").lower()
        interfaces = []
        for entry in listdir(device):
            if entry.startswith(name + ":"):
                iface = os.path.join(device, entry)
                iclass = (read_line(os.path.join(iface, "bInterfaceClass")) or "").lower()
                interfaces.append({"interface": entry, "class": USB_CLASSES.get(iclass, iclass or None),
                                   "driver": link_name(os.path.join(iface, "driver"))})
        busnum, devnum = read_int(os.path.join(device, "busnum")), read_int(os.path.join(device, "devnum"))
        node = f"/dev/bus/usb/{busnum:03d}/{devnum:03d}" if busnum is not None and devnum is not None else None
        label = " ".join(part for part in (read_line(os.path.join(device, "manufacturer")), read_line(os.path.join(device, "product"))) if part)
        drivers = sorted({i["driver"] for i in interfaces if i["driver"]})
        record = _record("usb", name, label or f"USB device {vendor}:{product}", node or name,
                         sysfs=f"/sys/bus/usb/devices/{name}", driver=link_name(os.path.join(device, "driver")),
                         details={"vendorId": vendor, "productId": product,
                                  "class": USB_CLASSES.get(device_class, device_class or None),
                                  "serial": read_line(os.path.join(device, "serial")),
                                  "speedMbps": read_line(os.path.join(device, "speed")),
                                  "interfaces": interfaces, "interfaceDrivers": drivers,
                                  "rootHub": name.startswith("usb")})
        record["permissions"] = permissions(node, root, caller) if node else None
        if not drivers and not name.startswith("usb"):
            record["limitations"].append("No kernel driver is bound to any of its interfaces, so the system can't use it yet.")
        record["limitations"].append("HANNAH lists USB devices but doesn't drive raw USB; it uses the device through its driver (serial, network, camera, audio).")
        out.append(record)
    return out


def serial(root: str = "/", caller: Optional[Caller] = None) -> List[dict]:
    by_id_dir = under(root, "/dev/serial/by-id")
    by_id: Dict[str, str] = {}
    for name in listdir(by_id_dir):
        target = os.path.realpath(os.path.join(by_id_dir, name))
        by_id[os.path.basename(target)] = f"/dev/serial/by-id/{name}"
    tty_base = under(root, "/sys/class/tty")
    out = []
    for name in listdir(tty_base):
        if not re.fullmatch(r"tty(USB|ACM|S|AMA)\d+", name):
            continue
        tty = os.path.join(tty_base, name)
        driver = link_name(os.path.join(tty, "device", "driver"))
        if name.startswith("ttyS"):
            # The 8250 driver registers ports that don't exist; the uart type is 0 for those.
            if read_int(os.path.join(tty, "type")) in (0, None) and name not in by_id:
                continue
        node = f"/dev/{name}"
        stable = by_id.get(name)
        record = _record("serial", name, stable.rsplit("/", 1)[-1] if stable else name, stable or node,
                         sysfs=f"/sys/class/tty/{name}", driver=driver,
                         details={"node": node, "byId": stable})
        record["permissions"] = permissions(node, root, caller)
        _access_note(record, "dialout")
        claim = claimed_by(node, root) or (claimed_by(stable, root) if stable else None)
        if claim:
            record["details"]["claimedBy"] = claim["owner"]
            record["limitations"].append(f"Claimed by {claim['owner']} ({claim['reason']}); HANNAH won't write to it.")
        else:
            record["capabilities"]["actions"].append("serial.write")
        if not stable and not name.startswith(("ttyS", "ttyAMA")):
            record["limitations"].append("No /dev/serial/by-id link, so the name can change when it is replugged.")
        record["dependencies"] += [d for d in ({"cdc_acm": ["kernel module cdc_acm"], "ftdi_sio": ["kernel module ftdi_sio"],
                                                "cp210x": ["kernel module cp210x"], "ch341": ["kernel module ch341"]}.get(driver or "", []))]
        record["limitations"].append("HANNAH writes bytes you give it; it doesn't speak device protocols or read replies yet.")
        out.append(record)
    return out


def i2c(root: str = "/", caller: Optional[Caller] = None) -> List[dict]:
    base = under(root, "/sys/class/i2c-adapter")
    names = set(n for n in listdir(base) if n.startswith("i2c-"))
    names |= set(n for n in listdir(under(root, "/dev")) if re.fullmatch(r"i2c-\d+", n))
    out = []
    for name in sorted(names, key=lambda n: int(n.split("-")[1])):
        adapter = os.path.join(base, name)
        node = f"/dev/{name}"
        record = _record("i2c", name, read_line(os.path.join(adapter, "name")) or name, node,
                         sysfs=f"/sys/class/i2c-adapter/{name}" if os.path.isdir(adapter) else None,
                         driver=link_name(os.path.join(adapter, "device", "driver")))
        record["permissions"] = permissions(node, root, caller)
        if record["permissions"] is None:
            record["configuration"].append(f"{node} doesn't exist; load the i2c-dev module (modprobe i2c-dev) to talk to the bus from user space.")
        else:
            _access_note(record, "i2c")
        record["dependencies"] += ["kernel module i2c-dev", "tool i2cdetect (i2c-tools) for scanning"]
        record["limitations"].append("No HANNAH action drives I2C yet; scanning a bus can upset some devices, so it isn't done automatically.")
        out.append(record)
    return out


def spi(root: str = "/", caller: Optional[Caller] = None) -> List[dict]:
    out = []
    for name in listdir(under(root, "/dev")):
        if not re.fullmatch(r"spidev\d+\.\d+", name):
            continue
        node = f"/dev/{name}"
        sys_dir = under(root, f"/sys/class/spidev/{name}")
        record = _record("spi", name, f"SPI bus {name[6:].replace('.', ' chip-select ')}", node,
                         sysfs=f"/sys/class/spidev/{name}" if os.path.isdir(sys_dir) else None,
                         driver=link_name(os.path.join(sys_dir, "device", "driver")))
        record["permissions"] = permissions(node, root, caller)
        _access_note(record, "spi")
        record["dependencies"].append("kernel module spidev (and a device-tree overlay enabling the bus on boards)")
        record["limitations"].append("No HANNAH action drives SPI yet.")
        out.append(record)
    return out


def gpio(root: str = "/", caller: Optional[Caller] = None) -> List[dict]:
    legacy = {}
    legacy_base = under(root, "/sys/class/gpio")
    for name in listdir(legacy_base):
        if name.startswith("gpiochip") and name[8:].isdigit():
            chip = os.path.join(legacy_base, name)
            legacy[os.path.realpath(os.path.join(chip, "device"))] = {
                "label": read_line(os.path.join(chip, "label")), "lines": read_int(os.path.join(chip, "ngpio")),
                "legacyBase": read_int(os.path.join(chip, "base"))}
    bus_base = under(root, "/sys/bus/gpio/devices")
    names = set(n for n in listdir(bus_base) if re.fullmatch(r"gpiochip\d+", n))
    names |= set(n for n in listdir(under(root, "/dev")) if re.fullmatch(r"gpiochip\d+", n))
    out = []
    for name in sorted(names, key=lambda n: int(n[8:])):
        chip_dir = os.path.join(bus_base, name)
        parent = os.path.dirname(os.path.realpath(chip_dir)) if os.path.exists(chip_dir) else None
        info = legacy.get(parent, {}) if parent else {}
        node = f"/dev/{name}"
        record = _record("gpio", name, info.get("label") or name, node,
                         sysfs=f"/sys/bus/gpio/devices/{name}" if os.path.exists(chip_dir) else None,
                         driver=link_name(os.path.join(parent, "driver")) if parent else None,
                         details={"label": info.get("label"), "lines": info.get("lines")})
        record["permissions"] = permissions(node, root, caller)
        if record["permissions"] is None:
            record["limitations"].append(f"{node} doesn't exist, so the character-device interface (libgpiod) can't reach it.")
        else:
            _access_note(record, "gpio")
            record["capabilities"]["actions"].append("gpio.set")
        record["dependencies"].append("tools gpioset and gpioget (libgpiod 2, package gpiod)")
        record["limitations"].append("A line set by gpioset may return to its default when gpioset exits; HANNAH reads it back and says so.")
        out.append(record)
    return out


def network(root: str = "/") -> List[dict]:
    from ..state.sysfs import net_interfaces
    out = []
    for iface in net_interfaces(root):
        kind = iface["kind"]
        if kind not in ("ethernet", "wifi", "can"):
            continue
        record = _record(kind, iface["name"], iface["name"], iface["name"], sysfs=f"/sys/class/net/{iface['name']}",
                         driver=iface["driver"], details={k: iface[k] for k in ("mac", "operstate", "carrier", "mtu", "speedMbps")})
        if kind == "wifi":
            record["capabilities"]["reads"] += ["network.status", "wifi.scan"]
            record["capabilities"]["actions"] += ["wifi.connect", "wifi.disconnect"]
            record["dependencies"].append("NetworkManager (nmcli)")
        elif kind == "ethernet":
            record["capabilities"]["reads"].append("network.status")
            record["dependencies"].append("NetworkManager (nmcli)")
        else:
            record["details"]["bitrate"] = read_int(under(root, f"/sys/class/net/{iface['name']}/can_bittiming/bitrate"))
            if iface["operstate"] == "down":
                record["configuration"].append(f"Bring it up with a bitrate: ip link set {iface['name']} type can bitrate 500000 && ip link set {iface['name']} up.")
            record["dependencies"] += ["kernel modules can, can_raw", "iproute2 (ip)", "can-utils for testing"]
            record["limitations"].append("No HANNAH action sends CAN frames; motor buses belong to HANNAH Robot OS.")
        out.append(record)
    return out


def bluetooth(root: str = "/") -> List[dict]:
    base = under(root, "/sys/class/bluetooth")
    out = []
    for name in listdir(base):
        if not re.fullmatch(r"hci\d+", name):
            continue
        adapter = os.path.join(base, name)
        record = _record("bluetooth", name, name, name, sysfs=f"/sys/class/bluetooth/{name}",
                         driver=link_name(os.path.join(adapter, "device", "driver")))
        record["details"]["bus"] = link_name(os.path.join(adapter, "device", "subsystem"))
        for rfkill in listdir(adapter):
            if rfkill.startswith("rfkill"):
                soft = read_int(os.path.join(adapter, rfkill, "soft"))
                hard = read_int(os.path.join(adapter, rfkill, "hard"))
                record["details"]["blocked"] = {"soft": soft == 1, "hard": hard == 1}
                if soft == 1:
                    record["configuration"].append("The adapter is soft-blocked; unblock it (rfkill unblock bluetooth).")
                if hard == 1:
                    record["limitations"].append("The adapter is blocked by a hardware switch.")
        record["capabilities"]["reads"].append("bluetooth.devices")
        record["capabilities"]["actions"] += ["bluetooth.connect", "bluetooth.disconnect"]
        record["dependencies"].append("BlueZ (bluetoothd, bluetoothctl)")
        record["limitations"].append("Pairing a new device needs its PIN or confirmation, so HANNAH connects only devices that are already paired.")
        out.append(record)
    return out


def cameras(root: str = "/", caller: Optional[Caller] = None) -> List[dict]:
    base = under(root, "/sys/class/video4linux")
    out = []
    for name in sorted(listdir(base), key=lambda n: int(re.sub(r"\D", "", n) or 0)):
        if not re.fullmatch(r"video\d+", name):
            continue
        dev = os.path.join(base, name)
        index = read_int(os.path.join(dev, "index"))
        node = f"/dev/{name}"
        record = _record("camera", name, read_line(os.path.join(dev, "name")) or name, node,
                         sysfs=f"/sys/class/video4linux/{name}",
                         driver=link_name(os.path.join(dev, "device", "driver")),
                         details={"index": index, "likelyCapture": index in (0, None)})
        record["permissions"] = permissions(node, root, caller)
        _access_note(record, "video")
        if index not in (0, None):
            record["limitations"].append("Probably a metadata node of the camera listed before it, not a picture stream.")
        record["limitations"].append("No HANNAH action captures images; apps open the camera through the desktop portal.")
        out.append(record)
    return out


_CARD = re.compile(r"^\s*(\d+)\s+\[([^\]]+)\]:\s+(\S+)\s+-\s+(.*)$")


def parse_asound_cards(text: str) -> List[dict]:
    lines = text.splitlines()
    out = []
    for index, line in enumerate(lines):
        match = _CARD.match(line)
        if match:
            longname = lines[index + 1].strip() if index + 1 < len(lines) and not _CARD.match(lines[index + 1]) else ""
            out.append({"index": int(match.group(1)), "id": match.group(2).strip(), "driver": match.group(3),
                        "name": match.group(4).strip(), "longName": longname})
    return out


def audio(root: str = "/") -> List[dict]:
    text = read_text(under(root, "/proc/asound/cards"))
    out = []
    for card in parse_asound_cards(text or ""):
        record = _record("audio", f"card{card['index']}", card["name"], f"/dev/snd/controlC{card['index']}",
                         sysfs=f"/sys/class/sound/card{card['index']}", driver=card["driver"],
                         details={"cardId": card["id"], "longName": card["longName"]})
        record["capabilities"]["reads"].append("audio.status")
        record["capabilities"]["actions"].append("audio.set_volume")
        record["dependencies"].append("PipeWire and WirePlumber (wpctl) in your session")
        record["limitations"].append("Volume is set on the default output of your session, not on the card directly.")
        out.append(record)
    return out


def input_devices(root: str = "/", caller: Optional[Caller] = None) -> List[dict]:
    """Keyboards, mice, touchpads, touchscreens and pen tablets from /proc/bus/input/devices. Listed only: HANNAH never reads input events."""
    out = []
    for item in inputs.input_devices(root) or []:
        kernel_name = item["event"] or re.sub(r"\W+", "-", item["name"]).strip("-")
        record = _record(item["kind"], kernel_name, item["name"], item["node"] or item["name"],
                         sysfs=f"/sys{item['sysfs']}" if item["sysfs"] else None,
                         details={k: item[k] for k in ("connection", "vendorId", "productId", "phys", "handlers")})
        record["permissions"] = permissions(item["node"], root, caller) if item["node"] else None
        record["dependencies"].append("the kernel's input subsystem (evdev); libinput in the desktop session")
        if item["connection"] == "bluetooth":
            record["capabilities"]["reads"].append("bluetooth.devices")
            record["dependencies"].append("BlueZ (bluetoothd)")
        record["limitations"].append("HANNAH lists input devices but never reads their events: reading a keyboard's events "
                                     "would see everything typed. Layout and pointer speed are GNOME settings.")
        out.append(record)
    return out


def printers(run: Optional[Runner]) -> Tuple[List[dict], Optional[str]]:
    """CUPS print queues from lpstat, and why there are none when they couldn't be read."""
    if run is None:
        return [], "lpstat wasn't run (no runner for a recorded tree)."
    found = printer_state.printers(run)
    out = []
    for item in found["printers"]:
        record = _record("printer", item["name"], item["name"], item["name"],
                         details={k: item[k] for k in ("default", "state", "enabled", "since", "job", "message")})
        record["dependencies"].append("CUPS (cupsd, lpstat)")
        if item["enabled"] is False:
            record["configuration"].append(f"The queue is disabled{' (' + item['message'] + ')' if item['message'] else ''}; "
                                           f"re-enable it in Settings > Printers.")
        if item["stateReason"]:
            record["limitations"].append(item["stateReason"])
        record["limitations"].append("HANNAH lists print queues; it doesn't print, add printers or change queues.")
        out.append(record)
    return out, found["reason"]


def enumerate_devices(root: str = "/", caller: Optional[Caller] = None, run: Optional[Runner] = None) -> dict:
    """Everything above, plus which sources weren't readable (so an empty list is never mistaken for 'nothing there').

    Print queues need `lpstat`. It is run through `run` (default: `run_tool`, syscmd's runner with the fixed
    system PATH, the C locale and a scrubbed environment) on the live system, and against a recorded tree
    only when a runner is passed. All lpstat calls share one 4 s budget (2 s each at most), and every
    command run is listed in `commands`.
    """
    caller = caller or Caller.current()
    if run is None and root in ("", "/"):
        run = run_tool
    tools = ToolBudget(run, total=4.0, per_call=2.0) if run is not None else None
    run = tools
    sources = {
        "usb": "/sys/bus/usb/devices", "serial": "/sys/class/tty", "i2c": "/sys/class/i2c-adapter",
        "spi": "/dev", "gpio": "/sys/bus/gpio/devices", "network": "/sys/class/net",
        "bluetooth": "/sys/class/bluetooth", "camera": "/sys/class/video4linux", "audio": "/proc/asound/cards",
        "input": "/proc/bus/input/devices",
    }
    queues, printer_reason = printers(run)
    devices = usb(root, caller) + serial(root, caller) + i2c(root, caller) + spi(root, caller) + gpio(root, caller) \
        + network(root) + bluetooth(root) + cameras(root, caller) + audio(root) + input_devices(root, caller) + queues
    unreadable = {name: f"{path} doesn't exist here" for name, path in sources.items() if not os.path.exists(under(root, path))}
    if printer_reason:
        unreadable["printer"] = printer_reason
    return {"devices": devices, "count": len(devices), "unreadable": unreadable, "commands": tools.commands if tools else []}
