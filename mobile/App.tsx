import * as Clipboard from "expo-clipboard";
import { NavigationBar } from "expo-navigation-bar";
import { StatusBar } from "expo-status-bar";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  AppState,
  Modal,
  Platform,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { SafeAreaProvider, SafeAreaView } from "react-native-safe-area-context";

import { checkRenderHealth, fetchTokenHealth, fetchWorkerEvents, triggerWorkerRun } from "./src/api";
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
import type {
  AppReleaseInfo,
  AppSettings,
  PlatformStatus,
  TokenHealth,
  TokenState,
  WorkerEvents,
  WorkerStatus,
} from "./src/types";
import { UpdateModal } from "./src/UpdateModal";
import {
  checkLatestRelease,
  getInstalledVersion,
  notifyUpdateAvailable,
  snoozeReleaseTag,
} from "./src/updater";

type Tab = "home" | "tokens" | "settings";

function tokenColor(state: TokenState): string {
  if (state === "valid") return "#22c55e";
  if (state === "expired") return "#ef4444";
  if (state === "missing") return "#f59e0b";
  return "#71717a";
}

function tokenLabel(state: TokenState): string {
  if (state === "valid") return "Valid";
  if (state === "expired") return "Expired";
  if (state === "missing") return "Missing";
  if (state === "error") return "Error";
  return "Unchecked";
}

function heroSummary(today: WorkerStatus | null): { title: string; sub: string; color: string } {
  if (!today) return { title: "Connecting…", sub: "Fetching today's run state", color: "#38bdf8" };
  const s = today.status;
  const platforms = today.platforms || [];
  const passed = platforms.filter((p) => p.category === "ok" || p.status.toLowerCase() === "accepted").length;
  const authCount = (today.authAlerts || []).length;
  const codeCount = (today.codeFailures || []).length;

  if (s === "done") {
    if (authCount > 0) {
      return {
        title: `${authCount} Token Expired`,
        sub: `${passed}/${platforms.length || 3} passed today • Open Tokens tab to fix`,
        color: "#ef4444",
      };
    }
    if (codeCount > 0) {
      return {
        title: `${codeCount} Code Failed`,
        sub: `${passed}/${platforms.length || 3} passed today • Tap a platform for details`,
        color: "#f59e0b",
      };
    }
    return {
      title: `Done — ${passed}/${platforms.length || 3} Passed`,
      sub: today.dryRun ? "Completed in dry-run mode" : "Today's POTDs submitted",
      color: "#22c55e",
    };
  }
  if (s === "triggered" || s === "manual_triggered") {
    return { title: "Running Now…", sub: "Waking Render and solving POTDs", color: "#38bdf8" };
  }
  if (s === "pending") {
    return {
      title: "Scheduled Today",
      sub: today.targetIst ? `Target: ${today.targetIst}` : "Waiting for daily window",
      color: "#38bdf8",
    };
  }
  if (s === "failed") {
    return {
      title: "Run Failed",
      sub: today.detail?.slice(0, 80) || today.error?.slice(0, 80) || `HTTP ${today.httpStatus || "?"}`,
      color: "#ef4444",
    };
  }
  return { title: "Not Run Yet Today", sub: "Cron schedules daily between 12 AM–12 PM IST", color: "#a1a1aa" };
}

function Dashboard() {
  const [tab, setTab] = useState<Tab>("home");
  const [settings, setSettings] = useState<AppSettings>({
    workerUrl: DEFAULT_WORKER_URL,
    renderUrl: DEFAULT_RENDER_URL,
    agentSecret: "",
  });
  const settingsRef = useRef(settings);
  settingsRef.current = settings;

  const [renderHealth, setRenderHealth] = useState<"checking" | "online" | "offline">("checking");
  const [events, setEvents] = useState<WorkerEvents | null>(null);
  const [tokenHealth, setTokenHealth] = useState<TokenHealth | null>(null);
  const [selectedPlatform, setSelectedPlatform] = useState<PlatformStatus | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [checkingTokens, setCheckingTokens] = useState(false);
  const [triggering, setTriggering] = useState(false);
  const [checkingUpdate, setCheckingUpdate] = useState(false);
  const [availableRelease, setAvailableRelease] = useState<AppReleaseInfo | null>(null);
  const [showUpdateModal, setShowUpdateModal] = useState(false);
  const [lastSyncText, setLastSyncText] = useState("");

  const checkForUpdates = useCallback(async (manual = false) => {
    setCheckingUpdate(true);
    try {
      const release = await checkLatestRelease({ ignoreSnooze: manual });
      if (release?.isNewer) {
        setAvailableRelease(release);
        setShowUpdateModal(true);
        if (!manual) await notifyUpdateAvailable(release);
      } else if (manual) {
        Alert.alert("Up to Date", `You're on v${getInstalledVersion()}.`);
      }
    } catch (err) {
      if (manual) {
        Alert.alert("Update Check Failed", err instanceof Error ? err.message : String(err));
      }
    } finally {
      setCheckingUpdate(false);
    }
  }, []);

  const syncState = useCallback(async (cfg: AppSettings, notifyOnAlert = true) => {
    setError("");
    const healthPromise = checkRenderHealth(cfg.renderUrl);

    try {
      const data = await fetchWorkerEvents(cfg.workerUrl);
      setEvents(data);
      if (data.tokenHealth) setTokenHealth(data.tokenHealth);
      const now = new Date();
      setLastSyncText(
        `Synced ${String(now.getHours()).padStart(2, "0")}:${String(now.getMinutes()).padStart(2, "0")}`,
      );

      if (notifyOnAlert) {
        const authAlerts = data.today.authAlerts || [];
        const codeFailures = data.today.codeFailures || [];
        const expiredTokens = data.tokenHealth?.expired || [];
        if (authAlerts.length > 0 || codeFailures.length > 0 || expiredTokens.length > 0) {
          const sig = JSON.stringify({
            rev: data.revision,
            auth: authAlerts.map((a) => `${a.platform}:${a.status}`),
            code: codeFailures.map((c) => `${c.platform}:${c.status}`),
            exp: expiredTokens,
          });
          const prev = await getLastAlertSignature();
          if (sig !== prev) {
            if (authAlerts.length > 0) {
              await sendTokenExpiryNotification(authAlerts);
            } else if (expiredTokens.length > 0) {
              await sendTokenExpiryNotification(
                expiredTokens.map((p) => ({
                  platform: p,
                  title: "",
                  slug: "",
                  status: "auth_expired",
                  category: "auth",
                  needsAttention: true,
                  actionRequired: "",
                })),
              );
            }
            if (codeFailures.length > 0) await sendCodeFailureNotification(codeFailures);
            await setLastAlertSignature(sig);
          }
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }

    setRenderHealth(await healthPromise);
  }, []);

  useEffect(() => {
    (async () => {
      await ensureNotificationPermissions();
      const loaded = await loadSettings();
      setSettings(loaded);
      await syncState(loaded, true);
      setLoading(false);
      void checkForUpdates(false);
    })();
  }, [checkForUpdates, syncState]);

  useEffect(() => {
    const sub = AppState.addEventListener("change", (next) => {
      if (next === "active") void syncState(settingsRef.current, true);
    });
    const timer = setInterval(() => {
      if (AppState.currentState === "active") {
        void syncState(settingsRef.current, true);
      }
    }, 30000);
    return () => {
      sub.remove();
      clearInterval(timer);
    };
  }, [syncState]);

  const onRefresh = async () => {
    setRefreshing(true);
    await syncState(settings, true);
    setRefreshing(false);
  };

  const onCheckTokens = async () => {
    setCheckingTokens(true);
    try {
      const fresh = await fetchTokenHealth(settings.workerUrl, true);
      setTokenHealth(fresh);
      if (fresh.expired.length > 0) {
        await sendTokenExpiryNotification(
          fresh.expired.map((p) => ({
            platform: p,
            title: "",
            slug: "",
            status: "auth_expired",
            category: "auth",
            needsAttention: true,
            actionRequired: "",
          })),
        );
      }
    } catch (err) {
      Alert.alert("Token Check Failed", err instanceof Error ? err.message : String(err));
    } finally {
      setCheckingTokens(false);
    }
  };

  const onTrigger = async () => {
    if (!settings.agentSecret) {
      setTab("settings");
      Alert.alert("Agent Secret Needed", "Add your AGENT_SECRET in Settings to trigger runs manually.");
      return;
    }
    try {
      setTriggering(true);
      await triggerWorkerRun(settings.workerUrl, settings.agentSecret);
      Alert.alert("Started", "Agent is waking Render and running today's POTDs.");
      setTimeout(() => void syncState(settings, true), 5000);
      setTimeout(() => void syncState(settings, true), 20000);
    } catch (err) {
      Alert.alert("Run Failed", err instanceof Error ? err.message : String(err));
    } finally {
      setTriggering(false);
    }
  };

  const onSaveSettings = async () => {
    await saveSettings(settings);
    setRefreshing(true);
    await syncState(settings, true);
    setRefreshing(false);
    Alert.alert("Saved", "Settings updated.");
  };

  const onCopyCommand = async (cmd: string) => {
    await Clipboard.setStringAsync(cmd);
    Alert.alert("Copied", cmd);
  };

  const onTestAlert = async () => {
    const ok = await sendTestNotification();
    if (!ok) Alert.alert("Disabled", "Enable notifications in Android Settings.");
  };

  const displayRun = events?.today?.platforms?.length ? events.today : events?.latestRun || events?.today || null;
  const byPlatform = new Map<string, PlatformStatus>();
  for (const item of displayRun?.platforms || []) byPlatform.set(item.platform, item);
  const hero = heroSummary(events?.today || null);
  const expiredCount = tokenHealth?.expired?.length || 0;

  return (
    <SafeAreaView style={styles.safe} edges={["top", "bottom"]}>
      <StatusBar style="light" />
      <NavigationBar style="dark" />

      <View style={styles.header}>
        <Text style={styles.brand}>PTOD Agent</Text>
        <View style={styles.statusPill}>
          <View style={[styles.dot, { backgroundColor: statusColor(renderHealth) }]} />
          <Text style={styles.pillText}>{renderHealth === "online" ? "Live" : renderHealth}</Text>
        </View>
      </View>

      <ScrollView
        style={styles.flex}
        contentContainerStyle={styles.content}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor="#38bdf8" />}
      >
        {tab === "home" && (
          <>
            <View style={[styles.heroCard, { borderColor: hero.color }]}>
              <Text style={styles.kicker}>TODAY • {events?.date || "—"}</Text>
              {loading ? (
                <ActivityIndicator color="#38bdf8" style={{ marginVertical: 14 }} />
              ) : (
                <>
                  <Text style={[styles.heroTitle, { color: hero.color }]}>{hero.title}</Text>
                  <Text style={styles.heroSub}>{hero.sub}</Text>
                </>
              )}
              {lastSyncText ? <Text style={styles.syncMeta}>{lastSyncText} • Auto-syncing</Text> : null}
              {error ? <Text style={styles.errText}>{error}</Text> : null}
            </View>

            <View style={styles.listCard}>
              {PLATFORM_ORDER.map((key, idx) => {
                const meta = PLATFORM_META[key];
                const item = byPlatform.get(key);
                const status = item?.status || "pending";
                const color =
                  item?.category === "code"
                    ? "#f59e0b"
                    : item?.category === "auth"
                      ? "#ef4444"
                      : statusColor(status);
                const tokState: TokenState = tokenHealth?.platforms?.[key]?.state || "unchecked";

                return (
                  <Pressable
                    key={key}
                    style={[styles.platformRow, idx > 0 && styles.rowDivider]}
                    onPress={() => item && setSelectedPlatform(item)}
                  >
                    <View style={styles.flex}>
                      <Text style={styles.rowTitle}>{meta.label}</Text>
                      <Text style={styles.rowSub} numberOfLines={1}>
                        {item?.title || `Token: ${tokenLabel(tokState)}`}
                      </Text>
                    </View>
                    <View style={[styles.badge, { borderColor: color }]}>
                      <Text style={[styles.badgeText, { color }]}>{status}</Text>
                    </View>
                  </Pressable>
                );
              })}
            </View>

            <Pressable style={styles.primaryBtn} onPress={onTrigger} disabled={triggering}>
              <Text style={styles.primaryBtnText}>{triggering ? "Starting Run…" : "Run Now"}</Text>
            </Pressable>
          </>
        )}

        {tab === "tokens" && (
          <>
            <View style={styles.card}>
              <Text style={styles.kicker}>LIVE TOKEN HEALTH</Text>
              <Text style={styles.cardTitle}>
                {expiredCount > 0 ? `${expiredCount} token(s) expired` : "Session status"}
              </Text>
              <Text style={styles.rowSub}>
                {tokenHealth?.checked_at
                  ? `Last checked ${tokenHealth.checked_at.slice(11, 16)} UTC`
                  : "Tap Check Tokens to verify cookies live (no LLM cost)."}
              </Text>
              <Pressable style={styles.primaryBtn} onPress={onCheckTokens} disabled={checkingTokens}>
                <Text style={styles.primaryBtnText}>
                  {checkingTokens ? "Checking…" : "Check Tokens"}
                </Text>
              </Pressable>
            </View>

            {PLATFORM_ORDER.map((key) => {
              const meta = PLATFORM_META[key];
              const state: TokenState = tokenHealth?.platforms?.[key]?.state || "unchecked";
              const color = tokenColor(state);
              return (
                <View key={key} style={styles.card}>
                  <View style={styles.spaceBetween}>
                    <Text style={styles.rowTitle}>{meta.label}</Text>
                    <View style={[styles.badge, { borderColor: color }]}>
                      <Text style={[styles.badgeText, { color }]}>{tokenLabel(state)}</Text>
                    </View>
                  </View>
                  <Text style={styles.rowSub}>{meta.envVars}</Text>
                  <Text style={styles.rowSub}>{meta.hint}</Text>
                  <Pressable style={styles.ghostBtn} onPress={() => onCopyCommand(meta.command)}>
                    <Text style={styles.ghostBtnText}>Copy Refresh Command</Text>
                  </Pressable>
                </View>
              );
            })}
          </>
        )}

        {tab === "settings" && (
          <>
            <View style={styles.card}>
              <Text style={styles.kicker}>CONNECTION</Text>
              <Text style={styles.inputLabel}>Worker URL</Text>
              <TextInput
                style={styles.input}
                value={settings.workerUrl}
                onChangeText={(v) => setSettings((s) => ({ ...s, workerUrl: v }))}
                autoCapitalize="none"
                autoCorrect={false}
                placeholderTextColor="#52525b"
              />
              <Text style={styles.inputLabel}>Render URL</Text>
              <TextInput
                style={styles.input}
                value={settings.renderUrl}
                onChangeText={(v) => setSettings((s) => ({ ...s, renderUrl: v }))}
                autoCapitalize="none"
                autoCorrect={false}
                placeholderTextColor="#52525b"
              />
              <Text style={styles.inputLabel}>Agent Secret (Keystore)</Text>
              <TextInput
                style={styles.input}
                value={settings.agentSecret}
                onChangeText={(v) => setSettings((s) => ({ ...s, agentSecret: v }))}
                placeholder="Only needed for Run Now"
                placeholderTextColor="#52525b"
                autoCapitalize="none"
                autoCorrect={false}
                secureTextEntry
              />
              <Pressable style={styles.primaryBtn} onPress={onSaveSettings}>
                <Text style={styles.primaryBtnText}>Save</Text>
              </Pressable>
            </View>

            <View style={styles.card}>
              <Text style={styles.kicker}>APP • v{getInstalledVersion()}</Text>
              <Pressable style={styles.ghostBtn} onPress={onTestAlert}>
                <Text style={styles.ghostBtnText}>Send Test Alert</Text>
              </Pressable>
              <Pressable style={styles.ghostBtn} onPress={() => void checkForUpdates(true)}>
                <Text style={styles.ghostBtnText}>
                  {checkingUpdate ? "Checking…" : "Check for Updates"}
                </Text>
              </Pressable>
            </View>
          </>
        )}
      </ScrollView>

      <View style={styles.tabBar}>
        {(
          [
            { id: "home", label: "Home" },
            { id: "tokens", label: expiredCount > 0 ? `Tokens (${expiredCount})` : "Tokens" },
            { id: "settings", label: "Settings" },
          ] as Array<{ id: Tab; label: string }>
        ).map((item) => {
          const active = tab === item.id;
          return (
            <Pressable key={item.id} style={styles.tabItem} onPress={() => setTab(item.id)}>
              <Text style={[styles.tabText, active && styles.tabTextActive]}>{item.label}</Text>
              {active ? <View style={styles.tabIndicator} /> : null}
            </Pressable>
          );
        })}
      </View>

      <Modal
        visible={selectedPlatform != null}
        transparent
        animationType="fade"
        onRequestClose={() => setSelectedPlatform(null)}
      >
        <View style={styles.backdrop}>
          <View style={styles.modalCard}>
            {selectedPlatform && (
              <>
                <Text style={styles.cardTitle}>
                  {PLATFORM_META[selectedPlatform.platform]?.label || selectedPlatform.platform}
                </Text>
                <Text style={styles.rowSub}>{selectedPlatform.title || selectedPlatform.slug}</Text>
                <Text style={styles.modalMeta}>Status: {selectedPlatform.status}</Text>
                {selectedPlatform.passedTestCases != null && selectedPlatform.totalTestCases != null ? (
                  <Text style={styles.modalMeta}>
                    Test cases: {selectedPlatform.passedTestCases}/{selectedPlatform.totalTestCases}
                  </Text>
                ) : null}
                {selectedPlatform.reasoningEffort ? (
                  <Text style={styles.modalMeta}>
                    Effort: {selectedPlatform.reasoningEffort} ({selectedPlatform.attemptsCount || 1} attempt)
                  </Text>
                ) : null}
                {selectedPlatform.actionRequired || selectedPlatform.errorMessage ? (
                  <Text style={styles.modalDetail}>
                    {selectedPlatform.actionRequired || selectedPlatform.errorMessage}
                  </Text>
                ) : null}
                {selectedPlatform.category === "auth" && (
                  <Pressable
                    style={styles.primaryBtn}
                    onPress={() =>
                      void onCopyCommand(PLATFORM_META[selectedPlatform.platform]?.command || "")
                    }
                  >
                    <Text style={styles.primaryBtnText}>Copy Refresh Command</Text>
                  </Pressable>
                )}
                <Pressable style={styles.ghostBtn} onPress={() => setSelectedPlatform(null)}>
                  <Text style={styles.ghostBtnText}>Close</Text>
                </Pressable>
              </>
            )}
          </View>
        </View>
      </Modal>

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
  flex: { flex: 1 },
  safe: { flex: 1, backgroundColor: "#09090b" },
  header: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    paddingHorizontal: 20,
    paddingTop: 12,
    paddingBottom: 12,
  },
  brand: { color: "#fafafa", fontSize: 22, fontWeight: "700" },
  statusPill: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    backgroundColor: "#18181b",
    borderRadius: 999,
    paddingHorizontal: 10,
    paddingVertical: 5,
  },
  dot: { width: 8, height: 8, borderRadius: 4 },
  pillText: { color: "#e4e4e7", fontSize: 12, fontWeight: "600", textTransform: "capitalize" },
  content: { paddingHorizontal: 16, paddingBottom: 24, gap: 14 },
  heroCard: {
    backgroundColor: "#18181b",
    borderWidth: 1,
    borderRadius: 18,
    padding: 20,
    gap: 6,
  },
  kicker: { color: "#71717a", fontSize: 11, fontWeight: "700", letterSpacing: 0.8 },
  heroTitle: { fontSize: 24, fontWeight: "700", marginTop: 2 },
  heroSub: { color: "#d4d4d8", fontSize: 14, lineHeight: 20 },
  syncMeta: { color: "#71717a", fontSize: 12, marginTop: 4 },
  errText: { color: "#f87171", fontSize: 12, marginTop: 4 },
  listCard: {
    backgroundColor: "#18181b",
    borderColor: "#27272a",
    borderWidth: 1,
    borderRadius: 16,
    overflow: "hidden",
  },
  platformRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    paddingHorizontal: 16,
    paddingVertical: 15,
  },
  rowDivider: { borderTopWidth: 1, borderTopColor: "#27272a" },
  rowTitle: { color: "#fafafa", fontSize: 16, fontWeight: "600" },
  rowSub: { color: "#a1a1aa", fontSize: 12, marginTop: 2 },
  badge: { borderWidth: 1, borderRadius: 999, paddingHorizontal: 10, paddingVertical: 3 },
  badgeText: { fontSize: 12, fontWeight: "600" },
  card: {
    backgroundColor: "#18181b",
    borderColor: "#27272a",
    borderWidth: 1,
    borderRadius: 16,
    padding: 16,
    gap: 10,
  },
  cardTitle: { color: "#fafafa", fontSize: 18, fontWeight: "700" },
  spaceBetween: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  primaryBtn: {
    backgroundColor: "#0284c7",
    borderRadius: 12,
    paddingVertical: 13,
    alignItems: "center",
    marginTop: 2,
  },
  primaryBtnText: { color: "#fafafa", fontSize: 15, fontWeight: "700" },
  ghostBtn: {
    borderColor: "#3f3f46",
    borderWidth: 1,
    borderRadius: 10,
    paddingVertical: 10,
    alignItems: "center",
  },
  ghostBtnText: { color: "#e4e4e7", fontSize: 13, fontWeight: "600" },
  inputLabel: { color: "#d4d4d8", fontSize: 12, marginTop: 2 },
  input: {
    backgroundColor: "#09090b",
    borderColor: "#3f3f46",
    borderWidth: 1,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10,
    color: "#fafafa",
    fontSize: 13,
  },
  tabBar: {
    flexDirection: "row",
    backgroundColor: "#09090b",
    borderTopWidth: 1,
    borderTopColor: "#27272a",
    paddingTop: 10,
    paddingBottom: 10,
  },
  tabItem: { flex: 1, alignItems: "center", gap: 4 },
  tabText: { color: "#71717a", fontSize: 13, fontWeight: "600" },
  tabTextActive: { color: "#fafafa" },
  tabIndicator: { width: 20, height: 2, borderRadius: 1, backgroundColor: "#38bdf8" },
  backdrop: {
    flex: 1,
    backgroundColor: "rgba(0,0,0,0.75)",
    justifyContent: "center",
    alignItems: "center",
    padding: 20,
  },
  modalCard: {
    width: "100%",
    maxWidth: 380,
    backgroundColor: "#18181b",
    borderColor: "#27272a",
    borderWidth: 1,
    borderRadius: 18,
    padding: 20,
    gap: 10,
  },
  modalMeta: { color: "#e4e4e7", fontSize: 13 },
  modalDetail: {
    backgroundColor: "#09090b",
    borderColor: "#27272a",
    borderWidth: 1,
    borderRadius: 10,
    padding: 12,
    color: "#d4d4d8",
    fontSize: 12,
    lineHeight: 18,
  },
});
