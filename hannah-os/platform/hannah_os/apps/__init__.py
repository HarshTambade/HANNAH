"""Applications on a HANNAH OS system: what is installed, what can be, and from where.

Three package sources, each asked with its own tool and a fixed output format
so nothing depends on a terminal's column widths:

    deb      dpkg-query -W -f=<DPKG_FORMAT>            (sources.py)
    snap     snapd's REST API on /run/snapd.socket, or `snap list --unicode=never`
    flatpak  flatpak list --app --columns=application,name,version,origin,installation

plus the desktop entries in $XDG_DATA_HOME and $XDG_DATA_DIRS (desktop.py),
each linked to the package that ships it where that can be told: a snap's
entries carry its name, a Flatpak's carry X-Flatpak, and a deb's are listed in
/var/lib/dpkg/info/<package>.list.

protect.py holds what may never be removed. info.py describes one package
(version, origin and whether that source is verified, size, licence, Flatpak
permissions); sources.py says which sources are verified. launch.py opens an
installed app in the person's session, for the Intelligence Service. The
actions themselves are in catalog/apps.py and catalog/devenv.py.
"""
from __future__ import annotations

from .desktop import DesktopEntry, desktop_entries, parse_desktop_entry
from .sources import (APT_ID, FLATPAK_ID, SNAP_ID, discover, id_problem, parse_apt_search, parse_dpkg,
                      parse_flatpak_list, parse_flatpak_search, parse_snap_find, parse_snap_list, parse_snapd_snaps)

__all__ = [
    "APT_ID", "FLATPAK_ID", "SNAP_ID", "DesktopEntry", "desktop_entries", "discover", "id_problem",
    "parse_apt_search", "parse_desktop_entry", "parse_dpkg", "parse_flatpak_list", "parse_flatpak_search",
    "parse_snap_find", "parse_snap_list", "parse_snapd_snaps",
]
