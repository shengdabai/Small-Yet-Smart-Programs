import { afterAll, describe, expect, test } from "bun:test";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// bun 1.3.x ignores [test] timeout in bunfig.toml; tests that start bash/bun/python children carry an explicit timeout.
const SLOW_TEST_MS = 60_000;

// 早报降级:来源健康只按本次采集输出与雷达 raw 的固定字段判断;飞书只发合并图。
// 全部本地:bun/git/codex/hermes/python 是桩,代理是回环服务器;不发任何真实请求。

const ROOT = join(import.meta.dir, "..");
const script = join(ROOT, "daily-scan.sh");
const healthPy = join(ROOT, "scripts", "source-health.py");
const dirs: string[] = [];
const tmp = (p: string) => { const d = mkdtempSync(join(tmpdir(), p)); dirs.push(d); return d; };

afterAll(() => {
  for (const dir of dirs) rmSync(dir, { force: true, recursive: true });
});

const HEAD = ["$ bun run scripts/pipeline.ts --mode daily", "=== DAILY SCAN ==="];
const HN = "[hackernews] fetched=100  new=1  threshold=50pts/30d";
const PH = "[producthunt] fetched=50  new=4";
const TOOLIFY_OK = "[toolify] tools_found=30  new=3";
const TOOLIFY_DOWN = "[toolify] unreachable — 后续可走 Firecrawl MCP";
const TAIL = "=== DAILY DONE === new=1  elapsed=22.7s";
const scanLog = (...lines: string[]) => [...HEAD, ...lines, TAIL].join("\n") + "\n";

const rawHealthy = {
  source_health: {
    last30days: { items_by_source: { reddit: 40, hackernews: 12 }, source_states: { reddit: { ok: 5 } }, ok: 5, total: 5, timeout: 0 },
    v2ex: { ok: true }, github: { ok: true },
  },
};

function health(log: string, raw: object | null, radarOk = "1") {
  const d = tmp("morning-health-");
  writeFileSync(join(d, "scan.log"), log);
  const rawPath = raw ? join(d, "raw.json") : "";
  if (raw) writeFileSync(rawPath, JSON.stringify(raw));
  const out = join(d, "health.json");
  const r = Bun.spawnSync(["python3", "-I", healthPy, join(d, "scan.log"), rawPath, radarOk, out]);
  return { code: r.exitCode, bad: r.stdout.toString().trim(), items: JSON.parse(readFileSync(out, "utf8")) as { name: string; ok: boolean; note: string }[] };
}

describe("source-health.py", () => {
  test("all sources healthy → nothing degraded", () => {
    const h = health(scanLog(HN, PH, TOOLIFY_OK), rawHealthy);
    expect(h.code).toBe(0);
    expect(h.bad).toBe("");
    expect(h.items.every((i) => i.ok)).toBe(true);
  }, SLOW_TEST_MS);

  test("unreachable Toolify and empty Product Hunt are named", () => {
    const h = health(scanLog(HN, "[producthunt] fetched=0  new=0", TOOLIFY_DOWN), rawHealthy);
    expect(h.bad).toBe("Product Hunt；Toolify");
  }, SLOW_TEST_MS);

  test("text that merely mentions a source mid-line is not counted as fetched", () => {
    const h = health(scanLog("codex: notes about [hackernews] fetched=9 new=9", PH, TOOLIFY_OK), rawHealthy);
    expect(h.bad).toBe("Hacker News · Show HN");
  }, SLOW_TEST_MS);

  test("missing radar raw and failed analysis are both reported", () => {
    const h = health(scanLog(HN, PH, TOOLIFY_OK), null, "0");
    expect(h.bad).toBe("抱怨雷达采集；抱怨雷达分析");
  }, SLOW_TEST_MS);

  test("Reddit with zero items and a partial last30days run are degraded, with counts", () => {
    const raw = structuredClone(rawHealthy);
    raw.source_health.last30days.items_by_source.reddit = 0;
    raw.source_health.last30days.ok = 3;
    raw.source_health.last30days.timeout = 2;
    raw.source_health.last30days.source_states.reddit = { ok: 3, "error:429": 2 } as never;
    const h = health(scanLog(HN, PH, TOOLIFY_OK), raw);
    expect(h.bad).toBe("Reddit(last30days)；last30days 查询");
    expect(h.items.find((i) => i.name === "Reddit(last30days)")?.note).toBe("0 条;部分查询 error");
    expect(h.items.find((i) => i.name === "last30days 查询")?.note).toBe("成功 3/5,超时 2");
  }, SLOW_TEST_MS);
});

// ---- proxy preflight ----

type Hit = { method: string; url: string };

function loopbackProxy(status: number) {
  const hits: Hit[] = [];
  const server = Bun.serve({ port: 0, fetch(req) { hits.push({ method: req.method, url: req.url }); return new Response(null, { status }); } });
  return { server, hits, url: `http://127.0.0.1:${server.port}` };
}

describe("public_signal_preflight", () => {
  const preflight = async (proxy: string, url: string) =>
    await Bun.spawn({
      cmd: ["/bin/bash", "-c", 'source "$1"; public_signal_preflight', "--", script],
      stdout: "ignore", stderr: "ignore",
      env: {
        ...process.env, SMART_PROGRAMS_LIBRARY_ONLY: "1", LOGDIR: tmp("smart-programs-pre-"),
        SMART_PROGRAMS_PROXY_URL: proxy, SMART_PROGRAMS_PREFLIGHT_URL: url, NO_PROXY: "", no_proxy: "",
      },
    }).exited;

  test("passes when the probe URL answers through the proxy", async () => {
    const p = loopbackProxy(200);
    try {
      expect(await preflight(p.url, "http://hn.example.invalid/api/probe")).toBe(0);
      expect(p.hits.length).toBe(1);
      expect(p.hits[0].url).toContain("hn.example.invalid");
    } finally { p.server.stop(true); }
  }, SLOW_TEST_MS);

  test("fails when the probe URL is refused", async () => {
    const p = loopbackProxy(403);
    try {
      expect(await preflight(p.url, "http://hn.example.invalid/api/probe")).not.toBe(0);
    } finally { p.server.stop(true); }
  }, SLOW_TEST_MS);

  test("the default probe is the Hacker News API the scan really uses, not toolify.ai", () => {
    const text = readFileSync(script, "utf8");
    expect(text).not.toMatch(/curl[^\n]*toolify\.ai/);
    expect(text).toMatch(/SMART_PROGRAMS_PREFLIGHT_URL:-https:\/\/hn\.algolia\.com\//);
  });
});

// ---- whole script with stubs ----

function stub(path: string, body: string) {
  mkdirSync(join(path, ".."), { recursive: true });
  writeFileSync(path, `#!/bin/bash\n${body}\n`);
  chmodSync(path, 0o755);
}

async function dailyRun(opts: { scanLog: string; scanExit?: number; radarExit?: number; finalHour?: string; redactExit?: number; proxy?: string; preflightUrl?: string }) {
  const root = tmp("smart-programs-e2e-");
  const repo = join(root, "repo");
  const logs = join(root, "logs");
  const sent = join(root, "hermes-message.txt");
  const calls = join(root, "calls.txt");
  mkdirSync(join(repo, "node_modules"), { recursive: true });
  mkdirSync(join(repo, "scripts"), { recursive: true });
  mkdirSync(logs);
  // real source-health.py, stubbed radar stage
  writeFileSync(join(repo, "scripts", "source-health.py"), readFileSync(healthPy));
  writeFileSync(join(root, "scan.log"), opts.scanLog);
  stub(join(repo, "radar", "run-stage.sh"), `
d="$(TZ=Asia/Shanghai date +%F)"; mkdir -p radar/data/raw radar/data/digest
echo '${JSON.stringify(rawHealthy)}' > "radar/data/raw/$d.json"
[ ${opts.radarExit ?? 0} -eq 0 ] || exit ${opts.radarExit ?? 0}
echo "### 1. 测试痛点 · 总分 7/10" > "radar/data/digest/$d-digest.md"; echo "$PWD/radar/data/digest/$d-digest.md"`);
  // $HOME/.bun/bin comes first on PATH, so this stub replaces bun.
  stub(join(root, "home", ".bun", "bin", "bun"), `
echo "bun $*" >> "${calls}"
case "$*" in
  "run scan:daily") cat "${join(root, "scan.log")}"; exit ${opts.scanExit ?? 0} ;;
  "run scripts/morning-merge.ts --export-products"*) echo '[]' > "$4" ;;
  "run scripts/morning-merge.ts --date"*) mkdir -p daily; d="$(date +%F)"; echo md > "daily/$d.md"; out=""; while [ $# -gt 0 ]; do [ "$1" = --out-json ] && out="$2"; shift; done; echo '{}' > "$out" ;;
  "run scripts/redact-check.ts"*) exit ${opts.redactExit ?? 0} ;;
esac
exit 0`);
  stub(join(root, "bin", "git"), `
echo "git $*" >> "${calls}"
case "$1" in
  symbolic-ref) echo main ;;
  rev-parse) echo origin/main ;;
esac
exit 0`);
  // python stub: delegate source-health to real python3, fake the renderer
  const realPy = Bun.which("python3") ?? "python3";
  stub(join(root, "bin", "py"), `
case "$1" in
  scripts/render-morning.py) printf PNG > "$3" ;;
  *) exec "${realPy}" -I "$@" ;;
esac`);
  stub(join(root, "bin", "codex"), "exit 0");
  stub(join(root, "bin", "hermes"), `printf '%s' "$4" > "${sent}"`);
  const proc = Bun.spawn({
    cmd: ["/bin/bash", script],
    cwd: repo, stdout: "ignore", stderr: "ignore",
    env: {
      ...process.env,
      HOME: join(root, "home"),
      SMART_PROGRAMS_DIR: repo,
      LOGDIR: logs,
      SMART_PROGRAMS_GIT_BIN: join(root, "bin", "git"),
      SMART_PROGRAMS_PYTHON_BIN: realPy,
      RADAR_PYTHON: join(root, "bin", "py"),
      RADAR_FINAL_HOUR: opts.finalHour ?? "0",
      CODEX_BIN: join(root, "bin", "codex"),
      HERMES: join(root, "bin", "hermes"),
      FEISHU_TARGET: "test-target",
      TASK_BRIDGE: "/nonexistent",
      SMART_PROGRAMS_PROXY_URL: opts.proxy ?? "",
      SMART_PROGRAMS_PREFLIGHT_URL: opts.preflightUrl ?? "",
      LC_ALL: "en_US.UTF-8", NO_PROXY: "", no_proxy: "",
    },
  });
  const code = await proc.exited;
  const date = new Date().toLocaleDateString("sv-SE");
  return {
    code,
    message: existsSync(sent) ? readFileSync(sent, "utf8") : null,
    log: readFileSync(join(logs, "smart-programs-daily.log"), "utf8"),
    calls: existsSync(calls) ? readFileSync(calls, "utf8") : "",
    done: existsSync(join(logs, `.smart-programs-done-${date}`)),
    date,
  };
}

const healthy = scanLog(HN, PH, TOOLIFY_OK);

describe("daily-scan.sh morning run", () => {
  test("a healthy run publishes, sends only the image and marks done", async () => {
    const r = await dailyRun({ scanLog: healthy });
    expect(r.code).toBe(0);
    expect(r.message).toMatch(/^MEDIA:.*morning-\d{4}-\d{2}-\d{2}\.png$/);
    expect(r.done).toBe(true);
    expect(r.log).not.toContain("降级：");
    expect(r.calls).toContain("git push origin main");
    expect(r.calls).toMatch(/morning-merge\.ts --date \S+ --radar \S+-digest\.md/);
  }, SLOW_TEST_MS);

  test("Toolify down is logged as degradation but the briefing still goes out", async () => {
    const r = await dailyRun({ scanLog: scanLog(HN, PH, TOOLIFY_DOWN) });
    expect(r.code).toBe(0);
    expect(r.log).toContain("降级：Toolify");
    expect(r.message).toMatch(/^MEDIA:/);
  }, SLOW_TEST_MS);

  test("radar failure before the final hour fails the run without publishing", async () => {
    const r = await dailyRun({ scanLog: healthy, radarExit: 1, finalHour: "25" });
    expect(r.code).not.toBe(0);
    expect(r.done).toBe(false);
    expect(r.calls).not.toContain("git push");
    expect(r.calls).not.toContain("scan:daily");
  }, SLOW_TEST_MS);

  test("radar failure in the final window degrades and still publishes", async () => {
    const r = await dailyRun({ scanLog: healthy, radarExit: 1, finalHour: "0" });
    expect(r.code).toBe(0);
    expect(r.log).toContain("降级：抱怨雷达分析");
    expect(r.calls).toContain("--radar  --health");
  }, SLOW_TEST_MS);

  test("too few radar candidates (rc=3) degrades immediately, no retry wait", async () => {
    const r = await dailyRun({ scanLog: healthy, radarExit: 3, finalHour: "25" });
    expect(r.code).toBe(0);
    expect(r.done).toBe(true);
  }, SLOW_TEST_MS);

  test("a redaction hit stops before git push and Feishu", async () => {
    const r = await dailyRun({ scanLog: healthy, redactExit: 1 });
    expect(r.code).not.toBe(0);
    expect(r.calls).not.toContain("git push");
    expect(r.message).not.toMatch(/^MEDIA:/);
    expect(r.done).toBe(false);
  }, SLOW_TEST_MS);

  test("a failed preflight and a failed scan are both kept in the degradation line", async () => {
    const p = loopbackProxy(403);
    try {
      const r = await dailyRun({ scanLog: healthy, scanExit: 1, proxy: p.url, preflightUrl: "http://hn.example.invalid/api/probe" });
      expect(r.code).toBe(0);
      expect(r.log).toContain("降级：公开信号代理预检未通过；公开信号采集部分失败或超时");
    } finally { p.server.stop(true); }
  }, SLOW_TEST_MS);
});
