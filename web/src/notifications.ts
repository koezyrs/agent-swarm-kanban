import { readStorage, writeStorage } from "./hooks";
import { T } from "./i18n";

const PREF_KEY = "agent-hq-notify";

export function notificationsSupported(): boolean {
  return typeof window !== "undefined" && "Notification" in window;
}

export function loadNotifyPref(): boolean {
  return readStorage<boolean>(PREF_KEY, false) === true;
}

export function saveNotifyPref(on: boolean): void {
  writeStorage(PREF_KEY, on);
}

/** Ask for permission. Returns true when notifications may be shown. */
export async function requestNotifyPermission(): Promise<boolean> {
  if (!notificationsSupported()) return false;
  if (Notification.permission === "granted") return true;
  if (Notification.permission === "denied") return false;
  try {
    return (await Notification.requestPermission()) === "granted";
  } catch {
    return false;
  }
}

/**
 * Show a system notification for a task that now needs the person.
 * `onFallbackClick` runs when the page-level fallback notification is clicked;
 * service worker notifications are routed through sw.js instead.
 */
export function showAttentionNotification(
  taskId: string,
  body: string,
  onFallbackClick: (taskId: string) => void
): void {
  if (!notificationsSupported() || Notification.permission !== "granted") return;
  const title = T.notifyTitle(taskId);
  const options: NotificationOptions = {
    body,
    tag: `attention-${taskId}`,
    icon: "/icon-192.png",
    data: { taskId },
  };
  const fallback = () => {
    try {
      const n = new Notification(title, options);
      n.onclick = () => {
        window.focus();
        onFallbackClick(taskId);
        n.close();
      };
    } catch {
      // Some mobile browsers only allow notifications from a service worker.
    }
  };
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.ready
      .then((reg) => reg.showNotification(title, options))
      .catch(fallback);
  } else {
    fallback();
  }
}
