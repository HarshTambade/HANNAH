import json
import os
import sys
from unittest import mock
import socketserver
import tempfile
import threading
import unittest

from _util import fixture, get, recording, result

from hannah_os.apps import desktop, sources
from hannah_os.apps.protect import removal_problems

FMT = "-f=" + sources.DPKG_FORMAT


def dpkg_row(name, status="ii ", priority="optional", essential=""):
    return f"{name}\t1.0\tamd64\t{status}\t{priority}\t{essential}\tsummary\n"


class ParsersTest(unittest.TestCase):
    def test_dpkg(self):
        rows = sources.parse_dpkg(fixture("dpkg-query.txt"))
        names = [row["id"] for row in rows]
        self.assertIn("vlc", names)
        self.assertNotIn("libreoffice-core", names)          # "rc": removed, config files left
        bash = next(row for row in rows if row["id"] == "bash")
        self.assertTrue(bash["essential"])
        self.assertEqual(bash["priority"], "required")
        self.assertEqual(len(sources.parse_dpkg(fixture("dpkg-query.txt"), installed_only=False)), 6)

    def test_dpkg_format_is_fixed(self):
        self.assertEqual(sources.DPKG_LIST[:2], ["dpkg-query", "-W"])
        self.assertTrue(sources.DPKG_LIST[2].startswith("-f=${Package}\\t"))

    def test_snap_list(self):
        rows = {row["id"]: row for row in sources.parse_snap_list(fixture("snap-list.txt"))}
        self.assertEqual(rows["firefox"]["publisher"], "mozilla")
        self.assertEqual(rows["firefox"]["publisherValidation"], "verified")
        self.assertEqual(rows["vlc"]["publisherValidation"], "starred")
        self.assertTrue(rows["thunderbird"]["disabled"])
        self.assertEqual(rows["core24"]["kind"], "base")
        self.assertEqual(rows["snapd"]["kind"], "snapd")

    def test_snapd_rest(self):
        rows = sources.parse_snapd_snaps(json.loads(fixture("snapd-snaps.json")))
        firefox = rows[0]
        self.assertEqual((firefox["id"], firefox["revision"], firefox["publisher"]), ("firefox", "7355", "mozilla"))
        self.assertEqual(firefox["desktopFiles"], ["/var/lib/snapd/desktop/applications/firefox_firefox.desktop"])
        with self.assertRaises(ValueError):
            sources.parse_snapd_snaps({"type": "error", "result": {}})

    def test_flatpak_and_search_parsers(self):
        apps = sources.parse_flatpak_list(fixture("flatpak-list.txt"))
        self.assertEqual([a["id"] for a in apps], ["org.gimp.GIMP", "com.spotify.Client", "org.mozilla.Thunderbird"])
        self.assertEqual(apps[2]["installation"], "user")
        self.assertEqual(sources.parse_flatpak_search(fixture("flatpak-search.txt"))[0]["remotes"], ["flathub"])
        apt = sources.parse_apt_search(fixture("apt-cache-search.txt"))
        self.assertEqual(apt[0], {"source": "apt", "id": "vlc", "summary": "multimedia player and streamer"})
        snaps = sources.parse_snap_find(fixture("snap-find.txt"))
        self.assertEqual(snaps[2]["summary"], "Free Media Player with built-in codecs. Play all audio and video formats.")

    def test_apt_simulation(self):
        plan = sources.parse_apt_simulation(fixture("apt-sim-full-upgrade.txt"))
        self.assertEqual(len(plan["upgrade"]), 5)
        self.assertEqual({row["id"] for row in plan["install"]}, {"linux-image-7.0.0-18-generic", "linux-modules-7.0.0-18-generic"})
        ssl = next(row for row in plan["upgrade"] if row["id"] == "libssl3t64")
        self.assertEqual((ssl["from"], ssl["to"], ssl["arch"]), ("3.5.3-1ubuntu2", "3.5.3-1ubuntu3", "amd64"))
        removed = sources.parse_apt_simulation(fixture("apt-sim-remove-libmutter.txt"))["remove"]
        self.assertEqual(len(removed), 7)

    def test_ids(self):
        self.assertIsNone(sources.id_problem("apt", "libreoffice-writer"))
        self.assertIsNone(sources.id_problem("apt", "g++"))
        self.assertIsNone(sources.id_problem("snap", "vlc"))
        self.assertIsNone(sources.id_problem("flatpak", "org.gimp.GIMP"))
        for source, bad in (("apt", "-y"), ("apt", "vlc; rm -rf /"), ("apt", "VLC"), ("apt", "a"), ("snap", "-classic"),
                            ("snap", "Foo"), ("snap", "a--b"), ("flatpak", "gimp"), ("flatpak", "org.gimp"), ("flatpak", "--user.x.y"),
                            ("deb", "vlc")):
            self.assertIsNotNone(sources.id_problem(source, bad), (source, bad))


class SnapdSocketTest(unittest.TestCase):
    def test_get_over_unix_socket_with_chunked_reply(self):
        body = fixture("snapd-snaps.json").encode()
        seen = []

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                seen.append(self.rfile.readline().decode().strip())
                while self.rfile.readline() not in (b"\r\n", b""):
                    pass
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n")
                for start in range(0, len(body), 700):
                    chunk = body[start:start + 700]
                    self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                self.wfile.write(b"0\r\n\r\n")

        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            path = os.path.join(tmp, "snapd.socket")
            server = socketserver.UnixStreamServer(path, Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                data = sources.snapd_get("/v2/snaps", path)
                self.assertEqual(seen, ["GET /v2/snaps HTTP/1.1"])
                self.assertEqual(sources.parse_snapd_snaps(data)[1]["id"], "core24")
                with recording({tuple(sources.DPKG_LIST): (0, fixture("dpkg-query.txt")),
                                tuple(sources.FLATPAK_LIST): (0, fixture("flatpak-list.txt"))}, tools={"dpkg-query", "flatpak", "snap"}) as rec:
                    found = sources.discover(snapd_socket=path, desktop=False)
                self.assertEqual([s["id"] for s in found["snap"]], ["firefox", "core24"])
                self.assertNotIn(list(sources.SNAP_LIST), rec.calls)       # the socket answered; no CLI needed
                self.assertEqual(len(found["flatpak"]), 3)
            finally:
                server.shutdown()
                server.server_close()

    def test_discover_falls_back_to_cli_and_reports_missing(self):
        with recording({tuple(sources.SNAP_LIST): (0, fixture("snap-list.txt"))}, tools={"snap"}) as rec:
            found = sources.discover(snapd_socket="/nonexistent/snapd.socket", desktop=False)
        self.assertEqual(rec.calls, [list(sources.SNAP_LIST)])
        self.assertEqual(len(found["snap"]), 7)
        self.assertIn("deb", found["unavailable"])
        self.assertIn("flatpak", found["unavailable"])


class DesktopEntriesTest(unittest.TestCase):
    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)

    def test_entries_linked_to_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, "home")
            usr = os.path.join(tmp, "usr/share")
            snapdir = os.path.join(tmp, "snapd/desktop")
            flat = os.path.join(tmp, "flatpak/exports/share")
            self.write(f"{usr}/applications/vlc.desktop", "[Desktop Entry]\nType=Application\nName=VLC media player\nName[de]=VLC Medienwiedergabe\n"
                       "Exec=/usr/bin/vlc --started-from-file %U\nIcon=vlc\nCategories=AudioVideo;Player;\n\n[Desktop Action play]\nName=Play\n")
            self.write(f"{usr}/applications/kde4/okular.desktop", "[Desktop Entry]\nType=Application\nName=Okular\nExec=okular %U\n")
            self.write(f"{usr}/applications/helper.desktop", "[Desktop Entry]\nType=Application\nName=Helper\nExec=helper\nNoDisplay=true\n")
            self.write(f"{usr}/applications/link.desktop", "[Desktop Entry]\nType=Link\nName=Site\nURL=https://example.org\n")
            self.write(f"{usr}/applications/gone.desktop", "[Desktop Entry]\nType=Application\nName=Gone\nExec=gone\n")
            self.write(f"{home}/.local/share/applications/gone.desktop", "[Desktop Entry]\nType=Application\nName=Gone\nHidden=true\n")
            self.write(f"{snapdir}/applications/firefox_firefox.desktop", "[Desktop Entry]\nType=Application\nName=Firefox Web Browser\n"
                       "Exec=env BAMF_DESKTOP_FILE_HINT=/var/lib/snapd/desktop/applications/firefox_firefox.desktop /snap/bin/firefox %u\n")
            self.write(f"{flat}/applications/org.gimp.GIMP.desktop", "[Desktop Entry]\nType=Application\nName=GNU Image Manipulation Program\n"
                       "Exec=/usr/bin/flatpak run --branch=stable --arch=x86_64 --command=gimp org.gimp.GIMP %U\nX-Flatpak=org.gimp.GIMP\n")
            owners = {f"{usr}/applications/vlc.desktop": "vlc"}
            dirs = [f"{home}/.local/share", usr, flat, snapdir]
            entries = {e.id: e for e in desktop.desktop_entries(dirs, owners, home=home)}
            self.assertEqual((entries["vlc.desktop"].source, entries["vlc.desktop"].package), ("deb", "vlc"))
            self.assertEqual(entries["vlc.desktop"].name, "VLC media player")
            self.assertEqual(entries["vlc.desktop"].categories, ["AudioVideo", "Player"])
            self.assertEqual((entries["firefox_firefox.desktop"].source, entries["firefox_firefox.desktop"].package), ("snap", "firefox"))
            self.assertEqual((entries["org.gimp.GIMP.desktop"].source, entries["org.gimp.GIMP.desktop"].package), ("flatpak", "org.gimp.GIMP"))
            self.assertIn("kde4-okular.desktop", entries)
            self.assertTrue(entries["helper.desktop"].no_display)
            self.assertNotIn("link.desktop", entries)
            self.assertNotIn("gone.desktop", entries)             # hidden in ~/.local/share, which shadows /usr/share

    def test_dpkg_info_lists(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.write(f"{tmp}/vlc-bin.list", "/.\n/usr\n/usr/bin/vlc\n")
            self.write(f"{tmp}/vlc:amd64.list", "/usr/share/applications/vlc.desktop\n/usr/share/doc/vlc\n")
            self.assertEqual(desktop.deb_desktop_owners(tmp), {"/usr/share/applications/vlc.desktop": "vlc"})


class ActionArgvTest(unittest.TestCase):
    def test_install_argv_per_source(self):
        install = get("apps.install")
        apt_argv = install.build({"source": "apt", "id": "vlc"})
        self.assertEqual(apt_argv[0], ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-q", "update"])
        self.assertEqual(apt_argv[1], ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-y", "--no-install-recommends",
                                       "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold", "--", "vlc"])
        self.assertEqual(install.build({"source": "snap", "id": "vlc"}), [["snap", "install", "vlc"]])
        flat = install.build({"source": "flatpak", "id": "org.gimp.GIMP"})
        self.assertEqual(flat[-1], ["flatpak", "install", "-y", "--noninteractive", "--system", "flathub", "org.gimp.GIMP"])
        self.assertEqual(install.risk.value, "privileged")
        with recording(tools=set()):   # the parameter rules only: the source checks have their own tests, not this host's apt
            self.assertEqual(install.check_params({"source": "apt", "id": "vlc"}), [])
            self.assertTrue(install.check_params({"source": "apt", "id": "--allow-unauthenticated"}))
            self.assertTrue(install.check_params({"source": "flatpak", "id": "gimp"}))
            self.assertTrue(install.check_params({"source": "pip", "id": "requests"}))
            self.assertTrue(install.check_params({"source": "apt", "id": "vlc", "extra": 1}))

    def test_install_verifies_by_requerying(self):
        install = get("apps.install")
        with recording({("dpkg-query", "-W", FMT, "--", "vlc"): (0, dpkg_row("vlc"))}) as rec:
            self.assertTrue(install.verify({"source": "apt", "id": "vlc"}, None).verified)
        self.assertEqual(rec.calls, [["dpkg-query", "-W", FMT, "--", "vlc"]])
        with recording({("dpkg-query",): (1, "", "dpkg-query: no packages found matching vlc")}):
            self.assertFalse(install.verify({"source": "apt", "id": "vlc"}, None).verified)
        with recording({("snap", "list"): (0, fixture("snap-list.txt"))}) as rec:
            self.assertTrue(install.verify({"source": "snap", "id": "vlc"}, None).verified)
        self.assertEqual(rec.calls, [["snap", "list", "--unicode=never", "--", "vlc"]])
        with recording({("flatpak", "info"): (1, "", "error: org.gimp.GIMP/*unspecified*/*unspecified* not installed")}) as rec:
            self.assertFalse(install.verify({"source": "flatpak", "id": "org.gimp.GIMP"}, None).verified)
        self.assertEqual(rec.calls, [["flatpak", "info", "--system", "org.gimp.GIMP"]])

    def test_remove_argv_and_verify(self):
        remove = get("apps.remove")
        self.assertEqual(remove.build({"source": "apt", "id": "vlc"}),
                         [["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "remove", "-y", "-o", "Dpkg::Options::=--force-confdef",
                           "-o", "Dpkg::Options::=--force-confold", "--", "vlc"]])
        self.assertEqual(remove.build({"source": "snap", "id": "vlc"}), [["snap", "remove", "vlc"]])
        self.assertEqual(remove.build({"source": "flatpak", "id": "org.gimp.GIMP"}),
                         [["flatpak", "uninstall", "-y", "--noninteractive", "--system", "org.gimp.GIMP"]])
        with recording({("dpkg-query",): (1, "")}):
            self.assertTrue(remove.verify({"source": "apt", "id": "vlc"}, None).verified)

    def test_update_argv_uses_only_installed_tools(self):
        update = get("apps.update")
        with recording(tools={"apt-get", "flatpak"}):
            argvs = update.build({})
        self.assertEqual(argvs, [["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-q", "update"],
                                 ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "-y", "-o", "Dpkg::Options::=--force-confdef",
                                  "-o", "Dpkg::Options::=--force-confold", "upgrade"],
                                 ["flatpak", "update", "-y", "--noninteractive", "--system"]])
        with recording(tools={"apt-get", "snap"}):
            self.assertEqual(update.build({"source": "snap"}), [["snap", "refresh"]])
        with recording({("apt-get", "-s"): (0, fixture("apt-sim-full-upgrade.txt"))}, tools={"apt-get"}):
            verification = update.verify({}, {"returncodes": [0, 0]})
        self.assertFalse(verification.verified)
        self.assertIn("libssl3t64", verification.observed)

    def test_search_and_list(self):
        search = get("apps.search")
        with recording(tools={"apt-cache", "snap", "flatpak"}):
            argvs = search.build({"query": "video player"})
        self.assertEqual(argvs, [["apt-cache", "search", "--names-only", "video player"], ["snap", "find", "video player"],
                                 ["flatpak", "search", "--columns=application,name,version,remotes,description", "video player"]])
        self.assertTrue(search.check_params({"query": "-o APT::x"}))
        self.assertTrue(search.check_params({"query": "a" * 80}))
        parsed = search.parse({"query": "vlc"}, [result(argvs[0], fixture("apt-cache-search.txt")),
                                                 result(argvs[1], "", 1, 'No matching snaps for "vlc"\n'),
                                                 result(argvs[2], fixture("flatpak-search.txt"))])
        self.assertEqual(len(parsed["results"]), 7)
        self.assertEqual(parsed["unavailable"], {})
        listing = get("apps.list")
        self.assertEqual(listing.build({}), [[sys.executable, "-m", "hannah_os.apps"]])
        self.assertEqual(listing.runs_as, "caller")

    def test_apps_cli_lists_for_the_caller(self):
        import contextlib, io
        from hannah_os.apps import __main__ as cli
        with recording({tuple(sources.DPKG_LIST): (0, fixture("dpkg-query.txt"))}, tools={"dpkg-query"}), \
                mock.patch.object(sources, "SNAPD_SOCKET", "/nonexistent"), \
                mock.patch.object(cli, "discover", lambda **kw: sources.discover(snapd_socket="/nonexistent", desktop=False)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(), 0)
        found = json.loads(out.getvalue())
        parsed = get("apps.list").parse({}, [result([sys.executable, "-m", "hannah_os.apps"], out.getvalue())])
        self.assertEqual(parsed["counts"]["deb"], 5)
        self.assertEqual(found["counts"]["deb"], 5)
        self.assertIn("skills", found)
        self.assertIn("snap", found["unavailable"])


class ProtectedTest(unittest.TestCase):
    def test_protected_list_refuses_without_asking_apt(self):
        for package in ("systemd", "linux-image-7.0.0-18-generic", "ubuntu-minimal", "gnome-shell", "apt", "dpkg", "sudo",
                        "polkitd", "network-manager", "hannah-os", "hannah-broker", "libc6"):
            with recording() as rec:
                problems = removal_problems("apt", package)
            self.assertTrue(problems and "part of the operating system" in problems[0], package)
            self.assertEqual(rec.calls, [], package)
        self.assertTrue(removal_problems("snap", "snapd"))
        self.assertTrue(removal_problems("snap", "core24"))
        self.assertTrue(removal_problems("flatpak", "org.gnome.Platform"))
        self.assertEqual(removal_problems("snap", "vlc"), [])

    def test_priority_required_or_important_is_refused(self):
        for priority, essential in (("required", ""), ("important", ""), ("optional", "yes")):
            with recording({("dpkg-query",): (0, dpkg_row("tzdata", priority=priority, essential=essential))}) as rec:
                problems = removal_problems("apt", "tzdata")
            self.assertTrue(problems, priority)
            self.assertFalse(any(call[0] == "apt-get" for call in rec.calls))

    def test_cascade_into_protected_is_refused(self):
        responses = {("dpkg-query", "-W", FMT, "--", "libmutter-17-0"): (0, dpkg_row("libmutter-17-0")),
                     ("dpkg-query",): (0, dpkg_row("other")),
                     ("apt-get", "-s", "remove", "--", "libmutter-17-0"): (0, fixture("apt-sim-remove-libmutter.txt"))}
        with recording(responses) as rec:
            problems = removal_problems("apt", "libmutter-17-0")
        self.assertIn(["apt-get", "-s", "remove", "--", "libmutter-17-0"], rec.calls)
        self.assertTrue(any("gnome-shell" in p for p in problems))
        self.assertTrue(any("ubuntu-desktop" in p for p in problems))

    def test_plain_removal_allowed_and_extra_check_wired(self):
        responses = {("dpkg-query",): (0, dpkg_row("vlc")), ("apt-get", "-s", "remove"): (0, fixture("apt-sim-remove-vlc.txt"))}
        with recording(responses):
            self.assertEqual(removal_problems("apt", "vlc"), [])
            self.assertEqual(get("apps.remove").check_params({"source": "apt", "id": "vlc"}), [])
        with recording():
            self.assertTrue(get("apps.remove").check_params({"source": "apt", "id": "systemd"}))
        with recording({("dpkg-query",): (1, "")}):
            self.assertEqual(removal_problems("apt", "notthere"), ["notthere isn't installed."])


# ---------------------------------------------------------------- package info, sources, launching

SNAP_INFO = """name:      vlc
summary:   The ultimate media player
publisher: VideoLAN**
store-url: https://snapcraft.io/vlc
contact:   https://www.videolan.org/support/
license:   GPL-2.0+
description: |
  VLC is the VideoLAN project's media player.
snap-id:      RT9mcUhVsRYrDLG8qnvGiy26NKvv6Qkd
tracking:     latest/stable
refresh-date: today at 09:12 UTC
channels:
  latest/stable:    3.0.21-1 2025-06-10 (3777) 341MB -
installed:          3.0.21-1            (3777) 341MB -
"""
SNAP_CONNECTIONS = """Interface        Plug                  Slot              Notes
audio-playback   vlc:audio-playback    :audio-playback   -
camera           vlc:camera            -                 -
home             vlc:home              :home             -
network          vlc:network           :network          -
"""

from hannah_os.apps import info as app_info  # noqa: E402
from hannah_os.apps import launch  # noqa: E402
from hannah_os.catalog import apps as catalog_apps  # noqa: E402
from hannah_os.audit import AuditLog  # noqa: E402

DESKTOP_FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "desktop-entries")
DESKTOP_DIRS = [os.path.join(DESKTOP_FIXTURES, "home", ".local", "share"), os.path.join(DESKTOP_FIXTURES, "usr", "share"),
                os.path.join(DESKTOP_FIXTURES, "flatpak", "exports", "share")]
INJECTED = ("vlc; rm -rf ~", "vlc && reboot", "$(reboot)", "-o", "--allow-unauthenticated", "../../etc/passwd", "vlc\nreboot",
            "`id`", "vlc|sh", "org.gimp.GIMP --command=sh", " vlc")


class SourceParsersTest(unittest.TestCase):
    def test_flatpak_info_installed_and_remote(self):
        gimp = sources.parse_flatpak_info(fixture("flatpak-info-gimp.txt"))
        self.assertEqual((gimp["id"], gimp["version"], gimp["origin"], gimp["license"]),
                         ("org.gimp.GIMP", "3.0.6", "flathub", "GPL-3.0+ AND LGPL-3.0+"))
        self.assertEqual(gimp["name"], "GNU Image Manipulation Program")
        self.assertEqual(gimp["installedSizeBytes"], 412_300_000)
        self.assertIsNone(gimp["downloadSizeBytes"])            # not printed for an installed app: unknown, not 0
        vlc = sources.parse_flatpak_info(fixture("flatpak-info-remote-vlc.txt"))
        self.assertEqual((vlc["id"], vlc["downloadSizeBytes"], vlc["origin"]), ("org.videolan.VLC", 33_900_000, None))
        self.assertIsNone(sources.parse_flatpak_info("error: org.x.Y not installed\n"))

    def test_flatpak_permissions(self):
        gimp = sources.parse_flatpak_permissions(fixture("flatpak-info-permissions-gimp.txt"))
        self.assertEqual(gimp["sockets"], ["x11", "wayland", "fallback-x11", "pulseaudio"])
        self.assertIn("host", gimp["filesystems"])
        self.assertIn("xdg-pictures:ro", gimp["filesystems"])
        self.assertEqual(gimp["sessionBus"]["org.freedesktop.FileManager1"], "talk")
        self.assertTrue(gimp["broad"])
        self.assertEqual(gimp["summary"][0], "Can read and change all your files and most of the system.")
        self.assertIn("Can read xdg-pictures.", gimp["summary"])
        self.assertIn("Uses the network.", gimp["summary"])
        vlc = sources.parse_flatpak_permissions(fixture("flatpak-info-metadata-vlc.txt"))   # [Application] etc. ignored
        self.assertEqual(vlc["devices"], ["all"])
        self.assertIn("Can use every device (cameras, USB, game controllers and more).", vlc["summary"])
        narrow = sources.parse_flatpak_permissions("[Context]\nshared=ipc;\nsockets=wayland;\nfilesystems=xdg-download;\n")
        self.assertFalse(narrow["broad"])

    def test_remotes_and_their_verification(self):
        remotes = sources.parse_flatpak_remotes(fixture("flatpak-info-remotes.txt"))
        self.assertEqual(remotes["flathub"], "https://dl.flathub.org/repo/")
        self.assertIsNone(sources.flatpak_remote_problem("flathub", remotes))
        self.assertIn("isn't a verified source", sources.flatpak_remote_problem("fedora", remotes))
        hijacked = sources.parse_flatpak_remotes(fixture("flatpak-info-remotes-hijacked.txt"))
        self.assertIn("flathub.example.net", sources.flatpak_remote_problem("flathub", hijacked))

    def test_apt_show_and_policy(self):
        shown = sources.parse_apt_show(fixture("apt-cache-show-vlc.txt"))
        self.assertEqual((shown["id"], shown["version"], shown["homepage"]), ("vlc", "3.0.21-8build1", "https://www.videolan.org/vlc/"))
        self.assertEqual((shown["installedSizeBytes"], shown["downloadSizeBytes"]), (160 * 1024, 15384))
        self.assertEqual(shown["summary"], "multimedia player and streamer")
        self.assertIn("\n\nThis package is a metapackage.", shown["description"])
        policy = sources.parse_apt_policy(fixture("apt-cache-show-policy-vlc.txt"))
        self.assertEqual((policy["installed"], policy["candidate"]), ("3.0.21-8build1", "3.0.21-8build1"))
        self.assertTrue(policy["versions"][0]["installed"])
        self.assertEqual([o["url"] for o in sources.apt_candidate_origins(policy)], ["http://archive.ubuntu.com/ubuntu"])
        self.assertIsNone(sources.apt_source_problem("vlc", policy))
        ppa = sources.parse_apt_policy(fixture("apt-cache-show-policy-ppa.txt"))
        self.assertIsNone(ppa["installed"])
        self.assertIn("would come from a PPA", sources.apt_source_problem("obs-studio", ppa))
        self.assertIn("no installable version", sources.apt_source_problem("nosuchpackage",
                                                                          sources.parse_apt_policy(fixture("apt-cache-show-policy-none.txt"))))
        for url, ok in (("http://archive.ubuntu.com/ubuntu", True), ("http://de.archive.ubuntu.com/ubuntu", True),
                        ("https://ppa.launchpadcontent.net/x/y/ubuntu", False), ("http://archive.ubuntu.com.evil.net/ubuntu", False),
                        ("https://download.example.com/apt", False), ("http://deb.debian.org/debian", True)):
            self.assertEqual(sources.apt_origin_verified(url), ok, url)

    def test_copyright_snap_and_sizes(self):
        self.assertEqual(sources.parse_copyright_licences(
            "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n\nFiles: *\nLicense: GPL-2+\n\n"
            "Files: debian/*\nLicense: GPL-2+\n\nFiles: src/x\nLicense: LGPL-2.1+\n"), ["GPL-2+", "LGPL-2.1+"])
        self.assertEqual(sources.parse_copyright_licences("This package was debianized by someone.\nLicense: see above\n"), [])
        snap = sources.parse_snap_info(SNAP_INFO)
        self.assertEqual((snap["publisher"], snap["publisherValidation"], snap["license"]), ("VideoLAN", "verified", "GPL-2.0+"))
        self.assertEqual((snap["version"], snap["revision"], snap["installedSizeBytes"]), ("3.0.21-1", "3777", 341_000_000))
        self.assertEqual(sources.parse_human_size("412,3 MB"), 412_300_000)
        self.assertIsNone(sources.parse_human_size("lots"))
        rows = app_info.parse_snap_connections(SNAP_CONNECTIONS)
        self.assertEqual([(r["interface"], r["slot"]) for r in rows][:2], [("audio-playback", ":audio-playback"), ("camera", None)])


class PackageInfoTest(unittest.TestCase):
    def test_installed_flatpak_has_permissions_and_a_verified_origin(self):
        responses = {tuple(sources.FLATPAK_REMOTES): (0, fixture("flatpak-info-remotes.txt")),
                     ("flatpak", "info", "org.gimp.GIMP"): (0, fixture("flatpak-info-gimp.txt")),
                     ("flatpak", "info", "--show-permissions", "org.gimp.GIMP"): (0, fixture("flatpak-info-permissions-gimp.txt"))}
        with recording(responses, tools={"flatpak"}) as rec:
            info = app_info.package_info("flatpak", "org.gimp.GIMP", desktop_dirs=DESKTOP_DIRS, home="/nonexistent")
        self.assertTrue(all(call[0] == "flatpak" for call in rec.calls))
        self.assertTrue(info["installed"])
        self.assertTrue(info["verified"])
        self.assertEqual((info["origin"], info["originUrl"], info["license"]), ("flathub", "https://dl.flathub.org/repo/", "GPL-3.0+ AND LGPL-3.0+"))
        self.assertIn("Can read and change all your files and most of the system.", info["permissions"]["summary"])
        self.assertEqual(info["desktopEntries"], [{"id": "org.gimp.GIMP.desktop", "name": "GNU Image Manipulation Program", "icon": "org.gimp.GIMP"}])
        self.assertIn("homepage", info["unknown"])                 # flatpak doesn't say: left unknown
        self.assertIn("downloadSizeBytes", info["unknown"])

    def test_flatpak_not_installed_reads_flathub_and_a_hijacked_remote_is_unverified(self):
        responses = {tuple(sources.FLATPAK_REMOTES): (0, fixture("flatpak-info-remotes-hijacked.txt")),
                     ("flatpak", "info"): (1, "", "error: org.videolan.VLC/*unspecified*/*unspecified* not installed"),
                     ("flatpak", "remote-info", "--system", "flathub", "org.videolan.VLC"): (0, fixture("flatpak-info-remote-vlc.txt")),
                     ("flatpak", "remote-info", "--system", "--show-metadata"): (0, fixture("flatpak-info-metadata-vlc.txt"))}
        with recording(responses, tools={"flatpak"}):
            info = app_info.package_info("flatpak", "org.videolan.VLC", desktop_dirs=[], home="/nonexistent")
        self.assertFalse(info["installed"])
        self.assertEqual(info["origin"], "flathub")
        self.assertFalse(info["verified"])
        self.assertIn("flathub.example.net", info["sourceProblem"])
        self.assertEqual(info["permissions"]["devices"], ["all"])
        self.assertEqual(app_info.summary(info)["broadPermissions"], True)

    def test_apt_package_from_the_archive_with_its_licence(self):
        with tempfile.TemporaryDirectory() as docs:
            os.makedirs(os.path.join(docs, "vlc"))
            with open(os.path.join(docs, "vlc", "copyright"), "w") as handle:
                handle.write("Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n\nFiles: *\nLicense: GPL-2+\n")
            responses = {("apt-cache", "policy", "--", "vlc"): (0, fixture("apt-cache-show-policy-vlc.txt")),
                         ("apt-cache", "show", "--no-all-versions", "--", "vlc"): (0, fixture("apt-cache-show-vlc.txt"))}
            with recording(responses, tools={"apt-cache"}) as rec:
                info = app_info.package_info("deb", "vlc", doc_dir=docs, desktop_dirs=[], home="/nonexistent", dpkg_info=docs)
        self.assertEqual(rec.calls, [["apt-cache", "policy", "--", "vlc"], ["apt-cache", "show", "--no-all-versions", "--", "vlc"]])
        self.assertEqual(info["source"], "apt")
        self.assertTrue(info["installed"])
        self.assertTrue(info["verified"])
        self.assertEqual(info["license"], "GPL-2+")
        self.assertEqual(info["originUrl"], "http://archive.ubuntu.com/ubuntu resolute/universe")
        self.assertIsNone(info["permissions"])
        self.assertIn("aren't sandboxed", info["permissionsNote"])

    def test_apt_package_from_a_ppa_is_unverified(self):
        responses = {("apt-cache", "policy"): (0, fixture("apt-cache-show-policy-ppa.txt")), ("apt-cache", "show"): (100, "", "E: No packages found")}
        with recording(responses, tools={"apt-cache"}):
            info = app_info.package_info("apt", "obs-studio", desktop_dirs=[], home="/nonexistent", dpkg_info="/nonexistent")
        self.assertFalse(info["installed"])
        self.assertFalse(info["verified"])
        self.assertIn("PPA", info["sourceProblem"])
        self.assertIn("E: No packages found", info["errors"]["show"])
        self.assertIn("NOT a verified source", app_info.describe(info))

    def test_snap(self):
        responses = {("snap", "info", "--unicode=never", "--", "vlc"): (0, SNAP_INFO),
                     ("snap", "connections", "--", "vlc"): (0, SNAP_CONNECTIONS)}
        with recording(responses, tools={"snap"}):
            info = app_info.package_info("snap", "vlc", desktop_dirs=[], home="/nonexistent")
        self.assertEqual((info["publisher"], info["origin"], info["verified"]), ("VideoLAN", "Snap Store", True))
        self.assertIn("camera (not connected)", info["permissions"]["summary"])

    def test_missing_tools_are_said_not_guessed(self):
        with recording(tools=set()) as rec:
            info = app_info.package_info("flatpak", "org.gimp.GIMP", desktop_dirs=[], home="/nonexistent")
        self.assertEqual(rec.calls, [])
        self.assertIsNone(info["installed"])
        self.assertIsNone(info["verified"])
        self.assertEqual(info["errors"], {"flatpak": "flatpak isn't installed."})

    def test_injected_ids_never_reach_a_tool(self):
        for bad in INJECTED:
            for source in ("apt", "deb", "snap", "flatpak"):
                with recording() as rec, self.assertRaises(ValueError):
                    app_info.package_info(source, bad, desktop_dirs=[])
                self.assertEqual(rec.calls, [], (source, bad))
        with self.assertRaises(ValueError):
            app_info.package_info("pip", "requests")


class InfoActionTest(unittest.TestCase):
    def test_schema_rejects_injected_ids_and_unknown_sources(self):
        info = get("apps.info")
        self.assertEqual(info.risk.value, "read")
        self.assertEqual(info.runs_as, "caller")
        self.assertEqual(info.check_params({"source": "deb", "id": "vlc"}), [])
        self.assertEqual(info.check_params({"source": "flatpak", "id": "org.gimp.GIMP"}), [])
        for bad in INJECTED:
            for source in ("apt", "snap", "flatpak"):
                self.assertTrue(info.check_params({"source": source, "id": bad}), (source, bad))
        self.assertTrue(info.check_params({"source": "pip", "id": "requests"}))
        self.assertTrue(info.check_params({"source": "apt", "id": "vlc", "remote": "ppa"}))

    def test_build_runs_the_apps_cli_with_the_id_after_double_dash(self):
        info = get("apps.info")
        self.assertEqual(info.build({"source": "deb", "id": "vlc"}), [[sys.executable, "-m", "hannah_os.apps", "info", "apt", "--", "vlc"]])
        parsed = info.parse({"source": "apt", "id": "vlc"}, [result(["x"], json.dumps({"id": "vlc", "verified": True}))])
        self.assertEqual(parsed, {"id": "vlc", "verified": True})
        failed = info.parse({"source": "apt", "id": "vlc"}, [result(["x"], json.dumps({"error": "nope"}), 2)])
        self.assertEqual(failed, {"error": "nope"})

    def test_cli_info(self):
        import contextlib, io
        from hannah_os.apps import __main__ as cli
        responses = {("apt-cache", "policy"): (0, fixture("apt-cache-show-policy-vlc.txt")),
                     ("apt-cache", "show"): (0, fixture("apt-cache-show-vlc.txt"))}
        out = io.StringIO()
        with recording(responses, tools={"apt-cache"}), contextlib.redirect_stdout(out), \
                mock.patch.object(app_info, "_desktop", lambda *a: None):
            self.assertEqual(cli.main(["info", "apt", "--", "vlc"]), 0)
        self.assertEqual(json.loads(out.getvalue())["version"], "3.0.21-8build1")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["info", "apt", "--", "vlc; reboot"]), 2)
            self.assertEqual(cli.main(["info", "apt", "vlc"]), 2)
        self.assertIn("isn't a valid apt package id", out.getvalue())


class InstallSourceTest(unittest.TestCase):
    def test_a_ppa_is_refused_and_the_archive_allowed(self):
        install = get("apps.install")
        with recording({("apt-cache", "policy"): (0, fixture("apt-cache-show-policy-ppa.txt"))}, tools={"apt-cache"}):
            problems = install.check_params({"source": "apt", "id": "obs-studio"})
        self.assertTrue(problems and "PPA" in problems[0])
        with recording({("apt-cache", "policy"): (0, fixture("apt-cache-show-policy-vlc.txt"))}, tools={"apt-cache"}):
            self.assertEqual(install.check_params({"source": "apt", "id": "vlc"}), [])

    SIM = ("NOTE: This is only a simulation!\n"
           "Inst libvlccore9 (3.0.21-8build1 Ubuntu:26.04/resolute [amd64])\n"
           "Inst libdvdcss2 (1.4.3-1~ppa1 LP-PPA-someone-dvd:26.04/resolute [amd64])\n"
           "Inst vlc (3.0.21-8build1 Ubuntu:26.04/resolute [amd64])\n"
           "Conf vlc (3.0.21-8build1 Ubuntu:26.04/resolute [amd64])\n")
    DEPS = ("libdvdcss2:\n  Installed: (none)\n  Candidate: 1.4.3-1~ppa1\n  Version table:\n     1.4.3-1~ppa1 500\n"
            "        500 https://ppa.launchpadcontent.net/someone/dvd/ubuntu resolute/main amd64 Packages\n"
            "libvlccore9:\n  Installed: (none)\n  Candidate: 3.0.21-8build1\n  Version table:\n     3.0.21-8build1 500\n"
            "        500 http://archive.ubuntu.com/ubuntu resolute/universe amd64 Packages\n")

    def test_a_dependency_from_a_ppa_is_refused(self):
        install = get("apps.install")
        responses = {("apt-cache", "policy", "--", "vlc"): (0, fixture("apt-cache-show-policy-vlc.txt")),
                     ("apt-get", "-s"): (0, self.SIM),
                     ("apt-cache", "policy", "--", "libdvdcss2"): (0, self.DEPS)}
        with recording(responses, tools={"apt-cache", "apt-get"}) as rec:
            problems = install.check_params({"source": "apt", "id": "vlc"})
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("libdvdcss2", problems[0])
        self.assertIn("PPA", problems[0])
        self.assertIn(["apt-get", "-s", "-q", "install", "--no-install-recommends", "--", "vlc"], rec.calls)
        self.assertIn(["apt-cache", "policy", "--", "libdvdcss2", "libvlccore9"], rec.calls)
        clean = self.DEPS.split("libvlccore9:")[0].replace("ppa.launchpadcontent.net/someone/dvd", "archive.ubuntu.com")
        responses[("apt-cache", "policy", "--", "libdvdcss2")] = (0, clean + "libvlccore9:" + self.DEPS.split("libvlccore9:")[1])
        with recording(responses, tools={"apt-cache", "apt-get"}):
            self.assertEqual(install.check_params({"source": "apt", "id": "vlc"}), [])

    def test_a_failed_simulation_or_a_missing_dependency_answer_is_refused(self):
        install = get("apps.install")
        base = {("apt-cache", "policy", "--", "vlc"): (0, fixture("apt-cache-show-policy-vlc.txt"))}
        with recording({**base, ("apt-get", "-s"): (100, "", "E: Unable to correct problems, you have held broken packages.")},
                       tools={"apt-cache", "apt-get"}):
            self.assertIn("held broken packages", install.check_params({"source": "apt", "id": "vlc"})[0])
        with recording({**base, ("apt-get", "-s"): (0, self.SIM), ("apt-cache", "policy", "--", "libdvdcss2"): (0, "")},
                       tools={"apt-cache", "apt-get"}):
            problems = install.check_params({"source": "apt", "id": "vlc"})
        self.assertEqual(len(problems), 2, problems)

    def test_policies_split_per_package(self):
        policies = sources.parse_apt_policies(self.DEPS)
        self.assertEqual(sorted(policies), ["libdvdcss2", "libvlccore9"])
        self.assertEqual(policies["libvlccore9"]["candidate"], "3.0.21-8build1")
        self.assertIsNone(sources.apt_source_problem("libvlccore9", policies["libvlccore9"]))

    def test_a_flathub_remote_pointing_elsewhere_is_refused(self):
        install = get("apps.install")
        with recording({tuple(sources.FLATPAK_REMOTES): (0, fixture("flatpak-info-remotes-hijacked.txt"))}, tools={"flatpak"}):
            self.assertTrue(install.check_params({"source": "flatpak", "id": "org.gimp.GIMP"}))
        with recording({tuple(sources.FLATPAK_REMOTES): (0, fixture("flatpak-info-remotes.txt"))}, tools={"flatpak"}):
            self.assertEqual(install.check_params({"source": "flatpak", "id": "org.gimp.GIMP"}), [])
        with recording({tuple(sources.FLATPAK_REMOTES): (0, "")}, tools={"flatpak"}):   # not added yet: install adds the real one
            self.assertEqual(install.check_params({"source": "flatpak", "id": "org.gimp.GIMP"}), [])

    def test_an_injected_id_is_refused_before_any_tool_runs(self):
        with recording(tools={"apt-cache", "flatpak"}) as rec:
            for bad in INJECTED:
                self.assertTrue(get("apps.install").check_params({"source": "apt", "id": bad}), bad)
        self.assertEqual(rec.calls, [])
        self.assertEqual(catalog_apps.source_problems("snap", "vlc"), [])


class LaunchTest(unittest.TestCase):
    def test_resolves_only_installed_visible_entries(self):
        entry, problem = launch.resolve("vlc.desktop", DESKTOP_DIRS, "/nonexistent")
        self.assertIsNone(problem)
        self.assertEqual(launch.command(entry), ["gtk-launch", "vlc.desktop"])
        gimp, _ = launch.resolve("org.gimp.GIMP.desktop", DESKTOP_DIRS, "/nonexistent")
        self.assertEqual(launch.command(gimp), ["flatpak", "run", "org.gimp.GIMP"])   # never the entry's Exec line
        self.assertIn("No installed application", launch.resolve("unknown-app.desktop", DESKTOP_DIRS, "/nonexistent")[1])
        self.assertIn("NoDisplay", launch.resolve("nm-applet-helper.desktop", DESKTOP_DIRS, "/nonexistent")[1])
        self.assertIn("hidden", launch.resolve("old-tool.desktop", DESKTOP_DIRS, "/nonexistent")[1])
        for bad in ("../vlc.desktop", "vlc", "vlc.desktop; reboot", "-x.desktop", "/usr/share/applications/vlc.desktop",
                    "vlc.desktop --exec=sh", "vlc..desktop", "", None, 7):
            self.assertIsNotNone(launch.id_problem(bad), bad)

    def test_action_is_described_for_planners_but_never_run_by_the_broker(self):
        act = get("apps.launch")
        self.assertEqual((act.risk.value, act.runs_as), ("user", "never"))
        self.assertTrue(act.check_params({"desktop_id": "vlc.desktop", "exec": "sh"}))
        self.assertTrue(act.check_params({"desktop_id": "../../x.desktop"}))
        self.assertTrue(act.check_params({"desktop_id": "definitely-not-installed.desktop"}))

    def test_scope_and_session_environment(self):
        argv = launch.scoped(["gtk-launch", "vlc.desktop"], "vlc.desktop", lambda tool: "/usr/bin/systemd-run")
        self.assertEqual(argv[:5], ["systemd-run", "--user", "--scope", "--quiet", "--collect"])
        self.assertTrue(argv[5].startswith("--unit=app-hannah-vlc-"))
        self.assertEqual(argv[6:], ["--", "gtk-launch", "vlc.desktop"])
        self.assertEqual(launch.scoped(["gtk-launch", "vlc.desktop"], "vlc.desktop", lambda tool: None), ["gtk-launch", "vlc.desktop"])
        with recording({("systemctl", "--user", "show-environment"): (0, "WAYLAND_DISPLAY=wayland-0\nPATH=/evil\nDISPLAY=:0\n")},
                       tools={"systemctl"}):
            env = launch.session_environment({"HOME": "/home/a", "PATH": "/usr/bin"})
        self.assertEqual((env["WAYLAND_DISPLAY"], env["DISPLAY"], env["PATH"]), ("wayland-0", ":0", "/usr/bin"))

    def test_run_audits_every_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            spawned = []
            launcher = launch.Launcher(audit_path=os.path.join(tmp, "audit.jsonl"), dirs=DESKTOP_DIRS, home="/nonexistent",
                                       which=lambda tool: None, environment={"WAYLAND_DISPLAY": "wayland-0"},
                                       spawn=lambda argv, env, wait: spawned.append(argv) or (None, ""))
            done = launcher.run({"desktop_id": "vlc.desktop"}, plan_hash="a" * 64, request_id="p:0")
            self.assertTrue(done["ok"])
            self.assertTrue(done["verification"]["verified"])
            self.assertIn("doesn't watch for the window", done["verification"]["detail"])
            self.assertEqual(spawned, [["gtk-launch", "vlc.desktop"]])
            refused = launcher.run({"desktop_id": "unknown.desktop"})
            self.assertEqual(refused["error"]["code"], "invalid-params")
            bad = launcher.run({"desktop_id": "vlc.desktop", "exec": "/bin/sh"})
            self.assertFalse(bad["ok"])
            self.assertEqual(len(spawned), 1)
            failing = launch.Launcher(audit_path=os.path.join(tmp, "audit.jsonl"), dirs=DESKTOP_DIRS, home="/nonexistent",
                                      which=lambda tool: None, environment={}, spawn=lambda argv, env, wait: (1, "gtk-launch: no such application"))
            failed = failing.run({"desktop_id": "vlc.desktop"})
            self.assertEqual(failed["error"]["code"], "failed")
            self.assertIn("no such application", failed["error"]["message"])
            log = AuditLog(os.path.join(tmp, "audit.jsonl"), recover=False)
            records = log.tail(limit=10)
            self.assertEqual([(r["decision"], r["status"]) for r in records],
                             [("allowed", "done"), ("denied", "invalid-params"), ("denied", "invalid-params"), ("allowed", "failed")])
            self.assertEqual(records[0]["plan_hash"], "a" * 64)
            self.assertEqual(records[0]["commands"], [["gtk-launch", "vlc.desktop"]])
            self.assertTrue(log.verify()["ok"])


if __name__ == "__main__":
    unittest.main()
