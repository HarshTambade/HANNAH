"""Fake `gdbus` and `bluetoothctl` programs for the Bluetooth LE tests. Not BlueZ.

They print what BlueZ's tools print as far as HANNAH reads it (GVariant text
from gdbus call, PropertiesChanged lines from gdbus monitor, [NEW]/[CHG] lines
from bluetoothctl), from a JSON state file the test controls. They show that
the adapter builds the right argument lists and reads that output; they don't
show that real BlueZ answers the same way.
"""
from __future__ import annotations

import json
import os
import stat
import sys

GDBUS = r'''
import fcntl, json, os, re, sys, time
STATE = os.environ["HANNAH_FAKE_BLUEZ"]

def load():
    handle = open(STATE, "r+")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle, json.load(handle)

def save(handle, state):
    handle.seek(0); handle.truncate(); json.dump(state, handle); handle.flush(); handle.close()

def ay(values):
    return "[" + ", ".join("byte 0x%02x" % v for v in values) + "]" if values else "@ay []"

def fail(name, text="Failed"):
    sys.stderr.write("Error: GDBus.Error:%s: %s\n" % (name, text)); sys.exit(1)

args = sys.argv[1:]
if args[0] == "monitor":
    log = STATE + ".monitor"
    open(log, "a").close()
    offset = 0
    while True:
        with open(log) as handle:
            handle.seek(offset); data = handle.read(); offset = handle.tell()
        if data:
            sys.stdout.write(data); sys.stdout.flush()
        time.sleep(0.03)

options, positional, index = {}, [], 1
while index < len(args):
    if args[index] in ("--object-path", "--method", "--timeout", "--dest"):
        options[args[index]] = args[index + 1]; index += 2
    elif args[index].startswith("--"):
        index += 1
    else:
        positional.append(args[index]); index += 1
path, method = options["--object-path"], options["--method"]
handle, state = load()
state["calls"].append([path, method.rsplit(".", 1)[-1], positional, options.get("--timeout")])
error = state.get("errors", {}).get(method.rsplit(".", 1)[-1])
if error:
    save(handle, state); fail(error)
out = "()"
if method.endswith("GetManagedObjects"):
    parts = ["objectpath '/org/bluez': {'org.freedesktop.DBus.Introspectable': @a{sv} {}}"]
    for device, entry in state["devices"].items():
        parts.append("objectpath '%s': {'org.bluez.Device1': {'Address': <'%s'>, 'Connected': <%s>}}" % (device, entry["address"], "true" if entry["connected"] else "false"))
        for service, uuid in entry["services"].items():
            parts.append("objectpath '%s/%s': {'org.bluez.GattService1': {'UUID': <'%s'>, 'Primary': <true>}}" % (device, service, uuid))
        for char, item in entry["chars"].items():
            flags = "[" + ", ".join("'%s'" % flag for flag in item["flags"]) + "]"
            parts.append("objectpath '%s/%s': {'org.bluez.GattCharacteristic1': {'UUID': <'%s'>, 'Service': <objectpath '%s/%s'>, 'Value': <%s>, 'Flags': <%s>, 'MTU': <uint16 23>}}"
                         % (device, char, item["uuid"], device, char.split("/")[0], ay(item["value"]), flags))
    out = "({" + ", ".join(parts) + "},)"
else:
    device = next((key for key in state["devices"] if path == key or path.startswith(key + "/")), None)
    if device is None:
        save(handle, state); fail("org.freedesktop.DBus.Error.UnknownObject", "Method on unknown object")
    entry = state["devices"][device]
    char = entry["chars"].get(path[len(device) + 1:]) if path != device else None
    name = method.rsplit(".", 1)[-1]
    if name == "Connect":
        entry["connected"] = True
    elif name == "Disconnect":
        entry["connected"] = False
    elif name == "Get":
        value = {"Connected": entry["connected"], "ServicesResolved": entry["connected"] and entry["resolved"]}[positional[1]]
        out = "(<%s>,)" % ("true" if value else "false")
    elif char is None:
        save(handle, state); fail("org.freedesktop.DBus.Error.UnknownMethod", "No such interface")
    elif not entry["connected"]:
        save(handle, state); fail("org.bluez.Error.NotConnected", "Not Connected")
    elif name == "ReadValue":
        out = "(%s,)" % ay(char["value"])
    elif name == "WriteValue":
        char["value"] = [int(item, 16) for item in re.findall(r"0x([0-9a-fA-F]{2})", positional[0])]
        if char.get("notifying"):
            with open(STATE + ".monitor", "a") as log:
                log.write("%s: org.freedesktop.DBus.Properties.PropertiesChanged ('org.bluez.GattCharacteristic1', {'Value': <%s>}, @as [])\n" % (path, ay(char["value"])))
    elif name == "StartNotify":
        char["notifying"] = True
    elif name == "StopNotify":
        char["notifying"] = False
save(handle, state)
print(out)
'''

BLUETOOTHCTL = r'''
import json, os, sys
state = os.environ["HANNAH_FAKE_BLUEZ"]
with open(state + ".scan", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
print("Discovery started")
print("[\x1b[0;93mCHG\x1b[0m] Controller 00:1A:7D:DA:71:13 Discovering: yes")
print("[\x1b[0;92mNEW\x1b[0m] Device C4:7C:8D:6A:12:34 Flower care")
print("[\x1b[0;92mNEW\x1b[0m] Device 5D:11:22:33:44:55 5D-11-22-33-44-55")
print("[\x1b[0;93mCHG\x1b[0m] Device C4:7C:8D:6A:12:34 RSSI: -61")
print("[\x1b[0;93mCHG\x1b[0m] Device 5D:11:22:33:44:55 RSSI: 0xffffffb5 (-75)")
print("[\x1b[0;93mCHG\x1b[0m] Device 5D:11:22:33:44:55 Name: Thermo")
'''


def install(folder: str, state: dict) -> str:
    """Write the fake programs into `folder` and the state file; returns the state file's path."""
    for name, body in (("gdbus", GDBUS), ("bluetoothctl", BLUETOOTHCTL)):
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f"#!{sys.executable}\n{body}")
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    state_path = os.path.join(folder, "bluez.json")
    write(state_path, state)
    return state_path


def read(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def write(path: str, state: dict) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"calls": [], "errors": {}, **state}, handle)
