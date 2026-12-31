import * as Clipboard from "expo-clipboard";
import { StatusBar } from "expo-status-bar";
import { useCallback, useEffect, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { SafeAreaProvider, SafeAreaView } from "react-native-safe-area-context";

import { checkRenderHealth, fetchWorkerStatus, triggerWorkerRun } from "./src/api";
import {
  DEFAULT_RENDER_URL,
  DEFAULT_WORKER_URL,
  PLATFORM_META,
  PLATFORM_ORDER,
  statusColor,
} from "./src/config";
import {
  ensureNotificationPermissions,
  sendCodeFailureNotification,
  sendTestNotification,
  sendTokenExpiryNotification,
} from "./src/notifications";
import {
  getLastAlertSignature,
  loadSettings,
  saveSettings,
  setLastAlertSignature,
} from "./src/storage";
import type { AppReleaseInfo, AppSettings, PlatformStatus, WorkerStatus } from "./src/types";
import { UpdateModal } from "./src/UpdateModal";
import {
  checkLatestRelease,
  getInstalledVersion,
  notifyUpdateAvailable,
  snoozeReleaseTag,
} from "./src/updater";

function Dashboard() {
  const [settings, setSettings] = useState<AppSettings>({
    workerUrl: DEFAULT_WORKER_URL,
    renderUrl: DEFAULT_RENDER_URL,
    agentSecret: "",
  });
  const [showSettings, setShowSettings] = useState(false);
  const [renderHealth, setRenderHealth] = useState<"checking" | "online" | "offline">("checking");
  const [workerStatus, setWorkerStatus] = useState<WorkerStatus | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [triggering, setTriggering] = useState(false);
  const [checkingUpdate, setCheckingUpdate] = useState(false);
  const [availableRelease, setAvailableRelease] = useState<AppReleaseInfo | null>(null);
  const [showUpdateModal, setShowUpdateModal] = useState(false);

  const checkForUpdates = useCallback(async (manual = false) => {
    setCheckingUpdate(true);
    try {
      const release = await checkLatestRelease({ ignoreSnooze: manual });
      if (release?.isNewer) {
        setAvailableRelease(release);
        setShowUpdateModal(true);
        if (!manual) await notifyUpdateAvailable(release);
      } else if (manual) {
        Alert.alert("Up to Date", `You're already running v${getInstalledVersion()}.`);
      }
    } catch (err) {
      if (manual) {
        Alert.alert("Update Check Failed", err instanceof Error ? err.message : String(err));
      }
    } finally {
      setCheckingUpdate(false);
    }
  }, []);

  const refresh = useCallback(async (cfg: AppSettings, notifyOnAlert = true) => {
    setError("");
    setRenderHealth("checking");
    const healthPromise = checkRenderHealth(cfg.renderUrl);

    let statusData: WorkerStatus | null = null;
    if (cfg.workerUrl) {
      try {
        statusData = await fetchWorkerStatus(cfg.workerUrl);
        setWorkerStatus(statusData);
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    } else {
      setShowSettings(true);
    }

    const health = await healthPromise;
    setRenderHealth(health);

    if (notifyOnAlert && statusData) {
      const authAlerts =
        statusData.authAlerts ??
        (statusData.alerts || []).filter((a) => a.category === "auth" || a.status === "auth_expired");
      const codeFailures =
        statusData.codeFailures ??
        (statusData.alerts || []).filter((a) => a.category === "code");

      if (authAlerts.length > 0 || codeFailures.length > 0) {
        const sig = JSON.stringify({
          date: statusData.date,
          auth: authAlerts.map((a) => `${a.platform}:${a.status}`),
          code: codeFailures.map((c) => `${c.platform}:${c.status}`),
        });
        const prevSig = await getLastAlertSignature();
        if (sig !== prevSig) {
          if (authAlerts.length > 0) await sendTokenExpiryNotification(authAlerts);
          if (codeFailures.length > 0) await sendCodeFailureNotification(codeFailures);
          await setLastAlertSignature(sig);
        }
      }
    }
  }, []);

  useEffect(() => {
    (async () => {
      await ensureNotificationPermissions();
      const loaded = await loadSettings();
      setSettings(loaded);
      await refresh(loaded, true);
      setLoading(false);
      void checkForUpdates(false);
    })();
  }, [checkForUpdates, refresh]);

  const onRefresh = async () => {
    setRefreshing(true);
    await refresh(settings, true);
    setRefreshing(false);
  };

  const onSave = async () => {
    await saveSettings(settings);
    setShowSettings(false);
    setRefreshing(true);
    await refresh(settings, true);
    setRefreshing(false);
  };

  const onTrigger = async () => {
    try {
      setTriggering(true);
      await triggerWorkerRun(settings.workerUrl, settings.agentSecret);
      Alert.alert("Triggered", "Cloudflare Worker is waking Render and starting today's run.");
      setTimeout(() => refresh(settings, true), 15000);
    } catch (err) {
      Alert.alert("Trigger Failed", err instanceof Error ? err.message : String(err));
    } finally {
      setTriggering(false);
    }
  };

  const onCopyCommand = async (cmd: string) => {
    await Clipboard.setStringAsync(cmd);
    Alert.alert("Copied", cmd);
  };

  const onTestAlert = async () => {
    const ok = await sendTestNotification();
    if (!ok) {
      Alert.alert("Notifications Disabled", "Enable notifications in Android Settings for PTOD Agent.");
    }
  };

  const byPlatform = new Map<string, PlatformStatus>();
  for (const item of workerStatus?.platforms || []) {
    byPlatform.set(item.platform, item);
  }
  const authAlerts =
    workerStatus?.authAlerts ??
    (workerStatus?.alerts || []).filter((a) => a.category === "auth" || a.status === "auth_expired");
  const codeFailures =
    workerStatus?.codeFailures ??
    (workerStatus?.alerts || []).filter((a) => a.category === "code");

  return (
    <SafeAreaView style={styles.safe}>
      <StatusBar style="light" />
      <ScrollView
        contentContainerStyle={styles.container}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor="#38bdf8" />}
      >
        <View style={styles.header}>
          <View>
            <Text style={styles.title}>PTOD Agent</Text>
            <Text style={styles.subtitle}>v{getInstalledVersion()} • Daily token & code monitor</Text>
          </View>
          <View style={[styles.pill, { borderColor: statusColor(renderHealth) }]}>
            <View style={[styles.dot, { backgroundColor: statusColor(renderHealth) }]} />
            <Text style={styles.pillText}>Render: {renderHealth}</Text>
          </View>
        </View>

        {authAlerts.length > 0 && (
          <View style={styles.authBanner}>
            <Text style={styles.authTitle}>Token Expired — Action Required</Text>
            {authAlerts.map((alert) => {
              const meta = PLATFORM_META[alert.platform];
              return (
                <Text key={alert.platform} style={styles.authBody}>
                  • {meta?.label || alert.platform} ({alert.status}): refresh {meta?.envVars || "credentials"}.
                </Text>
              );
            })}
          </View>
        )}

        {codeFailures.length > 0 && (
          <View style={styles.codeBanner}>
            <Text style={styles.codeTitle}>Code Submission Failed</Text>
            {codeFailures.map((fail) => {
              const meta = PLATFORM_META[fail.platform];
              const cases =
                fail.passedTestCases != null && fail.totalTestCases != null
                  ? ` (${fail.passedTestCases}/${fail.totalTestCases} cases)`
                  : "";
              const effort = fail.reasoningEffort ? ` [${fail.reasoningEffort}]` : "";
              return (
                <Text key={fail.platform} style={styles.codeBody}>
                  • {meta?.label || fail.platform}: {fail.status}
                  {cases}
                  {effort}
                  {fail.title ? ` — ${fail.title}` : ""}
                </Text>
              );
            })}
          </View>
        )}

        <View style={styles.card}>
          <Text style={styles.cardLabel}>Today's Schedule</Text>
          {loading ? (
            <ActivityIndicator color="#38bdf8" style={{ marginVertical: 12 }} />
          ) : (
            <>
              <Text style={styles.cardValue}>
                {workerStatus?.targetIst || workerStatus?.status || "Not connected"}
              </Text>
              <Text style={styles.meta}>
                Status: {workerStatus?.status || "—"}
                {workerStatus?.dryRun === true ? " (dry run)" : ""}
                {workerStatus?.finishedAt ? ` • Finished ${workerStatus.finishedAt.slice(11, 16)} UTC` : ""}
              </Text>
            </>
          )}
          {error ? <Text style={styles.errorText}>{error}</Text> : null}

          <View style={styles.row}>
            <Pressable style={styles.btnPrimary} onPress={onRefresh}>
              <Text style={styles.btnText}>Check Now</Text>
            </Pressable>
            <Pressable style={styles.btnSecondary} onPress={onTrigger} disabled={triggering}>
              <Text style={styles.btnText}>{triggering ? "Starting..." : "Run Now"}</Text>
            </Pressable>
          </View>
          <View style={styles.row}>
            <Pressable style={styles.btnGhost} onPress={onTestAlert}>
              <Text style={styles.btnGhostText}>Test Alert</Text>
            </Pressable>
            <Pressable style={styles.btnGhost} onPress={() => void checkForUpdates(true)}>
              <Text style={styles.btnGhostText}>{checkingUpdate ? "Checking…" : "Check Update"}</Text>
            </Pressable>
            <Pressable style={styles.btnGhost} onPress={() => setShowSettings((v) => !v)}>
              <Text style={styles.btnGhostText}>{showSettings ? "Hide" : "Settings"}</Text>
            </Pressable>
          </View>
        </View>

        {showSettings && (
          <View style={styles.card}>
            <Text style={styles.cardLabel}>Connection Settings</Text>
            <Text style={styles.inputLabel}>Cloudflare Worker URL</Text>
            <TextInput
              style={styles.input}
              placeholder="https://ptod-agent-scheduler.<you>.workers.dev"
              placeholderTextColor="#52525b"
              autoCapitalize="none"
              autoCorrect={false}
              value={settings.workerUrl}
              onChangeText={(v) => setSettings((s) => ({ ...s, workerUrl: v }))}
            />
            <Text style={styles.inputLabel}>Render URL</Text>
            <TextInput
              style={styles.input}
              placeholder={DEFAULT_RENDER_URL}
              placeholderTextColor="#52525b"
              autoCapitalize="none"
              autoCorrect={false}
              value={settings.renderUrl}
              onChangeText={(v) => setSettings((s) => ({ ...s, renderUrl: v }))}
            />
            <Text style={styles.inputLabel}>Agent Secret (stored in Android Keystore)</Text>
            <TextInput
              style={styles.input}
              placeholder="Optional — only needed for Run Now"
              placeholderTextColor="#52525b"
              autoCapitalize="none"
              autoCorrect={false}
              secureTextEntry
              value={settings.agentSecret}
              onChangeText={(v) => setSettings((s) => ({ ...s, agentSecret: v }))}
            />
            <Pressable style={styles.btnPrimary} onPress={onSave}>
              <Text style={styles.btnText}>Save & Refresh</Text>
            </Pressable>
          </View>
        )}

        <Text style={styles.sectionTitle}>Platforms</Text>
        {PLATFORM_ORDER.map((key) => {
          const meta = PLATFORM_META[key];
          const item = byPlatform.get(key);
          const status = item?.status || "waiting";
          const color =
            item?.category === "code"
              ? "#f59e0b"
              : item?.category === "auth"
                ? "#ef4444"
                : statusColor(status);
          const cases =
            item?.passedTestCases != null && item?.totalTestCases != null
              ? `${item.passedTestCases}/${item.totalTestCases} test cases`
              : "";
          return (
            <View key={key} style={styles.card}>
              <View style={styles.platformHeader}>
                <Text style={styles.platformName}>{meta.label}</Text>
                <View style={[styles.badge, { borderColor: color }]}>
                  <Text style={[styles.badgeText, { color }]}>{status}</Text>
                </View>
              </View>
              {item?.title ? <Text style={styles.problemTitle}>{item.title}</Text> : null}
              {cases || item?.reasoningEffort ? (
                <Text style={styles.meta}>
                  {[
                    cases,
                    item?.reasoningEffort ? `effort: ${item.reasoningEffort}` : "",
                    item?.attemptsCount ? `${item.attemptsCount} attempt(s)` : "",
                  ]
                    .filter(Boolean)
                    .join(" • ")}
                </Text>
              ) : null}
              <Text style={styles.meta}>Env var: {meta.envVars}</Text>
              <Text style={styles.hint}>
                {item?.needsAttention ? item.actionRequired || item.errorMessage || meta.hint : meta.hint}
              </Text>
              <Pressable style={styles.copyBtn} onPress={() => onCopyCommand(meta.command)}>
                <Text style={styles.copyText}>Copy Refresh Command</Text>
              </Pressable>
            </View>
          );
        })}
      </ScrollView>

      <UpdateModal
        visible={showUpdateModal}
        release={availableRelease}
        onLater={() => {
          if (availableRelease) void snoozeReleaseTag(availableRelease.tagName);
          setShowUpdateModal(false);
        }}
        onDismiss={() => setShowUpdateModal(false)}
      />
    </SafeAreaView>
  );
}

export default function App() {
  return (
    <SafeAreaProvider>
      <Dashboard />
    </SafeAreaProvider>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: "#09090b" },
  container: { padding: 16, gap: 12, paddingBottom: 32 },
  header: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginBottom: 4 },
  title: { fontSize: 24, fontWeight: "700", color: "#fafafa" },
  subtitle: { fontSize: 12, color: "#a1a1aa", marginTop: 2 },
  pill: { flexDirection: "row", alignItems: "center", gap: 6, borderWidth: 1, borderRadius: 999, paddingHorizontal: 10, paddingVertical: 5 },
  dot: { width: 8, height: 8, borderRadius: 4 },
  pillText: { color: "#e4e4e7", fontSize: 12, fontWeight: "600" },
  authBanner: { backgroundColor: "#450a0a", borderColor: "#ef4444", borderWidth: 1, borderRadius: 12, padding: 14, gap: 4 },
  authTitle: { color: "#fecaca", fontWeight: "700", fontSize: 14 },
  authBody: { color: "#fee2e2", fontSize: 13 },
  codeBanner: { backgroundColor: "#451a03", borderColor: "#f59e0b", borderWidth: 1, borderRadius: 12, padding: 14, gap: 4 },
  codeTitle: { color: "#fde68a", fontWeight: "700", fontSize: 14 },
  codeBody: { color: "#fef3c7", fontSize: 13 },
  card: { backgroundColor: "#18181b", borderColor: "#27272a", borderWidth: 1, borderRadius: 14, padding: 14, gap: 8 },
  cardLabel: { color: "#a1a1aa", fontSize: 12, fontWeight: "600", textTransform: "uppercase" },
  cardValue: { color: "#fafafa", fontSize: 18, fontWeight: "700" },
  meta: { color: "#a1a1aa", fontSize: 12 },
  hint: { color: "#d4d4d8", fontSize: 12, lineHeight: 17 },
  errorText: { color: "#f87171", fontSize: 12 },
  sectionTitle: { color: "#fafafa", fontSize: 16, fontWeight: "700", marginTop: 6 },
  platformHeader: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  platformName: { color: "#fafafa", fontSize: 16, fontWeight: "700" },
  problemTitle: { color: "#e4e4e7", fontSize: 13, fontWeight: "500" },
  badge: { borderWidth: 1, borderRadius: 999, paddingHorizontal: 10, paddingVertical: 2 },
  badgeText: { fontSize: 12, fontWeight: "600" },
  row: { flexDirection: "row", gap: 8, marginTop: 4 },
  btnPrimary: { flex: 1, backgroundColor: "#0284c7", borderRadius: 10, paddingVertical: 10, alignItems: "center" },
  btnSecondary: { flex: 1, backgroundColor: "#27272a", borderRadius: 10, paddingVertical: 10, alignItems: "center" },
  btnText: { color: "#fafafa", fontWeight: "600", fontSize: 13 },
  btnGhost: { flex: 1, borderColor: "#3f3f46", borderWidth: 1, borderRadius: 10, paddingVertical: 8, alignItems: "center" },
  btnGhostText: { color: "#d4d4d8", fontWeight: "600", fontSize: 12 },
  copyBtn: { marginTop: 4, borderColor: "#0284c7", borderWidth: 1, borderRadius: 8, paddingVertical: 8, alignItems: "center" },
  copyText: { color: "#38bdf8", fontSize: 12, fontWeight: "600" },
  inputLabel: { color: "#d4d4d8", fontSize: 12, marginTop: 4 },
  input: { backgroundColor: "#09090b", borderColor: "#3f3f46", borderWidth: 1, borderRadius: 8, paddingHorizontal: 10, paddingVertical: 8, color: "#fafafa", fontSize: 13 },
});
