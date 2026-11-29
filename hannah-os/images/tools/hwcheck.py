#!/usr/bin/env python3
"""Which HANNAH OS image fits this machine? Run it on the target machine (any Linux, live USB included).

    python3 hwcheck.py            a readable report
    python3 hwcheck.py --json     the same as JSON

It reads only /proc and /sys: the architecture, UEFI or legacy BIOS
(/sys/firmware/efi), the Secure Boot state (the SecureBoot and SetupMode EFI
variables), a TPM (/sys/class/tpm), memory, disks, GPUs and network
interfaces, and the board model on device-tree machines (Raspberry Pi,
Jetson). It then matches the machine to a class in images/hardware.json and
lists the editions and boards that fit, with the reasons others don't.
Nothing is changed and nothing is sent anywhere. Standard library only.

--root DIR reads DIR/proc and DIR/sys instead (the tests use fake trees).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HARDWARE = Path(__file__).resolve().parents[1] / "hardware.json"
EFI_GLOBAL = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
GPU_VENDORS = {"0x8086": "Intel", "0x1002": "AMD", "0x10de": "NVIDIA", "0x1af4": "virtio", "0x1234": "QEMU", "0x15ad": "VMware"}
ARCHES = {"x86_64": "x86-64", "amd64": "x86-64", "aarch64": "arm64", "arm64": "arm64"}


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip().strip("\x00")
    except OSError:
        return None


def _efivar(root: Path, name: str) -> int | None:
    """An EFI variable's one-byte value (efivarfs: 4 attribute bytes, then the data)."""
    try:
        data = (root / "sys/firmware/efi/efivars" / f"{name}-{EFI_GLOBAL}").read_bytes()
    except OSError:
        return None
    return data[4] if len(data) >= 5 else None


def probe(root: Path = Path("/")) -> dict:
    machine = _read(root / "proc/sys/kernel/arch") or os.uname().machine
    efi = (root / "sys/firmware/efi").is_dir()
    secure_boot = _efivar(root, "SecureBoot") if efi else None
    setup_mode = _efivar(root, "SetupMode") if efi else None
    tpms = []
    tpm_dir = root / "sys/class/tpm"
    if tpm_dir.is_dir():
        for dev in sorted(tpm_dir.iterdir()):
            if dev.name.startswith("tpm") and not dev.name.startswith("tpmrm"):
                tpms.append({"name": dev.name, "version": _read(dev / "tpm_version_major") or "unknown"})
    mem_kib = 0
    for line in (_read(root / "proc/meminfo") or "").splitlines():
        if line.startswith("MemTotal:"):
            mem_kib = int(line.split()[1])
    disks = []
    block = root / "sys/block"
    if block.is_dir():
        for dev in sorted(block.iterdir()):
            if dev.name.startswith(("loop", "ram", "zram", "dm-", "sr", "md")):
                continue
            sectors = int(_read(dev / "size") or 0)
            disks.append({"name": dev.name, "size_gib": round(sectors * 512 / 2**30, 1),
                          "removable": _read(dev / "removable") == "1",
                          "rotational": _read(dev / "queue/rotational") == "1"})
    gpus = []
    drm = root / "sys/class/drm"
    if drm.is_dir():
        for card in sorted(drm.iterdir()):
            if card.name.startswith("card") and "-" not in card.name:
                vendor = _read(card / "device/vendor")
                driver = (card / "device/driver").resolve().name if (card / "device/driver").exists() else None
                gpus.append({"card": card.name, "vendor": GPU_VENDORS.get(vendor or "", vendor or "unknown"), "driver": driver})
    nics = []
    net = root / "sys/class/net"
    if net.is_dir():
        for iface in sorted(net.iterdir()):
            if iface.name == "lo" or not (iface / "device").exists():
                continue
            nics.append({"name": iface.name, "wireless": (iface / "wireless").exists() or (iface / "phy80211").exists()})
    model = _read(root / "proc/device-tree/model") or _read(root / "sys/firmware/devicetree/base/model")
    compatible = _read(root / "proc/device-tree/compatible") or _read(root / "sys/firmware/devicetree/base/compatible") or ""
    return {
        "machine": machine, "arch": ARCHES.get(machine, machine),
        "firmware": "uefi" if efi else ("device-tree" if model else "bios"),
        "efi_platform_bits": int(_read(root / "sys/firmware/efi/fw_platform_size") or 0) or None,
        "secure_boot": {None: "unknown", 0: "disabled", 1: "enabled"}[secure_boot] if efi else "not-uefi",
        "setup_mode": None if setup_mode is None else bool(setup_mode),
        "tpm": tpms, "memory_mib": mem_kib // 1024, "disks": disks, "gpus": gpus, "network": nics,
        "model": model, "compatible": [c for c in compatible.replace("\x00", "\n").splitlines() if c],
    }


def classify(facts: dict) -> str | None:
    model = (facts.get("model") or "").lower()
    compatible = " ".join(facts.get("compatible", [])).lower()
    if "jetson" in model or "nvidia,tegra" in compatible:
        return "nvidia-jetson-orin"
    if "raspberry pi 4" in model or "raspberry pi 5" in model:
        return "raspberry-pi-4-5"
    if facts["firmware"] != "uefi":
        return None
    if facts["arch"] == "x86-64":
        wired = [n for n in facts["network"] if not n["wireless"]]
        no_display = not facts["gpus"]
        return "industrial-x86-64" if len(wired) >= 2 and no_display else "generic-x86-64-uefi"
    if facts["arch"] == "arm64":
        return "generic-arm64-uefi"
    return None


def recommend(facts: dict, hardware: dict | None = None) -> dict:
    hardware = hardware or json.loads(HARDWARE.read_text(encoding="utf-8"))
    classes = {c["id"]: c for c in hardware["classes"]}
    class_id = classify(facts)
    blockers, fits, notes = [], [], []
    if facts["arch"] not in {"x86-64", "arm64"}:
        blockers.append(f"architecture {facts['machine']} has no HANNAH OS image (x86-64 and arm64 only)")
    elif facts["firmware"] == "bios":
        blockers.append("the machine booted with legacy BIOS: HANNAH OS images need UEFI (turn off CSM/legacy boot in the firmware setup, if it has UEFI)")
    cls = classes.get(class_id) if class_id else None
    if cls and not cls["boards"]:
        blockers.append(f"{cls['name']}: needs a vendor BSP image, not the generic one")
        notes += cls.get("notes", [])
    if cls and cls["boards"] and not blockers:
        for edition in cls["editions"]:
            need = cls.get("min_ram_mib", {}).get(edition)
            if need and facts["memory_mib"] and facts["memory_mib"] < need:
                notes.append(f"{edition}: needs about {need} MiB of memory, this machine has {facts['memory_mib']} MiB")
                continue
            fits.append({"edition": edition, "board": cls["boards"][0]})
        notes += cls.get("notes", [])
    if facts["firmware"] == "uefi":
        if facts["secure_boot"] == "enabled":
            notes.append("Secure Boot is on: the image must be signed (build.sh --secure-boot-key/--secure-boot-cert) with a key this firmware trusts")
        if facts.get("setup_mode"):
            notes.append("the firmware is in Secure Boot setup mode: a signed image can enroll its own key")
    if any(n["wireless"] for n in facts["network"]):
        notes.append("the industrial edition blocks Wi-Fi and Bluetooth")
    if not any(not d["removable"] and d["size_gib"] >= 16 for d in facts["disks"]):
        notes.append("no fixed disk of 16 GiB or more found (the developer edition's root slots alone take 32 GiB)")
    return {"class": class_id, "class_name": cls["name"] if cls else None, "fits": fits, "blockers": blockers, "notes": notes,
            "tested": cls["tested"] if cls else "none"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=Path("/"), help="read ROOT/proc and ROOT/sys (for tests)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    facts = probe(args.root)
    result = recommend(facts)
    if args.json:
        print(json.dumps({"machine": facts, "recommendation": result}, indent=2))
        return 0 if result["fits"] else 1
    print(f"Architecture:  {facts['machine']} ({facts['arch']})")
    print(f"Firmware:      {facts['firmware']}" + (f", {facts['efi_platform_bits']}-bit" if facts["efi_platform_bits"] else ""))
    print(f"Secure Boot:   {facts['secure_boot']}" + (" (setup mode)" if facts.get("setup_mode") else ""))
    tpm = ", ".join("%s v%s" % (t["name"], t["version"]) for t in facts["tpm"])
    disks = ", ".join("%s %s GiB%s" % (d["name"], d["size_gib"], " removable" if d["removable"] else "") for d in facts["disks"])
    gpus = ", ".join("%s (%s)" % (g["vendor"], g["driver"] or "no driver") for g in facts["gpus"])
    nics = ", ".join(n["name"] + (" (wireless)" if n["wireless"] else "") for n in facts["network"])
    print(f"TPM:           {tpm or 'none found'}")
    print(f"Memory:        {facts['memory_mib']} MiB")
    print(f"Disks:         {disks or 'none found'}")
    print(f"GPUs:          {gpus or 'none found'}")
    print(f"Network:       {nics or 'none found'}")
    if facts["model"]:
        print(f"Board model:   {facts['model']}")
    print(f"Class:         {result['class_name'] or 'no matching class'} (tested: {result['tested']})")
    for fit in result["fits"]:
        print(f"Fits:          {fit['edition']} on board {fit['board']}")
    for blocker in result["blockers"]:
        print(f"Doesn't fit:   {blocker}")
    for note in result["notes"]:
        print(f"Note:          {note}")
    return 0 if result["fits"] else 1


if __name__ == "__main__":
    sys.exit(main())
