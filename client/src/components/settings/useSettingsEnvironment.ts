import { useCallback, useEffect, useState } from "react";
import { ACCOUNT_EVENT, isAccountSession } from "../../services/api";
import { ChaosEngine } from "../../services/ChaosEngine";
import { desktopFilesAvailable } from "../../services/DesktopFiles";
import { HannahOS, hasHannahOSBridge } from "../../services/HannahOS";
import { notificationPermission } from "../../services/ReminderService";
import { COMPANION_SETTINGS_IN_BUILD, type SettingsEnvironment } from "../../services/settingsMap";

/** The settings map's environment, measured here: the desktop app, HANNAH OS and its service, the account, the build. */
export function readSettingsEnvironment(hannahOS: SettingsEnvironment["hannahOS"]): SettingsEnvironment {
  let desktopApp = false;
  try { desktopApp = desktopFilesAvailable(); } catch { /* not the desktop app */ }
  return {
    desktopApp,
    hannahOS,
    signedIn: isAccountSession(),
    devBuild: ChaosEngine.available(),
    notifications: notificationPermission() !== "unsupported",
    companionCharacter: COMPANION_SETTINGS_IN_BUILD,
  };
}

export function useSettingsEnvironment() {
  const [hannahOS, setHannahOS] = useState<SettingsEnvironment["hannahOS"]>(() => (hasHannahOSBridge() ? "checking" : "absent"));
  const [version, setVersion] = useState(0);

  const check = useCallback(async () => {
    if (!hasHannahOSBridge()) { setHannahOS("absent"); return; }
    setHannahOS("checking");
    setHannahOS((await HannahOS.available()) ? "up" : "service-down");
  }, []);
  useEffect(() => { void check(); }, [check]);

  useEffect(() => {
    const refresh = () => setVersion((value) => value + 1);
    window.addEventListener(ACCOUNT_EVENT, refresh);
    return () => window.removeEventListener(ACCOUNT_EVENT, refresh);
  }, []);

  // Read on every render; `version` only makes a sign-in or sign-out render again.
  return { env: readSettingsEnvironment(hannahOS), recheck: check, version };
}
