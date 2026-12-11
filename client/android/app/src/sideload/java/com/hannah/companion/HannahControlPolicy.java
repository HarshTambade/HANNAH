package com.hannah.companion;

import java.util.Locale;
import java.util.regex.Pattern;

/**
 * What HANNAH may do on the phone's screen. Decided here, in the app's native
 * code, so neither the web page nor the AI can talk its way past it.
 *
 * Plain Java with no Android types, so the rules are unit-tested on any
 * machine (src/testSideload). They follow the desktop's rules in
 * client/plugins/desktop-tools/electron/dist/control.mjs (NEVER_CONTROL,
 * ASK_EVERY_ACTION, HUMAN_CHECK, NEVER_PRESS and ASK_BEFORE_PRESS):
 *
 * - Never, in any mode: HANNAH's own app (she could approve her own
 *   requests), the system's permission, install and lock-screen prompts,
 *   password managers and authenticator apps, banking, payment and crypto
 *   apps, Settings pages about security, privacy, accounts or accessibility,
 *   and any screen asking for a CAPTCHA, a one-time code, a PIN or card
 *   details. Password fields are never touched. Screens like these aren't
 *   even read back to the model: a code on screen would leave the phone.
 * - Asked every time, in any mode: buttons that pay, buy or delete, and any
 *   step in Settings or the Play Store.
 * - Asked in "ask" mode only: opening an app, the first typing in each app,
 *   and buttons that send, post, sign in, accept or change something.
 *   Autopilot skips these, and only the person can turn it on, in a native
 *   dialog.
 * - Going back, home or to recent apps is always allowed: it leaves a
 *   screen without answering anything on it.
 */
final class HannahControlPolicy {

    static final String MODE_ASK = "ask";
    static final String MODE_AUTOPILOT = "autopilot";

    enum Verdict { ALLOW, ASK, REFUSE }

    static final class Decision {
        final Verdict verdict;
        final String code;
        final String why;

        private Decision(Verdict verdict, String code, String why) {
            this.verdict = verdict;
            this.code = code;
            this.why = why;
        }

        static Decision allow() { return new Decision(Verdict.ALLOW, null, null); }
        static Decision ask(String why) { return new Decision(Verdict.ASK, null, why); }
        static Decision refuse(String code, String why) { return new Decision(Verdict.REFUSE, code, why); }

        @Override public String toString() { return verdict + (code == null ? "" : " " + code) + (why == null ? "" : ": " + why); }
    }

    /** What the action points at, as observed. All fields may be empty. */
    static final class Target {
        String label = "";
        String hint = "";
        String viewId = "";
        boolean password;
        boolean editable;

        Target() {}

        Target(String label, String hint, String viewId, boolean password, boolean editable) {
            this.label = label == null ? "" : label;
            this.hint = hint == null ? "" : hint;
            this.viewId = viewId == null ? "" : viewId;
            this.password = password;
            this.editable = editable;
        }
    }

    static final String[] ACTIONS = { "click", "long-press", "set-text", "scroll", "back", "home", "recents", "open-app" };

    private static final int FLAGS = Pattern.CASE_INSENSITIVE | Pattern.UNICODE_CASE;

    // ----- apps -----

    /** The system's own prompts: permissions, installs, the lock screen, notifications and quick settings, Google sign-in and payments. */
    private static final Pattern SYSTEM_PROMPTS = Pattern.compile(
        "^(com\\.android\\.systemui|com\\.android\\.keyguard|com\\.(google\\.)?android\\.permissioncontroller|com\\.(google\\.)?android\\.packageinstaller"
            + "|com\\.android\\.credentialmanager|com\\.google\\.android\\.gms|com\\.google\\.android\\.gsf|com\\.android\\.managedprovisioning"
            + "|com\\.miui\\.securitycenter|com\\.coloros\\.safecenter|com\\.samsung\\.android\\.(lool|biometrics.*|knox.*|authfw|samsungpass.*|kgclient))$", FLAGS);
    private static final Pattern PASSWORD_MANAGERS = Pattern.compile(
        "(1password|onepassword|bitwarden|lastpass|dashlane|keepass|kunzisoft|enpass|nordpass|proton\\.android\\.pass|callpod\\.android_apps\\.keeper|roboform|passwordmanager|samsungpass)", FLAGS);
    private static final Pattern AUTHENTICATORS = Pattern.compile(
        "(authenticator|\\bauthy\\b|duomobile|freeotp|beemdevelopment\\.aegis|\\.otp\\b)", FLAGS);
    /** Banking, payment and crypto apps: distinctive words anywhere in the package, short bank names only as a whole part. */
    private static final Pattern MONEY_APPS = Pattern.compile(
        "(bank|banking|wallet|paypal|venmo|squareup\\.cash|cashapp|zelle|revolut|monzo|starlingbank|chime|transferwise|phonepe|paytm|mobikwik|bhim|razorpay|paisa|spay|samsungpay|coinbase|binance|kraken|robinhood|metamask|trustwallet|crypto|bitcoin|wellsfargo|bofa|citibank|citimobile|capitalone|barclays|hsbc|santander|lloyds|natwest|halifax|hdfc|icici|kotak|yesbank|idfc|schwab|fidelity|vanguard|etrade|zerodha|groww|upstox|klarna|afterpay"
            + "|(^|[._])(pay|upi|sbi|axis|chase|ubs|wise|n26|bunq|bbva|ing|amex|citi|affirm)([._]|$))", FLAGS);
    private static final Pattern SETTINGS_APPS = Pattern.compile("^(com\\.android\\.settings|com\\.google\\.android\\.settings\\.intelligence|com\\.samsung\\.android\\.settings.*|com\\.miui\\.settings|com\\.oplus\\.settings.*)$", FLAGS);
    /** Asked every time, in any mode. */
    private static final Pattern ASK_EVERY_ACTION_APPS = Pattern.compile("^(com\\.android\\.vending)$", FLAGS);

    /** Null if HANNAH may act in this app, otherwise why not. */
    static String refusedApp(String pkg, String ownPackage) {
        String app = pkg == null ? "" : pkg.trim();
        if (app.isEmpty()) return "HANNAH can't tell which app is on screen.";
        if (ownPackage != null && (app.equals(ownPackage) || app.startsWith(ownPackage + "."))) return "That's HANNAH herself: she never acts on her own screens or approvals.";
        if (SYSTEM_PROMPTS.matcher(app).matches()) return "That's one of Android's own security, permission or account screens.";
        if (PASSWORD_MANAGERS.matcher(app).find()) return "That's a password manager.";
        if (AUTHENTICATORS.matcher(app).find()) return "That's an authenticator app.";
        if (MONEY_APPS.matcher(app).find()) return "That looks like a banking, payment or crypto app. Money stays with you.";
        return null;
    }

    static boolean isSettings(String pkg) {
        return pkg != null && SETTINGS_APPS.matcher(pkg).matches();
    }

    static boolean asksEveryAction(String pkg) {
        return isSettings(pkg) || (pkg != null && ASK_EVERY_ACTION_APPS.matcher(pkg).matches());
    }

    // ----- screens -----

    /** Proving you're a person or that it's you: the same words as control.mjs HUMAN_CHECK, plus a phone's PIN prompts. */
    static final Pattern HUMAN_CHECK = Pattern.compile(
        "(captcha|i'?m not a robot|verify (that )?you('| a)re (a )?human|are you (a )?human|human verification|passkey|security key|one[- ]time (pass)?code|one[- ]time password|verification code|authenticat(ion|or) code|\\b2fa\\b|two[- ](factor|step)|\\botp\\b|sms code|confirmation code|\\b\\d-digit code|(login|sign[- ]in) code|enter (the |your )?code\\b)", FLAGS);
    /** Paying: card details, bank details, payment PINs. */
    static final Pattern PAYMENT_SCREEN = Pattern.compile(
        "(\\bcvv2?\\b|\\bcvc\\b|card number|card verification|expiry date|expiration date|upi pin|\\bm-?pin\\b|enter (your )?(upi |card |atm )?pin\\b|net ?banking|\\biban\\b|routing number|sort code|account number)", FLAGS);
    /** Settings pages that guard the phone or the person. */
    static final Pattern SECURITY_SETTINGS = Pattern.compile(
        "(security|privacy|password|passkey|screen lock|lock screen|fingerprint|face unlock|biometric|encryption|credential|device admin|accessibility|special app access|install unknown apps|unknown sources|developer options|\\baccounts?\\b|google account|backup|factory reset|reset options|erase all data|find my device|permission manager|app permissions|default apps|sim lock|vpn)", FLAGS);
    /** Field names that ask for a code or PIN, even when the screen doesn't say so. */
    private static final Pattern CODE_FIELD = Pattern.compile("(otp|captcha|passcode|pin_?code|\\bpin\\b|verification_?code|verify_?code|sms_?code|security_?code|cvv|cvc)", FLAGS);

    /**
     * Null if the screen may be read and used, otherwise [code, why]. heading
     * is the page's title (in Settings, the first texts on screen): the main
     * Settings list mentions Security and Accounts too, and stays usable.
     */
    static String[] blockedScreen(String pkg, String screenText, String heading) {
        String text = screenText == null ? "" : screenText;
        if (HUMAN_CHECK.matcher(text).find()) return new String[] { "HUMAN_CHECK", "This screen asks for a CAPTCHA, passkey or verification code. Proving you're a person, or that it's you, stays with you: HANNAH never reads, answers or bypasses it." };
        if (PAYMENT_SCREEN.matcher(text).find()) return new String[] { "PAYMENT_SCREEN", "This screen asks for card, bank or payment PIN details. Paying stays with you." };
        if (isSettings(pkg) && heading != null && SECURITY_SETTINGS.matcher(heading).find()) return new String[] { "SECURITY_SETTINGS", "This Settings page is about security, privacy, accounts or accessibility. HANNAH never changes those." };
        return null;
    }

    // ----- buttons -----

    /** Paying and buying: asked about every time. The same words as control.mjs NEVER_PRESS. */
    static final Pattern PAY_LABEL = Pattern.compile(
        "\\b(pay( now)?|place (your )?order|confirm (and pay|order|payment|purchase)|complete (purchase|order|payment)|buy( now)?|checkout|check out|proceed to (pay|payment|checkout)|purchase|subscribe now|donate|transfer|send money|top ?up|recharge)\\b", FLAGS);
    /** Deleting: asked about every time. */
    static final Pattern DELETE_LABEL = Pattern.compile(
        "\\b(delete|remove|uninstall|erase|clear (all|data|storage|cache|history|chat)|reset|wipe|format|discard|empty (trash|bin)|deactivate|close account|force stop)\\b", FLAGS);
    /** Changing something for you elsewhere: asked about in "ask" mode. The same words as control.mjs ASK_BEFORE_PRESS, plus a phone's. */
    static final Pattern ASK_LABEL = Pattern.compile(
        "\\b(add to (cart|bag|basket)|order|book|reserve|send|post|publish|share|comment|reply|like|follow|subscribe|join|cancel|unsubscribe|sign ?(in|up|out)|log ?(in|out)|register|submit|save|apply|accept|agree|confirm|upload|report|block|message|call|dial|forward|allow|grant|install|update|download|turn (on|off)|enable|disable)\\b", FLAGS);

    static boolean isGlobal(String action) {
        return "back".equals(action) || "home".equals(action) || "recents".equals(action);
    }

    static boolean isKnownAction(String action) {
        for (String known : ACTIONS) if (known.equals(action)) return true;
        return false;
    }

    /**
     * Decide one action. pkg and screenText describe the app and screen in
     * front right now; openPackage is the app open-app would start; typedHere
     * is true once the person allowed typing in this app this session.
     */
    static Decision decide(String mode, String action, String pkg, String ownPackage, String screenText, String heading, Target target, String openPackage, boolean typedHere) {
        if (!isKnownAction(action)) return Decision.refuse("INVALID", "HANNAH doesn't know the action “" + action + "”.");
        boolean autopilot = MODE_AUTOPILOT.equals(mode);
        if (isGlobal(action)) return Decision.allow();

        if ("open-app".equals(action)) {
            String refused = refusedApp(openPackage, ownPackage);
            if (refused != null) return Decision.refuse("REFUSED_APP", refused);
            if (asksEveryAction(openPackage)) return Decision.ask("it opens " + (isSettings(openPackage) ? "Settings, which can change how your phone works" : "the Play Store, where apps are installed and bought"));
            return autopilot ? Decision.allow() : Decision.ask("HANNAH is opening another app");
        }

        String refused = refusedApp(pkg, ownPackage);
        if (refused != null) return Decision.refuse("REFUSED_APP", refused);
        String[] blocked = blockedScreen(pkg, screenText, heading);
        if (blocked != null) return Decision.refuse(blocked[0], blocked[1]);

        Target item = target == null ? new Target() : target;
        if (item.password) return Decision.refuse("SECURE_FIELD", "That's a password field. HANNAH never touches passwords.");
        String named = (item.label + " " + item.hint + " " + item.viewId).trim();
        if (HUMAN_CHECK.matcher(named).find() || CODE_FIELD.matcher(item.hint + " " + item.viewId).find()) return Decision.refuse("HUMAN_CHECK", "That field asks for a code, PIN or CAPTCHA. That stays with you.");

        if ("scroll".equals(action)) return Decision.allow();
        if (isSettings(pkg) && SECURITY_SETTINGS.matcher(item.label).find()) return Decision.refuse("SECURITY_SETTINGS", "That opens Settings about security, privacy, accounts or accessibility. HANNAH never changes those.");

        boolean press = "click".equals(action) || "long-press".equals(action);
        // Icon buttons often have no text, only an id like "btn_delete" or "payButton": its words count too.
        String ids = idWords(item.viewId);
        String label = (item.label + " " + ids).trim().toLowerCase(Locale.ROOT);
        String shown = shorten(item.label.isEmpty() ? ids : item.label);
        if (press && PAY_LABEL.matcher(label).find()) return Decision.ask("this looks like paying or buying (“" + shown + "”)");
        if (press && DELETE_LABEL.matcher(label).find()) return Decision.ask("this looks like deleting something (“" + shown + "”)");
        if (asksEveryAction(pkg)) return Decision.ask(isSettings(pkg) ? "it's in Settings, which can change how your phone works" : "it's in the Play Store, where apps are installed and bought");
        if (autopilot) return Decision.allow();
        if (press && ASK_LABEL.matcher(label).find()) return Decision.ask("this button may send, change or publish something (“" + shown + "”)");
        if ("set-text".equals(action) && !typedHere) return Decision.ask("HANNAH hasn't typed in this app yet in this session");
        return Decision.allow();
    }

    /** "com.app:id/btn_deleteChat" → "btn delete Chat": a view id's name as words, for the label checks. */
    static String idWords(String viewId) {
        String id = viewId == null ? "" : viewId;
        int slash = id.indexOf(":id/");
        if (slash >= 0) id = id.substring(slash + 4);
        return id.replaceAll("([a-z0-9])([A-Z])", "$1 $2").replaceAll("[_\\-.]+", " ").trim();
    }

    static String shorten(String text) {
        String clean = text == null ? "" : text.replaceAll("\\s+", " ").trim();
        return clean.length() > 60 ? clean.substring(0, 59) + "…" : clean;
    }

    private HannahControlPolicy() {}
}
