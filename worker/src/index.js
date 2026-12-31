const IST_OFFSET_MS = 5.5 * 60 * 60 * 1000;
const WINDOW_DURATION_MS = 12 * 60 * 60 * 1000;
const KV_TTL_SECONDS = 48 * 60 * 60;
const WAKE_MAX_ATTEMPTS = 18;
const WAKE_INTERVAL_MS = 5000;

function getIstParts(nowMs = Date.now()) {
  const ist = new Date(nowMs + IST_OFFSET_MS);
  const year = ist.getUTCFullYear();
  const month = String(ist.getUTCMonth() + 1).padStart(2, "0");
  const day = String(ist.getUTCDate()).padStart(2, "0");
  const date = `${year}-${month}-${day}`;
  const hour = ist.getUTCHours();
  const startOfDayUtcMs = Date.UTC(year, ist.getUTCMonth(), ist.getUTCDate()) - IST_OFFSET_MS;
  return { date, hour, startOfDayUtcMs };
}

function randomTargetMs(startOfDayUtcMs) {
  return startOfDayUtcMs + Math.floor(Math.random() * WINDOW_DURATION_MS);
}

function toIstString(epochMs) {
  return new Date(epochMs + IST_OFFSET_MS).toISOString().replace("T", " ").slice(0, 19) + " IST";
}

const ALERT_STATUSES = new Set([
  "auth_expired",
  "blocked_by_challenge",
  "missing_credentials",
  "missing_problem_id",
  "syntax_error",
  "smoke_test_failed",
  "error",
]);

function summarizeRunBody(bodyText) {
  try {
    const parsed = JSON.parse(bodyText);
    const list = Array.isArray(parsed?.result?.results)
      ? parsed.result.results
      : Array.isArray(parsed?.results)
        ? parsed.results
        : [];
    const platforms = list.map((item) => {
      const submit = item?.submit || {};
      const status = String(item?.status || submit?.status || "unknown");
      const actionRequired = submit?.action_required || item?.error || item?.syntax_error || "";
      return {
        platform: String(item?.platform || ""),
        title: String(item?.title || ""),
        slug: String(item?.slug || ""),
        status,
        needsAttention: ALERT_STATUSES.has(status),
        actionRequired: String(actionRequired).slice(0, 240),
      };
    });
    return {
      dryRun: typeof parsed?.dry_run === "boolean" ? parsed.dry_run : null,
      elapsedMs: typeof parsed?.elapsed_ms === "number" ? parsed.elapsed_ms : null,
      platforms,
      alerts: platforms.filter((p) => p.needsAttention),
    };
  } catch {
    return { dryRun: null, elapsedMs: null, platforms: [], alerts: [] };
  }
}

export {
  ALERT_STATUSES,
  IST_OFFSET_MS,
  KV_TTL_SECONDS,
  WINDOW_DURATION_MS,
  getIstParts,
  randomTargetMs,
  summarizeRunBody,
  toIstString,
};

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function wakeRender(baseUrl) {
  const healthUrl = `${baseUrl.replace(/\/$/, "")}/health`;
  for (let attempt = 1; attempt <= WAKE_MAX_ATTEMPTS; attempt++) {
    try {
      const resp = await fetch(healthUrl, { method: "GET" });
      if (resp.ok) return true;
    } catch {
      // Retry while Render spins up.
    }
    await sleep(WAKE_INTERVAL_MS);
  }
  return false;
}

async function wakeAndTrigger(env, kvKey, record) {
  try {
    const awake = await wakeRender(env.RENDER_URL);
    if (!awake) {
      throw new Error("Render service did not respond healthy in time");
    }

    const runUrl = `${env.RENDER_URL.replace(/\/$/, "")}/run`;
    const resp = await fetch(runUrl, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Agent-Secret": env.AGENT_SECRET,
      },
      body: JSON.stringify({ platforms: ["leetcode", "gfg", "tuf"] }),
    });

    const bodyText = await resp.text();
    const summary = resp.ok ? summarizeRunBody(bodyText) : { dryRun: null, elapsedMs: null, platforms: [], alerts: [] };
    const updated = {
      ...record,
      status: resp.ok ? "done" : "failed",
      httpStatus: resp.status,
      finishedAt: new Date().toISOString(),
      ...summary,
      detail: resp.ok ? "" : bodyText.slice(0, 500),
    };
    await env.POTD_KV.put(kvKey, JSON.stringify(updated), { expirationTtl: KV_TTL_SECONDS });
    return updated;
  } catch (err) {
    const failed = {
      ...record,
      status: "failed",
      finishedAt: new Date().toISOString(),
      error: String(err),
    };
    await env.POTD_KV.put(kvKey, JSON.stringify(failed), { expirationTtl: KV_TTL_SECONDS });
    return failed;
  }
}

export default {
  async scheduled(_controller, env, ctx) {
    const nowMs = Date.now();
    const { date, hour, startOfDayUtcMs } = getIstParts(nowMs);
    if (hour < 0 || hour >= 12) return;

    const kvKey = `schedule:${date}`;
    const raw = await env.POTD_KV.get(kvKey);
    let record = raw ? JSON.parse(raw) : null;

    if (!record) {
      const targetEpochMs = randomTargetMs(startOfDayUtcMs);
      record = {
        date,
        targetEpochMs,
        targetIst: toIstString(targetEpochMs),
        status: "pending",
      };
      await env.POTD_KV.put(kvKey, JSON.stringify(record), { expirationTtl: KV_TTL_SECONDS });
    }

    if (record.status !== "pending" || nowMs < record.targetEpochMs) return;

    const triggered = { ...record, status: "triggered", triggeredAt: new Date().toISOString() };
    await env.POTD_KV.put(kvKey, JSON.stringify(triggered), { expirationTtl: KV_TTL_SECONDS });
    ctx.waitUntil(wakeAndTrigger(env, kvKey, triggered));
  },

  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const { date } = getIstParts();
    const kvKey = `schedule:${date}`;

    if (url.pathname === "/status" && request.method === "GET") {
      const raw = await env.POTD_KV.get(kvKey);
      return Response.json(raw ? JSON.parse(raw) : { date, status: "not_scheduled" });
    }

    if (url.pathname === "/trigger" && request.method === "POST") {
      const secret = request.headers.get("X-Agent-Secret");
      if (!env.AGENT_SECRET || secret !== env.AGENT_SECRET) {
        return Response.json({ error: "unauthorized" }, { status: 401 });
      }
      const record = { date, status: "manual_triggered", triggeredAt: new Date().toISOString() };
      ctx.waitUntil(wakeAndTrigger(env, kvKey, record));
      return Response.json({ ok: true, status: "triggered" }, { status: 202 });
    }

    return Response.json({ service: "ptod-agent-scheduler", ok: true });
  },
};
