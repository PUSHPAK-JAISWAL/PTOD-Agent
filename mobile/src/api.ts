import type { TokenHealth, WorkerEvents, WorkerStatus } from "./types";

export async function checkRenderHealth(renderUrl: string): Promise<"online" | "offline"> {
  const base = renderUrl.trim().replace(/\/$/, "");
  if (!base) return "offline";
  try {
    const resp = await fetch(`${base}/health`, { method: "GET" });
    return resp.ok ? "online" : "offline";
  } catch {
    return "offline";
  }
}

export async function fetchWorkerEvents(workerUrl: string): Promise<WorkerEvents> {
  const base = workerUrl.trim().replace(/\/$/, "");
  if (!base) {
    throw new Error("Set your Cloudflare Worker URL in Settings first.");
  }
  const resp = await fetch(`${base}/events`, { method: "GET" });
  if (resp.status === 404) {
    const legacyResp = await fetch(`${base}/status`, { method: "GET" });
    if (!legacyResp.ok) throw new Error(`Worker returned HTTP ${legacyResp.status}`);
    const today = (await legacyResp.json()) as WorkerStatus;
    return {
      date: today.date || "",
      today,
      latestRun: today.status === "done" || today.status === "failed" ? today : null,
      tokenHealth: null,
      updatedAt: today.finishedAt || today.triggeredAt || "",
      revision: `${today.date || ""}:${today.status}`,
    };
  }
  if (!resp.ok) {
    throw new Error(`Worker /events returned HTTP ${resp.status}`);
  }
  return (await resp.json()) as WorkerEvents;
}

export async function fetchTokenHealth(workerUrl: string, refresh = false): Promise<TokenHealth> {
  const base = workerUrl.trim().replace(/\/$/, "");
  if (!base) {
    throw new Error("Set your Cloudflare Worker URL in Settings first.");
  }
  const url = `${base}/tokens${refresh ? "?refresh=1" : ""}`;
  const resp = await fetch(url, { method: "GET" });
  if (!resp.ok) {
    throw new Error(`Token check returned HTTP ${resp.status}`);
  }
  return (await resp.json()) as TokenHealth;
}

export async function triggerWorkerRun(workerUrl: string, agentSecret: string): Promise<void> {
  const base = workerUrl.trim().replace(/\/$/, "");
  if (!base) throw new Error("Set your Cloudflare Worker URL in Settings first.");
  if (!agentSecret) throw new Error("Set your AGENT_SECRET in Settings first.");

  const resp = await fetch(`${base}/trigger`, {
    method: "POST",
    headers: { "X-Agent-Secret": agentSecret },
  });
  if (!resp.ok) {
    throw new Error(`Trigger failed: HTTP ${resp.status}`);
  }
}
