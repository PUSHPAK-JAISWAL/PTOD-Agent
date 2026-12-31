import { useEffect, useState } from "react";
import {
  Linking,
  Modal,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  ToastAndroid,
  View,
} from "react-native";

import { formatMegabytes } from "./format";
import type { AppReleaseInfo } from "./types";
import {
  canInstallApk,
  cancelUpdateDownload,
  copyApkToPublicDownloads,
  downloadUpdateApk,
  getInstalledVersion,
  isNativeUpdaterAvailable,
  launchApkInstaller,
  requestInstallPermission,
  subscribeUpdateProgress,
  validateDownloadedApk,
} from "./updater";

type DownloadState =
  | { kind: "idle" }
  | { kind: "downloading"; percent: number; bytes: number; total: number }
  | { kind: "ready"; apkPath: string }
  | { kind: "needsPermission"; apkPath: string }
  | { kind: "signatureConflict"; apkPath: string; message: string; saved: boolean }
  | { kind: "failed"; message: string };

interface UpdateModalProps {
  visible: boolean;
  release: AppReleaseInfo | null;
  onLater: () => void;
  onDismiss: () => void;
}

export function UpdateModal({ visible, release, onLater, onDismiss }: UpdateModalProps) {
  const [state, setState] = useState<DownloadState>({ kind: "idle" });
  const currentVersion = getInstalledVersion();

  useEffect(() => {
    setState({ kind: "idle" });
  }, [release?.tagName, visible]);

  useEffect(() => {
    if (!visible) return;
    return subscribeUpdateProgress((p) => {
      setState({
        kind: "downloading",
        percent: p.progressPercent,
        bytes: p.bytesDownloaded,
        total: p.totalBytes,
      });
    });
  }, [visible]);

  if (!release) return null;

  async function startDownload() {
    if (!release) return;
    if (!isNativeUpdaterAvailable()) {
      await Linking.openURL(
        Platform.OS === "android" ? release.apkDownloadUrl : release.releasePageUrl,
      );
      return;
    }

    setState({ kind: "downloading", percent: 0, bytes: 0, total: release.apkSizeBytes ?? 0 });
    try {
      const apkPath = await downloadUpdateApk(release.apkDownloadUrl);
      const validation = await validateDownloadedApk(apkPath);

      if (validation.hasSignatureConflict) {
        setState({
          kind: "signatureConflict",
          apkPath,
          message: validation.reason || "Downloaded APK uses a different signing key.",
          saved: false,
        });
        return;
      }

      const allowed = await canInstallApk();
      if (allowed) {
        setState({ kind: "ready", apkPath });
        const launched = await launchApkInstaller(apkPath);
        if (!launched && Platform.OS === "android") {
          ToastAndroid.show("Tap 'Install Now' to complete update", ToastAndroid.SHORT);
        }
      } else {
        setState({ kind: "needsPermission", apkPath });
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Download failed";
      if (msg.toLowerCase().includes("cancelled")) {
        setState({ kind: "idle" });
        return;
      }
      setState({ kind: "failed", message: msg });
    }
  }

  async function handleSaveToDownloads(apkPath: string, message: string) {
    const ok = await copyApkToPublicDownloads(apkPath);
    if (ok) {
      setState({ kind: "signatureConflict", apkPath, message, saved: true });
      if (Platform.OS === "android") {
        ToastAndroid.show("Saved to Downloads/PTODAgent-android.apk", ToastAndroid.LONG);
      }
    }
  }

  return (
    <Modal
      visible={visible}
      transparent
      animationType="fade"
      onRequestClose={() => {
        if (state.kind !== "downloading") onLater();
      }}
    >
      <View style={styles.backdrop}>
        <View style={styles.card}>
          <Text style={styles.title}>
            {state.kind === "downloading"
              ? "Downloading Update…"
              : state.kind === "ready"
                ? "Ready to Install"
                : state.kind === "needsPermission"
                  ? "Permission Needed"
                  : state.kind === "signatureConflict"
                    ? "Signature Conflict"
                    : state.kind === "failed"
                      ? "Download Incomplete"
                      : "New Update Available"}
          </Text>

          <View style={styles.versionRow}>
            <Text style={styles.chipMuted}>v{currentVersion}</Text>
            <Text style={styles.arrow}>→</Text>
            <Text style={styles.chipNew}>{release.tagName}</Text>
          </View>

          {state.kind === "downloading" ? (
            <View style={styles.box}>
              <View style={styles.spaceBetween}>
                <Text style={styles.boxTitle}>In-App Download</Text>
                <Text style={styles.percent}>{state.percent >= 0 ? `${state.percent}%` : "…"}</Text>
              </View>
              <View style={styles.track}>
                <View
                  style={[
                    styles.fill,
                    { width: `${state.percent >= 0 ? Math.min(100, state.percent) : 35}%` },
                  ]}
                />
              </View>
              <Text style={styles.boxSub}>
                {formatMegabytes(state.bytes)} / {state.total > 0 ? formatMegabytes(state.total) : "APK"}
              </Text>
            </View>
          ) : state.kind === "ready" ? (
            <View style={[styles.box, styles.okBox]}>
              <Text style={styles.okTitle}>Download complete</Text>
              <Text style={styles.boxText}>
                Tap Install Now to replace the old APK in place. Saved settings stay intact.
              </Text>
            </View>
          ) : state.kind === "needsPermission" ? (
            <View style={[styles.box, styles.warnBox]}>
              <Text style={styles.warnTitle}>Install permission required</Text>
              <Text style={styles.boxText}>
                Allow &ldquo;Install unknown apps&rdquo; for PTOD Agent, then return and tap Install Now.
              </Text>
            </View>
          ) : state.kind === "signatureConflict" ? (
            <View style={[styles.box, styles.warnBox]}>
              <Text style={styles.warnTitle}>Different signing key detected</Text>
              <Text style={styles.boxText}>{state.message}</Text>
              <Text style={styles.boxSub}>
                Save to Downloads, uninstall current build, and install once.
              </Text>
              {state.saved ? <Text style={styles.okTitle}>Saved to Downloads/PTODAgent-android.apk</Text> : null}
            </View>
          ) : state.kind === "failed" ? (
            <View style={[styles.box, styles.errBox]}>
              <Text style={styles.errTitle}>Could not finish download</Text>
              <Text style={styles.boxText}>{state.message}</Text>
            </View>
          ) : (
            <View style={styles.notesBox}>
              <ScrollView>
                <Text style={styles.boxTitle}>{release.releaseTitle}</Text>
                <Text style={styles.boxText}>
                  {release.releaseNotes || "Latest PTOD Agent APK from GitHub Releases."}
                </Text>
              </ScrollView>
            </View>
          )}

          <View style={styles.actions}>
            {state.kind === "downloading" ? (
              <Pressable
                style={styles.btnGhost}
                onPress={() => {
                  cancelUpdateDownload();
                  setState({ kind: "idle" });
                }}
              >
                <Text style={styles.btnGhostText}>Cancel</Text>
              </Pressable>
            ) : state.kind === "ready" ? (
              <>
                <Pressable style={styles.btnGhost} onPress={onDismiss}>
                  <Text style={styles.btnGhostText}>Close</Text>
                </Pressable>
                <Pressable style={styles.btnPrimary} onPress={() => void launchApkInstaller(state.apkPath)}>
                  <Text style={styles.btnPrimaryText}>Install Now</Text>
                </Pressable>
              </>
            ) : state.kind === "needsPermission" ? (
              <>
                <Pressable style={styles.btnGhost} onPress={onLater}>
                  <Text style={styles.btnGhostText}>Later</Text>
                </Pressable>
                <Pressable
                  style={styles.btnPrimary}
                  onPress={() => {
                    void requestInstallPermission().then(() =>
                      setState({ kind: "ready", apkPath: state.apkPath }),
                    );
                  }}
                >
                  <Text style={styles.btnPrimaryText}>Allow &amp; Install</Text>
                </Pressable>
              </>
            ) : state.kind === "signatureConflict" ? (
              <>
                <Pressable style={styles.btnGhost} onPress={onDismiss}>
                  <Text style={styles.btnGhostText}>Dismiss</Text>
                </Pressable>
                <Pressable
                  style={styles.btnPrimary}
                  onPress={() => void handleSaveToDownloads(state.apkPath, state.message)}
                >
                  <Text style={styles.btnPrimaryText}>{state.saved ? "Saved" : "Save APK"}</Text>
                </Pressable>
              </>
            ) : state.kind === "failed" ? (
              <>
                <Pressable
                  style={styles.btnGhost}
                  onPress={() => void Linking.openURL(release.apkDownloadUrl)}
                >
                  <Text style={styles.btnGhostText}>Browser</Text>
                </Pressable>
                <Pressable style={styles.btnPrimary} onPress={() => void startDownload()}>
                  <Text style={styles.btnPrimaryText}>Retry</Text>
                </Pressable>
              </>
            ) : (
              <>
                <Pressable style={styles.btnGhost} onPress={onLater}>
                  <Text style={styles.btnGhostText}>Later</Text>
                </Pressable>
                <Pressable style={styles.btnPrimary} onPress={() => void startDownload()}>
                  <Text style={styles.btnPrimaryText}>
                    {Platform.OS === "android" ? "Update Now" : "View Release"}
                  </Text>
                </Pressable>
              </>
            )}
          </View>
        </View>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  backdrop: { flex: 1, backgroundColor: "rgba(0,0,0,0.75)", justifyContent: "center", alignItems: "center", padding: 20 },
  card: { width: "100%", maxWidth: 400, backgroundColor: "#18181b", borderColor: "#27272a", borderWidth: 1, borderRadius: 20, padding: 20, gap: 14 },
  title: { color: "#fafafa", fontSize: 19, fontWeight: "700", textAlign: "center" },
  versionRow: { flexDirection: "row", justifyContent: "center", alignItems: "center", gap: 8 },
  chipMuted: { color: "#a1a1aa", backgroundColor: "#27272a", paddingHorizontal: 10, paddingVertical: 3, borderRadius: 6, fontSize: 12, fontWeight: "600" },
  arrow: { color: "#38bdf8", fontSize: 14, fontWeight: "700" },
  chipNew: { color: "#38bdf8", borderColor: "#0284c7", borderWidth: 1, backgroundColor: "#082f49", paddingHorizontal: 10, paddingVertical: 3, borderRadius: 6, fontSize: 12, fontWeight: "700" },
  box: { backgroundColor: "#09090b", borderColor: "#27272a", borderWidth: 1, borderRadius: 12, padding: 14, gap: 6 },
  notesBox: { maxHeight: 140, backgroundColor: "#09090b", borderColor: "#27272a", borderWidth: 1, borderRadius: 12, padding: 12 },
  okBox: { borderColor: "#22c55e" },
  warnBox: { borderColor: "#f59e0b" },
  errBox: { borderColor: "#ef4444" },
  spaceBetween: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  boxTitle: { color: "#fafafa", fontSize: 13, fontWeight: "700" },
  okTitle: { color: "#86efac", fontSize: 13, fontWeight: "700" },
  warnTitle: { color: "#fde68a", fontSize: 13, fontWeight: "700" },
  errTitle: { color: "#fca5a5", fontSize: 13, fontWeight: "700" },
  percent: { color: "#38bdf8", fontSize: 12, fontWeight: "700" },
  track: { height: 8, width: "100%", borderRadius: 999, backgroundColor: "#27272a", overflow: "hidden" },
  fill: { height: "100%", backgroundColor: "#0284c7", borderRadius: 999 },
  boxText: { color: "#d4d4d8", fontSize: 12, lineHeight: 17, marginTop: 2 },
  boxSub: { color: "#a1a1aa", fontSize: 11 },
  actions: { flexDirection: "row", gap: 10 },
  btnGhost: { flex: 1, borderColor: "#3f3f46", borderWidth: 1, borderRadius: 10, paddingVertical: 11, alignItems: "center" },
  btnGhostText: { color: "#d4d4d8", fontSize: 13, fontWeight: "600" },
  btnPrimary: { flex: 1.3, backgroundColor: "#0284c7", borderRadius: 10, paddingVertical: 11, alignItems: "center" },
  btnPrimaryText: { color: "#fafafa", fontSize: 13, fontWeight: "700" },
});
