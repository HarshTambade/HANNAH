# ADR 0006: Desktop shell — GNOME 50 on Wayland

- Status: Accepted (2026-11-29)

## Context

The Desktop and Developer editions need a complete, accessible, maintained
desktop. Ubuntu 26.04 ships GNOME 50, Wayland only (no Xorg session).

## Decision

- Use Ubuntu's GNOME 50 on Wayland with gdm3, PipeWire/WirePlumber, BlueZ,
  NetworkManager and gnome-initial-setup. HANNAH writes no compositor or shell.
- HANNAH integrates through:
  - the HANNAH desktop app (the Electron `.deb`), started minimized to the tray at login;
  - a global shortcut, Super+Space, as a GNOME custom keybinding in the dconf
    defaults, running `hannah-os ask --gui` (which opens `hannah://ask`);
  - desktop notifications from the app;
  - Nautilus scripts: "Ask HANNAH about these files", "Organize with HANNAH";
  - GNOME's polkit agent, for privileged actions requested through the broker (ADR 0007);
  - a GNOME Shell extension, later (not written).
- gnome-initial-setup stays; HANNAH's own first run happens in the app.

## Consequences

- Wayland gives apps no global key grabs or screen reading; HANNAH uses
  GNOME's keybinding settings and the desktop portals instead.
- Shell extensions break between GNOME versions, so nothing essential lives in one.
- The app must handle `hannah://ask` and a start-hidden flag; neither exists
  yet in `client/electron-main.ts`.

## Alternatives

- An own compositor (wlroots, Smithay): years to reach GNOME's accessibility, input and HiDPI support.
- KDE Plasma: capable, but not Ubuntu's default desktop.
