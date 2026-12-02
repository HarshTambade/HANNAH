"""Static checks of the Robot OS disk image configuration and build.sh --dry-run.

The Robot OS image is the robot edition of HANNAH OS (ADR 0005): its mkosi
configuration lives in the shared tree hannah-os/images/mkosi (common/, the
headless layer, editions/robot/, boards/), and robot-os/images/build.sh is a
thin wrapper around hannah-os/images/build.sh. These tests check the Robot OS
parts at those locations: units, udev rules, firewall, SSH, journald,
branding, and the wrapper's dry-run assembly per profile.

They run anywhere, macOS included. They do not build or boot an image: that
happens only in .github/workflows/robot-os-image-ci.yml on a Linux runner.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from hannah_robot_os.image import firstboot

ROBOT = Path(__file__).resolve().parents[2]
REPO = ROBOT.parent
SHARED = REPO / "hannah-os" / "images"
MKOSI = SHARED / "mkosi"
COMMON = MKOSI / "common"
COMMON_EXTRA = COMMON / "mkosi.extra"
HEADLESS = MKOSI / "layers" / "headless"
HEADLESS_EXTRA = HEADLESS / "mkosi.extra"
ROBOT_EDITION = MKOSI / "editions" / "robot"
EXTRA = ROBOT_EDITION / "mkosi.extra"
EXTRAS = [COMMON_EXTRA, HEADLESS_EXTRA, EXTRA]
UNITS = ROBOT / "systemd"
COMMON_POSTINST = (COMMON / "mkosi.postinst.chroot").read_text()
ROBOT_POSTINST = (ROBOT_EDITION / "postinst.chroot").read_text()
POSTINST = COMMON_POSTINST + (HEADLESS / "postinst.chroot").read_text() + ROBOT_POSTINST
PROFILES = json.loads((ROBOT / "image-profiles" / "profiles.json").read_text())["profiles"]
EDITIONS = json.loads((SHARED / "editions.json").read_text())
ROBOT_SPEC = next(e for e in EDITIONS["editions"] if e["id"] == "robot")
# Robot OS's first-boot unit is installed under this name; the platform owns hannah-firstboot.service.
RENAMED = {"hannah-firstboot.service": "hannah-robot-firstboot.service"}
BOARDS = ["uefi-x86-64", "uefi-arm64", "rpi"]


def extra_file(rel: str) -> Path:
    """The file at /rel in the robot image, from whichever layer ships it."""
    found = [root / rel for root in EXTRAS if (root / rel).exists()]
    assert len(found) == 1, f"/{rel} must come from exactly one layer, found {found}"
    return found[0]


def parse_ini(path: Path) -> list[tuple[str, str, str]]:
    """(section, key, value) for every setting. Repeated keys are kept; indented lines continue a value."""
    out: list[tuple[str, str, str]] = []
    section = None
    for number, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if raw[:1].isspace() and out:
            s, k, v = out[-1]
            out[-1] = (s, k, (v + " " + line).strip())
            continue
        m = re.fullmatch(r"\[([A-Za-z][A-Za-z -]*)\]", line)
        if m:
            section = m.group(1)
            continue
        assert section, f"{path}:{number}: setting outside a section"
        assert "=" in line, f"{path}:{number}: not key=value: {line!r}"
        key, _, value = line.partition("=")
        assert re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", key.strip()), f"{path}:{number}: bad key {key!r}"
        out.append((section, key.strip(), value.strip()))
    return out


def values(settings, section, key):
    return [v for s, k, v in settings if s == section and k == key]


# --- mkosi configuration ---------------------------------------------------

MKOSI_KEYS = {
    "Distribution": {"Distribution", "Release", "Repositories", "Architecture", "Mirror"},
    "Output": {"ImageId", "Format", "ManifestFormat", "ImageVersion", "OutputDirectory", "Seed"},
    "Content": {"KernelModulesInitrdExclude", "KernelModulesInitrdInclude", "WithDocs", "Locale", "Timezone", "Keymap", "Autologin", "KernelCommandLine", "Packages",
                "Bootable", "Bootloader", "UnifiedKernelImages"},
}
GENERATED_SCALARS = {("Distribution", "Architecture"), ("Distribution", "Mirror"), ("Output", "ImageId"),
                     ("Output", "ImageVersion"), ("Output", "OutputDirectory"), ("Output", "Seed")}
LIST_KEYS = {"Packages", "KernelCommandLine", "Repositories"}


def mkosi_files(board):
    layer_confs = [MKOSI / layer / "mkosi.conf" for layer in ROBOT_SPEC["layers"] if (MKOSI / layer / "mkosi.conf").exists()]
    return [COMMON / "mkosi.conf", *layer_confs, *sorted((MKOSI / "boards" / board / "mkosi.conf.d").glob("*.conf"))]


@pytest.mark.parametrize("board", BOARDS)
def test_mkosi_settings_are_known_and_assigned_once(board):
    seen = set(GENERATED_SCALARS)
    for path in mkosi_files(board):
        for section, key, _ in parse_ini(path):
            assert key in MKOSI_KEYS.get(section, set()), f"{path.name}: unexpected [{section}] {key}="
            if key not in LIST_KEYS:
                assert (section, key) not in seen, f"{path.name}: {key}= is also set elsewhere (assign scalars once)"
                seen.add((section, key))


def test_mkosi_base_is_ubuntu_hardened_and_passwordless():
    s = parse_ini(COMMON / "mkosi.conf")
    assert values(s, "Distribution", "Distribution") == ["ubuntu"]
    assert values(s, "Distribution", "Release") == ["resolute"]
    assert values(s, "Output", "Format") == ["disk"]
    assert values(s, "Content", "Autologin") == ["no"]
    assert not any(k in {"RootPassword", "Password"} for _, k, _ in s), "no account may get a password"
    cmdline = " ".join(values(s, "Content", "KernelCommandLine")).split()
    assert "ro" in cmdline and "systemd.firstboot=no" in cmdline
    packages = " ".join(values(s, "Content", "Packages")).split()
    for required in ["systemd", "udev", "nftables", "openssh-server", "python3", "plymouth", "sudo", "iproute2"]:
        assert required in packages
    assert not any(p.startswith("linux-image") for p in packages), "the kernel is chosen per build (standard or rt)"
    robot = " ".join(values(parse_ini(ROBOT_EDITION / "mkosi.conf"), "Content", "Packages")).split()
    assert "can-utils" in robot
    assert {"ros-lyrical-ros-base", "ros-lyrical-navigation2"} <= set(robot), "ROS 2 Lyrical, Tier 1 on Ubuntu 26.04"
    assert not any("jazzy" in p for p in robot)


def test_boards():
    for board in ["uefi-x86-64", "uefi-arm64"]:
        uefi = parse_ini(MKOSI / f"boards/{board}/mkosi.conf.d/50-board.conf")
        assert values(uefi, "Content", "Bootable") == ["yes"]
        assert values(uefi, "Content", "Bootloader") == ["systemd-boot"]
    rpi = parse_ini(MKOSI / "boards/rpi/mkosi.conf.d/50-board.conf")
    assert values(rpi, "Content", "Bootable") == ["no"]
    assert "linux-firmware-raspi" in " ".join(values(rpi, "Content", "Packages")).split()


# --- partitions ------------------------------------------------------------

REPART_KEYS = {"Type", "Label", "Format", "CopyFiles", "ExcludeFiles", "SizeMinBytes", "SizeMaxBytes", "GrowFileSystem"}


@pytest.mark.parametrize("board", BOARDS)
def test_partition_layout_is_ab_with_separate_var(board):
    parts = []
    for path in sorted((MKOSI / "boards" / board / "mkosi.repart").glob("*.conf")):
        s = parse_ini(path)
        assert {sec for sec, _, _ in s} == {"Partition"}
        assert {k for _, k, _ in s} <= REPART_KEYS, path.name
        parts.append({k: values(s, "Partition", k) for k in REPART_KEYS})
    types = [p["Type"][0] for p in parts]
    assert types == ["esp", "root", "root", "linux-generic"]
    root_a, root_b, var = parts[1], parts[2], parts[3]
    assert root_a["Label"] == ["@IMAGE_ID@_@IMAGE_VERSION@"]
    assert root_a["Format"] == ["ext4"] and root_a["CopyFiles"] == ["/"]
    # Fixed size and mounted read-only: systemd-growfs-root would fail every boot trying to grow it.
    assert root_a["GrowFileSystem"] == ["no"]
    # The GPT auto-generator still adds systemd-growfs-root on some systemd versions: masked in the image.
    assert "systemctl mask systemd-growfs-root.service" in COMMON_POSTINST
    assert "/var/" in root_a["ExcludeFiles"], "/var lives on its own partition"
    assert root_b["Label"] == ["_empty"] and not root_b["Format"] and not root_b["CopyFiles"]
    assert root_a["SizeMinBytes"] == root_b["SizeMinBytes"] == root_a["SizeMaxBytes"] == root_b["SizeMaxBytes"] == ["@ROOT_SIZE@"]
    assert var["Label"] == ["hannah-var"] and var["CopyFiles"] == ["/var:/"]
    # /etc/fstab, written by the common postinst script, mounts these by label.
    assert "PARTLABEL=hannah-var /var ext4" in COMMON_POSTINST
    assert 'ROOT_SPEC="PARTLABEL=${HANNAH_IMAGE_ID}_${HANNAH_IMAGE_VERSION}"' in COMMON_POSTINST
    assert "${ROOT_SPEC} / ext4 ro," in COMMON_POSTINST


def test_sysupdate_transfers_match_the_partition_labels_and_verify_signatures():
    for path in sorted((MKOSI / "sysupdate").glob("*.transfer.in")):
        s = parse_ini(path)
        assert values(s, "Transfer", "Verify") == ["yes"], f"{path.name}: updates must be signature-checked"
        assert values(s, "Source", "Type") == ["url-file"]
        assert values(s, "Source", "Path") == ["@UPDATE_URL@"]
    root = parse_ini(MKOSI / "sysupdate/10-root.transfer.in")
    assert values(root, "Target", "MatchPattern") == ["@IMAGE_ID@_@v"]
    assert values(root, "Target", "MatchPartitionType") == ["root"]
    uki = parse_ini(MKOSI / "sysupdate/20-uki.transfer.in")
    assert values(uki, "Target", "TriesLeft") == ["3"], "boot counting gives the fallback"


# --- systemd units ---------------------------------------------------------

UNIT_KEYS = {
    "Unit": {"Description", "Documentation", "After", "Before", "Wants", "Requires", "Conflicts",
             "ConditionPathExists", "ConditionDirectoryNotEmpty", "RequiresMountsFor"},
    "Service": {"Type", "User", "Group", "SupplementaryGroups", "WorkingDirectory", "Environment", "ExecStart",
                "Restart", "RestartSec", "RemainAfterExit", "StandardOutput", "TimeoutStartSec", "NoNewPrivileges",
                "PrivateTmp", "ProtectSystem", "ProtectHome", "ReadWritePaths", "DeviceAllow"},
    "Timer": {"OnBootSec", "OnUnitActiveSec", "RandomizedDelaySec", "Persistent"},
    "Install": {"WantedBy", "RequiredBy"},
}
ROOT_SERVICES = {"hannah-firstboot.service", "hannah-hostname.service", "hannah-update.service"}
DISTRO_UNITS = {"multi-user.target", "timers.target", "boot-complete.target", "network-online.target",
                "network.target", "network-pre.target", "local-fs.target", "systemd-tmpfiles-setup.service",
                "nftables.service", "ssh.service", "systemd-networkd.service", "systemd-resolved.service",
                "systemd-timesyncd.service"}


def all_units():
    files = sorted(UNITS.iterdir())
    for root in EXTRAS:
        files += sorted((root / "usr/lib/systemd/system").glob("*.d/*.conf"))
    return files


def tmpfiles_dirs():
    dirs = set()
    for name in ["usr/lib/tmpfiles.d/hannah-robot-os.conf", "usr/lib/tmpfiles.d/hannah-system.conf"]:
        for line in extra_file(name).read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                fields = line.split()
                if fields[0] == "d":
                    dirs.add(fields[1])
    return dirs


@pytest.mark.parametrize("path", all_units(), ids=lambda p: p.name if p.parent == UNITS else f"{p.parent.name}/{p.name}")
def test_unit_files_lint(path):
    s = parse_ini(path)
    for section, key, value in s:
        assert key in UNIT_KEYS.get(section, set()), f"{path.name}: unexpected [{section}] {key}="
    if path.parent != UNITS:
        return  # drop-in
    sections = {sec for sec, _, _ in s}
    if path.suffix == ".service":
        assert "Service" in sections
        execs = values(s, "Service", "ExecStart")
        assert len(execs) == 1 and execs[0].startswith("/"), "one ExecStart with an absolute path"
        assert values(s, "Service", "Type")[0] in {"simple", "oneshot", "exec", "notify"}
        user = values(s, "Service", "User")
        if path.name in ROOT_SERVICES:
            assert not user
        else:
            assert user == ["hannah"] and values(s, "Service", "Group") == ["hannah"], "least privilege: the hannah user"
            assert values(s, "Service", "NoNewPrivileges") == ["true"]
            assert values(s, "Service", "ProtectSystem") == ["strict"]
            assert values(s, "Service", "ProtectHome") == ["true"]
        for rw in " ".join(values(s, "Service", "ReadWritePaths")).split():
            assert rw in tmpfiles_dirs(), f"{rw} must be created by tmpfiles.d, or the unit fails to start"
        for allow in values(s, "Service", "DeviceAllow"):
            assert re.fullmatch(r"(/dev/[^\s*?]+|char-[\w-]+|block-[\w-]+) [rwm]+", allow), f"bad DeviceAllow {allow!r} (no globs)"
    if path.suffix == ".timer":
        assert "Timer" in sections
    for target in values(s, "Install", "WantedBy") + values(s, "Install", "RequiredBy"):
        assert target in DISTRO_UNITS or (UNITS / target).exists(), target


def test_target_wants_existing_units():
    s = parse_ini(UNITS / "hannah-robot-os.target")
    for unit in " ".join(values(s, "Unit", "Wants")).split():
        assert (UNITS / unit).exists(), unit


def test_every_installable_unit_is_enabled_in_the_image():
    enable = re.search(r"systemctl enable \\\n(.*?)\n\S", ROBOT_POSTINST, re.S)
    assert enable, "the robot edition's postinst must enable units"
    enabled = set(enable.group(1).replace("\\", " ").split())
    installed = {RENAMED.get(unit.name, unit.name) for unit in UNITS.iterdir()}
    for unit in UNITS.iterdir():
        if values(parse_ini(unit), "Install", "WantedBy") or values(parse_ini(unit), "Install", "RequiredBy"):
            assert RENAMED.get(unit.name, unit.name) in enabled, f"{unit.name} has [Install] but the image doesn't enable it"
    # hannah-robot.service is the robot runtime's, added by the assembler (hannah-os/images/tools/assemble.py).
    component_units = {"hannah-robot.service"}
    for unit in enabled:
        assert unit in installed or unit in DISTRO_UNITS or unit in component_units, unit
    assert "hannah-firstboot.service" not in enabled, "the platform's unit; Robot OS's is hannah-robot-firstboot.service"


def test_unit_executables_ship_in_the_image():
    for unit in UNITS.iterdir():
        for cmd in values(parse_ini(unit), "Service", "ExecStart"):
            binary = cmd.split()[0]
            if binary.startswith(("/usr/libexec/hannah/", "/usr/sbin/hannah-", "/usr/bin/hannah-")):
                shipped = EXTRA / binary.lstrip("/")
                assert shipped.exists() and os.access(shipped, os.X_OK), f"{binary} must be in the robot edition's mkosi.extra and executable"


def test_ros2_runtime_uses_lyrical_and_is_skipped_without_ros():
    conditions = values(parse_ini(UNITS / "hannah-ros2-runtime.service"), "Unit", "ConditionPathExists")
    assert "/opt/ros/lyrical/setup.bash" in conditions and not any("jazzy" in c for c in conditions)
    assert not (EXTRA / "usr/lib/systemd/system/hannah-ros2-runtime.service.d").exists(), "the unit itself names Lyrical; no drop-in needed"


# --- device access ---------------------------------------------------------

UDEV_TOKEN = re.compile(r'\s*([A-Z_]+(?:\{[^}]+\})?)\s*(==|!=|\+=|-=|:=|=)\s*"([^"]*)"\s*(?:,|$)')
UDEV_KEYS = {"ACTION", "SUBSYSTEM", "DRIVER", "KERNEL", "ATTR", "ATTRS", "ENV", "GROUP", "MODE", "SYMLINK", "TAG", "OWNER"}


def udev_rules():
    rules = []
    path = EXTRA / "usr/lib/udev/rules.d/70-hannah-motor-controllers.rules"
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        assert not line.endswith("\\"), "keep each rule on one line"
        tokens, pos = [], 0
        while pos < len(line):
            m = UDEV_TOKEN.match(line, pos)
            assert m, f"line {number}: can't parse near {line[pos:]!r}"
            tokens.append(m.groups())
            pos = m.end()
        rules.append(tokens)
    return rules


def test_udev_rules_syntax_and_least_privilege():
    rules = udev_rules()
    assert rules
    for tokens in rules:
        keys = {re.sub(r"\{.*", "", k) for k, _, _ in tokens}
        assert keys <= UDEV_KEYS, keys - UDEV_KEYS
        assert any(op in {"==", "!="} for _, op, _ in tokens), "every rule matches something"
        assert any(op in {"=", "+=", ":="} for _, op, _ in tokens), "every rule assigns something"
        for key, op, value in tokens:
            if key == "MODE":
                assert re.fullmatch(r"0[0-7]{2}0", value), "never world-accessible"
            if key == "GROUP":
                assert value == "dialout"
            if key == "SYMLINK":
                assert value.startswith("hannah/")
            if op == "==" and key.startswith(("ATTR{", "ATTRS{")) and "id" in key:
                assert re.fullmatch(r"[0-9a-f]{4}", value)


@pytest.mark.parametrize("name,vid,pid", [("odrive", "1209", "0d32"), ("dynamixel", "0403", "6014"), ("vesc", "0483", "5740")])
def test_stable_names_for_motor_controllers(name, vid, pid):
    rules = udev_rules()
    matching = [t for t in rules if ("ATTRS{idVendor}", "==", vid) in t and ("ATTRS{idProduct}", "==", pid) in t]
    symlinks = {v for t in matching for k, _, v in t if k == "SYMLINK"}
    assert f"hannah/{name}" in symlinks and f"hannah/{name}-$env{{ID_SERIAL_SHORT}}" in symlinks


def test_service_user_can_reach_serial_controllers():
    assert "--groups dialout" in ROBOT_POSTINST and "--shell /usr/sbin/nologin" in ROBOT_POSTINST
    assert "usermod --append --groups dialout hannah" in ROBOT_POSTINST, "also when sysusers.d made the user"
    s = parse_ini(UNITS / "hannah-motor-controller.service")
    assert values(s, "Service", "SupplementaryGroups") == ["dialout"]
    assert {"char-ttyUSB rw", "char-ttyACM rw"} <= set(values(s, "Service", "DeviceAllow"))


def test_socketcan():
    modules = (EXTRA / "usr/lib/modules-load.d/hannah-can.conf").read_text().split()
    assert {"can", "can_raw"} <= set(modules)
    net = parse_ini(EXTRA / "usr/lib/systemd/network/80-hannah-can.network")
    assert values(net, "Match", "Type") == ["can"]
    assert values(net, "Link", "RequiredForOnline") == ["no"]
    assert int(values(net, "CAN", "BitRate")[0]) in {125000, 250000, 500000, 1000000}
    nm = (EXTRA / "etc/NetworkManager/conf.d/50-hannah-can.conf").read_text()
    assert re.search(r"^\[keyfile\]\nunmanaged-devices=interface-name:can\*;", nm, re.M), "networkd, not NetworkManager, runs CAN"
    assert "systemd-networkd.service" in ROBOT_POSTINST


# --- hardening -------------------------------------------------------------

def test_tmpfiles_syntax():
    for name in ["usr/lib/tmpfiles.d/hannah-robot-os.conf", "usr/lib/tmpfiles.d/hannah-system.conf"]:
        for line in extra_file(name).read_text().splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            fields = line.split(None, 6)
            assert fields[0] in {"d", "f"} and fields[1].startswith("/")
            assert re.fullmatch(r"0[0-7]{3}", fields[2]) and fields[3] in {"root", "hannah"} and fields[4] in {"root", "hannah"}


def test_ssh_keys_only():
    conf = dict(line.split(None, 1) for line in extra_file("etc/ssh/sshd_config.d/50-hannah.conf").read_text().splitlines()
                if line.strip() and not line.startswith("#"))
    assert conf["PasswordAuthentication"] == "no"
    assert conf["KbdInteractiveAuthentication"] == "no"
    assert conf["PermitRootLogin"] == "no"
    assert conf["AllowGroups"] == firstboot.ADMIN_USER
    assert conf["HostKey"] == f"{firstboot.SYSTEM_DIR}/ssh/ssh_host_ed25519_key"
    assert conf["AuthorizedKeysFile"] == f"{firstboot.SYSTEM_DIR}/ssh/authorized_keys/%u"
    assert "rm -f /etc/ssh/ssh_host_*" in COMMON_POSTINST, "no host key may be shared by every robot"
    assert "passwd --lock root" in COMMON_POSTINST and "usermod --password '*' hannah-admin" in COMMON_POSTINST
    assert "chpasswd" not in POSTINST
    assert ROBOT_SPEC["headless"] and ROBOT_SPEC["ssh"] == "enabled"


def test_firewall_is_outbound_only():
    nft = extra_file("etc/nftables.conf").read_text()
    assert re.search(r"chain input \{\s*type filter hook input priority filter; policy drop;", nft)
    assert re.search(r"chain forward \{\s*type filter hook forward priority filter; policy drop;", nft)
    assert re.search(r"chain output \{\s*type filter hook output priority filter; policy accept;", nft)
    assert "dport 22" not in nft, "SSH is closed unless provisioning opens it for listed networks"
    assert f'include "{firstboot.SYSTEM_DIR}/firewall/*.nft"' in nft
    tmpfiles = extra_file("usr/lib/tmpfiles.d/hannah-system.conf").read_text()
    assert f"{firstboot.SYSTEM_DIR}/firewall/00-local.nft" in tmpfiles, "the include pattern always matches a file"
    # tmpfiles writes an argument without a trailing newline, and nft rejects a file holding only an unterminated
    # comment: the whole firewall then fails to load. The rules files are created empty.
    robot_tmpfiles = (MKOSI / "editions/robot/mkosi.extra/usr/lib/tmpfiles.d/hannah-robot-os.conf").read_text()
    for line in (tmpfiles + robot_tmpfiles).splitlines():
        fields = line.split()
        if fields and fields[0].startswith(("f", "w")) and fields[1].endswith(".nft"):
            assert len(fields) <= 6, f"no tmpfiles argument for an nft file: {line}"
    assert "inet hannah input" in firstboot.ssh_firewall_rules([ipaddress.ip_network("10.0.0.0/8")])


def test_journald_watchdog_and_sysctl():
    journal = parse_ini(extra_file("usr/lib/systemd/journald.conf.d/50-hannah.conf"))
    assert values(journal, "Journal", "SystemMaxUse") and values(journal, "Journal", "RuntimeMaxUse")
    watchdog = parse_ini(extra_file("usr/lib/systemd/system.conf.d/50-hannah-watchdog.conf"))
    assert values(watchdog, "Manager", "RuntimeWatchdogSec") == ["30s"]
    sysctl = extra_file("usr/lib/sysctl.d/90-hannah-hardening.conf").read_text()
    for line in sysctl.splitlines():
        if line.strip() and not line.startswith("#"):
            assert re.fullmatch(r"[a-z0-9_.]+ = -?\d+", line), line
    assert "kernel.kptr_restrict = 2" in sysctl


def test_sudo_is_only_for_the_admin():
    lines = [l for l in extra_file("etc/sudoers.d/50-hannah-admin").read_text().splitlines() if l and not l.startswith("#")]
    assert lines == ["hannah-admin ALL=(ALL:ALL) NOPASSWD: ALL"]


def test_branding_says_not_safety_certified():
    assert "not safety certified" in ROBOT_SPEC["pretty_name"]
    assert 'PRETTY_NAME="${HANNAH_PRETTY_NAME}"' in COMMON_POSTINST and 'NAME="HANNAH OS"' in COMMON_POSTINST
    assert "HANNAH_SAFETY_NOTICE=\"Not safety certified." in ROBOT_POSTINST
    assert "NOT SAFETY CERTIFIED" in (EXTRA / "etc/motd").read_text()
    assert "not safety certified" in (EXTRA / "etc/issue").read_text()
    theme = parse_ini(EXTRA / "usr/share/plymouth/themes/hannah-robot/hannah-robot.plymouth")
    assert "Not safety certified" in values(theme, "two-step", "SubTitle")[0]
    assert values(parse_ini(EXTRA / "etc/plymouth/plymouthd.conf"), "Daemon", "Theme") == ["hannah-robot"]


# --- scripts, versions, build.sh -------------------------------------------

SCRIPTS = [
    ROBOT / "images/build.sh",
    ROBOT / "images/scripts/qemu-smoke.sh",
    SHARED / "build.sh",
    SHARED / "scripts/qemu-smoke.sh",
    COMMON / "mkosi.postinst.chroot",
    COMMON / "mkosi.finalize",
    HEADLESS / "postinst.chroot",
    ROBOT_EDITION / "postinst.chroot",
    EXTRA / "usr/bin/hannah-robot-os",
    EXTRA / "usr/sbin/hannah-firstboot",
    EXTRA / "usr/libexec/hannah/boot-ready",
    EXTRA / "usr/libexec/hannah/update-hook",
]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_scripts_parse_and_are_executable(script):
    assert os.access(script, os.X_OK), f"{script.name} must be executable"
    shebang = script.read_text().splitlines()[0]
    shell = "bash" if "bash" in shebang else "sh"
    assert shebang in {"#!/bin/sh", "#!/usr/bin/env bash"}
    assert subprocess.run([shell, "-n", str(script)]).returncode == 0
    if shutil.which("shellcheck"):
        result = subprocess.run(["shellcheck", "-S", "warning", "-x", "-s", shell, str(script)], capture_output=True, text=True,
                                cwd=script.parent)
        assert result.returncode == 0, result.stdout


def test_boot_check_markers_agree():
    boot_ready = (EXTRA / "usr/libexec/hannah/boot-ready").read_text()
    smoke = (ROBOT / "images/scripts/qemu-smoke.sh").read_text()
    for marker in ["HANNAH-BOOT-CHECK: PASS", "HANNAH-BOOT-CHECK: FAIL", "HANNAH-BOOT-CHECK: hannah-robot-os.target"]:
        assert marker in boot_ready and marker in smoke
    assert "HANNAH Robot OS READY" in smoke
    assert 'print("HANNAH Robot OS READY")' in (ROBOT / "src/hannah_robot_os/__main__.py").read_text()
    shared = (SHARED / "scripts/qemu-smoke.sh").read_text()
    for option in ["--pass-marker", "--fail-marker", "--require"]:
        assert option in shared


def test_pinned_versions_match_ci():
    versions = dict(re.findall(r"^([A-Z_]+)=(.*)$", (MKOSI / "VERSIONS").read_text(), re.M))
    assert re.fullmatch(r"v\d+(\.\d+)*", versions["MKOSI_VERSION"])
    assert versions["UBUNTU_RELEASE"] == versions["TOOLS_TREE_RELEASE"] == "resolute"
    assert versions["TOOLS_TREE_DISTRIBUTION"] == "ubuntu" and versions["ROS_DISTRO"] == "lyrical"
    workflow = (REPO / ".github/workflows/robot-os-image-ci.yml").read_text()
    pins = re.findall(r"uses: systemd/mkosi@(\S+)", workflow)
    assert pins and set(pins) == {versions["MKOSI_VERSION"]}, "every mkosi install in CI uses the pinned version"
    assert "qemu-smoke.sh" in workflow and "SHA256SUMS" in workflow
    assert "robot-os/images/mkosi" not in workflow, "the mkosi tree moved to hannah-os/images/mkosi"


def test_robot_os_has_no_mkosi_tree_of_its_own():
    assert not (ROBOT / "images/mkosi").exists(), "the robot edition's configuration lives in hannah-os/images/mkosi"


@pytest.fixture
def platform(tmp_path):
    """A stand-in for hannah-os/platform with every file the assembler requires (the real one may not be merged yet)."""
    root = tmp_path / "platform"
    for rel in ["hannah_os/__init__.py", "hannah_os/cli.py", "data/systemd/hannah-broker.service",
                "data/systemd/hannah-boot-check.service", "data/systemd/hannah-firstboot.service",
                "data/systemd-user/hannah-intelligence.service", "data/polkit/org.hannah.os.policy",
                "data/sysusers.d/hannah.conf", "data/tmpfiles.d/hannah-os.conf"]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(f"# test stand-in for {rel}\n")
    return root


def _dry_run(out, platform, *args):
    env = dict(os.environ, HANNAH_PLATFORM_DIR=str(platform))
    return subprocess.run(["bash", str(ROBOT / "images/build.sh"), *args, "--out", str(out), "--dry-run"],
                          capture_output=True, text=True, env=env)


def shared_board(prof):
    return "rpi" if prof["image"]["board"] == "rpi" else f"uefi-{prof['image']['arch']}"


@pytest.mark.parametrize("profile", [p["id"] for p in PROFILES])
def test_build_dry_run_assembles_each_profile(tmp_path, platform, profile):
    result = _dry_run(tmp_path / "o", platform, "--profile", profile, "--version", "1.2.3")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "no image built" in result.stdout
    prof = next(p for p in PROFILES if p["id"] == profile)
    board = shared_board(prof)
    assert f"--edition robot --board {board}" in result.stdout
    assert prof["ros2"] == "lyrical" and prof["base"] == "ubuntu-26.04"
    project = tmp_path / "o/project"
    generated = parse_ini(project / "mkosi.conf.d/00-build.conf")
    assert values(generated, "Distribution", "Architecture") == [prof["image"]["arch"]]
    assert values(generated, "Output", "ImageId") == ["hannah-os-robot"]
    if prof["image"]["kernel"] == "rt":
        kernel = "linux-image-realtime"
    elif board == "rpi":
        kernel = "linux-image-raspi"
    else:
        kernel = "linux-image-generic"
    assert values(generated, "Content", "Packages") == [kernel]
    for repart in (project / "mkosi.repart").glob("*.conf"):
        assert "@" not in repart.read_text(), "labels and sizes are filled in"
    assert "Label=hannah-os-robot_1.2.3" in (project / "mkosi.repart/10-root-a.conf").read_text()
    extra = project / "mkosi.extra"
    assert (extra / "usr/lib/systemd/system/hannah-robot-os.target").exists()
    assert (extra / "usr/lib/systemd/system/hannah-robot-firstboot.service").exists()
    assert "test stand-in" in (extra / "usr/lib/systemd/system/hannah-firstboot.service").read_text(), "the platform's unit"
    assert "hannah-robot-firstboot.service" in (extra / "usr/lib/systemd/system/hannah-hostname.service").read_text()
    assert (extra / "opt/hannah-robot-os/src/hannah_robot_os/__main__.py").exists()
    assert not list((extra / "opt/hannah-robot-os/src").rglob("__pycache__"))
    assert json.loads((extra / "etc/hannah-robot-os/config.json").read_text())["profile"] == profile
    info = (extra / "usr/lib/hannah/build-info").read_text()
    assert f"HANNAH_BOARD={board}" in info and "HANNAH_IMAGE_VERSION=1.2.3" in info and "HANNAH_EDITION=robot" in info
    assert not (extra / "usr/lib/sysupdate.d").exists(), "no update source unless asked for"
    sources = (project / "mkosi.sandbox/etc/apt/sources.list.d/ros2.sources").read_text()
    assert "URIs: http://packages.ros.org/ros2/ubuntu" in sources and "Suites: resolute" in sources
    assert json.loads((extra / "etc/hannah/edition.json").read_text())["edition"] == "robot"


def test_build_rt_flag_and_update_source(tmp_path, platform):
    pubring = tmp_path / "pubring.gpg"
    pubring.write_bytes(b"test key")
    result = _dry_run(tmp_path / "o", platform, "--profile", "robotos-dev-x86_64", "--rt",
                      "--update-url", "https://updates.example.com/robot-os/", "--update-pubring", str(pubring))
    assert result.returncode == 0, result.stdout + result.stderr
    project = tmp_path / "o/project"
    assert "Packages=\n        linux-image-realtime\n" in (project / "mkosi.conf.d/00-build.conf").read_text()
    root = (project / "mkosi.extra/usr/lib/sysupdate.d/10-root.transfer").read_text()
    assert "Path=https://updates.example.com/robot-os/" in root and "hannah-os-robot_@v.root-x86-64.raw.xz" in root
    assert (project / "mkosi.extra/usr/lib/systemd/import-pubring.gpg").read_bytes() == b"test key"


def test_build_refuses_unsigned_update_source_and_unknown_profile(tmp_path, platform):
    no_ring = _dry_run(tmp_path / "a", platform, "--profile", "robotos-dev-x86_64", "--update-url", "https://x.example/")
    assert no_ring.returncode == 2 and "--update-pubring" in no_ring.stderr
    plain = _dry_run(tmp_path / "b", platform, "--profile", "robotos-dev-x86_64", "--update-url", "http://x.example/", "--update-pubring", __file__)
    assert plain.returncode == 2 and "https://" in plain.stderr
    assert _dry_run(tmp_path / "c", platform, "--profile", "no-such-profile").returncode == 3
    rpi_rt = _dry_run(tmp_path / "d", platform, "--profile", "robotos-rpi5-arm64", "--rt")
    assert rpi_rt.returncode == 2 and "real-time kernel" in rpi_rt.stderr


def test_build_needs_the_platform_package(tmp_path, platform):
    (platform / "data/systemd/hannah-broker.service").unlink()
    (platform / "hannah_os/cli.py").unlink()
    result = _dry_run(tmp_path / "o", platform, "--profile", "robotos-dev-x86_64")
    assert result.returncode == 2
    assert "data/systemd/hannah-broker.service" in result.stderr and "hannah_os/cli.py" in result.stderr


def test_validate_manifests_passes():
    result = subprocess.run(["python3", str(ROBOT / "tools/validate_manifests.py")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
