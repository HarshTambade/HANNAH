"""Static checks of the HANNAH OS image inputs and build.sh --dry-run for every edition and board.

These run anywhere, macOS included. They build and boot nothing: images are
built only by .github/workflows/hannah-os-images.yml on Linux runners. The
hannah-os platform package may not be merged yet, so the assembly is tested
against a stand-in platform tree with every file the assembler requires.

    python3 -m pytest hannah-os/images/tests
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

IMAGES = Path(__file__).resolve().parents[1]
REPO = IMAGES.parents[1]
MKOSI = IMAGES / "mkosi"
EDITIONS = json.loads((IMAGES / "editions.json").read_text())
EDITION_IDS = [e["id"] for e in EDITIONS["editions"]]
COMBOS = [(e["id"], b) for e in EDITIONS["editions"] for b in e["boards"]]
VERSIONS = dict(re.findall(r"^([A-Z_]+)=(.*)$", (MKOSI / "VERSIONS").read_text(), re.M))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, IMAGES / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


assemble = _load("assemble")
hwcheck = _load("hwcheck")


def edition(edition_id):
    return next(e for e in EDITIONS["editions"] if e["id"] == edition_id)


def parse_ini(path: Path) -> list[tuple[str, str, str]]:
    """(section, key, value) for every setting of an mkosi, repart or systemd file; indented lines continue a value."""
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


def packages_of(path: Path) -> list[str]:
    return " ".join(values(parse_ini(path), "Content", "Packages")).split()


def edition_packages(edition_id: str, board: str = "uefi-x86-64") -> list[str]:
    found = packages_of(MKOSI / "common/mkosi.conf")
    for layer in edition(edition_id)["layers"]:
        if (MKOSI / layer / "mkosi.conf").exists():
            found += packages_of(MKOSI / layer / "mkosi.conf")
    for conf in sorted((MKOSI / "boards" / board / "mkosi.conf.d").glob("*.conf")):
        found += packages_of(conf)
    return found


# --- fixtures ----------------------------------------------------------------

PLATFORM_FILES = list(assemble.PLATFORM_FILES)


@pytest.fixture
def platform(tmp_path):
    root = tmp_path / "platform"
    for rel in PLATFORM_FILES:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        body = "[Unit]\nDescription=stand-in\n\n[Service]\nType=simple\nExecStart=/usr/bin/hannah-os serve\n\n[Install]\nWantedBy=multi-user.target\n" \
            if rel.endswith(".service") else f"# test stand-in for {rel}\n"
        (root / rel).write_text(body)
    return root


def _ar(members: list[tuple[str, bytes]]) -> bytes:
    out = b"!<arch>\n"
    for name, data in members:
        header = f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(data):<10}`\n".encode()
        out += header + data + (b"\n" if len(data) % 2 else b"")
    return out


def _tar(files: dict[str, bytes], mode: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def make_deb(path: Path, arch: str = "amd64", package: str = "hannah-desktop") -> Path:
    control = f"Package: {package}\nVersion: 1.8.0\nArchitecture: {arch}\nMaintainer: test\nDescription: test app\n".encode()
    desktop = b"[Desktop Entry]\nName=HANNAH\nExec=/opt/HANNAH/hannah-desktop %U\nType=Application\n"
    path.write_bytes(_ar([("debian-binary", b"2.0\n"),
                          ("control.tar.gz", _tar({"./control": control}, "w:gz")),
                          ("data.tar.xz", _tar({"./usr/share/applications/hannah-desktop.desktop": desktop,
                                                "./opt/HANNAH/hannah-desktop": b"\x7fELF"}, "w:xz"))]))
    return path


def dry_run(out: Path, platform: Path, *args: str):
    return subprocess.run(["bash", str(IMAGES / "build.sh"), *args, "--out", str(out), "--platform-dir", str(platform), "--dry-run"],
                          capture_output=True, text=True)


def build_args(edition_id: str, board: str, tmp_path: Path) -> list[str]:
    args = ["--edition", edition_id, "--board", board, "--version", "1.2.3"]
    if "desktop-app-deb" in edition(edition_id)["requires"]:
        arch = EDITIONS["boards"][board]["deb_arch"]
        args += ["--desktop-app-deb", str(make_deb(tmp_path / f"hannah-desktop_{arch}.deb", arch))]
    return args


def assembled(tmp_path, platform, edition_id, board="uefi-x86-64", **kw):
    deb = None
    if "desktop-app-deb" in edition(edition_id)["requires"]:
        deb = make_deb(tmp_path / "app.deb", EDITIONS["boards"][board]["deb_arch"])
    return assemble.assemble(edition_id=edition_id, board_id=board, version="1.2.3", project_dir=tmp_path / "project",
                             output_dir=tmp_path / "output", platform_dir=platform, desktop_app_deb=deb, dry_run=True, **kw)


# --- every edition on every board ---------------------------------------------

@pytest.mark.parametrize("edition_id,board", COMBOS)
def test_every_edition_assembles_in_dry_run_on_each_board(tmp_path, platform, edition_id, board):
    result = dry_run(tmp_path / "o", platform, *build_args(edition_id, board, tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Dry run: project assembled, no image built." in result.stdout
    project = tmp_path / "o/project"
    spec, board_spec = edition(edition_id), EDITIONS["boards"][board]
    generated = parse_ini(project / "mkosi.conf.d/00-build.conf")
    assert values(generated, "Distribution", "Architecture") == [board_spec["arch"]]
    assert values(generated, "Output", "ImageId") == [f"hannah-os-{edition_id}"]
    assert values(generated, "Content", "Packages")[0].split()[0] == VERSIONS[board_spec["kernel_package"]]
    confs = sorted(p.name for p in (project / "mkosi.conf.d").glob("*.conf"))
    assert confs[0] == "00-build.conf" and confs[-1] == "50-board.conf"
    for conf in [project / "mkosi.conf", *(project / "mkosi.conf.d").glob("*.conf"), *(project / "mkosi.repart").glob("*.conf")]:
        parse_ini(conf)
    for repart in (project / "mkosi.repart").glob("*.conf"):
        assert "@" not in repart.read_text(), "labels and sizes are filled in"
    root_a = parse_ini(project / "mkosi.repart/10-root-a.conf")
    assert values(root_a, "Partition", "Label") == [f"hannah-os-{edition_id}_1.2.3"]
    assert values(root_a, "Partition", "SizeMinBytes") == [spec.get("root_size_by_board", {}).get(board, spec["root_size"])]
    extra = project / "mkosi.extra"
    info = json.loads((extra / "etc/hannah/edition.json").read_text())
    assert info == {"edition": edition_id, "name": f"HANNAH OS {spec['name']}", "version": "1.2.3", "image_based": True,
                    "base": "ubuntu-26.04", "board": board, "arch": board_spec["arch"], "image_id": f"hannah-os-{edition_id}"}
    build_info = (extra / "usr/lib/hannah/build-info").read_text()
    assert f"HANNAH_EDITION={edition_id}\n" in build_info and f"HANNAH_BOARD={board}\n" in build_info
    assert (extra / "usr/lib/hannah-os/python/hannah_os/cli.py").exists()
    assert (extra / "usr/bin/hannah-os").exists()
    summary = json.loads((tmp_path / "o/assembly.json").read_text())
    assert summary["edition"] == edition_id and summary["files"]


def test_editions_json_names_existing_layers_and_boards():
    assert EDITION_IDS == ["desktop", "developer", "robot", "iot", "industrial"]
    assert "NOT BUILT" in EDITIONS["status"]
    assert EDITIONS["base"]["id"] == "ubuntu-26.04" and EDITIONS["base"]["codename"] == VERSIONS["UBUNTU_RELEASE"]
    for spec in EDITIONS["editions"]:
        for layer in spec["layers"]:
            assert (MKOSI / layer).is_dir(), layer
        for board in spec["boards"]:
            assert (MKOSI / "boards" / board / "mkosi.conf.d/50-board.conf").exists()
            assert board in EDITIONS["boards"]
        assert re.fullmatch(r"\d+G", spec["root_size"]) and re.fullmatch(r"\d+G", spec["var_size"])
        for board, size in spec.get("root_size_by_board", {}).items():
            assert board in spec["boards"] and re.fullmatch(r"\d+G", size), (spec["id"], board)
        assert spec["default_target"] == ("multi-user.target" if spec["headless"] else "graphical.target")
        assert spec["ssh"] == ("enabled" if spec["headless"] else "disabled"), "sshd off by default except on headless editions"
    assert set(EDITIONS["boards"]) == {p.name for p in (MKOSI / "boards").iterdir()}


@pytest.mark.parametrize("edition_id", EDITION_IDS)
def test_package_lists_are_sane(edition_id):
    for board in edition(edition_id)["boards"]:
        packages = edition_packages(edition_id, board)
        assert len(packages) == len(set(packages)), f"listed twice: {sorted(p for p in packages if packages.count(p) > 1)}"
        for package in packages:
            assert re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", package), package
        assert not any(p.startswith("linux-image") for p in packages), "the kernel is chosen per board and build"
        assert {"systemd", "python3", "nftables", "network-manager", "polkitd", "sudo", "openssh-server"} <= set(packages)
        assert not any("jazzy" in p for p in packages)


def test_all_editions_share_the_identical_common_core(tmp_path, platform):
    def tree_hash(root: Path, rels):
        h = hashlib.sha256()
        for rel in sorted(rels):
            h.update(rel.encode() + b"\0" + (root / rel).read_bytes() + b"\0")
        return h.hexdigest()

    source = MKOSI / "common"
    source_rels = [p.relative_to(source / "mkosi.extra").as_posix() for p in (source / "mkosi.extra").rglob("*") if p.is_file()]
    expected = tree_hash(source / "mkosi.extra", source_rels)
    top = tree_hash(source, ["mkosi.conf", "mkosi.postinst.chroot", "mkosi.finalize"])
    hashes = {}
    for edition_id in EDITION_IDS:
        out = tmp_path / edition_id
        out.mkdir()
        summary = assembled(out, platform, edition_id)
        project = Path(summary["project"])
        common = [rel for rel, origin in summary["files"].items() if origin == "common"]
        assert sorted(common) == sorted(source_rels), "every common file is in every edition"
        hashes[edition_id] = (tree_hash(project / "mkosi.extra", common), tree_hash(project, ["mkosi.conf", "mkosi.postinst.chroot", "mkosi.finalize"]))
    assert set(hashes.values()) == {(expected, top)}, hashes


def test_an_edition_cannot_overwrite_a_common_file(tmp_path, platform, monkeypatch):
    copy = tmp_path / "mkosi"
    shutil.copytree(MKOSI, copy)
    clash = copy / "editions/iot/mkosi.extra/etc/nftables.conf"
    clash.parent.mkdir(parents=True, exist_ok=True)
    clash.write_text("flush ruleset\n")
    monkeypatch.setattr(assemble, "MKOSI", copy)
    with pytest.raises(assemble.AssemblyError, match=r"/etc/nftables.conf: from common and layer:editions/iot"):
        assembled(tmp_path, platform, "iot")


def test_missing_platform_files_fail_loudly_with_the_list(tmp_path, platform):
    for rel in ["data/polkit/org.hannah.os.policy", "data/systemd-user/hannah-intelligence.service"]:
        (platform / rel).unlink()
    result = dry_run(tmp_path / "o", platform, "--edition", "iot", "--board", "uefi-x86-64")
    assert result.returncode == 2
    assert "data/polkit/org.hannah.os.policy" in result.stderr and "data/systemd-user/hannah-intelligence.service" in result.stderr


def test_platform_files_land_where_the_units_expect(tmp_path, platform):
    (platform / "data/systemd/hannah-extra.service").write_text("[Unit]\nDescription=more\n")
    files = assembled(tmp_path, platform, "iot")["files"]
    for dest in ["usr/lib/systemd/system/hannah-broker.service", "usr/lib/systemd/system/hannah-boot-check.service",
                 "usr/lib/systemd/system/hannah-firstboot.service", "usr/lib/systemd/user/hannah-intelligence.service",
                 "usr/share/polkit-1/actions/org.hannah.os.policy", "usr/lib/sysusers.d/hannah.conf",
                 "usr/lib/tmpfiles.d/hannah-os.conf", "usr/lib/hannah-os/python/hannah_os/__init__.py",
                 "usr/lib/systemd/system/hannah-extra.service"]:
        assert files[dest] == "platform", dest
    pth = (MKOSI / "common/mkosi.extra/usr/lib/python3/dist-packages/hannah_os.pth").read_text().strip()
    assert pth == "/usr/lib/hannah-os/python"
    launcher = (MKOSI / "common/mkosi.extra/usr/bin/hannah-os").read_text()
    assert 'exec /usr/bin/python3 -m hannah_os.cli "$@"' in launcher


# --- desktop and developer ----------------------------------------------------

@pytest.mark.parametrize("edition_id", ["desktop", "developer"])
def test_desktop_editions_require_the_app_deb(tmp_path, platform, edition_id):
    result = dry_run(tmp_path / "o", platform, "--edition", edition_id, "--board", "uefi-x86-64")
    assert result.returncode == 2 and "--desktop-app-deb" in result.stderr


def test_desktop_app_deb_is_installed_as_a_local_package(tmp_path, platform):
    summary = assembled(tmp_path, platform, "desktop")
    project = Path(summary["project"])
    assert summary["desktop_app"]["package"] == "hannah-desktop"
    assert (project / "mkosi.packages/app.deb").exists()
    # mkosi splits lists on newlines (and commas), not spaces: "linux-image-generic hannah-desktop" on one
    # line is looked up as a single package (CI, 2026-11-29). One package per line.
    build = (project / "mkosi.conf.d/00-build.conf").read_text()
    assert "Packages=\n        linux-image-generic\n        hannah-desktop\n" in build
    env = (project / "mkosi.extra/usr/lib/hannah/desktop-app.env").read_text()
    assert "HANNAH_APP_EXEC=/opt/HANNAH/hannah-desktop" in env
    favorites = (project / "mkosi.extra/etc/dconf/db/local.d/51-hannah-app").read_text()
    assert "favorite-apps=['hannah-desktop.desktop'" in favorites


def test_desktop_app_deb_for_the_wrong_architecture_is_refused(tmp_path, platform):
    deb = make_deb(tmp_path / "app.deb", "amd64")
    with pytest.raises(assemble.AssemblyError, match="is for amd64, the board needs arm64"):
        assemble.assemble(edition_id="desktop", board_id="uefi-arm64", version="1.2.3", project_dir=tmp_path / "p",
                          output_dir=tmp_path / "o", platform_dir=platform, desktop_app_deb=deb, dry_run=True)


def test_desktop_packages_and_integration():
    packages = set(edition_packages("desktop"))
    assert {"ubuntu-desktop-minimal", "gnome-shell", "gdm3", "pipewire", "wireplumber", "bluez", "flatpak", "snapd",
            "gnome-initial-setup"} <= packages
    extra = MKOSI / "editions/desktop/mkosi.extra"
    autostart = (extra / "etc/xdg/autostart/hannah.desktop").read_text()
    assert "Exec=/usr/libexec/hannah/start-desktop-app --hidden" in autostart and "[Desktop Entry]" in autostart
    assert (extra / "usr/share/applications/hannah-system.desktop").read_text().startswith("[Desktop Entry]\n")
    assert (extra / "etc/dconf/profile/user").read_text().split() == ["user-db:user", "system-db:local"]
    flathub = parse_ini(extra / "usr/lib/systemd/system/hannah-flathub.service")
    assert "https://dl.flathub.org/repo/flathub.flatpakrepo" in values(flathub, "Service", "ExecStart")[0]
    postinst = (MKOSI / "editions/desktop/postinst.chroot").read_text()
    assert "dconf update" in postinst and "hannah-flathub.service" in postinst and "gdm.service" in postinst


def test_dconf_keybinding_file_syntax():
    text = (MKOSI / "editions/desktop/mkosi.extra/etc/dconf/db/local.d/50-hannah").read_text()
    sections: dict[str, dict[str, str]] = {}
    current = None
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        m = re.fullmatch(r"\[([a-z0-9-]+(?:/[a-z0-9-]+)*)\]", line)
        if m:
            current = sections.setdefault(m.group(1), {})
            continue
        assert current is not None, line
        key, _, value = line.partition("=")
        assert re.fullmatch(r"[a-z][a-z0-9-]*", key), key
        assert re.fullmatch(r"'[^']*'|\[('[^']*'(, '[^']*')*)?\]|true|false|-?\d+", value), f"not a GVariant literal: {value}"
        current[key] = value
    media = sections["org/gnome/settings-daemon/plugins/media-keys"]
    paths = re.findall(r"'([^']*)'", media["custom-keybindings"])
    assert paths == ["/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/hannah-ask/"]
    binding = sections[paths[0].strip("/")]
    assert binding == {"name": "'Ask HANNAH'", "command": "'hannah-os ask --gui'", "binding": "'<Super>space'"}
    assert "<Super>space" not in sections["org/gnome/desktop/wm/keybindings"]["switch-input-source"], "no clash with input switching"


def test_nautilus_scripts_pass_the_selected_paths(tmp_path):
    scripts = MKOSI / "editions/desktop/mkosi.extra/etc/skel/.local/share/nautilus/scripts"
    assert sorted(p.name for p in scripts.iterdir()) == ["Ask HANNAH about these files", "Organize with HANNAH"]
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "hannah-os").write_text('#!/bin/sh\nfor a in "$@"; do printf "[%s]\\n" "$a"; done\n')
    (fake / "hannah-os").chmod(0o755)
    for script in scripts.iterdir():
        assert os.access(script, os.X_OK)
        env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}",
                   NAUTILUS_SCRIPT_SELECTED_FILE_PATHS="/home/a/My File.txt\n/home/a/*.pdf\n")
        out = subprocess.run(["sh", str(script)], capture_output=True, text=True, env=env)
        assert out.returncode == 0, out.stderr
        args = re.findall(r"\[(.*)\]", out.stdout)
        assert args[:2] == ["ask", "--gui"] and args[-3:] == ["--", "/home/a/My File.txt", "/home/a/*.pdf"]
        empty = subprocess.run(["sh", str(script)], capture_output=True, text=True, env=dict(env, NAUTILUS_SCRIPT_SELECTED_FILE_PATHS=""))
        assert empty.returncode == 0 and empty.stdout == ""


# The HANNAH Shell extension (ADR 0012). These are static checks only (syntax
# and text matching): there is no GJS runtime here, so no behaviour of the
# extension is exercised, and it has not run in a GNOME session. A gjs-based
# behavioural test belongs in CI once a GJS runtime is available there.
EXTENSION = MKOSI / "editions/desktop/mkosi.extra/usr/share/gnome-shell/extensions/hannah@os.hannah"


def test_shell_extension_metadata_matches_its_directory():
    assert sorted(p.name for p in EXTENSION.iterdir()) == ["extension.js", "metadata.json", "stylesheet.css"]
    meta = json.loads((EXTENSION / "metadata.json").read_text())
    assert meta["uuid"] == EXTENSION.name == "hannah@os.hannah"
    assert meta["shell-version"] == ["50"]
    assert meta["name"] and meta["description"]


def test_shell_extension_parses(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed: extension.js syntax not checked")
    copy = tmp_path / "extension.mjs"  # an ES module whatever node's default module type is
    copy.write_text((EXTENSION / "extension.js").read_text())
    result = subprocess.run([node, "--check", str(copy)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_shell_extension_static_checks_argv_only_and_rules_present():
    js = (EXTENSION / "extension.js").read_text()
    code = "\n".join(line for line in js.splitlines() if not line.lstrip().startswith("//"))
    assert "export default class" in code and "extends Extension" in code
    for banned in ["sh -c", "'sh'", '"sh"', "bash", "/bin/sh", "spawn_command_line", "GLib.spawn", "Util.spawn",
                   "token", "password", "apiKey", "secret"]:
        assert banned not in code, banned
    # Every spawn is Gio.Subprocess with an argv array.
    assert re.findall(r"Gio\.Subprocess\.new\((\w+)", code) == ["argv", "OPEN_APP"]
    assert "const OPEN_APP = ['/usr/libexec/hannah/start-desktop-app'];" in code
    for argv in ["[HANNAH_CLI, 'assistant', 'status', '--json']", "[HANNAH_CLI, 'assistant', paused ? 'pause' : 'resume']"]:
        assert argv in code, argv
    assert "const HANNAH_CLI = 'hannah-os';" in code
    for label in ["'Open HANNAH'", "'Pause assistant'", "'Share active app with HANNAH', false", "Assistant controls unavailable",
                  "audio-input-microphone-symbolic"]:
        assert label in code, label
    # The sharing switch is the same file context.py reads, written private (0600).
    assert "'context-sharing.json'" in code and "Gio.FileCreateFlags.PRIVATE" in code and "shareActiveApp" in code
    assert "org.hannah.Shell.Context" in code and "FocusedAppId" in code and "FocusedWindowTitle" in code
    # Focus is tracked only after sharing is turned on, and everything is undone in disable().
    enable = code[code.index("    enable() {"):code.index("    _sharingChanged(")]
    assert "notify::focus-window" not in enable
    disable = code[code.index("    disable() {"):]
    for cleanup in ["_unwatchFocus()", "_indicator?.destroy()", "bus_unown_name", "unexport()",
                    "_monitor.disconnect(", "_monitor.cancel()"]:
        assert cleanup in disable, cleanup


def test_shell_extension_static_checks_switch_file_is_watched_and_polling_backs_off():
    js = (EXTENSION / "extension.js").read_text()
    code = "\n".join(line for line in js.splitlines() if not line.lstrip().startswith("//"))
    # Another writer (context.py's set_sharing) changing the switch reaches the extension.
    enable = code[code.index("    enable() {"):code.index("    _sharingChanged(")]
    assert "sharingFile().monitor_file(" in enable and "_sharingFileChanged()" in enable
    changed = code[code.index("    _sharingFileChanged() {"):code.index("    _dropWindow() {")]
    assert "readSharing()" in changed and "showSharing(enabled)" in changed and "_sharingChanged(enabled)" in changed
    # Same trust rule as context.sharing_enabled: regular, owned by the user, no group/other bits, no symlink.
    read = code[code.index("function readSharing()"):code.index("function writeSharing(")]
    for rule in ["NOFOLLOW_SYMLINKS", "Gio.FileType.REGULAR", "& 0o077", "'owner::user'", "GLib.get_user_name()"]:
        assert rule in read, rule
    # No fixed 5-second timer for the whole session: the poll is rescheduled, slower while the CLI is missing.
    assert "GLib.SOURCE_CONTINUE" not in code
    assert "const STATUS_SECONDS = 5;" in code and "const UNAVAILABLE_SECONDS = 60;" in code
    assert "this._schedule(status !== null ? STATUS_SECONDS : UNAVAILABLE_SECONDS)" in code
    assert "if (this._polling)" in code


def test_dconf_enables_the_shell_extension():
    text = (MKOSI / "editions/desktop/mkosi.extra/etc/dconf/db/local.d/50-hannah").read_text()
    section = text[text.index("[org/gnome/shell]\n"):].split("\n\n")[0]
    assert "enabled-extensions=['hannah@os.hannah']" in section.splitlines()


def _start_app(tmp_path, *args, firstrun_done):
    app = tmp_path / "app"
    app.write_text('#!/bin/sh\nfor a in "$@"; do printf "[%s]\\n" "$a"; done\n')
    app.chmod(0o755)
    env_file = tmp_path / "desktop-app.env"
    env_file.write_text(f"HANNAH_APP_EXEC={app}\n")
    state = tmp_path / "state"
    (state / "hannah").mkdir(parents=True, exist_ok=True)
    marker = state / "hannah/firstrun.done"
    if firstrun_done:
        marker.write_text("")
    elif marker.exists():
        marker.unlink()
    script = MKOSI / "editions/desktop/mkosi.extra/usr/libexec/hannah/start-desktop-app"
    env = dict(os.environ, HANNAH_APP_ENV=str(env_file), XDG_STATE_HOME=str(state), HOME=str(tmp_path))
    out = subprocess.run(["sh", str(script), *args], capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    return re.findall(r"\[(.*)\]", out.stdout)


def test_first_login_opens_the_app_for_its_first_run(tmp_path):
    # gnome-initial-setup has done language, network and account; HANNAH's own first run is in the app window.
    assert _start_app(tmp_path, "--hidden", firstrun_done=False) == []
    assert _start_app(tmp_path, "--hidden", "hannah://ask", "a b", firstrun_done=False) == ["hannah://ask", "a b"]
    assert _start_app(tmp_path, "--hidden", firstrun_done=True) == ["--hidden"]
    assert _start_app(tmp_path, "hannah://ask", firstrun_done=True) == ["hannah://ask"]
    autostart = (MKOSI / "editions/desktop/mkosi.extra/etc/xdg/autostart/hannah.desktop").read_text()
    assert "Exec=/usr/libexec/hannah/start-desktop-app --hidden" in autostart
    assert "gnome-initial-setup" in (MKOSI / "editions/desktop/postinst.chroot").read_text()


@pytest.mark.parametrize("edition_id", ["desktop", "developer"])
def test_desktop_editions_install_search_providers_and_dbus_services(tmp_path, platform, edition_id):
    (platform / "data/gnome-shell/search-providers").mkdir(parents=True)
    (platform / "data/gnome-shell/search-providers/org.hannah.Search.ini").write_text("[Shell Search Provider]\n")
    (platform / "data/dbus-1/services").mkdir(parents=True)
    (platform / "data/dbus-1/services/org.hannah.Search.service").write_text("[D-BUS Service]\nName=org.hannah.Search\n")
    files = assembled(tmp_path, platform, edition_id)["files"]
    assert files["usr/share/gnome-shell/search-providers/org.hannah.Search.ini"] == "platform"
    assert files["usr/share/dbus-1/services/org.hannah.Search.service"] == "platform"
    assert files["usr/share/gnome-shell/extensions/hannah@os.hannah/extension.js"] == "layer:editions/desktop"


def test_desktop_data_dirs_are_optional_and_not_on_headless_editions(tmp_path, platform):
    for sub in ["plain", "iot"]:
        (tmp_path / sub).mkdir()
    files = assembled(tmp_path / "plain", platform, "desktop")["files"]  # neither directory exists in the platform
    assert not any(f.startswith(("usr/share/gnome-shell/search-providers/", "usr/share/dbus-1/")) for f in files)
    (platform / "data/dbus-1/services").mkdir(parents=True)
    (platform / "data/dbus-1/services/org.hannah.Search.service").write_text("[D-BUS Service]\n")
    files = assembled(tmp_path / "iot", platform, "iot")["files"]
    assert not any(f.startswith(("usr/share/gnome-shell/", "usr/share/dbus-1/")) for f in files)


def test_desktop_has_the_at_spi_runtime_for_computer_use():
    for edition_id in ["desktop", "developer"]:
        assert {"at-spi2-core", "gir1.2-atspi-2.0", "python3-gi"} <= set(edition_packages(edition_id))


def test_developer_adds_tools_ros_and_sdk(tmp_path, platform):
    packages = set(edition_packages("developer"))
    assert {"build-essential", "git", "cmake", "ninja-build", "python3-venv", "nodejs", "npm",
            f"ros-{VERSIONS['ROS_DISTRO']}-desktop", "ros-dev-tools"} <= packages
    assert edition("developer")["layers"][0] == "editions/desktop"
    files = assembled(tmp_path, platform, "developer")["files"]
    for dest in ["opt/hannah-sdk/python/hannah_edge/__main__.py", "opt/hannah-sdk/python/hannah_robot/__main__.py",
                 "opt/hannah-sdk/sdk/devices/js/index.js", "usr/lib/python3/dist-packages/hannah_sdk.pth"]:
        assert dest in files, dest
    assert (tmp_path / "project/mkosi.sandbox/etc/apt/sources.list.d/ros2.sources").exists()


# --- robot ----------------------------------------------------------------------

def test_robot_edition_contains_robot_os_and_ros_lyrical(tmp_path, platform):
    summary = assembled(tmp_path, platform, "robot")
    files = summary["files"]
    for unit in (REPO / "robot-os/systemd").iterdir():
        name = assemble.ROBOT_UNIT_RENAMES.get(unit.name, unit.name)
        assert files[f"usr/lib/systemd/system/{name}"] == "component:robot-os"
    assert files["usr/lib/systemd/system/hannah-firstboot.service"] == "platform"
    for dest in ["usr/lib/udev/rules.d/70-hannah-motor-controllers.rules", "usr/lib/modules-load.d/hannah-can.conf",
                 "usr/sbin/hannah-firstboot", "usr/libexec/hannah/boot-ready", "opt/hannah-robot-os/src/hannah_robot_os/__main__.py",
                 "opt/hannah-robot-os/src/hannah_robot_os/ros2/__main__.py"]:
        assert dest in files, dest
    # hannah-ros2-runtime.service is skipped unless its start script is on the image, executable.
    unit_text = (REPO / "robot-os/systemd/hannah-ros2-runtime.service").read_text()
    assert "ConditionPathExists=/opt/hannah-robot-os/scripts/start-ros2.sh" in unit_text
    assert files["opt/hannah-robot-os/scripts/start-ros2.sh"] == "component:robot-os"
    assert os.access(tmp_path / "project/mkosi.extra/opt/hannah-robot-os/scripts/start-ros2.sh", os.X_OK)
    # The robot runtime takes approved missions from HANNAH; idle until the robot is enrolled.
    assert files["opt/hannah-robot/hannah_robot/__main__.py"] == "component:robot-runtime"
    unit = (tmp_path / "project/mkosi.extra/usr/lib/systemd/system/hannah-robot.service")
    text = unit.read_text() if unit.exists() else ""
    if text:
        assert "ConditionPathExists=/etc/hannah-robot/profile.json" in text and "User=hannah-robot" in text
    assert files["usr/libexec/hannah/start-robot-runtime"] == "component:robot-runtime"
    postinst = (IMAGES / "mkosi/editions/robot/postinst.chroot").read_text()
    assert "hannah-robot.service" in postinst and "useradd --system --gid hannah-robot" in postinst
    packages = set(edition_packages("robot"))
    assert {"ros-lyrical-ros-base", "ros-lyrical-navigation2", "ros-lyrical-nav2-bringup", "can-utils"} <= packages
    sources = (tmp_path / "project/mkosi.sandbox/etc/apt/sources.list.d/ros2.sources").read_text()
    assert f"URIs: {VERSIONS['ROS_APT_URL']}" in sources and "Suites: resolute" in sources
    assert "Signed-By: /usr/share/keyrings/ros-archive-keyring.gpg" in sources
    assert summary["ros"]["keyring"] == "not fetched (dry run)"


def test_ros_editions_need_a_verified_key_outside_a_dry_run(tmp_path, platform):
    with pytest.raises(assemble.AssemblyError, match="ROS archive key"):
        assemble.assemble(edition_id="robot", board_id="uefi-x86-64", version="1.2.3", project_dir=tmp_path / "p",
                          output_dir=tmp_path / "o", platform_dir=platform)
    keyring = tmp_path / "ros-archive-keyring.gpg"
    keyring.write_bytes(b"verified by build.sh")
    summary = assemble.assemble(edition_id="robot", board_id="uefi-x86-64", version="1.2.3", project_dir=tmp_path / "p",
                                output_dir=tmp_path / "o", platform_dir=platform, ros_keyring=keyring)
    assert (tmp_path / "p/mkosi.sandbox/usr/share/keyrings/ros-archive-keyring.gpg").read_bytes() == b"verified by build.sh"
    assert summary["ros"]["keyring"] == "verified"
    build = (IMAGES / "build.sh").read_text()
    assert 'gpg --show-keys --with-colons' in build and '"$fpr" != "$ROS_KEY_FINGERPRINT"' in build
    assert re.fullmatch(r"[0-9A-F]{40}", VERSIONS["ROS_KEY_FINGERPRINT"])
    assert VERSIONS["ROS_KEY_URL"].startswith("https://")


def test_rt_kernel_only_for_robot_on_uefi(tmp_path, platform):
    summary = assembled(tmp_path, platform, "robot", rt=True)
    assert summary["kernel_package"] == VERSIONS["UBUNTU_RT_KERNEL_PACKAGE"]
    for edition_id, board in [("robot", "rpi"), ("iot", "uefi-x86-64")]:
        with pytest.raises(assemble.AssemblyError, match="real-time kernel"):
            assembled(tmp_path / edition_id, platform, edition_id, board, rt=True)


# --- iot and industrial -----------------------------------------------------------

DESKTOP_PACKAGES = {"ubuntu-desktop-minimal", "gnome-shell", "gdm3", "gnome-session", "nautilus", "flatpak", "snapd",
                    "pipewire", "wireplumber", "xdg-desktop-portal-gnome", "gnome-initial-setup"}
RADIO_PACKAGES = {"bluez", "wpasupplicant", "iw", "iwd", "wireless-tools", "wireless-regdb", "crda", "rfkill", "blueman"}


@pytest.mark.parametrize("edition_id", ["robot", "iot", "industrial"])
def test_headless_editions_have_no_desktop(tmp_path, platform, edition_id):
    for board in edition(edition_id)["boards"]:
        assert not DESKTOP_PACKAGES & set(edition_packages(edition_id, board))
    files = assembled(tmp_path, platform, edition_id)["files"]
    assert not any(f.startswith(("etc/xdg/", "etc/dconf/", "etc/skel/")) for f in files)
    assert "etc/ssh/sshd_config.d/50-hannah.conf" in files and "usr/lib/systemd/system/hannah-ssh-hostkey.service" in files


def test_gateway_editions_run_hannah_edge_and_a_local_broker(tmp_path, platform):
    for edition_id in ["iot", "industrial"]:
        files = assembled(tmp_path / edition_id, platform, edition_id)["files"]
        assert files["usr/lib/systemd/system/hannah-edge.service"] == "component:hannah-edge"
        assert "opt/hannah-edge/hannah_edge/__main__.py" in files
        assert "mosquitto" in edition_packages(edition_id)
    conf = (MKOSI / "layers/gateway/mkosi.extra/etc/mosquitto/conf.d/50-hannah-local.conf").read_text()
    listeners = re.findall(r"^listener (\d+) (\S+)$", conf, re.M)
    assert listeners and {address for _, address in listeners} <= {"127.0.0.1", "::1", "localhost"}, "loopback only"


def test_industrial_has_no_wifi_or_bluetooth_and_a_stricter_firewall():
    for board in edition("industrial")["boards"]:
        assert not RADIO_PACKAGES & set(edition_packages("industrial", board))
    assert "bluez" in edition_packages("iot"), "the iot edition keeps Bluetooth"
    extra = MKOSI / "editions/industrial/mkosi.extra"
    blocked = re.findall(r"^install (\S+) /bin/false$", (extra / "etc/modprobe.d/hannah-no-wireless.conf").read_text(), re.M)
    assert {"cfg80211", "bluetooth"} <= set(blocked)
    nft = (extra / "usr/lib/hannah/nftables.d/50-industrial.nft").read_text()
    assert re.search(r"type filter hook output priority filter \+ 10; policy drop;", nft)
    assert "oifgroup 10" in nft and "oifgroup 20" in nft and "dport 22" not in nft
    assert "auditd" in edition_packages("industrial")
    assert (extra / "etc/audit/rules.d/50-hannah.rules").read_text().count("-k ") >= 5
    postinst = (MKOSI / "editions/industrial/postinst.chroot").read_text()
    assert "systemctl mask wpa_supplicant.service bluetooth.service" in postinst
    spec = edition("industrial")
    assert spec["headless"] and not spec["etc_overlay"] and spec["ssh"] == "enabled"


# --- the common core ------------------------------------------------------------------

def test_common_firewall_denies_inbound():
    nft = (MKOSI / "common/mkosi.extra/etc/nftables.conf").read_text()
    assert re.search(r"chain input \{\s*type filter hook input priority filter; policy drop;", nft)
    assert re.search(r"chain forward \{\s*type filter hook forward priority filter; policy drop;", nft)
    assert "dport 22" not in nft
    assert 'include "/usr/lib/hannah/nftables.d/*.nft"' in nft
    assert (MKOSI / "common/mkosi.extra/usr/lib/hannah/nftables.d/00-base.nft").exists(), "the include always matches"


def test_ssh_is_key_only_everywhere_and_off_on_desktops():
    base = dict(line.split(None, 1) for line in (MKOSI / "common/mkosi.extra/etc/ssh/sshd_config.d/40-hannah-base.conf").read_text().splitlines()
                if line.strip() and not line.startswith("#"))
    assert base["PasswordAuthentication"] == "no" and base["KbdInteractiveAuthentication"] == "no" and base["PermitRootLogin"] == "no"
    postinst = (MKOSI / "common/mkosi.postinst.chroot").read_text()
    assert 'if [ "${HANNAH_SSH}" = "enabled" ]; then' in postinst
    assert "systemctl disable ssh.service ssh.socket" in postinst


def test_os_release_fields():
    postinst = (MKOSI / "common/mkosi.postinst.chroot").read_text()
    block = re.search(r"cat > /usr/lib/os-release <<EOF\n(.*?)\nEOF", postinst, re.S).group(1)
    fields = dict(line.split("=", 1) for line in block.splitlines())
    assert fields["NAME"] == '"HANNAH OS"' and fields["ID"] == "hannah" and fields["ID_LIKE"] == "ubuntu"
    assert fields["VERSION_CODENAME"] == "resolute" and fields["LOGO"] == "hannah"
    assert fields["VARIANT_ID"] == "${HANNAH_EDITION}" and fields["IMAGE_VERSION"] == '"${HANNAH_IMAGE_VERSION}"'
    for key in fields:
        assert re.fullmatch(r"[A-Z_]+", key)
    assert "ln -sf ../usr/lib/os-release /etc/os-release" in postinst


def test_branding_reuses_the_app_logo(tmp_path, platform):
    files = assembled(tmp_path, platform, "iot")["files"]
    icon = tmp_path / "project/mkosi.extra/usr/share/icons/hicolor/scalable/apps/hannah.svg"
    assert files["usr/share/icons/hicolor/scalable/apps/hannah.svg"] == "branding"
    assert icon.read_bytes() == (REPO / "client/public/icon.svg").read_bytes()
    for spec in EDITIONS["editions"]:
        themes = [MKOSI / layer / "mkosi.extra/etc/plymouth/plymouthd.conf" for layer in spec["layers"]]
        themes = [t for t in themes if t.exists()]
        assert len(themes) == 1, spec["id"]
        theme = values(parse_ini(themes[0]), "Daemon", "Theme")[0]
        assert any((MKOSI / layer / f"mkosi.extra/usr/share/plymouth/themes/{theme}/{theme}.plymouth").exists()
                   for layer in ["common", *spec["layers"]])


def test_unit_files_parse_and_their_hannah_binaries_ship(tmp_path, platform):
    for edition_id in EDITION_IDS:
        out = tmp_path / edition_id
        out.mkdir()
        summary = assembled(out, platform, edition_id)
        extra = Path(summary["project"]) / "mkosi.extra"
        for unit in sorted((extra / "usr/lib/systemd/system").glob("*.service")) + sorted((extra / "usr/lib/systemd/system").glob("*.d/*.conf")):
            settings = parse_ini(unit)
            guarded = set(values(settings, "Unit", "ConditionPathExists"))
            for cmd in values(settings, "Service", "ExecStart") + values(settings, "Service", "ExecStartPre"):
                binary = cmd.lstrip("-@+!").split()[0]
                if binary in guarded:
                    continue  # the unit is skipped while the program is absent (hannah-ros2-runtime's start-ros2.sh)
                if "/hannah" in binary:
                    shipped = extra / binary.lstrip("/")
                    assert shipped.exists() and os.access(shipped, os.X_OK), f"{edition_id}: {unit.name} runs {binary}, not in the image tree"


def test_every_hannah_unit_the_postinsts_enable_is_in_the_image(tmp_path, platform):
    for edition_id in EDITION_IDS:
        out = tmp_path / edition_id
        out.mkdir()
        summary = assembled(out, platform, edition_id)
        files = summary["files"]
        scripts = [MKOSI / "common/mkosi.postinst.chroot", *[MKOSI / l / "postinst.chroot" for l in edition(edition_id)["layers"]]]
        for script in scripts:
            if not script.exists():
                continue
            for block in re.findall(r"systemctl (?:--global )?enable((?: \\\n\s+\S+| \S+)+)", script.read_text()):
                for unit in block.replace("\\", " ").split():
                    if unit.startswith("hannah-"):
                        where = "usr/lib/systemd/user" if "intelligence" in unit else "usr/lib/systemd/system"
                        assert f"{where}/{unit}" in files, f"{edition_id}: {script.parent.name} enables {unit}, which isn't shipped"


def test_image_check_service_and_flag(tmp_path, platform):
    unit = parse_ini(MKOSI / "common/mkosi.extra/usr/lib/systemd/system/hannah-image-check.service")
    assert values(unit, "Unit", "ConditionKernelCommandLine") == ["hannah.image_check=1"]
    script = (MKOSI / "common/mkosi.extra/usr/libexec/hannah/image-check").read_text()
    for marker in ["HANNAH-IMAGE-CHECK: PASS", "HANNAH-IMAGE-CHECK: FAIL", "HANNAH-IMAGE-CHECK: hannah-broker active",
                   "/usr/bin/hannah-os catalog"]:
        assert marker in script
    smoke = (IMAGES / "scripts/qemu-smoke.sh").read_text()
    assert '"HANNAH-IMAGE-CHECK: PASS"' in smoke and '"HANNAH-IMAGE-CHECK: FAIL"' in smoke
    summary = assembled(tmp_path, platform, "iot", image_check=True)
    conf = (Path(summary["project"]) / "mkosi.conf.d/00-build.conf").read_text()
    assert "KernelCommandLine=console=tty0 console=ttyS0,115200 hannah.image_check=1" in conf


# --- signing, updates, secrets ---------------------------------------------------------

def test_secure_boot_keys_are_passed_in_never_kept(tmp_path, platform):
    key, cert = tmp_path / "db.key", tmp_path / "db.crt"
    key.write_text("test")
    cert.write_text("test")
    summary = assembled(tmp_path, platform, "iot", secure_boot_key=key, secure_boot_cert=cert)
    conf = parse_ini(Path(summary["project"]) / "mkosi.conf.d/00-build.conf")
    assert values(conf, "Validation", "SecureBoot") == ["yes"]
    assert values(conf, "Validation", "SecureBootKey") == [str(key.resolve())]
    assert not list(Path(summary["project"]).rglob("db.key")), "the key is referenced, not copied into the project"
    with pytest.raises(assemble.AssemblyError, match="both"):
        assembled(tmp_path / "a", platform, "iot", secure_boot_key=key)
    with pytest.raises(assemble.AssemblyError, match="no UEFI"):
        assembled(tmp_path / "b", platform, "iot", "rpi", secure_boot_key=key, secure_boot_cert=cert)
    inside = IMAGES / "tests" / "db-inside-repo.key"
    try:
        inside.write_text("test")
        with pytest.raises(assemble.AssemblyError, match="inside the repository"):
            assembled(tmp_path / "c", platform, "iot", secure_boot_key=inside, secure_boot_cert=cert)
    finally:
        inside.unlink()


def test_update_transfers_are_filled_in(tmp_path, platform):
    ring = tmp_path / "pubring.gpg"
    ring.write_bytes(b"k")
    summary = assembled(tmp_path, platform, "iot", update_url="https://updates.example.com/iot/", update_pubring=ring)
    extra = Path(summary["project"]) / "mkosi.extra"
    root = (extra / "usr/lib/sysupdate.d/10-root.transfer").read_text()
    assert "@" not in root.replace("@v", "") and "MatchPattern=hannah-os-iot_@v.root-x86-64.raw.xz" in root
    uki = parse_ini(extra / "usr/lib/sysupdate.d/20-uki.transfer")
    assert values(uki, "Transfer", "Verify") == ["yes"] and values(uki, "Target", "TriesLeft") == ["3"]
    with pytest.raises(assemble.AssemblyError, match="https"):
        assembled(tmp_path / "x", platform, "iot", update_url="http://plain/", update_pubring=ring)


SECRET_FILES = (".key", ".pem", ".p12", ".pfx", ".gpg", ".asc", ".der", ".crt")
# Built from parts so this file doesn't match itself.
KEY_MARKERS = [b"-----BEGIN " + kind for kind in (b"PRIVATE KEY", b"RSA PRIVATE KEY", b"EC PRIVATE KEY", b"OPENSSH PRIVATE KEY",
                                                  b"PGP PRIVATE KEY BLOCK", b"PGP PUBLIC KEY BLOCK", b"CERTIFICATE")]


def test_no_secrets_or_keys_are_committed():
    roots = [IMAGES, REPO / "robot-os/images", REPO / "hannah-os/adr"]
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file() or "out" in path.relative_to(root).parts or "__pycache__" in path.parts:
                continue
            assert not path.name.endswith(SECRET_FILES), f"{path} looks like a key file"
            data = path.read_bytes()
            for marker in KEY_MARKERS:
                assert marker not in data, f"{path}: no keys in the repository (the ROS key is fetched and verified at build time)"
    for conf in MKOSI.rglob("*.conf"):
        settings = conf.read_text().splitlines()
        assert not [l for l in settings if not l.lstrip().startswith("#") and re.match(r"(?i)\s*\w*(password|passwd)\s*=", l)], conf


# --- scripts, versions, CI ----------------------------------------------------------

SCRIPTS = sorted({
    IMAGES / "build.sh", IMAGES / "scripts/qemu-smoke.sh", MKOSI / "common/mkosi.postinst.chroot", MKOSI / "common/mkosi.finalize",
    *MKOSI.glob("*/*/postinst.chroot"), *MKOSI.glob("boards/*/postinst.chroot"),
    *[p for p in MKOSI.rglob("*") if p.is_file() and p.read_bytes()[:2] == b"#!" and "/usr/" in p.as_posix()],
    *(MKOSI / "editions/desktop/mkosi.extra/etc/skel/.local/share/nautilus/scripts").iterdir(),
})


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.relative_to(IMAGES).as_posix())
def test_scripts_parse_and_are_executable(script):
    text = script.read_text()
    shebang = text.splitlines()[0]
    if shebang.startswith("#!/usr/sbin/nft"):
        return
    assert shebang in {"#!/bin/sh", "#!/usr/bin/env bash"}, shebang
    assert os.access(script, os.X_OK), f"{script.name} must be executable"
    shell = "bash" if "bash" in shebang else "sh"
    assert subprocess.run([shell, "-n", str(script)]).returncode == 0
    assert not re.search(r"rm -rf /(home|usr|etc|var)?\s*$", text, re.M), "never remove a system directory"
    if shutil.which("shellcheck"):
        result = subprocess.run(["shellcheck", "-S", "warning", "-x", "-s", shell, str(script)], capture_output=True, text=True, cwd=script.parent)
        assert result.returncode == 0, result.stdout


def test_versions_are_consistent_with_ci():
    assert VERSIONS["UBUNTU_RELEASE"] == VERSIONS["TOOLS_TREE_RELEASE"] == "resolute"
    assert VERSIONS["UBUNTU_VERSION"] == "26.04" and VERSIONS["TOOLS_TREE_DISTRIBUTION"] == "ubuntu"
    assert VERSIONS["ROS_DISTRO"] == "lyrical"
    assert re.fullmatch(r"v\d+(\.\d+)*", VERSIONS["MKOSI_VERSION"])
    assert VERSIONS["UBUNTU_SNAPSHOT"] == "" or re.fullmatch(r"\d{8}T\d{6}Z", VERSIONS["UBUNTU_SNAPSHOT"])
    common = parse_ini(MKOSI / "common/mkosi.conf")
    assert values(common, "Distribution", "Distribution") == ["ubuntu"]
    assert values(common, "Distribution", "Release") == [VERSIONS["UBUNTU_RELEASE"]]
    for name in ["hannah-os-images.yml", "robot-os-image-ci.yml"]:
        workflow = (REPO / ".github/workflows" / name).read_text()
        pins = re.findall(r"uses: systemd/mkosi@(\S+)", workflow)
        assert pins and set(pins) == {VERSIONS["MKOSI_VERSION"]}, f"{name}: every mkosi install uses the pinned version"


def test_images_workflow_builds_and_boots_every_edition():
    workflow = (REPO / ".github/workflows/hannah-os-images.yml").read_text()
    for edition_id in EDITION_IDS:
        assert edition_id in workflow
    for word in ["uefi-x86-64", "uefi-arm64", "ubuntu-24.04-arm", "qemu-smoke.sh", "--image-check", "SHA256SUMS",
                 "upload-artifact", "hannah-os/images/build.sh", "ovmf"]:
        assert word in workflow, word
    assert "python -m pytest" in workflow and "shellcheck" in workflow


# --- Ubuntu Core, Yocto, hardware, ADRs ----------------------------------------------

def test_ubuntu_core_inputs():
    snap = (IMAGES / "snap/snapcraft.yaml").read_text()
    assert re.search(r"^base: core26$", snap, re.M)
    assert "stage-packages: [python3]" in snap and "$SNAP/usr/bin/python3" in snap, "core26 has no Python"
    for name in ["model-iot.json", "model-industrial.json"]:
        model = json.loads((IMAGES / "ubuntu-core" / name).read_text())
        assert model["type"] == "model" and model["base"] == "core26" and model["grade"] == "dangerous"
        assert "BLOCKED" in model["hannah-signing-note"]
        assert "hannah-edge" in {s["name"] for s in model["snaps"]}
        for s in model["snaps"]:
            assert "/" not in s["name"]
        assert "sign-key-sha3-384" not in model, "unsigned input"


def test_yocto_layer_is_a_starting_point():
    layer = IMAGES / "yocto/meta-hannah"
    conf = (layer / "conf/layer.conf").read_text()
    assert "NOT BUILT" in conf and "unverified" in conf
    assert re.search(r'^LAYERSERIES_COMPAT_meta-hannah = ".*scarthgap.*"$', conf, re.M)
    recipes = sorted(p.relative_to(layer).as_posix() for p in layer.rglob("*.bb"))
    assert recipes == ["recipes-hannah/hannah-edge/hannah-edge_0.1.bb", "recipes-hannah/hannah-os/hannah-os_0.1.bb",
                       "recipes-hannah/images/hannah-image-iot.bb"]
    image = (layer / "recipes-hannah/images/hannah-image-iot.bb").read_text()
    assert "core-image-minimal" in image and "hannah-os" in image and "hannah-edge" in image and "systemd" in image


def test_hardware_classes_are_honest():
    hardware = json.loads((IMAGES / "hardware.json").read_text())
    ids = {c["id"] for c in hardware["classes"]}
    assert ids == {"generic-x86-64-uefi", "generic-arm64-uefi", "raspberry-pi-4-5", "nvidia-jetson-orin", "industrial-x86-64"}
    for cls in hardware["classes"]:
        assert cls["tested"] == "none"
        assert set(cls["boards"]) <= set(EDITIONS["boards"]) and set(cls["editions"]) <= set(EDITION_IDS)
        for edition_id in cls["editions"]:
            assert set(cls["boards"]) & set(edition(edition_id)["boards"]), (cls["id"], edition_id)
        assert cls["boot_firmware"]
    jetson = next(c for c in hardware["classes"] if c["id"] == "nvidia-jetson-orin")
    assert jetson["boards"] == [] and any("BSP" in n for n in jetson["notes"])


def test_adrs_are_decisions():
    adr = REPO / "hannah-os/adr"
    names = sorted(p.name for p in adr.glob("*.md"))
    assert names == ["0001-linux-foundation.md", "0002-image-builder-mkosi.md", "0003-ubuntu-core-26.md", "0004-yocto.md",
                     "0005-robot-os-moves-to-ubuntu-26.04.md", "0006-desktop-shell.md", "0007-privileged-operation-broker.md",
                     "0008-application-packaging.md", "0009-editions.md", "0010-vendor-bsp-and-firmware.md",
                     "0011-ros2-lyrical.md", "0012-desktop-alpha-shell-layer.md"]
    for name in names:
        text = (adr / name).read_text()
        assert text.startswith(f"# ADR {name[:4]}: ")
        assert "- Status: " in text
        for heading in ["## Context", "## Decision", "## Consequences", "## Alternatives"]:
            assert heading in text, f"{name}: {heading}"


# --- hwcheck ------------------------------------------------------------------------

def fake_machine(root: Path, *, arch="x86_64", uefi=True, secure_boot=None, setup_mode=None, tpm=None, mem_mib=8192,
                 disks=(("nvme0n1", 512),), gpus=("0x8086",), nics=(("enp1s0", False),), model=None, compatible=None):
    (root / "proc/sys/kernel").mkdir(parents=True)
    (root / "proc/sys/kernel/arch").write_text(arch + "\n")
    (root / "proc/meminfo").write_text(f"MemTotal:       {mem_mib * 1024} kB\nMemFree:        1000 kB\n")
    if uefi:
        efivars = root / "sys/firmware/efi/efivars"
        efivars.mkdir(parents=True)
        (root / "sys/firmware/efi/fw_platform_size").write_text("64\n")
        for name, value in [("SecureBoot", secure_boot), ("SetupMode", setup_mode)]:
            if value is not None:
                (efivars / f"{name}-{hwcheck.EFI_GLOBAL}").write_bytes(b"\x06\x00\x00\x00" + bytes([value]))
    if tpm:
        (root / "sys/class/tpm/tpm0").mkdir(parents=True)
        (root / "sys/class/tpm/tpm0/tpm_version_major").write_text(f"{tpm}\n")
    for name, gib in disks:
        dev = root / "sys/block" / name
        (dev / "queue").mkdir(parents=True)
        (dev / "size").write_text(str(gib * 2**30 // 512))
        (dev / "removable").write_text("0")
        (dev / "queue/rotational").write_text("0")
    (root / "sys/block/loop0").mkdir(parents=True, exist_ok=True)
    for i, vendor in enumerate(gpus):
        (root / f"sys/class/drm/card{i}/device").mkdir(parents=True)
        (root / f"sys/class/drm/card{i}/device/vendor").write_text(vendor + "\n")
    (root / "sys/class/net/lo").mkdir(parents=True)
    for name, wireless in nics:
        (root / f"sys/class/net/{name}/device").mkdir(parents=True)
        if wireless:
            (root / f"sys/class/net/{name}/wireless").mkdir()
    if model:
        (root / "proc/device-tree").mkdir(parents=True)
        (root / "proc/device-tree/model").write_text(model + "\x00")
        if compatible:
            (root / "proc/device-tree/compatible").write_text("\x00".join(compatible) + "\x00")
    return root


def fits(root):
    return {(f["edition"], f["board"]) for f in hwcheck.recommend(hwcheck.probe(root))["fits"]}


def test_hwcheck_uefi_pc_with_secure_boot_and_tpm(tmp_path):
    root = fake_machine(tmp_path, secure_boot=1, setup_mode=0, tpm=2, nics=(("enp1s0", False), ("wlp2s0", True)))
    facts = hwcheck.probe(root)
    assert facts["arch"] == "x86-64" and facts["firmware"] == "uefi" and facts["efi_platform_bits"] == 64
    assert facts["secure_boot"] == "enabled" and facts["setup_mode"] is False
    assert facts["tpm"] == [{"name": "tpm0", "version": "2"}] and facts["memory_mib"] == 8192
    assert [d["name"] for d in facts["disks"]] == ["nvme0n1"] and facts["gpus"][0]["vendor"] == "Intel"
    result = hwcheck.recommend(facts)
    assert result["class"] == "generic-x86-64-uefi" and result["tested"] == "none"
    assert fits(root) == {(e, "uefi-x86-64") for e in EDITION_IDS}
    assert any("must be signed" in n for n in result["notes"]) and any("Wi-Fi" in n for n in result["notes"])


def test_hwcheck_bios_machine_gets_no_image(tmp_path):
    root = fake_machine(tmp_path, uefi=False)
    result = hwcheck.recommend(hwcheck.probe(root))
    assert result["fits"] == [] and "legacy BIOS" in result["blockers"][0]
    assert hwcheck.main(["--root", str(root), "--json"]) == 1


def test_hwcheck_small_memory_drops_the_desktop(tmp_path):
    assert fits(fake_machine(tmp_path, mem_mib=3000)) == {("robot", "uefi-x86-64"), ("iot", "uefi-x86-64"), ("industrial", "uefi-x86-64")}


def test_hwcheck_industrial_box(tmp_path):
    root = fake_machine(tmp_path, gpus=(), nics=(("enp1s0", False), ("enp2s0", False)), mem_mib=4096)
    result = hwcheck.recommend(hwcheck.probe(root))
    assert result["class"] == "industrial-x86-64" and ("industrial", "uefi-x86-64") in fits(root)


def test_hwcheck_arm64_uefi(tmp_path):
    root = fake_machine(tmp_path, arch="aarch64", gpus=())
    assert hwcheck.recommend(hwcheck.probe(root))["class"] == "generic-arm64-uefi"
    assert ("desktop", "uefi-arm64") in fits(root)


def test_hwcheck_raspberry_pi(tmp_path):
    root = fake_machine(tmp_path, arch="aarch64", uefi=False, gpus=(), mem_mib=4096, disks=(("mmcblk0", 64),),
                        model="Raspberry Pi 4 Model B Rev 1.4", compatible=["raspberrypi,4-model-b", "brcm,bcm2711"])
    facts = hwcheck.probe(root)
    assert facts["firmware"] == "device-tree" and facts["secure_boot"] == "not-uefi"
    assert fits(root) == {("robot", "rpi"), ("iot", "rpi")}


def test_hwcheck_jetson_needs_a_vendor_bsp(tmp_path):
    root = fake_machine(tmp_path, arch="aarch64", gpus=(), model="NVIDIA Jetson AGX Orin Developer Kit",
                        compatible=["nvidia,p3737-0000+p3701-0000", "nvidia,tegra234"])
    result = hwcheck.recommend(hwcheck.probe(root))
    assert result["class"] == "nvidia-jetson-orin" and result["fits"] == []
    assert "vendor BSP" in result["blockers"][0]


def test_hwcheck_cli_prints_a_report(tmp_path, capsys):
    root = fake_machine(tmp_path, tpm=2)
    assert hwcheck.main(["--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "Firmware:      uefi, 64-bit" in out and "TPM:           tpm0 v2" in out and "Fits:          desktop on board uefi-x86-64" in out


def test_initrd_carries_only_boot_drivers():
    """With every module the UKI was 797 MB and OVMF couldn't load it in a 2 GB VM (CI, 2026-11-29)."""
    common = (IMAGES / "mkosi/common/mkosi.conf").read_text()
    assert "KernelModulesInitrdExclude=.*" in common
    include = common.split("KernelModulesInitrdInclude=", 1)[1]
    for needed in ("/virtio", "/drivers/nvme/", "/drivers/ata/", "/drivers/mmc/", "/fs/ext4/", "/fs/fat/"):
        assert needed in include, needed


def test_the_skeleton_has_the_manual_directory_before_packages_install(tmp_path, platform):
    # WithDocs=no means dpkg never makes /usr/share/man/man1, and openjdk's update-alternatives then fails the
    # developer image's whole install (CI, 2026-12-01). The common skeleton makes it; a board's skeleton adds to it.
    for board in ("uefi-x86-64", "rpi"):
        project = Path(assembled(tmp_path / board, platform, "iot", board)["project"])
        assert (project / "mkosi.skeleton/usr/share/man/man1").is_dir()
    assert (project / "mkosi.skeleton/boot/firmware/README").is_file()
