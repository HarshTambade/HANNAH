package com.hannah.companion;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;

import com.hannah.companion.HannahControlPolicy.Decision;
import com.hannah.companion.HannahControlPolicy.Target;
import com.hannah.companion.HannahControlPolicy.Verdict;

import org.junit.Test;

/** The phone-control rules, run with ./gradlew testSideloadDebugUnitTest (no device needed). */
public class HannahControlPolicyTest {

    private static final String OWN = "com.hannah.companion";
    private static final String ASK = HannahControlPolicy.MODE_ASK;
    private static final String AUTO = HannahControlPolicy.MODE_AUTOPILOT;

    private static Decision press(String mode, String pkg, String label) {
        return HannahControlPolicy.decide(mode, "click", pkg, OWN, "Chats\n" + label, "Chats", new Target(label, "", "", false, false), null, false);
    }

    private static Decision type(String mode, String pkg, Target field, boolean typedHere) {
        return HannahControlPolicy.decide(mode, "set-text", pkg, OWN, "New message", "WhatsApp", field, null, typedHere);
    }

    @Test
    public void neverActsInHannahItselfOrTheSystemsSecurityPrompts() {
        for (String pkg : new String[] { OWN, "com.android.systemui", "com.google.android.permissioncontroller", "com.android.packageinstaller", "com.google.android.gms", "com.android.credentialmanager" }) {
            assertNotNull(pkg, HannahControlPolicy.refusedApp(pkg, OWN));
            assertEquals(pkg, Verdict.REFUSE, press(AUTO, pkg, "OK").verdict);
        }
    }

    @Test
    public void neverActsInPasswordManagersAuthenticatorsOrMoneyApps() {
        String[] refused = {
            "com.x8bit.bitwarden", "com.onepassword.android", "com.lastpass.lpandroid", "com.kunzisoft.keepass.free", "proton.android.pass",
            "com.google.android.apps.authenticator2", "com.azure.authenticator", "com.authy.authy",
            "com.google.android.apps.walletnfcrel", "com.google.android.apps.nbu.paisa.user", "com.phonepe.app", "net.one97.paytm", "com.paypal.android.p2pmobile",
            "com.chase.sig.android", "com.sbi.lotusintouch", "com.snapwork.hdfc", "com.coinbase.android", "com.binance.dev", "com.squareup.cash", "com.revolut.revolut",
        };
        for (String pkg : refused) {
            assertNotNull(pkg, HannahControlPolicy.refusedApp(pkg, OWN));
            Decision opening = HannahControlPolicy.decide(AUTO, "open-app", "com.whatsapp", OWN, "", "", null, pkg, false);
            assertEquals(pkg, Verdict.REFUSE, opening.verdict);
            assertEquals("REFUSED_APP", opening.code);
        }
        for (String pkg : new String[] { "com.whatsapp", "com.spotify.music", "com.google.android.youtube", "com.instagram.android", "com.google.android.apps.maps", "com.android.chrome", "com.google.android.apps.photos", "com.android.settings", "com.purchasely.demo" }) {
            assertNull(pkg, HannahControlPolicy.refusedApp(pkg, OWN));
        }
    }

    @Test
    public void codeCaptchaAndCardScreensAreNeverReadOrUsed() {
        String[] screens = {
            "Enter the 6-digit code we sent to +91 98xxxx", "Your OTP is 482913", "I'm not a robot", "Use your passkey to sign in", "Two-factor authentication",
            "Card number\nExpiry date\nCVV", "Enter UPI PIN", "Net banking",
        };
        for (String screen : screens) {
            assertNotNull(screen, HannahControlPolicy.blockedScreen("com.whatsapp", screen, ""));
            Decision decision = HannahControlPolicy.decide(AUTO, "scroll", "com.android.chrome", OWN, screen, "", null, null, false);
            assertEquals(screen, Verdict.REFUSE, decision.verdict);
        }
        assertNull(HannahControlPolicy.blockedScreen("com.whatsapp", "Aman\nSee you at 6\nType a message", "WhatsApp"));
    }

    @Test
    public void goingBackHomeOrToRecentsIsAlwaysAllowedEvenFromABlockedScreen() {
        for (String action : new String[] { "back", "home", "recents" }) {
            assertEquals(Verdict.ALLOW, HannahControlPolicy.decide(ASK, action, "com.phonepe.app", OWN, "Enter UPI PIN", "", null, null, false).verdict);
        }
    }

    @Test
    public void passwordAndCodeFieldsAreNeverTouched() {
        assertEquals("SECURE_FIELD", type(AUTO, "com.whatsapp", new Target("", "Password", "", true, true), true).code);
        assertEquals("HUMAN_CHECK", type(AUTO, "com.whatsapp", new Target("", "", "com.app:id/otp_input", false, true), true).code);
        assertEquals("HUMAN_CHECK", type(AUTO, "com.whatsapp", new Target("", "Verification code", "", false, true), true).code);
    }

    @Test
    public void payingAndDeletingAskInEveryModeIncludingAutopilot() {
        for (String mode : new String[] { ASK, AUTO }) {
            for (String label : new String[] { "Pay now", "Place order", "Buy", "Proceed to checkout", "Send money", "Delete chat", "Uninstall", "Clear data" }) {
                assertEquals(mode + " " + label, Verdict.ASK, press(mode, "com.amazon.mShop.android.shopping", label).verdict);
            }
        }
    }

    @Test
    public void settingsAndThePlayStoreAskEveryTimeAndSecurityPagesAreRefused() {
        assertEquals(Verdict.ASK, HannahControlPolicy.decide(AUTO, "click", "com.android.settings", OWN, "Display\nDark theme", "Display", new Target("Dark theme", "", "", false, false), null, false).verdict);
        assertEquals(Verdict.ASK, HannahControlPolicy.decide(AUTO, "click", "com.android.vending", OWN, "Spotify", "Spotify", new Target("Open", "", "", false, false), null, false).verdict);
        assertEquals(Verdict.ASK, HannahControlPolicy.decide(AUTO, "open-app", OWN, OWN, "", "", null, "com.android.settings", false).verdict);
        // The main Settings list mentions Security and Accounts: it stays usable, but those entries and pages don't.
        String mainList = "Settings\nNetwork & internet\nDisplay\nSecurity & privacy\nPasswords & accounts";
        assertEquals(Verdict.ASK, HannahControlPolicy.decide(AUTO, "click", "com.android.settings", OWN, mainList, "Settings\nSearch settings", new Target("Display", "", "", false, false), null, false).verdict);
        assertEquals("SECURITY_SETTINGS", HannahControlPolicy.decide(AUTO, "click", "com.android.settings", OWN, mainList, "Settings\nSearch settings", new Target("Security & privacy", "", "", false, false), null, false).code);
        assertEquals("SECURITY_SETTINGS", HannahControlPolicy.decide(AUTO, "scroll", "com.android.settings", OWN, "Screen lock\nFingerprint", "Security", null, null, false).code);
        assertEquals("SECURITY_SETTINGS", HannahControlPolicy.decide(AUTO, "click", "com.android.settings", OWN, "Use HANNAH phone control", "Accessibility", new Target("HANNAH phone control", "", "", false, false), null, false).code);
    }

    @Test
    public void askModeAsksBeforeOpeningAppsTypingFirstAndSendingAutopilotDoesNot() {
        assertEquals(Verdict.ASK, HannahControlPolicy.decide(ASK, "open-app", OWN, OWN, "", "", null, "com.whatsapp", false).verdict);
        assertEquals(Verdict.ALLOW, HannahControlPolicy.decide(AUTO, "open-app", OWN, OWN, "", "", null, "com.whatsapp", false).verdict);

        Target field = new Target("", "Message", "com.whatsapp:id/entry", false, true);
        assertEquals(Verdict.ASK, type(ASK, "com.whatsapp", field, false).verdict);
        assertEquals(Verdict.ALLOW, type(ASK, "com.whatsapp", field, true).verdict);
        assertEquals(Verdict.ALLOW, type(AUTO, "com.whatsapp", field, false).verdict);

        assertEquals(Verdict.ASK, press(ASK, "com.whatsapp", "Send").verdict);
        assertEquals(Verdict.ALLOW, press(AUTO, "com.whatsapp", "Send").verdict);
        assertEquals(Verdict.ALLOW, press(ASK, "com.whatsapp", "Aman").verdict);
        assertEquals(Verdict.ALLOW, HannahControlPolicy.decide(ASK, "scroll", "com.whatsapp", OWN, "Chats", "Chats", null, null, false).verdict);
    }

    @Test
    public void iconButtonsAreJudgedByTheirViewIdToo() {
        assertEquals("btn delete Chat", HannahControlPolicy.idWords("com.app:id/btn_deleteChat"));
        // No text, only an id: paying and deleting still ask in autopilot, sending asks in ask mode.
        for (String id : new String[] { "com.shop:id/pay_button", "com.shop:id/buyNow", "com.app:id/menu_delete", "com.app:id/action_uninstall" }) {
            assertEquals(id, Verdict.ASK, HannahControlPolicy.decide(AUTO, "click", "com.shop", OWN, "Cart", "Cart", new Target("", "", id, false, false), null, false).verdict);
        }
        assertEquals(Verdict.ASK, HannahControlPolicy.decide(ASK, "click", "com.whatsapp", OWN, "Chats", "Chats", new Target("", "", "com.whatsapp:id/send", false, false), null, false).verdict);
        assertEquals(Verdict.ALLOW, HannahControlPolicy.decide(AUTO, "click", "com.whatsapp", OWN, "Chats", "Chats", new Target("", "", "com.whatsapp:id/send", false, false), null, false).verdict);
        // "payment_history" is not "pay": only whole words count.
        assertEquals(Verdict.ALLOW, HannahControlPolicy.decide(AUTO, "click", "com.shop", OWN, "Orders", "Orders", new Target("", "", "com.shop:id/payment_history", false, false), null, false).verdict);
    }

    @Test
    public void unknownActionsAreRefused() {
        assertEquals("INVALID", HannahControlPolicy.decide(AUTO, "swipe-notifications", "com.whatsapp", OWN, "", "", null, null, false).code);
    }
}
