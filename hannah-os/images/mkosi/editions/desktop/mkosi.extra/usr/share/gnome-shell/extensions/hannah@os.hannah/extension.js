// HANNAH in GNOME Shell's top bar (GNOME 50, ESM extension).
//
// The panel menu shows the assistant's state and has:
//   - Open HANNAH: starts the HANNAH desktop app (/usr/libexec/hannah/start-desktop-app);
//   - Pause assistant: runs `hannah-os assistant pause` / `resume`, and reads
//     `hannah-os assistant status --json` every 5 seconds while it answers,
//     every 60 seconds while it does not (that CLI is a P07 contract that does
//     not exist yet, so in this build the menu shows "unavailable"), and at
//     once when the menu opens;
//   - a microphone line, and a microphone icon in the top bar while HANNAH is listening;
//   - Share active app with HANNAH: off by default. While on, an eye icon shows
//     in the top bar and the focused app id and window title are published on
//     the session bus (org.hannah.Shell, /org/hannah/Shell,
//     org.hannah.Shell.Context) for the Intelligence Service
//     (hannah_os/intelligence/context.py). While off, nothing about windows
//     is tracked or published. The switch file is watched, so a change made
//     by another writer (context.py's set_sharing) turns tracking on or off
//     here too. While on, any client on the session bus can read these
//     properties, window titles included (ADR 0012).
//
// Every command is an argument vector through Gio.Subprocess: never a shell.
// The extension holds no tokens or other secrets. When `hannah-os assistant`
// is missing or fails, the menu says the assistant controls are unavailable
// and the Pause switch is disabled; it never pretends.
//
// NOT VERIFIED: this extension has not run in a GNOME session. It was written
// against GNOME 50's extension API and checked only for syntax (node --check)
// and for the rules above, by hannah-os/images/tests/test_editions.py.
// See hannah-os/adr/0012-desktop-alpha-shell-layer.md.

import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import GObject from 'gi://GObject';
import Shell from 'gi://Shell';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

const HANNAH_CLI = 'hannah-os';
const OPEN_APP = ['/usr/libexec/hannah/start-desktop-app'];
const STATUS_SECONDS = 5;
const UNAVAILABLE_SECONDS = 60;
const MAX_FIELD = 200;
const BUS_NAME = 'org.hannah.Shell';
const OBJECT_PATH = '/org/hannah/Shell';
const CONTEXT_IFACE = `<node>
  <interface name="org.hannah.Shell.Context">
    <property name="SharingEnabled" type="b" access="read"/>
    <property name="FocusedAppId" type="s" access="read"/>
    <property name="FocusedWindowTitle" type="s" access="read"/>
  </interface>
</node>`;

// The switch context.py reads: $XDG_STATE_HOME/hannah/context-sharing.json, mode 0600.
function sharingFile() {
    return Gio.File.new_for_path(GLib.build_filenamev([GLib.get_user_state_dir(), 'hannah', 'context-sharing.json']));
}

// Same rule as context.py: on only when the file is a regular file owned by
// this user with no group or other permissions, and says shareActiveApp: true.
function readSharing() {
    try {
        const file = sharingFile();
        const info = file.query_info('standard::type,unix::mode,owner::user',
            Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, null);
        if (info.get_file_type() !== Gio.FileType.REGULAR)
            return false;
        if ((info.get_attribute_uint32('unix::mode') & 0o077) !== 0)
            return false;
        if (info.get_attribute_string('owner::user') !== GLib.get_user_name())
            return false;
        const [ok, bytes] = file.load_contents(null);
        if (!ok)
            return false;
        const data = JSON.parse(new TextDecoder().decode(bytes));
        return data?.shareActiveApp === true;
    } catch {
        return false;
    }
}

function writeSharing(enabled) {
    const file = sharingFile();
    GLib.mkdir_with_parents(file.get_parent().get_path(), 0o700);
    const body = new TextEncoder().encode(`${JSON.stringify({shareActiveApp: enabled})}\n`);
    file.replace_contents(body, null, false,
        Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, null);
}

function clean(text) {
    return String(text ?? '').replace(/[\u0000-\u001f\u007f]/g, ' ').trim().slice(0, MAX_FIELD);
}

// Run argv (no shell) and call done({ok, stdout, stderr, error}).
function run(argv, cancellable, done) {
    let proc;
    try {
        proc = Gio.Subprocess.new(argv, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE);
    } catch (e) {
        done({ok: false, stdout: '', stderr: '', error: e.message});
        return;
    }
    proc.communicate_utf8_async(null, cancellable, (p, res) => {
        try {
            const [, stdout, stderr] = p.communicate_utf8_finish(res);
            done({ok: p.get_successful(), stdout: stdout ?? '', stderr: stderr ?? '', error: null});
        } catch (e) {
            if (!e.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                done({ok: false, stdout: '', stderr: '', error: e.message});
        }
    });
}

// What the Context D-Bus interface reads. Empty while sharing is off.
class ContextState {
    constructor() {
        this.sharing = false;
        this.appId = '';
        this.title = '';
    }

    get SharingEnabled() {
        return this.sharing;
    }

    get FocusedAppId() {
        return this.sharing ? this.appId : '';
    }

    get FocusedWindowTitle() {
        return this.sharing ? this.title : '';
    }
}

const HannahIndicator = GObject.registerClass(
class HannahIndicator extends PanelMenu.Button {
    _init(context) {
        super._init(0.0, 'HANNAH');
        this._context = context;
        this._cancellable = new Gio.Cancellable();

        const box = new St.BoxLayout({style_class: 'panel-status-indicators-box hannah-indicators'});
        this._stateIcon = new St.Icon({icon_name: 'hannah', style_class: 'system-status-icon hannah-state'});
        this._micIcon = new St.Icon({icon_name: 'audio-input-microphone-symbolic',
            style_class: 'system-status-icon hannah-listening', visible: false});
        this._shareIcon = new St.Icon({icon_name: 'view-reveal-symbolic',
            style_class: 'system-status-icon hannah-sharing', visible: false});
        box.add_child(this._stateIcon);
        box.add_child(this._micIcon);
        box.add_child(this._shareIcon);
        this.add_child(box);

        this._stateItem = new PopupMenu.PopupMenuItem('Assistant: checking…', {reactive: false});
        this.menu.addMenuItem(this._stateItem);

        const open = new PopupMenu.PopupMenuItem('Open HANNAH');
        open.connect('activate', () => this._openApp());
        this.menu.addMenuItem(open);
        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        this._pauseItem = new PopupMenu.PopupSwitchMenuItem('Pause assistant', false);
        this._pauseItem.setSensitive(false);
        this._pauseItem.connect('toggled', (_item, state) => this._setPaused(state));
        this.menu.addMenuItem(this._pauseItem);

        this._micItem = new PopupMenu.PopupMenuItem('Microphone: unknown', {reactive: false});
        this.menu.addMenuItem(this._micItem);
        this.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        this._shareItem = new PopupMenu.PopupSwitchMenuItem('Share active app with HANNAH', false);
        this._shareItem.connect('toggled', (_item, state) => this._setSharing(state));
        this.menu.addMenuItem(this._shareItem);
        this._shareNote = new PopupMenu.PopupMenuItem('Off: HANNAH does not see which app you use', {reactive: false});
        this.menu.addMenuItem(this._shareNote);

        this._showSharing(this._context.sharing);
        this._timer = 0;
        this._polling = false;
        this._refresh();
        this.menu.connect('open-state-changed', (_menu, open) => {
            if (open)
                this._refresh();
        });
    }

    set onSharingChanged(callback) {
        this._onSharingChanged = callback;
    }

    _openApp() {
        try {
            Gio.Subprocess.new(OPEN_APP, Gio.SubprocessFlags.NONE);
        } catch (e) {
            Main.notify('HANNAH', `Could not open HANNAH: ${e.message}`);
        }
    }

    _unavailable(reason) {
        this._stateItem.label.text = `Assistant controls unavailable: ${clean(reason) || 'no answer from hannah-os'}`;
        this._pauseItem.setSensitive(false);
        this._micItem.label.text = 'Microphone: unknown';
        this._micIcon.visible = false;
        this._stateIcon.icon_name = 'hannah';
    }

    // The next status read: soon while the CLI answers (the listening icon
    // depends on it), rarely while it does not.
    _schedule(seconds) {
        if (this._timer)
            GLib.source_remove(this._timer);
        this._timer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, seconds, () => {
            this._timer = 0;
            this._refresh();
            return GLib.SOURCE_REMOVE;
        });
    }

    _refresh() {
        if (this._polling)
            return;
        this._polling = true;
        run([HANNAH_CLI, 'assistant', 'status', '--json'], this._cancellable, result => {
            this._polling = false;
            if (this._cancellable.is_cancelled())
                return;
            let status = null;
            if (!result.ok) {
                this._unavailable(result.error || result.stderr);
            } else {
                try {
                    status = JSON.parse(result.stdout);
                } catch {
                    this._unavailable('hannah-os assistant status did not return JSON');
                }
            }
            if (status !== null)
                this._showStatus(status);
            this._schedule(status !== null ? STATUS_SECONDS : UNAVAILABLE_SECONDS);
        });
    }

    _showStatus(status) {
        const paused = status?.paused === true || status?.state === 'paused';
        const listening = !paused && (status?.listening === true || status?.state === 'listening');
        this._stateItem.label.text = paused ? 'Assistant: paused' : listening ? 'Assistant: listening' : 'Assistant: on';
        this._stateIcon.icon_name = paused ? 'media-playback-pause-symbolic' : 'hannah';
        this._pauseItem.setSensitive(true);
        this._pauseItem.setToggleState(paused);
        this._micIcon.visible = listening;
        this._micItem.label.text = listening ? 'Microphone: HANNAH is listening' : 'Microphone: not listening';
    }

    _setPaused(paused) {
        this._pauseItem.setSensitive(false);
        run([HANNAH_CLI, 'assistant', paused ? 'pause' : 'resume'], this._cancellable, result => {
            if (this._cancellable.is_cancelled())
                return;
            if (!result.ok) {
                this._pauseItem.setToggleState(!paused);
                this._unavailable(result.error || result.stderr);
                return;
            }
            this._refresh();
        });
    }

    _setSharing(enabled) {
        try {
            writeSharing(enabled);
        } catch (e) {
            this._shareItem.setToggleState(!enabled);
            this._shareNote.label.text = `Could not save the setting: ${clean(e.message)}`;
            return;
        }
        this._showSharing(enabled);
        this._onSharingChanged?.(enabled);
    }

    showSharing(enabled) {
        this._showSharing(enabled);
    }

    _showSharing(enabled) {
        this._shareItem.setToggleState(enabled);
        this._shareIcon.visible = enabled;
        this._shareNote.label.text = enabled
            ? 'On: HANNAH can see the focused app and window title'
            : 'Off: HANNAH does not see which app you use';
    }

    destroy() {
        this._cancellable.cancel();
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = 0;
        }
        super.destroy();
    }
});

export default class HannahExtension extends Extension {
    enable() {
        this._context = new ContextState();
        this._context.sharing = readSharing();
        this._dbus = Gio.DBusExportedObject.wrapJSObject(CONTEXT_IFACE, this._context);
        this._dbus.export(Gio.DBus.session, OBJECT_PATH);
        this._nameId = Gio.bus_own_name_on_connection(Gio.DBus.session, BUS_NAME, Gio.BusNameOwnerFlags.NONE, null, null);

        this._indicator = new HannahIndicator(this._context);
        this._indicator.onSharingChanged = enabled => this._sharingChanged(enabled);
        Main.panel.addToStatusArea(this.uuid, this._indicator);

        this._focusId = 0;
        this._titleId = 0;
        this._window = null;
        this._sharingChanged(this._context.sharing);

        // Follow the switch file, so another writer cannot leave the panel and
        // context.py disagreeing about whether sharing is on.
        this._monitor = sharingFile().monitor_file(Gio.FileMonitorFlags.NONE, null);
        this._monitorId = this._monitor.connect('changed', () => this._sharingFileChanged());
    }

    _sharingFileChanged() {
        if (!this._context)
            return;
        const enabled = readSharing();
        if (enabled === this._context.sharing)
            return;
        this._indicator?.showSharing(enabled);
        this._sharingChanged(enabled);
    }

    _sharingChanged(enabled) {
        this._context.sharing = enabled;
        this._unwatchFocus();
        if (enabled) {
            this._focusId = global.display.connect('notify::focus-window', () => this._focusChanged());
            this._focusChanged();
        } else {
            this._context.appId = '';
            this._context.title = '';
        }
        this._publish();
    }

    _dropWindow() {
        if (this._window && this._titleId) {
            try {
                this._window.disconnect(this._titleId);
            } catch {
                // the window is already gone
            }
        }
        this._titleId = 0;
        this._window = null;
    }

    _focusChanged() {
        this._dropWindow();
        this._window = global.display.focus_window;
        if (this._window)
            this._titleId = this._window.connect('notify::title', () => this._readWindow());
        this._readWindow();
    }

    _readWindow() {
        const win = this._window;
        const app = win ? Shell.WindowTracker.get_default().get_window_app(win) : null;
        this._context.appId = clean(app?.get_id());
        this._context.title = clean(win?.get_title());
        this._publish();
    }

    _publish() {
        this._dbus?.emit_property_changed('SharingEnabled', new GLib.Variant('b', this._context.SharingEnabled));
        this._dbus?.emit_property_changed('FocusedAppId', new GLib.Variant('s', this._context.FocusedAppId));
        this._dbus?.emit_property_changed('FocusedWindowTitle', new GLib.Variant('s', this._context.FocusedWindowTitle));
    }

    _unwatchFocus() {
        if (this._focusId)
            global.display.disconnect(this._focusId);
        this._focusId = 0;
        this._dropWindow();
    }

    disable() {
        if (this._monitor) {
            this._monitor.disconnect(this._monitorId);
            this._monitor.cancel();
            this._monitor = null;
        }
        this._unwatchFocus();
        this._indicator?.destroy();
        this._indicator = null;
        if (this._nameId) {
            Gio.bus_unown_name(this._nameId);
            this._nameId = 0;
        }
        this._dbus?.unexport();
        this._dbus = null;
        this._context = null;
    }
}
