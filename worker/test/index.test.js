import assert from "node:assert/strict";
import { afterEach, beforeEach, describe, it } from "node:test";

import worker, {
  IST_OFFSET_MS,
  KV_TTL_SECONDS,
  WINDOW_DURATION_MS,
  getIstParts,
  randomTargetMs,
  summarizeRunBody,
  toIstString,
} from "../src/index.js";

function createFakeKV() {
  const store = new Map();
  const optionsByKey = new Map();
  const puts = [];
  return {
    store,
    optionsByKey,
    puts,
    async get(key) {
      return store.has(key) ? store.get(key) : null;
    },
    async put(key, value, options) {
      store.set(key, value);
      optionsByKey.set(key, options);
      puts.push({ key, value: JSON.parse(value), options });
    },
  };
}

function createFakeCtx() {
  const tasks = [];
  return {
    tasks,
    waitUntil(promise) {
      tasks.push(Promise.resolve(promise));
    },
    async flush() {
      await Promise.all(tasks);
    },
  };
}

function createEnv(overrides = {}) {
  return {
    POTD_KV: createFakeKV(),
    RENDER_URL: "https://ptod-agent.onrender.com",
    AGENT_SECRET: "test-secret-123",
    ...overrides,
  };
}

describe("ptod-agent Cloudflare Worker", () => {
  let originalFetch;
  let originalDateNow;
  let originalSetTimeout;
  let originalMathRandom;
  let sleepCalls;

  beforeEach(() => {
    originalFetch = globalThis.fetch;
    originalDateNow = Date.now;
    originalSetTimeout = globalThis.setTimeout;
    originalMathRandom = Math.random;
    sleepCalls = [];
    globalThis.setTimeout = (fn, ms, ...args) => {
      sleepCalls.push(ms);
      return originalSetTimeout(fn, 0, ...args);
    };
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    Date.now = originalDateNow;
    globalThis.setTimeout = originalSetTimeout;
    Math.random = originalMathRandom;
  });

  describe("IST window helpers and boundaries", () => {
    it("computes IST date, hour, and startOfDayUtcMs at window boundaries", () => {
      // 2026-12-30 18:30:00 UTC === 2026-12-31 00:00:00 IST
      const startIst = Date.UTC(2026, 11, 30, 18, 30, 0);
      assert.deepEqual(getIstParts(startIst), {
        date: "2026-12-31",
        hour: 0,
        startOfDayUtcMs: startIst,
      });
      assert.equal(toIstString(startIst), "2026-12-31 00:00:00 IST");

      // 2026-12-31 06:29:59 UTC === 2026-12-31 11:59:59 IST (inside window)
      const lastMinute = Date.UTC(2026, 11, 31, 6, 29, 59);
      assert.deepEqual(getIstParts(lastMinute), {
        date: "2026-12-31",
        hour: 11,
        startOfDayUtcMs: startIst,
      });

      // 2026-12-31 06:30:00 UTC === 2026-12-31 12:00:00 IST (outside window)
      const noonIst = Date.UTC(2026, 11, 31, 6, 30, 0);
      assert.deepEqual(getIstParts(noonIst), {
        date: "2026-12-31",
        hour: 12,
        startOfDayUtcMs: startIst,
      });

      // 2026-12-30 18:29:59 UTC === 2026-12-30 23:59:59 IST (prev IST day, outside window)
      const prevDayEnd = Date.UTC(2026, 11, 30, 18, 29, 59);
      const prevDayStart = Date.UTC(2026, 11, 29, 18, 30, 0);
      assert.deepEqual(getIstParts(prevDayEnd), {
        date: "2026-12-30",
        hour: 23,
        startOfDayUtcMs: prevDayStart,
      });
    });

    it("randomTargetMs always falls strictly within [00:00 IST, 12:00 IST)", () => {
      const startIst = Date.UTC(2026, 11, 30, 18, 30, 0);
      const endIst = startIst + WINDOW_DURATION_MS;
      assert.equal(IST_OFFSET_MS, 5.5 * 60 * 60 * 1000);
      assert.equal(WINDOW_DURATION_MS, 12 * 60 * 60 * 1000);

      Math.random = () => 0;
      assert.equal(randomTargetMs(startIst), startIst);

      Math.random = () => 0.99999999;
      const maxTarget = randomTargetMs(startIst);
      assert.ok(maxTarget >= startIst && maxTarget < endIst);
    });

    it("skips scheduled ticks at or after 12:00 IST (06:30 UTC)", async () => {
      const env = createEnv();
      const ctx = createFakeCtx();
      let fetchCalled = false;
      globalThis.fetch = async () => {
        fetchCalled = true;
        return new Response("ok");
      };

      // 12:00 IST = 06:30 UTC
      Date.now = () => Date.UTC(2026, 11, 31, 6, 30, 0);
      await worker.scheduled({}, env, ctx);
      await ctx.flush();

      assert.equal(env.POTD_KV.store.size, 0);
      assert.equal(ctx.tasks.length, 0);
      assert.equal(fetchCalled, false);
    });

    it("schedules on 00:00 IST (18:30 UTC prev day) and 11:59 IST (06:29 UTC)", async () => {
      globalThis.fetch = async () => {
        throw new Error("should not fetch when target is in future");
      };

      // 00:00 IST = 18:30 UTC previous day
      const envStart = createEnv();
      const ctxStart = createFakeCtx();
      const startUtc = Date.UTC(2026, 11, 30, 18, 30, 0);
      Date.now = () => startUtc;
      Math.random = () => 0.5;

      await worker.scheduled({}, envStart, ctxStart);
      const savedStart = JSON.parse(await envStart.POTD_KV.get("schedule:2026-12-31"));
      assert.equal(savedStart.date, "2026-12-31");
      assert.equal(savedStart.status, "pending");
      assert.equal(savedStart.targetEpochMs, startUtc + 6 * 60 * 60 * 1000);
      assert.equal(savedStart.targetIst, "2026-12-31 06:00:00 IST");
      assert.deepEqual(envStart.POTD_KV.optionsByKey.get("schedule:2026-12-31"), {
        expirationTtl: KV_TTL_SECONDS,
      });

      // 11:59 IST = 06:29 UTC (last minute inside window)
      const envEnd = createEnv();
      const ctxEnd = createFakeCtx();
      const lastMinUtc = Date.UTC(2026, 11, 31, 6, 29, 0);
      Date.now = () => lastMinUtc;
      Math.random = () => 0.99999;

      await worker.scheduled({}, envEnd, ctxEnd);
      const savedEnd = JSON.parse(await envEnd.POTD_KV.get("schedule:2026-12-31"));
      assert.equal(savedEnd.date, "2026-12-31");
      assert.equal(savedEnd.status, "pending");
      assert.ok(savedEnd.targetEpochMs >= startUtc);
      assert.ok(savedEnd.targetEpochMs < startUtc + WINDOW_DURATION_MS);
    });
  });

  describe("scheduled execution flow", () => {
    it("first tick schedules one pending target in [00:00 IST, 12:00 IST) with TTL and does not trigger early", async () => {
      const env = createEnv();
      const ctx = createFakeCtx();
      let fetchCalls = 0;
      globalThis.fetch = async () => {
        fetchCalls += 1;
        return new Response("ok");
      };

      const startIst = Date.UTC(2026, 11, 30, 18, 30, 0);
      Date.now = () => startIst + 60_000;
      Math.random = () => 0.25; // 03:00 IST

      await worker.scheduled({}, env, ctx);
      await ctx.flush();

      const kvKey = "schedule:2026-12-31";
      const record = JSON.parse(await env.POTD_KV.get(kvKey));
      assert.equal(record.status, "pending");
      assert.equal(record.targetEpochMs, startIst + 3 * 60 * 60 * 1000);
      assert.ok(record.targetEpochMs >= startIst);
      assert.ok(record.targetEpochMs < startIst + WINDOW_DURATION_MS);
      assert.equal(env.POTD_KV.optionsByKey.get(kvKey).expirationTtl, 48 * 60 * 60);
      assert.equal(fetchCalls, 0);

      // Tick strictly before targetEpochMs does NOT re-schedule or trigger
      Date.now = () => record.targetEpochMs - 1;
      Math.random = () => 0.0;
      await worker.scheduled({}, env, ctx);
      await ctx.flush();

      assert.equal(env.POTD_KV.puts.length, 1);
      assert.equal(fetchCalls, 0);
      assert.equal(ctx.tasks.length, 0);
    });

    it("triggers at/after targetEpochMs, retries /health wake, calls POST /run with secret, and marks done", async () => {
      const env = createEnv({ RENDER_URL: "https://ptod-agent.onrender.com/" });
      const ctx = createFakeCtx();
      const startIst = Date.UTC(2026, 11, 30, 18, 30, 0);
      const targetEpochMs = startIst + 2 * 60 * 60 * 1000;

      await env.POTD_KV.put(
        "schedule:2026-12-31",
        JSON.stringify({
          date: "2026-12-31",
          targetEpochMs,
          targetIst: toIstString(targetEpochMs),
          status: "pending",
        }),
        { expirationTtl: KV_TTL_SECONDS },
      );

      const calls = [];
      let healthAttempt = 0;
      globalThis.fetch = async (url, init = {}) => {
        calls.push({ url: String(url), init });
        if (String(url).endsWith("/health")) {
          healthAttempt += 1;
          if (healthAttempt === 1) return new Response("starting", { status: 503 });
          if (healthAttempt === 2) throw new TypeError("network down");
          return new Response(JSON.stringify({ status: "ok" }), { status: 200 });
        }
        return new Response(JSON.stringify({ dry_run: true, results: [] }), { status: 200 });
      };

      Date.now = () => targetEpochMs;
      await worker.scheduled({}, env, ctx);

      // Immediately marked "triggered" before background wakeAndTrigger resolves
      assert.equal(env.POTD_KV.puts.length, 2);
      assert.equal(env.POTD_KV.puts[1].value.status, "triggered");
      assert.equal(env.POTD_KV.puts[1].options.expirationTtl, KV_TTL_SECONDS);
      assert.equal(ctx.tasks.length, 1);

      await ctx.flush();

      assert.equal(calls.length, 5);
      assert.deepEqual(
        calls.map((c) => `${c.init.method} ${c.url}`),
        [
          "GET https://ptod-agent.onrender.com/health",
          "GET https://ptod-agent.onrender.com/health",
          "GET https://ptod-agent.onrender.com/health",
          "POST https://ptod-agent.onrender.com/run",
          "GET https://ptod-agent.onrender.com/tokens/status",
        ],
      );
      assert.deepEqual(sleepCalls, [5000, 5000]);

      const runCall = calls[3];
      assert.equal(runCall.init.headers["Content-Type"], "application/json");
      assert.equal(runCall.init.headers["X-Agent-Secret"], "test-secret-123");
      assert.deepEqual(JSON.parse(runCall.init.body), {
        platforms: ["leetcode", "gfg", "tuf"],
      });

      const finalRecord = JSON.parse(await env.POTD_KV.get("schedule:2026-12-31"));
      assert.equal(finalRecord.status, "done");
      assert.equal(finalRecord.httpStatus, 200);
      assert.ok(finalRecord.triggeredAt);
      assert.ok(finalRecord.finishedAt);
      assert.equal(finalRecord.detail, "");
      assert.equal(finalRecord.dryRun, true);
      assert.deepEqual(finalRecord.platforms, []);
      assert.deepEqual(finalRecord.alerts, []);
      assert.equal(env.POTD_KV.optionsByKey.get("schedule:2026-12-31").expirationTtl, KV_TTL_SECONDS);
    });

    it("summarizeRunBody extracts platform alerts and actionRequired safely", () => {
      const summary = summarizeRunBody(
        JSON.stringify({
          dry_run: false,
          elapsed_ms: 4200,
          results: [
            {
              platform: "leetcode",
              title: "Two Sum",
              slug: "two-sum",
              status: "Accepted",
              submit: { status: "Accepted", code: "HIDDEN_CODE" },
            },
            {
              platform: "gfg",
              title: "Card Rotation",
              slug: "card-rotation5834",
              status: "auth_expired",
              submit: {
                status: "auth_expired",
                action_required: "Refresh GFG_COOKIE via update_tokens.py",
              },
            },
          ],
        }),
      );
      assert.equal(summary.dryRun, false);
      assert.equal(summary.elapsedMs, 4200);
      assert.equal(summary.platforms.length, 2);
      assert.equal(summary.authAlerts.length, 1);
      assert.equal(summary.codeFailures.length, 0);
      assert.equal(summary.alerts.length, 1);
      assert.equal(summary.alerts[0].platform, "gfg");
      assert.equal(summary.alerts[0].category, "auth");
      assert.equal(summary.alerts[0].needsAttention, true);
      assert.match(summary.alerts[0].actionRequired, /GFG_COOKIE/);
      assert.equal(JSON.stringify(summary).includes("HIDDEN_CODE"), false);

      const withCodeFail = summarizeRunBody(
        JSON.stringify({
          dry_run: false,
          results: [
            {
              platform: "gfg",
              title: "Initial Arrangement of Cards",
              slug: "card-rotation5834",
              status: "Time limit exceeded",
              reasoning_effort: "high",
              attempts: [{ effort: "low" }, { effort: "medium" }, { effort: "high" }],
              submit: {
                status: "Time limit exceeded",
                error_message: "Time limit exceeded",
                passed_test_cases: 914,
                total_test_cases: 1068,
              },
            },
          ],
        }),
      );
      assert.equal(withCodeFail.authAlerts.length, 0);
      assert.equal(withCodeFail.codeFailures.length, 1);
      assert.equal(withCodeFail.codeFailures[0].category, "code");
      assert.equal(withCodeFail.codeFailures[0].passedTestCases, 914);
      assert.equal(withCodeFail.codeFailures[0].totalTestCases, 1068);
      assert.equal(withCodeFail.codeFailures[0].attemptsCount, 3);
      assert.equal(withCodeFail.codeFailures[0].reasoningEffort, "high");
    });

    it("does not re-trigger when status is already triggered or done", async () => {
      const startIst = Date.UTC(2026, 11, 30, 18, 30, 0);
      const targetEpochMs = startIst + 60 * 60 * 1000;
      Date.now = () => targetEpochMs + 10_000;

      let fetchCalls = 0;
      globalThis.fetch = async () => {
        fetchCalls += 1;
        return new Response("ok");
      };

      for (const status of ["triggered", "done"]) {
        const env = createEnv();
        const ctx = createFakeCtx();
        await env.POTD_KV.put(
          "schedule:2026-12-31",
          JSON.stringify({
            date: "2026-12-31",
            targetEpochMs,
            targetIst: toIstString(targetEpochMs),
            status,
          }),
          { expirationTtl: KV_TTL_SECONDS },
        );

        await worker.scheduled({}, env, ctx);
        await ctx.flush();

        assert.equal(ctx.tasks.length, 0, `should not schedule task when status=${status}`);
        assert.equal(env.POTD_KV.puts.length, 1, `should not overwrite KV when status=${status}`);
      }
      assert.equal(fetchCalls, 0);
    });

    it("marks failed without calling POST /run if /health never recovers", async () => {
      const env = createEnv();
      const ctx = createFakeCtx();
      const startIst = Date.UTC(2026, 11, 30, 18, 30, 0);
      const targetEpochMs = startIst + 60 * 60 * 1000;
      await env.POTD_KV.put(
        "schedule:2026-12-31",
        JSON.stringify({
          date: "2026-12-31",
          targetEpochMs,
          targetIst: toIstString(targetEpochMs),
          status: "pending",
        }),
      );

      let healthCalls = 0;
      let runCalls = 0;
      globalThis.fetch = async (url) => {
        if (String(url).endsWith("/health")) {
          healthCalls += 1;
          return new Response("down", { status: 502 });
        }
        runCalls += 1;
        return new Response("ok", { status: 200 });
      };

      Date.now = () => targetEpochMs;
      await worker.scheduled({}, env, ctx);
      await ctx.flush();

      assert.equal(healthCalls, 18);
      assert.equal(runCalls, 0);
      const finalRecord = JSON.parse(await env.POTD_KV.get("schedule:2026-12-31"));
      assert.equal(finalRecord.status, "failed");
      assert.match(finalRecord.error, /did not respond healthy/i);
    });

    it("marks failed when POST /run returns non-2xx", async () => {
      const env = createEnv();
      const ctx = createFakeCtx();
      const startIst = Date.UTC(2026, 11, 30, 18, 30, 0);
      const targetEpochMs = startIst + 60 * 60 * 1000;
      await env.POTD_KV.put(
        "schedule:2026-12-31",
        JSON.stringify({
          date: "2026-12-31",
          targetEpochMs,
          targetIst: toIstString(targetEpochMs),
          status: "pending",
        }),
      );

      globalThis.fetch = async (url) => {
        if (String(url).endsWith("/health")) {
          return new Response("ok", { status: 200 });
        }
        return new Response("server boom", { status: 500 });
      };

      Date.now = () => targetEpochMs;
      await worker.scheduled({}, env, ctx);
      await ctx.flush();

      const finalRecord = JSON.parse(await env.POTD_KV.get("schedule:2026-12-31"));
      assert.equal(finalRecord.status, "failed");
      assert.equal(finalRecord.httpStatus, 500);
      assert.equal(finalRecord.detail, "server boom");
    });
  });

  describe("HTTP routes", () => {
    it("GET /status returns not_scheduled when absent and scheduled JSON when present", async () => {
      Date.now = () => Date.UTC(2026, 11, 31, 1, 0, 0); // 2026-12-31 06:30 IST
      const env = createEnv();
      const ctx = createFakeCtx();

      const emptyResp = await worker.fetch(
        new Request("https://worker.example/status", { method: "GET" }),
        env,
        ctx,
      );
      assert.equal(emptyResp.status, 200);
      assert.deepEqual(await emptyResp.json(), {
        date: "2026-12-31",
        status: "not_scheduled",
      });

      const expected = {
        date: "2026-12-31",
        targetEpochMs: Date.UTC(2026, 11, 31, 3, 0, 0),
        targetIst: "2026-12-31 08:30:00 IST",
        status: "pending",
      };
      await env.POTD_KV.put("schedule:2026-12-31", JSON.stringify(expected));

      const scheduledResp = await worker.fetch(
        new Request("https://worker.example/status", { method: "GET" }),
        env,
        ctx,
      );
      assert.equal(scheduledResp.status, 200);
      assert.deepEqual(await scheduledResp.json(), expected);
    });

    it("POST /trigger returns 401 on missing, wrong, or unconfigured X-Agent-Secret", async () => {
      Date.now = () => Date.UTC(2026, 11, 31, 1, 0, 0);
      let fetchCalled = false;
      globalThis.fetch = async () => {
        fetchCalled = true;
        return new Response("ok");
      };

      const env = createEnv();
      const ctx = createFakeCtx();

      const missingResp = await worker.fetch(
        new Request("https://worker.example/trigger", { method: "POST" }),
        env,
        ctx,
      );
      assert.equal(missingResp.status, 401);
      assert.deepEqual(await missingResp.json(), { error: "unauthorized" });

      const wrongResp = await worker.fetch(
        new Request("https://worker.example/trigger", {
          method: "POST",
          headers: { "X-Agent-Secret": "wrong-secret" },
        }),
        env,
        ctx,
      );
      assert.equal(wrongResp.status, 401);

      const noSecretEnv = createEnv({ AGENT_SECRET: "" });
      const unsetResp = await worker.fetch(
        new Request("https://worker.example/trigger", {
          method: "POST",
          headers: { "X-Agent-Secret": "" },
        }),
        noSecretEnv,
        ctx,
      );
      assert.equal(unsetResp.status, 401);

      await ctx.flush();
      assert.equal(ctx.tasks.length, 0);
      assert.equal(fetchCalled, false);
    });

    it("POST /trigger returns 202 on valid secret and runs wake + trigger", async () => {
      Date.now = () => Date.UTC(2026, 11, 31, 1, 0, 0);
      const env = createEnv();
      const ctx = createFakeCtx();
      const calls = [];
      globalThis.fetch = async (url, init = {}) => {
        calls.push({ url: String(url), init });
        if (String(url).endsWith("/health")) {
          return new Response("ok", { status: 200 });
        }
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      };

      const resp = await worker.fetch(
        new Request("https://worker.example/trigger", {
          method: "POST",
          headers: { "X-Agent-Secret": "test-secret-123" },
        }),
        env,
        ctx,
      );
      assert.equal(resp.status, 202);
      assert.deepEqual(await resp.json(), { ok: true, status: "triggered" });
      assert.equal(ctx.tasks.length, 1);

      await ctx.flush();

      assert.deepEqual(
        calls.map((c) => `${c.init.method} ${c.url}`),
        [
          "GET https://ptod-agent.onrender.com/health",
          "POST https://ptod-agent.onrender.com/run",
          "GET https://ptod-agent.onrender.com/tokens/status",
        ],
      );
      assert.equal(calls[1].init.headers["X-Agent-Secret"], "test-secret-123");
      const saved = JSON.parse(await env.POTD_KV.get("schedule:2026-12-31"));
      assert.equal(saved.status, "done");
      assert.equal(saved.httpStatus, 200);
    });

    it("GET /events returns today, latestRun, and tokenHealth snapshot", async () => {
      Date.now = () => Date.UTC(2026, 11, 31, 4, 0, 0);
      const env = createEnv();
      const ctx = createFakeCtx();
      await env.POTD_KV.put(
        "latest_run",
        JSON.stringify({ date: "2026-12-30", status: "done", finishedAt: "2026-12-30T05:00:00Z" }),
      );
      await env.POTD_KV.put(
        "tokens:latest",
        JSON.stringify({ checked_at: "2026-12-31T03:00:00Z", platforms: {}, expired: ["gfg"], missing: [] }),
      );

      const resp = await worker.fetch(new Request("https://worker.example/events"), env, ctx);
      assert.equal(resp.status, 200);
      const body = await resp.json();
      assert.equal(body.date, "2026-12-31");
      assert.equal(body.today.status, "not_scheduled");
      assert.equal(body.latestRun.date, "2026-12-30");
      assert.deepEqual(body.tokenHealth.expired, ["gfg"]);
      assert.ok(body.revision);
    });

    it("GET /tokens?refresh=1 queries Render /tokens/status and caches result", async () => {
      const env = createEnv();
      const ctx = createFakeCtx();
      const mockHealth = {
        checked_at: "2026-12-31T05:00:00Z",
        platforms: {
          leetcode: { platform: "leetcode", state: "valid", http_status: 200 },
          gfg: { platform: "gfg", state: "expired", http_status: 403 },
          tuf: { platform: "tuf", state: "valid", http_status: 200 },
        },
        expired: ["gfg"],
        missing: [],
      };
      globalThis.fetch = async (url, init = {}) => {
        assert.equal(String(url), "https://ptod-agent.onrender.com/tokens/status");
        assert.equal(init.headers["X-Agent-Secret"], "test-secret-123");
        return new Response(JSON.stringify(mockHealth), { status: 200 });
      };

      const resp = await worker.fetch(
        new Request("https://worker.example/tokens?refresh=1"),
        env,
        ctx,
      );
      assert.equal(resp.status, 200);
      assert.deepEqual(await resp.json(), mockHealth);
      assert.deepEqual(JSON.parse(await env.POTD_KV.get("tokens:latest")), mockHealth);
    });

    it("returns service info on unknown routes", async () => {
      const env = createEnv();
      const ctx = createFakeCtx();
      const resp = await worker.fetch(new Request("https://worker.example/"), env, ctx);
      assert.equal(resp.status, 200);
      assert.deepEqual(await resp.json(), { service: "ptod-agent-scheduler", ok: true });
    });
  });
});
