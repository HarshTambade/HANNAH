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


if __name__ == "__main__":
    unittest.main()
