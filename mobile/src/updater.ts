import AsyncStorage from "@react-native-async-storage/async-storage";
import Constants from "expo-constants";
import * as Notifications from "expo-notifications";
import { NativeEventEmitter, NativeModules, Platform } from "react-native";

import { isVersionNewer, normalizeSemver } from "./format";
import type { AppReleaseInfo } from "./types";

const REPO_SLUG =
  (Constants.expoConfig?.extra as { githubRepo?: string } | undefined)?.githubRepo ||
  "PUSHPAK-JAISWAL/PTOD-Agent";

const LATEST_RELEASE_API = `https://api.github.com/repos/${REPO_SLUG}/releases/latest`;
const FALLBACK_APK_URL = `https://github.com/${REPO_SLUG}/releases/latest/download/PTODAgent-android.apk`;
const RELEASES_PAGE_URL = `https://github.com/${REPO_SLUG}/releases`;
const SNOOZE_KEY = "ptod.update.snoozed_tag";
const NOTIFIED_KEY = "ptod.update.notified_tag";
const UPDATE_CHANNEL_ID = "app-updates";

export interface UpdateProgressPayload {
  progressPercent: number;
  bytesDownloaded: number;
  totalBytes: number;
}

export interface ApkValidationResult {
  isValid: boolean;
  hasSignatureConflict: boolean;
  packageName?: string;
  reason?: string;
}

interface PtodUpdaterNative {
  canInstallApk(): Promise<boolean>;
  requestInstallPermission(): Promise<boolean>;
  downloadApk(downloadUrl: string, fileName: string): Promise<string>;
  cancelDownload(): void;
  validateApk(apkPath: string): Promise<ApkValidationResult>;
  launchInstaller(apkPath: string): Promise<boolean>;
  copyToDownloads(apkPath: string, fileName: string): Promise<boolean>;
}

const nativeUpdater: PtodUpdaterNative | undefined =
  Platform.OS === "android"
    ? (NativeModules.PtodUpdater as PtodUpdaterNative | undefined)
    : undefined;

export function isNativeUpdaterAvailable(): boolean {
  return Platform.OS === "android" && nativeUpdater != null;
}

export function getInstalledVersion(): string {
  return normalizeSemver(Constants.expoConfig?.version ?? "1.0.0");
}

export function subscribeUpdateProgress(
  listener: (progress: UpdateProgressPayload) => void,
): () => void {
  if (!nativeUpdater) return () => undefined;
  const emitter = new NativeEventEmitter(nativeUpdater as never);
  const sub = emitter.addListener("PtodUpdateProgress", (event: unknown) => {
    listener(event as UpdateProgressPayload);
  });
  return () => sub.remove();
}

export async function notifyUpdateAvailable(release: AppReleaseInfo): Promise<void> {
  if (Platform.OS !== "android") return;
  try {
    await Notifications.setNotificationChannelAsync(UPDATE_CHANNEL_ID, {
      name: "App Updates",
      importance: Notifications.AndroidImportance.HIGH,
      vibrationPattern: [0, 200, 120, 200],
      lightColor: "#0284c7",
    });
    const lastNotified = await AsyncStorage.getItem(NOTIFIED_KEY);
    if (lastNotified === release.tagName) return;

    await Notifications.scheduleNotificationAsync({
      content: {
        title: `Update Available: ${release.tagName}`,
        body: "Tap to open PTOD Agent and install the latest APK in-app.",
        data: { type: "app_update", tag: release.tagName },
      },
      trigger: { channelId: UPDATE_CHANNEL_ID },
    });
    await AsyncStorage.setItem(NOTIFIED_KEY, release.tagName);
  } catch {
    // Non-fatal if notifications are disabled.
  }
}

export async function checkLatestRelease(options?: {
  ignoreSnooze?: boolean;
}): Promise<AppReleaseInfo | null> {
  const res = await fetch(LATEST_RELEASE_API, {
    headers: {
      Accept: "application/vnd.github.v3+json",
      "User-Agent": "PTODAgent-MobileApp",
    },
  });

  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`GitHub Releases returned HTTP ${res.status}`);

  const json = (await res.json()) as {
    tag_name?: string;
    name?: string;
    body?: string;
    published_at?: string;
    html_url?: string;
    assets?: Array<{ name?: string; browser_download_url?: string; size?: number }>;
  };

  const tagNameRaw = (json.tag_name ?? "").trim();
  if (!tagNameRaw) return null;

  const normalizedTag = normalizeSemver(tagNameRaw);
  const isNewer = isVersionNewer(normalizedTag, getInstalledVersion());

  if (!options?.ignoreSnooze && isNewer) {
    const snoozed = await AsyncStorage.getItem(SNOOZE_KEY);
    if (snoozed === `v${normalizedTag}`) return null;
  }

  const apkAsset = (json.assets ?? []).find((a) => a.name?.toLowerCase().endsWith(".apk"));
  return {
    tagName: `v${normalizedTag}`,
    versionName: normalizedTag,
    releaseTitle: (json.name ?? "").trim() || `PTOD Agent v${normalizedTag}`,
    releaseNotes: (json.body ?? "").trim(),
    publishedAt: json.published_at ?? "",
    apkDownloadUrl: apkAsset?.browser_download_url || FALLBACK_APK_URL,
    apkSizeBytes: typeof apkAsset?.size === "number" ? apkAsset.size : null,
    releasePageUrl: json.html_url || RELEASES_PAGE_URL,
    isNewer,
  };
}

export async function snoozeReleaseTag(tagName: string): Promise<void> {
  await AsyncStorage.setItem(SNOOZE_KEY, tagName);
}

export async function canInstallApk(): Promise<boolean> {
  return nativeUpdater ? nativeUpdater.canInstallApk() : false;
}

export async function requestInstallPermission(): Promise<boolean> {
  return nativeUpdater ? nativeUpdater.requestInstallPermission() : false;
}

export async function downloadUpdateApk(url: string): Promise<string> {
  if (!nativeUpdater) throw new Error("In-app APK install requires an installed Android build.");
  return nativeUpdater.downloadApk(url, "PTODAgent-android.apk");
}

export function cancelUpdateDownload(): void {
  nativeUpdater?.cancelDownload();
}

export async function validateDownloadedApk(apkPath: string): Promise<ApkValidationResult> {
  if (!nativeUpdater) {
    return { isValid: false, hasSignatureConflict: false, reason: "Android native updater unavailable." };
  }
  return nativeUpdater.validateApk(apkPath);
}

export async function launchApkInstaller(apkPath: string): Promise<boolean> {
  return nativeUpdater ? nativeUpdater.launchInstaller(apkPath) : false;
}

export async function copyApkToPublicDownloads(apkPath: string): Promise<boolean> {
  return nativeUpdater ? nativeUpdater.copyToDownloads(apkPath, "PTODAgent-android.apk") : false;
}
