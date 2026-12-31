import AsyncStorage from "@react-native-async-storage/async-storage";
import * as SecureStore from "expo-secure-store";

import { DEFAULT_RENDER_URL, DEFAULT_WORKER_URL } from "./config";
import type { AppSettings } from "./types";

const WORKER_URL_KEY = "ptod_worker_url";
const RENDER_URL_KEY = "ptod_render_url";
const AGENT_SECRET_KEY = "ptod_agent_secret";
const LAST_ALERT_KEY = "ptod_last_alert_sig";

export async function loadSettings(): Promise<AppSettings> {
  const [workerUrl, renderUrl, agentSecret] = await Promise.all([
    AsyncStorage.getItem(WORKER_URL_KEY),
    AsyncStorage.getItem(RENDER_URL_KEY),
    SecureStore.getItemAsync(AGENT_SECRET_KEY).catch(() => null),
  ]);
  return {
    workerUrl: workerUrl || DEFAULT_WORKER_URL,
    renderUrl: renderUrl || DEFAULT_RENDER_URL,
    agentSecret: agentSecret || "",
  };
}

export async function saveSettings(settings: AppSettings): Promise<void> {
  await Promise.all([
    AsyncStorage.setItem(
      WORKER_URL_KEY,
      (settings.workerUrl.trim() || DEFAULT_WORKER_URL).replace(/\/$/, ""),
    ),
    AsyncStorage.setItem(
      RENDER_URL_KEY,
      (settings.renderUrl.trim() || DEFAULT_RENDER_URL).replace(/\/$/, ""),
    ),
    settings.agentSecret
      ? SecureStore.setItemAsync(AGENT_SECRET_KEY, settings.agentSecret.trim())
      : SecureStore.deleteItemAsync(AGENT_SECRET_KEY).catch(() => undefined),
  ]);
}

export async function getLastAlertSignature(): Promise<string> {
  return (await AsyncStorage.getItem(LAST_ALERT_KEY)) || "";
}

export async function setLastAlertSignature(sig: string): Promise<void> {
  await AsyncStorage.setItem(LAST_ALERT_KEY, sig);
}
