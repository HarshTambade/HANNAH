/** The home's real sources: the app's existing clients, nothing new. */
import workforce from "../../services/Workforce";
import { Projects } from "../../services/Projects";
import { HannahOS, hasHannahOSBridge } from "../../services/HannahOS";
import { Devices } from "../../services/Devices";
import { isAccountSession } from "../../services/api";
import type { HomeDeps } from "../../services/desktopHome";

export const homeDeps: HomeDeps = {
  signedIn: () => isAccountSession(),
  workforce: {
    tasks: () => workforce.tasks(),
    bots: () => workforce.bots(),
    approvals: (status = "pending") => workforce.approvals(status),
    notifications: () => workforce.notifications(),
  },
  projects: { list: () => Projects.list(), chats: () => Projects.chats() },
  hannahOS: { hasBridge: hasHannahOSBridge, available: () => HannahOS.available(), summary: () => HannahOS.summary() },
  devices: { inventory: () => Devices.inventory() },
};
