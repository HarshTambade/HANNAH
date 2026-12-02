import { useState } from "react";
import { Bell } from "lucide-react";
import { notificationPermission, requestNotificationPermission } from "../../services/ReminderService";

const STATE: Record<string, string> = {
  granted: "Allowed. Reminders and automation results can reach you while HANNAH is in the background.",
  denied: "Blocked. Reminders and automation results show only while HANNAH is open. Allow notifications for HANNAH in your system's or browser's settings to change this.",
  default: "Not decided yet. HANNAH asks only when you press the button.",
  unsupported: "This app can't show notifications on this device.",
};

/** Settings → Notifications: the permission as the browser or desktop reports it, and the one request HANNAH can make. */
export default function NotificationsSection() {
  const [permission, setPermission] = useState(notificationPermission);
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 text-sm">
      <p className="min-w-0 flex-1 text-slate-700" role="status">{STATE[permission] ?? permission}</p>
      {permission === "default" && (
        <button type="button" className="btn-outline !py-1.5 text-xs" onClick={async () => setPermission(await requestNotificationPermission())}><Bell size={13} /> Allow notifications</button>
      )}
    </div>
  );
}
