/**
 * 早报合并:把当日「抱怨雷达」digest 与「机会简报」日报合成一份完整 Markdown,
 * 并输出给出图脚本用的结构化 JSON。
 *
 * 用法:
 *   bun run scripts/morning-merge.ts --export-products <out.json>
 *       导出近 30 天机会库产品清单(供雷达分析做「痛点↔现成产品」对照)
 *   bun run scripts/morning-merge.ts --date YYYY-MM-DD --radar <digest.md|''> \
 *       --radar-raw <raw.json|''> --health <health.json> --out-md daily/<date>.md --out-json <card.json>
 *
 * 不写任何本机路径、聊天 ID 或人名;公开仓前另有 scripts/redact-check.ts 闸门。
 */
import { db, init } from "./db.ts";
import { existsSync, readFileSync, writeFileSync } from "node:fs";

init();
const args = process.argv.slice(2);
const arg = (k: string, d = "") => {
  const i = args.indexOf(k);
  return i >= 0 && args[i + 1] !== undefined ? args[i + 1] : d;
};

type Prod = { name: string; desc: string; source: string; url: string; total: number | null; tier: string | null; summary: string | null };

function products(days = 30, limit = 60): Prod[] {
  return db.query(`
    SELECT COALESCE(c.name_zh, c.name) AS name,
           COALESCE(c.description_zh, c.description, '') AS desc,
           c.source, COALESCE(c.url,'') AS url, s.total, s.tier, s.summary_zh AS summary
    FROM candidates c LEFT JOIN scored s ON s.candidate_id = c.id
    WHERE c.last_seen >= datetime('now', ?)
    ORDER BY (s.total IS NULL), s.total DESC, c.signal_score DESC NULLS LAST
    LIMIT ?`).all(`-${days} days`, limit) as Prod[];
}

const oneLine = (s: string, n: number) => {
  const t = (s || "").replace(/\s+/g, " ").trim();
  return t.length > n ? t.slice(0, n).replace(/[，,。.;；\s]+$/, "") + "…" : t;
};

if (args.includes("--export-products")) {
  const out = arg("--export-products");
  const list = products().map((p) => ({ name: p.name, desc: oneLine(p.desc, 80), source: p.source }));
  writeFileSync(out, JSON.stringify(list, null, 1));
  console.log(`[morning-merge] exported ${list.length} products → ${out}`);
  process.exit(0);
}

const date = arg("--date");
if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) throw new Error("--date YYYY-MM-DD required");
const radarPath = arg("--radar");
const healthPath = arg("--health");
const outMd = arg("--out-md");
const outJson = arg("--out-json");
if (!outMd || !outJson) throw new Error("--out-md and --out-json required");

// ---------- 来源健康 ----------
type Health = { name: string; ok: boolean; note: string };
const health: Health[] = existsSync(healthPath) ? JSON.parse(readFileSync(healthPath, "utf8")) : [];

// ---------- 抱怨雷达 ----------
type Pain = { title: string; total: number; scores: Record<string, number>; pain: string; idea: string; verify: string; risk: string; match: string; evidence: string; url: string };
const radarMd = radarPath && existsSync(radarPath) ? readFileSync(radarPath, "utf8") : "";
const pains: Pain[] = [];
if (radarMd) {
  const re = /^###\s+\d+\.\s+(.+?)\s*·\s*总分\s*([\d.]+)\/10\s*$/gm;
  const heads = [...radarMd.matchAll(re)];
  heads.forEach((m, i) => {
    const start = m.index! + m[0].length;
    const nextSection = radarMd.indexOf("\n## ", start);
    const end = i + 1 < heads.length ? heads[i + 1].index! : nextSection > 0 ? nextSection : radarMd.length;
    const body = radarMd.slice(start, end);
    const f = (k: string) => (new RegExp(`\\*\\*${k}\\*\\*\\s*[:：]\\s*([^\\n]+)`).exec(body)?.[1] ?? "").trim();
    const quick: Record<string, string> = {};
    for (const part of f("速读").split("｜")) {
      const j = part.indexOf("=");
      if (j > 0) quick[part.slice(0, j).trim()] = part.slice(j + 1).trim();
    }
    const scores: Record<string, number> = {};
    for (const [, k, v] of f("打分").matchAll(/(需求|可行|利基|变现|空白)\s*(\d+(?:\.\d+)?)/g)) scores[k] = Number(v);
    const ev = f("证据");
    pains.push({
      title: quick["标题"] || m[1].trim(),
      total: Number(m[2]),
      scores,
      pain: quick["痛点"] || f("用户在抱怨/想要"),
      idea: quick["切口"] || f("怎么做成产品"),
      verify: quick["验证"] || f("今日验证"),
      risk: quick["风险"] || f("主要风险"),
      match: f("现成产品对照"),
      evidence: ev.replace(/\[原帖\]\([^)]+\)/g, "").replace(/\s*·\s*$/, "").trim(),
      url: /\]\((https?:\/\/[^)]+)\)/.exec(ev)?.[1] ?? "",
    });
  });
}

// ---------- 产品机会 ----------
const top = db.query(`
  SELECT COALESCE(c.name_zh,c.name) AS name, COALESCE(c.description_zh,c.description,'') AS desc,
         c.source, COALESCE(c.url,'') AS url, s.total, s.tier, s.summary_zh AS summary
  FROM scored s JOIN candidates c ON c.id = s.candidate_id
  WHERE s.tier IN ('⭐⭐⭐','⭐⭐') AND s.scored_at >= datetime('now','-30 days')
  ORDER BY s.total DESC LIMIT 5`).all() as Prod[];
const fresh = db.query(`
  SELECT COALESCE(c.name_zh,c.name) AS name, COALESCE(c.description_zh,c.description,'') AS desc,
         c.source, COALESCE(c.url,'') AS url, s.total, s.tier, s.summary_zh AS summary
  FROM candidates c LEFT JOIN scored s ON s.candidate_id = c.id
  WHERE date(c.first_seen) = date(?)
  ORDER BY c.signal_score DESC NULLS LAST LIMIT 15`).all(date) as Prod[];

const srcLabel: Record<string, string> = { hackernews: "Hacker News", producthunt: "Product Hunt", toolify: "Toolify" };
const label = (s: string) => srcLabel[s] ?? s;

// ---------- Markdown(完整版,推 GitHub) ----------
const degraded = health.filter((h) => !h.ok);
const L: string[] = [];
L.push(`# 早报 · 抱怨雷达 + 产品机会 — ${date}`, "");
L.push(`> 痛点 ${pains.length} 个 · 长期候选 ${top.length} 个 · 今日新产品 ${fresh.length} 个 · 来源 ${health.length - degraded.length}/${health.length} 正常`, "");
L.push("## 来源健康", "");
for (const h of health) L.push(`- ${h.ok ? "✅" : "⚠️"} **${h.name}**${h.note ? ` — ${h.note}` : ""}`);
if (degraded.length) L.push("", `> 本期降级:${degraded.map((h) => h.name).join("、")}。下列结论只基于正常来源。`);
L.push("");

L.push("## 一、今日痛点(抱怨雷达)", "");
if (!radarMd) {
  L.push("_本期抱怨雷达未产出(见来源健康)。_", "");
} else {
  // 雷达原文完整保留(去掉它自己的一级标题)
  L.push(radarMd.replace(/^# .*\n+/, "").replace(/^## /gm, "### ").replace(/^### (\d+\.)/gm, "#### $1").trim(), "");
}

L.push("## 二、产品机会(机会简报 · 7 维评分)", "");
L.push("### 值得长期推进(近 30 天 ⭐⭐⭐/⭐⭐)", "");
if (!top.length) L.push("_暂无(诚实结果,继续手头项目)_");
for (const p of top) L.push(`- **${p.name}** · ${p.tier} ${p.total}/35 · ${label(p.source)}`, `  ${oneLine(p.summary || p.desc, 160)}`, p.url ? `  ${p.url}` : "");
L.push("", "### 今日新增产品信号", "");
if (!fresh.length) L.push("_今日无新增_");
for (const p of fresh) L.push(`- **${p.name}** · ${label(p.source)}${p.total != null ? ` · ${p.total}/35` : ""}`, `  ${oneLine(p.desc, 160)}`, p.url ? `  ${p.url}` : "");
L.push("");

L.push("## 三、痛点 ↔ 现成产品", "");
if (!pains.length) L.push("_无痛点数据_");
for (const p of pains) L.push(`- **${p.title}**:${p.match || "未对照"}`);
L.push("", "---", "_机器初筛 + LLM 初评。评分是暂估,不是市场验证;⭐⭐⭐ 只代表值得人工 review(见 METHODOLOGY.md 反陷阱 5)。_", "");
writeFileSync(outMd, L.filter((x, i, a) => !(x === "" && a[i - 1] === "")).join("\n"));

// ---------- 卡片 JSON(给出图) ----------
writeFileSync(outJson, JSON.stringify({
  date,
  health,
  pains: pains.slice(0, 5).map((p) => ({ title: p.title, total: p.total, scores: p.scores, pain: p.pain, idea: p.idea, verify: p.verify, match: p.match, evidence: p.evidence })),
  top: top.slice(0, 3).map((p) => ({ name: p.name, tier: p.tier, total: p.total, source: label(p.source), line: oneLine(p.summary || p.desc, 60) })),
  fresh: fresh.slice(0, 5).map((p) => ({ name: oneLine(p.name, 40), source: label(p.source), line: oneLine(p.desc, 56) })),
}, null, 1));
console.log(`[morning-merge] ${date}: pains=${pains.length} top=${top.length} fresh=${fresh.length} degraded=${degraded.length}`);
