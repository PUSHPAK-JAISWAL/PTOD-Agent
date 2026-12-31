import * as Notifications from "expo-notifications";
import { Platform } from "react-native";

import { PLATFORM_META } from "./config";
import type { PlatformStatus } from "./types";

const CHANNEL_ID = "token-alerts";

Notifications.setNotificationHandler({
  handleNotification: async () => ({
    shouldShowAlert: true,
    shouldShowBanner: true,
    shouldShowList: true,
    shouldPlaySound: true,
    shouldSetBadge: true,
  }),
});

export async function ensureNotificationPermissions(): Promise<boolean> {
  if (Platform.OS === "android") {
    await Notifications.setNotificationChannelAsync(CHANNEL_ID, {
      name: "Token Expiry Alerts",
      importance: Notifications.AndroidImportance.HIGH,
      vibrationPattern: [0, 250, 250, 250],
      lightColor: "#ef4444",
    });
  }
  const existing = await Notifications.getPermissionsAsync();
  if (existing.status === "granted") return true;
  const requested = await Notifications.requestPermissionsAsync();
  return requested.status === "granted";
}

export async function sendTokenExpiryNotification(alerts: PlatformStatus[]): Promise<void> {
  if (alerts.length === 0) return;
  const allowed = await ensureNotificationPermissions();
  if (!allowed) return;

  const first = alerts[0];
  const meta = PLATFORM_META[first.platform];
  const names = alerts.map((a) => PLATFORM_META[a.platform]?.label || a.platform).join(", ");
  const title =
    alerts.length === 1
      ? `${meta?.label || first.platform} token needs refresh`
      : `PTOD tokens need refresh (${names})`;
  const body =
    first.status === "auth_expired" || first.status === "missing_credentials"
      ? `Update ${meta?.envVars || "session cookie"}: ${meta?.command || "uv run python scripts/update_tokens.py --sync-render"}`
      : first.actionRequired || `${first.platform} reported ${first.status}`;

  await Notifications.scheduleNotificationAsync({
    content: {
      title,
      body,
      sound: true,
      data: { platform: first.platform, status: first.status },
    },
    trigger: null,
  });
}

export async function sendTestNotification(): Promise<boolean> {
  const allowed = await ensureNotificationPermissions();
  if (!allowed) return false;

  await Notifications.scheduleNotificationAsync({
    content: {
      title: "PTOD Agent alerts active",
      body: "You'll be notified here whenever a LeetCode, GFG, or TUF token expires.",
      sound: true,
    },
    trigger: null,
  });
  return true;
}
