import * as Notifications from "expo-notifications";
import { Platform } from "react-native";

import { PLATFORM_META } from "./config";
import type { PlatformStatus } from "./types";

const AUTH_CHANNEL_ID = "token-alerts";
const CODE_CHANNEL_ID = "code-alerts";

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
    await Promise.all([
      Notifications.setNotificationChannelAsync(AUTH_CHANNEL_ID, {
        name: "Token Expiry Alerts",
        importance: Notifications.AndroidImportance.HIGH,
        vibrationPattern: [0, 250, 250, 250],
        lightColor: "#ef4444",
      }),
      Notifications.setNotificationChannelAsync(CODE_CHANNEL_ID, {
        name: "Code Submission Failures",
        importance: Notifications.AndroidImportance.HIGH,
        vibrationPattern: [0, 200, 150, 200],
        lightColor: "#f59e0b",
      }),
    ]);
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
  const body = `Update ${meta?.envVars || "session cookie"}: ${meta?.command || "uv run python scripts/update_tokens.py --sync-render"}`;

  await Notifications.scheduleNotificationAsync({
    content: { title, body, sound: true, data: { type: "auth", platform: first.platform } },
    trigger: Platform.OS === "android" ? { channelId: AUTH_CHANNEL_ID } : null,
  });
}

export async function sendCodeFailureNotification(failures: PlatformStatus[]): Promise<void> {
  if (failures.length === 0) return;
  const allowed = await ensureNotificationPermissions();
  if (!allowed) return;

  const first = failures[0];
  const meta = PLATFORM_META[first.platform];
  const names = failures.map((f) => PLATFORM_META[f.platform]?.label || f.platform).join(", ");
  const cases =
    first.passedTestCases != null && first.totalTestCases != null
      ? ` (${first.passedTestCases}/${first.totalTestCases})`
      : "";
  const title =
    failures.length === 1
      ? `${meta?.label || first.platform} code failed: ${first.status}`
      : `PTOD code failed on: ${names}`;
  const body = `${first.title || first.slug}${cases}${first.errorMessage ? ` — ${first.errorMessage}` : ""}`.slice(
    0,
    180,
  );

  await Notifications.scheduleNotificationAsync({
    content: { title, body, sound: true, data: { type: "code", platform: first.platform } },
    trigger: Platform.OS === "android" ? { channelId: CODE_CHANNEL_ID } : null,
  });
}

export async function sendTestNotification(): Promise<boolean> {
  const allowed = await ensureNotificationPermissions();
  if (!allowed) return false;

  await Notifications.scheduleNotificationAsync({
    content: {
      title: "PTOD Agent alerts active",
      body: "You'll be alerted when a token expires or when any platform fails code submission.",
      sound: true,
    },
    trigger: Platform.OS === "android" ? { channelId: AUTH_CHANNEL_ID } : null,
  });
  return true;
}
