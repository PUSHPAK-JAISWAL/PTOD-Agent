import type { WorkerStatus } from "./types";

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

export async function fetchWorkerStatus(workerUrl: string): Promise<WorkerStatus> {
  const base = workerUrl.trim().replace(/\/$/, "");
  if (!base) {
    throw new Error("Set your Cloudflare Worker URL in Settings first.");
  }
  const resp = await fetch(`${base}/status`, { method: "GET" });
  if (!resp.ok) {
    throw new Error(`Worker /status returned HTTP ${resp.status}`);
  }
  return (await resp.json()) as WorkerStatus;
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
