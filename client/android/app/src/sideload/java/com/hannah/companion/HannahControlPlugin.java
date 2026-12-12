package com.hannah.companion;

import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.os.Build;
import android.provider.Settings;

import com.getcapacitor.JSObject;
import com.getcapacitor.PermissionState;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;

import org.json.JSONException;
import org.json.JSONObject;

/**
 * The web layer's handle on HannahControlService (sideload build only; the
 * Play build doesn't register this plugin, so the app sees no phone control).
 *
 * The web page can ask; only native code says yes. Starting a session and
 * turning autopilot on each show a native dialog the page can't press, and
 * every action is checked again by HannahControlPolicy in the service.
 * Stopping and going back to "ask" mode need no dialog: they only take
 * permission away.
 */
@CapacitorPlugin(
    name = "HannahControl",
    permissions = { @Permission(alias = "notifications", strings = { "android.permission.POST_NOTIFICATIONS" }) }
)
public class HannahControlPlugin extends Plugin {

    @Override
    public void load() {
        HannahControlService.listener = (state) -> notifyListeners("state", toJS(state));
    }

    /** The autopilot question while it's on screen. */
    private AlertDialog autopilotDialog;

    @Override
    protected void handleOnDestroy() {
        HannahControlService.listener = null;
        // A dialog left behind by a closed activity would never answer, and phone control waits while one is open.
        if (autopilotDialog != null) autopilotDialog.dismiss();
    }

    private static JSObject toJS(JSONObject json) {
        try {
            return JSObject.fromJSONObject(json);
        } catch (JSONException error) {
            return new JSObject();
        }
    }

    private HannahControlService service(PluginCall call) {
        HannahControlService service = HannahControlService.instance;
        if (service == null) call.reject("Turn on HANNAH in Android's Accessibility settings first (Settings → Phone control → Turn on).", "NOT_ENABLED");
        return service;
    }

    @PluginMethod
    public void status(PluginCall call) {
        JSObject state = toJS(HannahControlService.state(getContext()));
        state.put("build", "sideload");
        call.resolve(state);
    }

    /** Android's Accessibility settings, where the person turns the service on or off. */
    @PluginMethod
    public void openSettings(PluginCall call) {
        try {
            Intent intent = new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            getContext().startActivity(intent);
            call.resolve();
        } catch (ActivityNotFoundException error) {
            call.reject("This phone has no Accessibility settings screen.", "NO_SETTINGS");
        }
    }

    @PluginMethod
    public void setMode(PluginCall call) {
        String mode = call.getString("mode", HannahControlPolicy.MODE_ASK);
        if (!HannahControlPolicy.MODE_AUTOPILOT.equals(mode)) {
            HannahControlService.saveMode(getContext(), HannahControlPolicy.MODE_ASK);
            call.resolve(new JSObject().put("mode", HannahControlPolicy.MODE_ASK));
            return;
        }
        if (getActivity() == null) {
            call.reject("Open HANNAH to turn on autopilot.", "NO_ACTIVITY");
            return;
        }
        getActivity().runOnUiThread(() -> {
            if (autopilotDialog != null && autopilotDialog.isShowing()) {
                call.reject("The autopilot question is already on screen.", "BUSY");
                return;
            }
            boolean[] answered = { false };
            boolean[] closed = { false };
            // While this is on screen HannahControlService does nothing: a fallback tap is a real touch and could land on it.
            Runnable close = () -> {
                if (closed[0]) return;
                closed[0] = true;
                HannahControlService.questionsOpen.decrementAndGet();
            };
            AlertDialog dialog = new AlertDialog.Builder(getActivity())
                .setTitle("Turn on autopilot?")
                .setMessage("HANNAH will stop asking before ordinary steps while she uses your phone: opening apps, typing, and buttons that send or post.\n\n"
                    + "She still asks before paying, buying, deleting, and anything in Settings or the Play Store, and she never acts in banking, payment or password apps, on security settings, or on code and CAPTCHA screens.\n\n"
                    + "Every step is in Settings → Phone control, and Stop in the notification ends it at once.")
                .setPositiveButton("Turn on autopilot", (d, which) -> {
                    answered[0] = true;
                    close.run();
                    HannahControlService.saveMode(getContext(), HannahControlPolicy.MODE_AUTOPILOT);
                    call.resolve(new JSObject().put("mode", HannahControlPolicy.MODE_AUTOPILOT));
                })
                .setNegativeButton("Keep asking", (d, which) -> {
                    answered[0] = true;
                    close.run();
                    call.resolve(new JSObject().put("mode", HannahControlService.savedMode(getContext())));
                })
                .create();
            dialog.setOnDismissListener((d) -> {
                close.run();
                if (autopilotDialog == d) autopilotDialog = null;
                if (!answered[0]) call.resolve(new JSObject().put("mode", HannahControlService.savedMode(getContext())));
            });
            if (dialog.getWindow() != null) dialog.getWindow().getDecorView().setFilterTouchesWhenObscured(true);
            HannahControlService.questionsOpen.incrementAndGet();
            autopilotDialog = dialog;
            try {
                dialog.show();
            } catch (RuntimeException error) {
                close.run();
                autopilotDialog = null;
                call.reject("Android couldn't show the autopilot question.", "FAILED");
            }
        });
    }

    @PluginMethod
    public void start(PluginCall call) {
        if (service(call) == null) return;
        // The ongoing notification with Stop is the person's way out: no notifications, no session.
        if (Build.VERSION.SDK_INT >= 33 && getPermissionState("notifications") != PermissionState.GRANTED) {
            requestPermissionForAlias("notifications", call, "notificationsAnswered");
            return;
        }
        startSession(call);
    }

    @PermissionCallback
    private void notificationsAnswered(PluginCall call) {
        if (Build.VERSION.SDK_INT >= 33 && getPermissionState("notifications") != PermissionState.GRANTED) {
            call.reject("Notifications weren't allowed. Android needs them to show that HANNAH is using your phone, with a Stop button.", "NOTIFICATIONS_DENIED");
            return;
        }
        startSession(call);
    }

    private void startSession(PluginCall call) {
        HannahControlService service = service(call);
        if (service == null) return;
        Integer minutes = call.getInt("minutes", 10);
        service.startSession(call.getString("reason", ""), minutes == null ? 10 : minutes, (ok, code, message) -> {
            if (!ok) {
                call.reject(message, code);
                return;
            }
            JSObject result = toJS(HannahControlService.state(getContext()));
            result.put("started", true);
            call.resolve(result);
        });
    }

    @PluginMethod
    public void stop(PluginCall call) {
        HannahControlService.stopSession("You stopped it in HANNAH.");
        call.resolve(new JSObject().put("active", false));
    }

    @PluginMethod
    public void observe(PluginCall call) {
        HannahControlService service = service(call);
        if (service == null) return;
        service.run(() -> {
            try {
                call.resolve(toJS(service.observe()));
            } catch (HannahControlService.ControlException error) {
                call.reject(error.getMessage(), error.code);
            } catch (RuntimeException error) {
                call.reject("HANNAH couldn't read the screen: " + error.getMessage(), "FAILED");
            }
        });
    }

    @PluginMethod
    public void act(PluginCall call) {
        HannahControlService service = service(call);
        if (service == null) return;
        JSObject options = call.getData();
        service.run(() -> {
            try {
                call.resolve(toJS(service.act(options)));
            } catch (HannahControlService.ControlException error) {
                call.reject(error.getMessage(), error.code);
            } catch (RuntimeException error) {
                call.reject("HANNAH couldn't do that: " + error.getMessage(), "FAILED");
            }
        });
    }

    @PluginMethod
    public void apps(PluginCall call) {
        HannahControlService service = service(call);
        if (service == null) return;
        String query = call.getString("query", "");
        service.run(() -> call.resolve(new JSObject().put("apps", service.apps(query))));
    }

    @PluginMethod
    public void log(PluginCall call) {
        call.resolve(new JSObject().put("entries", HannahControlService.logEntries()));
    }
}
