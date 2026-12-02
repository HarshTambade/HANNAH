# ADR 0012: Desktop Alpha shell layer — a GNOME Shell extension, not a fork

- Status: Accepted (2026-12-02)

## Context

HANNAH OS Desktop Alpha needs HANNAH to be present in the desktop itself, not
only in an app window: a top-bar presence with the assistant's state, a way
to pause the assistant at any moment, a visible sign while the microphone is
listening, and (for context awareness) the active app, but only while the
person has visibly allowed it. It also needs a clean handoff from GNOME's
first-boot setup to HANNAH's own first run.

ADR 0006 chose Ubuntu's GNOME 50 on Wayland and deferred a Shell extension.
Before this decision the desktop edition had only dconf defaults, an
autostart entry and Nautilus scripts. Wayland gives ordinary apps no way to
see which window has focus, so an app cannot provide active-app context on
its own.

## Decision

- HANNAH sits above GNOME through a GNOME Shell extension,
  `hannah@os.hannah` (`/usr/share/gnome-shell/extensions/hannah@os.hannah`,
  `shell-version` `["50"]`), enabled for every account through the dconf
  default `org/gnome/shell/enabled-extensions`. No compositor fork, no
  patched gnome-shell: the normal desktop stays.
- The extension adds a top-bar menu:
  - the assistant's state, read from `hannah-os assistant status --json`
    (`{"paused": bool, "listening": bool}`; a `state` field of `paused` or
    `listening` is accepted too) every five seconds while that command
    answers, every sixty seconds while it does not, and at once when the
    menu opens. Each read starts a Python process; a D-Bus signal from the
    assistant should replace this poll once the assistant has one;
  - **Open HANNAH**, which runs `/usr/libexec/hannah/start-desktop-app`;
  - **Pause assistant**, which runs `hannah-os assistant pause` or `resume`;
  - a microphone line, plus a microphone icon in the top bar while HANNAH
    is listening;
  - **Share active app with HANNAH**, off by default. While on, an eye icon
    stays in the top bar and the focused app id and window title are
    published on the session bus as properties of
    `org.hannah.Shell.Context` (`org.hannah.Shell`, `/org/hannah/Shell`):
    `SharingEnabled`, `FocusedAppId`, `FocusedWindowTitle`. While off, the
    extension does not track windows and the properties are empty.
- The switch is stored in `$XDG_STATE_HOME/hannah/context-sharing.json`
  (0600). The extension watches that file (`Gio.FileMonitor`), so a change
  from another writer turns focus tracking on or off and updates the switch
  and eye icon. Both sides count the switch as on only when the file is a
  regular file owned by the user with no group or other permissions.
  `hannah_os/intelligence/context.py` reads it: `context_snapshot()`
  calls its reader (in the image, `busctl_reader()`, which reads the D-Bus
  properties) only when the switch is on, and returns `{"shared": false}`
  otherwise.
- **Not wired yet:** nothing in the platform calls `context_snapshot()` or
  `busctl_reader()`. The Intelligence Service (`intelligence/server.py`,
  `pipeline.py`) does not attach the snapshot to requests, so the published
  context reaches no part of HANNAH in this build. Wiring it in, with a test
  that a request carries `{"shared": false}` by default, is a follow-up for
  the Intelligence Service, outside this GNOME package (P09).
- Every command the extension runs is an argument vector through
  `Gio.Subprocess`; it never starts a shell and holds no secrets. When
  `hannah-os assistant` is missing or fails, the menu says the assistant
  controls are unavailable and the Pause switch is disabled.
- First-run handoff: gdm runs gnome-initial-setup while no account exists;
  it handles language, network and the account. At the first login,
  `start-desktop-app` drops `--hidden` while
  `~/.local/state/hannah/firstrun.done` is absent, so the HANNAH app opens
  its window and runs HANNAH's own first run (privacy, AI providers, local
  model, voice, character). The app must write that file when the person
  finishes, and after that it would start in the tray. **Not yet
  implemented:** no code writes `firstrun.done` today, so the window opens
  at every login until the app-side write lands (follow-up with the app's
  first run, P04).
- `assemble.py` installs the platform's `data/gnome-shell/search-providers`
  and `data/dbus-1/services` on editions with a desktop, when they exist.
- The desktop image installs at-spi2-core, gir1.2-atspi-2.0 and python3-gi
  for the computer-use helper, which reads app controls over AT-SPI.

## Consequences

- None of this has run in a GNOME session. The extension was checked only
  for syntax (`node --check`) and by static text checks for the rules above
  in `hannah-os/images/tests/test_editions.py` (no GJS runtime is available,
  so no behaviour of the extension is tested; a gjs-based test belongs in CI
  once one is); `context.py` is unit-tested
  with a fake reader and a fake busctl. It needs a run on a real GNOME 50
  desktop (or a VM built by CI) before Desktop Alpha ships.
- Shell extensions break between GNOME versions. The extension declares
  only `"50"` and must be re-checked on each GNOME release. Nothing
  essential depends on it: HANNAH keeps working without it (Super+Space,
  the app, the tray); only the top-bar controls and active-app context
  are lost.
- While sharing is on, `FocusedAppId` and `FocusedWindowTitle` are readable
  properties, so any client on the person's session bus can read them, not
  only HANNAH. Window titles can contain document names and email subjects.
  The file check in `context.py` protects only HANNAH's own reader. This is
  the same trust level as the session bus itself, sharing is off by default,
  and while on it is visibly on (eye icon) the whole time; the person can
  turn it off from the same menu. Restricting the read to HANNAH (a method
  call that checks the caller instead of readable properties) is a possible
  later hardening.
- The app must write `~/.local/state/hannah/firstrun.done` when its first
  run finishes, or it opens its window at every login.
- `hannah-os assistant pause|resume|status --json` is a contract with the
  platform CLI (P07, OS-side global pause). It does not exist yet, so in
  this build the menu always shows "unavailable" and the Pause switch stays
  disabled; P07 is a blocker for the Pause control working.

## Alternatives

- Fork gnome-shell or mutter, or write an own compositor: full control of
  the panel and focus, but HANNAH would carry GNOME's accessibility, input,
  HiDPI and security fixes forever. Rejected; the master requirement also
  says no compositor fork.
- Only a tray icon from the Electron app (StatusNotifierItem): GNOME has no
  tray without an extension, and an app cannot see the focused window on
  Wayland, so neither the presence nor the context would work.
- Read the focused window over AT-SPI from the Intelligence Service: works
  only for accessible apps, and gives the person no visible switch or
  indicator in the shell.
- Context sharing on by default with an opt-out: rejected; context
  awareness is allowed only with visible user control.
