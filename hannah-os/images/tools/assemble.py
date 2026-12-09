#!/usr/bin/env python3
"""Assemble the mkosi project for one HANNAH OS edition on one board.

hannah-os/images/build.sh calls this, then runs mkosi on the result. It works
on any system (macOS included) and builds nothing itself:

    assemble.py --edition robot --board uefi-x86-64 --version 0.1.0 --project DIR --output DIR [...]

The project is: mkosi/common (every edition, byte for byte) + the edition's
layers in order (each layer's mkosi.conf becomes mkosi.conf.d/30-NN-*.conf,
its mkosi.extra is merged, its postinst.chroot runs after the common one) +
the board (mkosi.conf.d, mkosi.repart, mkosi.skeleton, postinst.chroot) + the
HANNAH OS platform package and units + the edition's components + a
generated mkosi.conf.d/00-build.conf.

No file may come from two places: a layer can't overwrite a common file, and
the assembler stops with a list of every collision. Platform files that are
missing stop the assembly with a list of every missing file.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shlex
import shutil
import sys
import tarfile
import uuid
from pathlib import Path

IMAGES = Path(__file__).resolve().parents[1]
REPO = IMAGES.parents[1]
MKOSI = IMAGES / "mkosi"
EDITIONS_FILE = IMAGES / "editions.json"
SKIP_DIRS = {"__pycache__", ".pytest_cache", "tests"}
SKIP_SUFFIXES = (".pyc", ".pyo")

# hannah-os/platform files every image installs: source (relative to the
# platform directory) -> path in the image. They must all exist.
PLATFORM_FILES = {
    "hannah_os/__init__.py": "usr/lib/hannah-os/python/hannah_os/__init__.py",
    "hannah_os/cli.py": "usr/lib/hannah-os/python/hannah_os/cli.py",
    "data/systemd/hannah-broker.service": "usr/lib/systemd/system/hannah-broker.service",
    "data/systemd/hannah-boot-check.service": "usr/lib/systemd/system/hannah-boot-check.service",
    "data/systemd/hannah-firstboot.service": "usr/lib/systemd/system/hannah-firstboot.service",
    "data/systemd-user/hannah-intelligence.service": "usr/lib/systemd/user/hannah-intelligence.service",
    "data/polkit/org.hannah.os.policy": "usr/share/polkit-1/actions/org.hannah.os.policy",
    "data/sysusers.d/hannah.conf": "usr/lib/sysusers.d/hannah.conf",
    "data/tmpfiles.d/hannah-os.conf": "usr/lib/tmpfiles.d/hannah-os.conf",
}
# Every other file in these platform directories is installed too.
PLATFORM_DIRS = {
    "hannah_os": "usr/lib/hannah-os/python/hannah_os",
    "data/systemd": "usr/lib/systemd/system",
    "data/systemd-user": "usr/lib/systemd/user",
    "data/polkit": "usr/share/polkit-1/actions",
    "data/sysusers.d": "usr/lib/sysusers.d",
    "data/tmpfiles.d": "usr/lib/tmpfiles.d",
}
# Desktop integration from the platform, installed only on editions with a
# desktop (not headless): GNOME Shell search providers and D-Bus session
# services. Either directory may be absent; then nothing is installed from it.
DESKTOP_PLATFORM_DIRS = {
    "data/gnome-shell/search-providers": "usr/share/gnome-shell/search-providers",
    "data/dbus-1/services": "usr/share/dbus-1/services",
}
# Robot OS's first-boot unit is renamed: the platform owns hannah-firstboot.service.
ROBOT_UNIT_RENAMES = {"hannah-firstboot.service": "hannah-robot-firstboot.service"}


class AssemblyError(Exception):
    pass


def load_editions(path: Path = EDITIONS_FILE) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def read_versions(path: Path = MKOSI / "VERSIONS") -> dict:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


def edition_by_id(editions: dict, edition_id: str) -> dict:
    for edition in editions["editions"]:
        if edition["id"] == edition_id:
            return edition
    raise AssemblyError(f"unknown edition {edition_id!r}; editions: {', '.join(e['id'] for e in editions['editions'])}")


def source_files(root: Path):
    """Every file under root, sorted, without caches, compiled files or tests."""
    for folder, names, files in os.walk(root):
        names[:] = sorted(n for n in names if n not in SKIP_DIRS and not n.endswith(".egg-info"))
        for name in sorted(files):
            if not name.endswith(SKIP_SUFFIXES):
                path = Path(folder) / name
                yield path, path.relative_to(root).as_posix()


class Project:
    """The mkosi project being written, with the origin of every image file."""

    def __init__(self, path: Path):
        self.path = path
        self.extra = path / "mkosi.extra"
        self.origins: dict[str, str] = {}
        self.collisions: list[str] = []

    def add_file(self, dest: str, origin: str, src: Path | None = None, data: bytes | None = None, mode: int | None = None):
        dest = dest.lstrip("/")
        if dest in self.origins:
            self.collisions.append(f"/{dest}: from {self.origins[dest]} and {origin}")
            return
        self.origins[dest] = origin
        target = self.extra / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        if src is not None:
            shutil.copy2(src, target)
        else:
            target.write_bytes(data or b"")
        if mode is not None:
            target.chmod(mode)

    def add_tree(self, root: Path, dest: str, origin: str):
        for path, rel in source_files(root):
            self.add_file(f"{dest.strip('/')}/{rel}" if dest.strip("/") else rel, origin, src=path)


def substitute(text: str, values: dict) -> str:
    for key, value in values.items():
        text = text.replace(f"@{key}@", value)
    return text


# --- the desktop app .deb -----------------------------------------------------

def _ar_members(data: bytes):
    if not data.startswith(b"!<arch>\n"):
        raise AssemblyError("not a .deb (ar archive) file")
    pos = 8
    while pos + 60 <= len(data):
        header = data[pos:pos + 60]
        name = header[:16].decode("ascii", "replace").strip().rstrip("/")
        size = int(header[48:58].decode("ascii").strip())
        start = pos + 60
        yield name, data[start:start + size]
        pos = start + size + (size % 2)


def _open_tar(name: str, blob: bytes) -> tarfile.TarFile:
    if name.endswith(".zst"):
        raise AssemblyError(f"{name} is zstd-compressed, which this Python can't read; repack the .deb with xz or gzip")
    return tarfile.open(fileobj=io.BytesIO(blob), mode="r:*")


def read_deb(path: Path) -> dict:
    """Package name, version, architecture and the .desktop launcher of a .deb, without dpkg."""
    members = dict(_ar_members(path.read_bytes()))
    control_name = next((n for n in members if n.startswith("control.tar")), None)
    data_name = next((n for n in members if n.startswith("data.tar")), None)
    if not control_name or not data_name:
        raise AssemblyError(f"{path.name}: no control or data archive inside")
    fields = {}
    with _open_tar(control_name, members[control_name]) as tar:
        member = next((m for m in tar.getmembers() if m.name.lstrip("./") == "control"), None)
        if member is None:
            raise AssemblyError(f"{path.name}: no control file")
        for line in tar.extractfile(member).read().decode("utf-8").splitlines():
            if line and not line[0].isspace() and ":" in line:
                key, _, value = line.partition(":")
                fields[key.strip()] = value.strip()
    desktop = []
    with _open_tar(data_name, members[data_name]) as tar:
        for member in tar.getmembers():
            name = member.name.lstrip("./")
            if member.isfile() and name.startswith("usr/share/applications/") and name.endswith(".desktop"):
                text = tar.extractfile(member).read().decode("utf-8", "replace")
                exec_line = next((l[5:] for l in text.splitlines() if l.startswith("Exec=")), "")
                desktop.append({"id": name.rsplit("/", 1)[1], "exec": shlex.split(exec_line)[0] if exec_line.strip() else ""})
    for key in ("Package", "Version", "Architecture"):
        if not fields.get(key):
            raise AssemblyError(f"{path.name}: control file has no {key}")
    if not desktop or not desktop[0]["exec"]:
        raise AssemblyError(f"{path.name}: no usr/share/applications/*.desktop launcher with an Exec= line")
    return {"package": fields["Package"], "version": fields["Version"], "architecture": fields["Architecture"],
            "desktop_id": desktop[0]["id"], "exec": desktop[0]["exec"]}


# --- components ---------------------------------------------------------------

def add_platform(project: Project, platform_dir: Path, desktop: bool = False):
    missing = [rel for rel in PLATFORM_FILES if not (platform_dir / rel).is_file()]
    if missing:
        raise AssemblyError(
            f"the hannah-os platform package at {platform_dir} is missing files every image needs:\n"
            + "\n".join(f"  {rel}" for rel in missing))
    dirs = {**PLATFORM_DIRS, **(DESKTOP_PLATFORM_DIRS if desktop else {})}
    for rel_dir, dest in dirs.items():
        if (platform_dir / rel_dir).is_dir():
            project.add_tree(platform_dir / rel_dir, dest, "platform")


def add_robot_os(project: Project, robot_profile: str):
    robot = REPO / "robot-os"
    project.add_tree(robot / "src", "opt/hannah-robot-os/src", "component:robot-os")
    for name in ("README.md", "pyproject.toml"):
        project.add_file(f"opt/hannah-robot-os/{name}", "component:robot-os", src=robot / name)
    # Start scripts the units run (hannah-ros2-runtime.service: scripts/start-ros2.sh).
    for path, rel in source_files(robot / "scripts"):
        project.add_file(f"opt/hannah-robot-os/scripts/{rel}", "component:robot-os", src=path, mode=0o755)
    for unit in sorted((robot / "systemd").iterdir()):
        text = unit.read_text(encoding="utf-8")
        for old, new in ROBOT_UNIT_RENAMES.items():
            text = text.replace(old, new)
        name = ROBOT_UNIT_RENAMES.get(unit.name, unit.name)
        project.add_file(f"usr/lib/systemd/system/{name}", "component:robot-os", data=text.encode("utf-8"))
    config = json.loads((robot / "config/default-config.json").read_text(encoding="utf-8"))
    config["profile"] = robot_profile
    project.add_file("etc/hannah-robot-os/config.json", "component:robot-os", data=(json.dumps(config, indent=2) + "\n").encode())


ROBOT_RUNTIME_UNIT = """# HANNAH robot runtime on HANNAH Robot OS: connects the robot to HANNAH and
# carries out missions a person approved there (robotics/runtime). Built from
# robotics/deploy/hannah-robot.service for the image; written by assemble.py.
#
# Idle until the robot is enrolled: `hannah-robot-enroll` (as the
# hannah-robot user) writes /etc/hannah-robot/profile.json. A restart never
# resumes a mission: the runtime starts with the robot holding.
[Unit]
Description=HANNAH robot runtime (approved missions from HANNAH)
After=network-online.target hannah-safety-gateway.service hannah-motor-controller.service
Wants=network-online.target
ConditionPathExists=/etc/hannah-robot/profile.json

[Service]
Type=simple
User=hannah-robot
Group=hannah-robot
Environment=PYTHONUNBUFFERED=1
ExecStartPre=/usr/libexec/hannah/start-robot-runtime doctor --profile /etc/hannah-robot/profile.json --state-dir /var/lib/hannah-robot/state
ExecStart=/usr/libexec/hannah/start-robot-runtime run --profile /etc/hannah-robot/profile.json --state-dir /var/lib/hannah-robot/state
KillSignal=SIGTERM
TimeoutStopSec=15
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ProtectKernelTunables=true
ProtectControlGroups=true
RestrictSUIDSGID=true
ReadOnlyPaths=/etc/hannah-robot /opt/hannah-robot
ReadWritePaths=/var/lib/hannah-robot
StateDirectory=hannah-robot

[Install]
WantedBy=hannah-robot-os.target
"""

ROBOT_RUNTIME_START = """#!/bin/sh
# Start the HANNAH robot runtime (robotics/runtime), with ROS 2 Lyrical's
# environment when ROS 2 is installed, so its ROS 2 adapter can use rclpy.
# Arguments go to `python3 -m hannah_robot` (run, doctor, enroll).
set -eu
if [ -f /opt/ros/lyrical/setup.sh ]; then
    # ROS's setup script reads unset variables; relax -u while it runs.
    set +u
    # shellcheck disable=SC1091
    . /opt/ros/lyrical/setup.sh
    set -u
fi
PYTHONPATH="/opt/hannah-robot${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec python3 -m hannah_robot "$@"
"""


def add_robot_runtime(project: Project):
    project.add_tree(REPO / "robotics/runtime/hannah_robot", "opt/hannah-robot/hannah_robot", "component:robot-runtime")
    project.add_file("usr/lib/systemd/system/hannah-robot.service", "component:robot-runtime", data=ROBOT_RUNTIME_UNIT.encode())
    project.add_file("usr/libexec/hannah/start-robot-runtime", "component:robot-runtime", data=ROBOT_RUNTIME_START.encode(), mode=0o755)


def add_hannah_edge(project: Project):
    project.add_tree(REPO / "hannah-os/runtime/hannah_edge", "opt/hannah-edge/hannah_edge", "component:hannah-edge")
    project.add_file("usr/lib/systemd/system/hannah-edge.service", "component:hannah-edge",
                     src=IMAGES / "systemd/hannah-edge.service")


def add_sdk(project: Project):
    project.add_tree(REPO / "hannah-os/runtime/hannah_edge", "opt/hannah-sdk/python/hannah_edge", "component:hannah-sdk")
    project.add_tree(REPO / "robotics/runtime/hannah_robot", "opt/hannah-sdk/python/hannah_robot", "component:hannah-sdk")
    project.add_tree(REPO / "hannah-os/sdk", "opt/hannah-sdk/sdk", "component:hannah-sdk")


def add_desktop_app(project: Project, deb: Path, deb_arch: str) -> dict:
    info = read_deb(deb)
    if info["architecture"] not in {deb_arch, "all"}:
        raise AssemblyError(f"{deb.name} is for {info['architecture']}, the board needs {deb_arch}")
    packages = project.path / "mkosi.packages"
    packages.mkdir(parents=True, exist_ok=True)
    shutil.copy2(deb, packages / deb.name)
    env = f"# Written by build.sh from {deb.name}.\nHANNAH_APP_PACKAGE={shlex.quote(info['package'])}\nHANNAH_APP_EXEC={shlex.quote(info['exec'])}\nHANNAH_APP_DESKTOP_ID={shlex.quote(info['desktop_id'])}\n"
    project.add_file("usr/lib/hannah/desktop-app.env", "generated", data=env.encode())
    dconf = ("# Written by build.sh from the HANNAH app's .deb: the dock favorites.\n"
             "[org/gnome/shell]\n"
             f"favorite-apps=['{info['desktop_id']}', 'hannah-system.desktop', 'org.gnome.Nautilus.desktop', "
             "'org.gnome.Ptyxis.desktop', 'org.gnome.Software.desktop', 'org.gnome.Settings.desktop']\n")
    project.add_file("etc/dconf/db/local.d/51-hannah-app", "generated", data=dconf.encode())
    return info


def add_branding(project: Project):
    icon = REPO / "client/public/icon.svg"
    if not icon.is_file():
        raise AssemblyError(f"missing the HANNAH logo {icon}")
    project.add_file("usr/share/icons/hicolor/scalable/apps/hannah.svg", "branding", src=icon)
    project.add_file("usr/share/pixmaps/hannah.svg", "branding", src=icon)


# --- the whole project ----------------------------------------------------------

def assemble(*, edition_id: str, board_id: str, version: str, project_dir: Path, output_dir: Path,
             platform_dir: Path, desktop_app_deb: Path | None = None, rt: bool = False, splash: bool = False,
             image_check: bool = False, secure_boot_key: Path | None = None, secure_boot_cert: Path | None = None,
             update_url: str | None = None, update_pubring: Path | None = None, ros_keyring: Path | None = None,
             robot_profile: str | None = None, dry_run: bool = False, git_commit: str = "unknown",
             editions: dict | None = None, versions: dict | None = None) -> dict:
    editions = editions or load_editions()
    versions = versions or read_versions()
    edition = edition_by_id(editions, edition_id)
    boards = editions["boards"]
    if board_id not in boards:
        raise AssemblyError(f"unknown board {board_id!r}; boards: {', '.join(boards)}")
    if board_id not in edition["boards"]:
        raise AssemblyError(f"the {edition_id} edition is not made for the {board_id} board (boards: {', '.join(edition['boards'])})")
    board = boards[board_id]
    if "desktop-app-deb" in edition["requires"]:
        if desktop_app_deb is None:
            raise AssemblyError(f"the {edition_id} edition needs --desktop-app-deb PATH (the HANNAH app's .deb from client/electron-builder.yml)")
        if not desktop_app_deb.is_file():
            raise AssemblyError(f"--desktop-app-deb {desktop_app_deb} does not exist")
    if rt and not (edition["rt"] and board["rt_kernel_package"]):
        raise AssemblyError(f"a real-time kernel is offered for the robot edition on UEFI boards only, not {edition_id} on {board_id}")
    if (secure_boot_key is None) != (secure_boot_cert is None):
        raise AssemblyError("Secure Boot signing needs both --secure-boot-key and --secure-boot-cert")
    if secure_boot_key is not None:
        if board["firmware"] != "uefi":
            raise AssemblyError(f"Secure Boot signing is for UEFI boards; {board_id} has no UEFI")
        for path in (secure_boot_key, secure_boot_cert):
            if not path.is_file():
                raise AssemblyError(f"{path} does not exist")
            try:
                path.resolve().relative_to(REPO)
            except ValueError:
                pass
            else:
                raise AssemblyError(f"{path} is inside the repository: keep signing keys out of it")
    if update_url:
        if not update_url.startswith("https://"):
            raise AssemblyError("--update-url must be https://")
        if update_pubring is None or not update_pubring.is_file():
            raise AssemblyError("--update-url needs --update-pubring FILE (the GPG key updates are signed with)")
        if board["firmware"] != "uefi":
            raise AssemblyError("signed A/B updates are implemented for the UEFI boards only")
    if edition["ros"] and ros_keyring is None and not dry_run:
        raise AssemblyError("this edition installs ROS 2: build.sh must fetch and verify the ROS archive key first")
    profile = robot_profile or edition.get("robot_profiles", {}).get(board_id)

    image_id = f"hannah-os-{edition_id}"
    if project_dir.exists():
        shutil.rmtree(project_dir)
    project_dir.mkdir(parents=True)
    project = Project(project_dir)

    # 1. Common core.
    common = MKOSI / "common"
    for name in ("mkosi.conf", "mkosi.postinst.chroot", "mkosi.finalize"):
        shutil.copy2(common / name, project_dir / name)
    project.add_tree(common / "mkosi.extra", "", "common")

    # 2. Edition layers, in order, then 3. the board.
    confd = project_dir / "mkosi.conf.d"
    confd.mkdir()
    postinsts = []
    for number, layer in enumerate(edition["layers"], 1):
        layer_dir = MKOSI / layer
        if not layer_dir.is_dir():
            raise AssemblyError(f"layer {layer} does not exist")
        slug = layer.replace("/", "-")
        if (layer_dir / "mkosi.conf").is_file():
            shutil.copy2(layer_dir / "mkosi.conf", confd / f"30-{number:02d}-{slug}.conf")
        if (layer_dir / "mkosi.extra").is_dir():
            project.add_tree(layer_dir / "mkosi.extra", "", f"layer:{layer}")
        if (layer_dir / "postinst.chroot").is_file():
            postinsts.append((f"{number:02d}-{slug}", layer_dir / "postinst.chroot"))
    board_dir = MKOSI / "boards" / board_id
    for conf in sorted((board_dir / "mkosi.conf.d").glob("*.conf")):
        shutil.copy2(conf, confd / conf.name)
    # A board may need a larger root: the x86-64 robot packages outgrew 6G (5.96 GB installed); the Pi keeps 6G for 16 GB cards.
    root_size = edition.get("root_size_by_board", {}).get(board_id, edition["root_size"])
    sizes = {"IMAGE_ID": image_id, "IMAGE_VERSION": version, "ROOT_SIZE": root_size, "VAR_SIZE": edition["var_size"]}
    (project_dir / "mkosi.repart").mkdir()
    for conf in sorted((board_dir / "mkosi.repart").glob("*.conf")):
        (project_dir / "mkosi.repart" / conf.name).write_text(substitute(conf.read_text(encoding="utf-8"), sizes), encoding="utf-8")
    # The skeleton is laid down before any package installs: the common one, then the board's on top.
    for skeleton in (common / "mkosi.skeleton", board_dir / "mkosi.skeleton"):
        if skeleton.is_dir():
            shutil.copytree(skeleton, project_dir / "mkosi.skeleton", dirs_exist_ok=True)
    if (board_dir / "postinst.chroot").is_file():
        postinsts.append((f"90-board-{board_id}", board_dir / "postinst.chroot"))
    for name, path in postinsts:
        project.add_file(f"usr/lib/hannah/image-build/{name}.postinst", f"postinst:{name}", src=path, mode=0o755)

    # 4. Platform, components, branding.
    add_platform(project, platform_dir, desktop=not edition["headless"])
    add_branding(project)
    app = None
    for component in edition["components"]:
        if component == "robot-os":
            if not profile:
                raise AssemblyError("the robot edition needs a Robot OS profile id")
            add_robot_os(project, profile)
        elif component == "robot-runtime":
            add_robot_runtime(project)
        elif component == "hannah-edge":
            add_hannah_edge(project)
        elif component == "hannah-sdk":
            add_sdk(project)
        elif component == "desktop-app":
            app = add_desktop_app(project, desktop_app_deb, board["deb_arch"])
        else:
            raise AssemblyError(f"unknown component {component!r}")

    # 5. Generated files.
    edition_json = {"edition": edition_id, "name": f"HANNAH OS {edition['name']}", "version": version, "image_based": True,
                    "base": editions["base"]["id"], "board": board_id, "arch": board["arch"], "image_id": image_id}
    project.add_file("etc/hannah/edition.json", "generated", data=(json.dumps(edition_json, indent=2) + "\n").encode())
    kernel_key = board["rt_kernel_package"] if rt else board["kernel_package"]
    kernel_package = versions[kernel_key]
    kernel_kind = "rt" if rt else "standard"
    cmdline_extra = []
    if splash:
        cmdline_extra.append("splash")
    if image_check:
        cmdline_extra.append("hannah.image_check=1")
    build_info = {
        "HANNAH_EDITION": edition_id, "HANNAH_EDITION_NAME": f"HANNAH OS {edition['name']}",
        "HANNAH_PRETTY_NAME": edition["pretty_name"].format(version=version), "HANNAH_BOARD": board_id,
        "HANNAH_ARCH": board["arch"], "HANNAH_KERNEL": kernel_kind, "HANNAH_IMAGE_ID": image_id,
        "HANNAH_IMAGE_VERSION": version, "HANNAH_GIT_COMMIT": git_commit,
        "HANNAH_HEADLESS": "yes" if edition["headless"] else "no", "HANNAH_ETC_OVERLAY": "yes" if edition["etc_overlay"] else "no",
        "HANNAH_SSH": edition["ssh"], "HANNAH_DEFAULT_TARGET": edition["default_target"],
        "HANNAH_EXTRA_CMDLINE": " ".join(cmdline_extra),
    }
    if profile and "robot-os" in edition["components"]:
        build_info["HANNAH_PROFILE"] = profile
    text = "# Written by hannah-os/images/build.sh. Sourced by the image build scripts.\n"
    text += "".join(f"{key}={shlex.quote(value)}\n" for key, value in build_info.items())
    project.add_file("usr/lib/hannah/build-info", "generated", data=text.encode())

    if update_url:
        for transfer in sorted((MKOSI / "sysupdate").glob("*.transfer.in")):
            body = substitute(transfer.read_text(encoding="utf-8"), {"UPDATE_URL": update_url, "ARCH": board["arch"], "IMAGE_ID": image_id})
            project.add_file(f"usr/lib/sysupdate.d/{transfer.name[:-3]}", "generated", data=body.encode())
        project.add_file("usr/lib/systemd/import-pubring.gpg", "generated", src=update_pubring)

    ros = None
    if edition["ros"]:
        sandbox = project_dir / "mkosi.sandbox"
        keyring = "/usr/share/keyrings/ros-archive-keyring.gpg"
        sources = (f"# packages.ros.org, ROS 2 {versions['ROS_DISTRO']}: the source the ros2-apt-source package sets up.\n"
                   f"# Used only while the image is built (mkosi sandbox tree).\n"
                   f"Types: deb\nURIs: {versions['ROS_APT_URL']}\nSuites: {versions['UBUNTU_RELEASE']}\nComponents: main\n"
                   f"Architectures: {board['deb_arch']}\nSigned-By: {keyring}\n")
        (sandbox / "etc/apt/sources.list.d").mkdir(parents=True)
        (sandbox / "etc/apt/sources.list.d/ros2.sources").write_text(sources, encoding="utf-8")
        if ros_keyring is not None:
            (sandbox / keyring.lstrip("/")).parent.mkdir(parents=True)
            shutil.copy2(ros_keyring, sandbox / keyring.lstrip("/"))
        ros = {"distro": versions["ROS_DISTRO"], "keyring": "verified" if ros_keyring else "not fetched (dry run)"}

    seed = uuid.uuid5(uuid.NAMESPACE_URL, f"hannah-os/{edition_id}/{board_id}/{version}")
    lines = [f"# Generated by build.sh for {edition_id} on {board_id}. Do not edit.", "[Distribution]", f"Architecture={board['arch']}"]
    if versions.get("UBUNTU_SNAPSHOT"):
        archive = "ubuntu" if board["deb_arch"] == "amd64" else "ubuntu-ports"
        lines.append(f"Mirror=https://snapshot.ubuntu.com/{archive}/{versions['UBUNTU_SNAPSHOT']}/")
    lines += ["", "[Output]", f"ImageId={image_id}", f"ImageVersion={version}", f"OutputDirectory={output_dir}", f"Seed={seed}",
              "", "[Content]", "Packages=", f"        {kernel_package}"] + ([f"        {app['package']}"] if app else [])
    if board["firmware"] == "uefi":
        lines.append("KernelCommandLine=" + " ".join([board["console"], *cmdline_extra]))
    if secure_boot_key is not None:
        lines += ["", "[Validation]", "SecureBoot=yes", f"SecureBootKey={secure_boot_key.resolve()}",
                  f"SecureBootCertificate={secure_boot_cert.resolve()}"]
    (confd / "00-build.conf").write_text("\n".join(lines) + "\n", encoding="utf-8")

    if project.collisions:
        raise AssemblyError("files that come from two places (an edition may not overwrite another layer's file):\n"
                            + "\n".join(f"  {c}" for c in project.collisions))
    return {"edition": edition_id, "board": board_id, "arch": board["arch"], "version": version, "image_id": image_id,
            "kernel_package": kernel_package, "project": str(project_dir), "ros": ros, "desktop_app": app,
            "secure_boot": secure_boot_key is not None, "files": dict(sorted(project.origins.items()))}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--edition", required=True)
    p.add_argument("--board", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--project", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--platform-dir", required=True, type=Path)
    p.add_argument("--desktop-app-deb", type=Path)
    p.add_argument("--rt", action="store_true")
    p.add_argument("--splash", action="store_true")
    p.add_argument("--image-check", action="store_true")
    p.add_argument("--secure-boot-key", type=Path)
    p.add_argument("--secure-boot-cert", type=Path)
    p.add_argument("--update-url")
    p.add_argument("--update-pubring", type=Path)
    p.add_argument("--ros-keyring", type=Path)
    p.add_argument("--robot-profile")
    p.add_argument("--git-commit", default="unknown")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--summary", type=Path, help="write the assembly summary (JSON) here")
    a = p.parse_args(argv)
    try:
        summary = assemble(edition_id=a.edition, board_id=a.board, version=a.version, project_dir=a.project, output_dir=a.output,
                           platform_dir=a.platform_dir, desktop_app_deb=a.desktop_app_deb, rt=a.rt, splash=a.splash,
                           image_check=a.image_check, secure_boot_key=a.secure_boot_key, secure_boot_cert=a.secure_boot_cert,
                           update_url=a.update_url, update_pubring=a.update_pubring, ros_keyring=a.ros_keyring,
                           robot_profile=a.robot_profile, dry_run=a.dry_run, git_commit=a.git_commit)
    except AssemblyError as error:
        print(f"assemble: {error}", file=sys.stderr)
        return 2
    if a.summary:
        a.summary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Edition:  {summary['edition']}   Board: {summary['board']}   Arch: {summary['arch']}   Version: {summary['version']}")
    print(f"Kernel:   {summary['kernel_package']}   Secure Boot signing: {'yes' if summary['secure_boot'] else 'no (unsigned)'}")
    if summary["ros"]:
        print(f"ROS 2:    {summary['ros']['distro']} from packages.ros.org, key {summary['ros']['keyring']}")
    if summary["desktop_app"]:
        print(f"App:      {summary['desktop_app']['package']} {summary['desktop_app']['version']}")
    print(f"Files:    {len(summary['files'])} in mkosi.extra")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
