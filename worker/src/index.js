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

const AUTH_STATUSES = new Set([
  "auth_expired",
  "blocked_by_challenge",
  "missing_credentials",
]);

const CODE_STATUSES = new Set([
  "syntax_error",
  "smoke_test_failed",
  "submit_error",
  "wrong answer",
  "time limit exceeded",
  "runtime error",
  "compilation error",
  "memory limit exceeded",
  "output limit exceeded",
  "constraint_failed",
  "failed",
]);

const OK_STATUSES = new Set(["accepted", "dry_run", "correct"]);

const ALERT_STATUSES = new Set([
  ...AUTH_STATUSES,
  "syntax_error",
  "smoke_test_failed",
  "missing_problem_id",
  "error",
]);

function classifyStatus(rawStatus) {
  const low = String(rawStatus || "").trim().toLowerCase();
  if (AUTH_STATUSES.has(low)) return "auth";
  if (OK_STATUSES.has(low)) return "ok";
  if (CODE_STATUSES.has(low) || low.includes("time limit") || low.includes("wrong") || low.includes("error")) {
    return "code";
  }
  return "system";
}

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
      const category = classifyStatus(status);
      const errorMessage = String(
        submit?.error_message || item?.syntax_error || item?.error || "",
      ).slice(0, 240);
      const actionRequired = String(submit?.action_required || errorMessage || "").slice(0, 240);
      return {
        platform: String(item?.platform || ""),
        title: String(item?.title || ""),
        slug: String(item?.slug || ""),
        status,
        category,
        needsAttention: category !== "ok",
        actionRequired,
        errorMessage,
        reasoningEffort: String(item?.reasoning_effort || ""),
        attemptsCount: Array.isArray(item?.attempts) ? item.attempts.length : 0,
        passedTestCases:
          typeof submit?.passed_test_cases === "number" ? submit.passed_test_cases : null,
        totalTestCases:
          typeof submit?.total_test_cases === "number" ? submit.total_test_cases : null,
      };
    });
    return {
      dryRun: typeof parsed?.dry_run === "boolean" ? parsed.dry_run : null,
      elapsedMs: typeof parsed?.elapsed_ms === "number" ? parsed.elapsed_ms : null,
      platforms,
      authAlerts: platforms.filter((p) => p.category === "auth"),
      codeFailures: platforms.filter((p) => p.category === "code"),
      alerts: platforms.filter((p) => p.needsAttention),
    };
  } catch {
    return {
      dryRun: null,
      elapsedMs: null,
      platforms: [],
      authAlerts: [],
      codeFailures: [],
      alerts: [],
    };
  }
}

export {
  ALERT_STATUSES,
  AUTH_STATUSES,
  CODE_STATUSES,
  IST_OFFSET_MS,
  KV_TTL_SECONDS,
  WINDOW_DURATION_MS,
  classifyStatus,
  getIstParts,
  randomTargetMs,
  summarizeRunBody,
  toIstString,
};

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function logEvent(event, meta = {}) {
  console.log(JSON.stringify({ event, at: new Date().toISOString(), ...meta }));
}

async function wakeRender(baseUrl) {
  const healthUrl = `${baseUrl.replace(/\/$/, "")}/health`;
  for (let attempt = 1; attempt <= WAKE_MAX_ATTEMPTS; attempt++) {
    try {
      const resp = await fetch(healthUrl, { method: "GET" });
      if (resp.ok) {
        logEvent("wake_ok", { attempt, httpStatus: resp.status });
        return true;
      }
      logEvent("wake_retry", { attempt, httpStatus: resp.status });
    } catch (err) {
      logEvent("wake_retry", { attempt, error: err?.name || "fetch_error" });
    }
    await sleep(WAKE_INTERVAL_MS);
  }
  logEvent("wake_failed", { attempts: WAKE_MAX_ATTEMPTS });
  return false;
}

const LATEST_RUN_KEY = "latest_run";
const TOKENS_KEY = "tokens:latest";

function jsonWithCors(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      "Content-Type": "application/json",
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type,X-Agent-Secret",
      "Cache-Control": "no-store",
    },
  });
}

async function fetchAndCacheTokenHealth(env) {
  if (!env.RENDER_URL || !env.AGENT_SECRET) return null;
  const tokensUrl = `${env.RENDER_URL.replace(/\/$/, "")}/tokens/status`;
  try {
    const resp = await fetch(tokensUrl, {
      method: "GET",
      headers: { "X-Agent-Secret": env.AGENT_SECRET },
    });
    if (!resp.ok) {
      logEvent("token_check_failed", { httpStatus: resp.status });
      return null;
    }
    const data = await resp.json();
    await env.POTD_KV.put(TOKENS_KEY, JSON.stringify(data), { expirationTtl: KV_TTL_SECONDS });
    logEvent("token_check_ok", {
      expired: data?.expired || [],
      missing: data?.missing || [],
    });
    return data;
  } catch (err) {
    logEvent("token_check_error", { error: String(err).slice(0, 160) });
    return null;
  }
}

async function wakeAndTrigger(env, kvKey, record) {
  try {
    logEvent("run_start", { date: record.date, trigger: record.status });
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
    const summary = resp.ok
      ? summarizeRunBody(bodyText)
      : { dryRun: null, elapsedMs: null, platforms: [], authAlerts: [], codeFailures: [], alerts: [] };
    const updated = {
      ...record,
      status: resp.ok ? "done" : "failed",
      httpStatus: resp.status,
      finishedAt: new Date().toISOString(),
      ...summary,
      detail: resp.ok ? "" : bodyText.slice(0, 500),
    };
    await env.POTD_KV.put(kvKey, JSON.stringify(updated), { expirationTtl: KV_TTL_SECONDS });
    await env.POTD_KV.put(LATEST_RUN_KEY, JSON.stringify(updated), { expirationTtl: KV_TTL_SECONDS });
    await fetchAndCacheTokenHealth(env);
    logEvent(resp.ok ? "run_completed" : "run_failed", {
      date: record.date,
      httpStatus: resp.status,
      elapsedMs: summary.elapsedMs,
      authAlerts: summary.authAlerts.map((a) => `${a.platform}:${a.status}`),
      codeFailures: summary.codeFailures.map((c) => `${c.platform}:${c.status}`),
    });
    return updated;
  } catch (err) {
    const failed = {
      ...record,
      status: "failed",
      finishedAt: new Date().toISOString(),
      error: String(err),
    };
    await env.POTD_KV.put(kvKey, JSON.stringify(failed), { expirationTtl: KV_TTL_SECONDS });
    await env.POTD_KV.put(LATEST_RUN_KEY, JSON.stringify(failed), { expirationTtl: KV_TTL_SECONDS });
    logEvent("run_error", { date: record.date, error: String(err).slice(0, 200) });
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
      logEvent("scheduled_created", { date, targetIst: record.targetIst });
    }

    if (record.status !== "pending" || nowMs < record.targetEpochMs) {
      logEvent("scheduled_skip", { date, status: record.status, targetIst: record.targetIst });
      return;
    }

    const triggered = { ...record, status: "triggered", triggeredAt: new Date().toISOString() };
    await env.POTD_KV.put(kvKey, JSON.stringify(triggered), { expirationTtl: KV_TTL_SECONDS });
    logEvent("scheduled_triggered", { date, targetIst: record.targetIst });
    ctx.waitUntil(wakeAndTrigger(env, kvKey, triggered));
  },

  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const { date } = getIstParts();
    const kvKey = `schedule:${date}`;

    if (request.method === "OPTIONS") {
      return jsonWithCors({ ok: true }, 204);
    }

    if (url.pathname === "/status" && request.method === "GET") {
      const raw = await env.POTD_KV.get(kvKey);
      return jsonWithCors(raw ? JSON.parse(raw) : { date, status: "not_scheduled" });
    }

    if (url.pathname === "/events" && request.method === "GET") {
      const [todayRaw, latestRaw, tokensRaw] = await Promise.all([
        env.POTD_KV.get(kvKey),
        env.POTD_KV.get(LATEST_RUN_KEY),
        env.POTD_KV.get(TOKENS_KEY),
      ]);
      const today = todayRaw ? JSON.parse(todayRaw) : { date, status: "not_scheduled" };
      const latestRun = latestRaw ? JSON.parse(latestRaw) : null;
      const tokenHealth = tokensRaw ? JSON.parse(tokensRaw) : null;
      const updatedAt =
        today?.finishedAt || today?.triggeredAt || latestRun?.finishedAt || tokenHealth?.checked_at || "";
      const revision = `${date}:${today?.status || ""}:${today?.finishedAt || ""}:${tokenHealth?.checked_at || ""}`;
      return jsonWithCors({ date, today, latestRun, tokenHealth, updatedAt, revision });
    }

    if (url.pathname === "/tokens" && request.method === "GET") {
      const shouldRefresh = url.searchParams.get("refresh") === "1";
      let tokenHealth = null;
      if (shouldRefresh) {
        tokenHealth = await fetchAndCacheTokenHealth(env);
      }
      if (!tokenHealth) {
        const cached = await env.POTD_KV.get(TOKENS_KEY);
        tokenHealth = cached ? JSON.parse(cached) : null;
      }
      return jsonWithCors(tokenHealth || { checked_at: null, platforms: {}, expired: [], missing: [] });
    }

    if (url.pathname === "/trigger" && request.method === "POST") {
      const secret = request.headers.get("X-Agent-Secret");
      if (!env.AGENT_SECRET || secret !== env.AGENT_SECRET) {
        return jsonWithCors({ error: "unauthorized" }, 401);
      }
      const record = { date, status: "manual_triggered", triggeredAt: new Date().toISOString() };
      logEvent("manual_trigger", { date });
      ctx.waitUntil(wakeAndTrigger(env, kvKey, record));
      return jsonWithCors({ ok: true, status: "triggered" }, 202);
    }

    return jsonWithCors({ service: "ptod-agent-scheduler", ok: true });
  },
};
