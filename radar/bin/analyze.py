#!/usr/bin/env python3
"""analyze.py — 把过滤后的候选转成:
  1. 确定性 digest(<DATE>-digest-fallback.md) —— codex 不可用时的兜底
  2. codex prompt(<DATE>-codex-prompt.txt) —— 交给 codex 做聚类+机会打分+中文 digest

不调用任何 LLM,纯整理。LLM 增强由 analyze.sh 调 codex 完成。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "sources.json"
PROFILE = ROOT / "config" / ("profile.local.json" if (ROOT / "config" / "profile.local.json").exists() else "profile.example.json")
DIGEST_DIR = ROOT / "data" / "digest"
# 旧版历史归档目录(可选,本机私有路径只经环境变量传入,不写进公开仓)
HISTORY_ARCHIVE_ROOT = Path(os.environ.get("RADAR_HISTORY_ARCHIVE_ROOT", "/nonexistent-radar-history"))
ARCHIVE_SCAN_TIMEOUT = float(os.environ.get("RADAR_HISTORY_ARCHIVE_TIMEOUT", "15"))
ARCHIVE_SCAN_CODE = (
    "import sys, pathlib\n"
    "root = pathlib.Path(sys.argv[1])\n"
    "if root.exists():\n"
    "    for p in root.glob('*/data/digest/????-??-??-digest.md'):\n"
    "        print(p)\n"
)

RECENT_HISTORY_DAYS = int(os.environ.get("RADAR_RECENT_HISTORY_DAYS", "14"))
MAX_PROMPT_CANDIDATES = int(os.environ.get("RADAR_PROMPT_CANDIDATES", "30"))


def log(msg: str) -> None:
    print(f"[analyze] {msg}", file=sys.stderr, flush=True)


def rank_key(item: dict) -> float:
    base = float(item.get("engagement_score", 0)) * 2 + item.get("score", 0) + item.get("num_comments", 0) * 1.5
    base *= 0.62 if item.get("signal_level") == "early" else 1.0
    return base * (0.18 if item.get("complaint_intent") == "weak" else 1.0)


def parse_date(value: str) -> datetime | None:
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except Exception:
        return None


def normalize_text(value: str) -> str:
    words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", (value or "").lower())
    return " ".join(words)


def token_set(value: str) -> set[str]:
    return set(normalize_text(value).split())


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / max(1, len(a | b))


def repo_from_url(url: str) -> str:
    if "github.com/" not in (url or ""):
        return ""
    try:
        parts = url.split("github.com/", 1)[1].split("/")
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}".lower()
    except Exception:
        return ""
    return ""


def archive_digest_paths() -> list[Path]:
    """List archived digests in a child process with a time limit.

    Under launchd the external archive volume is suspected to stall
    (2026-10-09: every run hung after loading candidates until the outer 420s
    timeout). A stalled or failed scan only loses cold-archive dedupe, so the
    run continues with local history. Archived file bodies are still read in
    this process, but only for days missing locally.
    """
    proc = subprocess.Popen(
        [sys.executable, "-c", ARCHIVE_SCAN_CODE, str(HISTORY_ARCHIVE_ROOT)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    try:
        out, _ = proc.communicate(timeout=ARCHIVE_SCAN_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.stdout.close()
        try:
            proc.wait(timeout=2)  # 有界回收;卡在文件系统里收不了尸也不拖住本次运行
        except subprocess.TimeoutExpired:
            pass
        log(f"历史归档 {HISTORY_ARCHIVE_ROOT} 扫描超过 {ARCHIVE_SCAN_TIMEOUT}s,本次只用本地历史")
        return []
    if proc.returncode != 0:
        log(f"历史归档 {HISTORY_ARCHIVE_ROOT} 扫描退出码 {proc.returncode},本次只用本地历史")
        return []
    return [Path(line) for line in out.splitlines() if line]


def digest_history_paths() -> list[Path]:
    """Return archived and local daily digests, preferring the local copy."""
    by_name: dict[str, Path] = {}
    for path in archive_digest_paths():
        by_name[path.name] = path
    if DIGEST_DIR.exists():
        for path in DIGEST_DIR.glob("????-??-??-digest.md"):
            by_name[path.name] = path
    return [by_name[name] for name in sorted(by_name)]


def load_recent_top_history(date: str, days: int = RECENT_HISTORY_DAYS) -> dict:
    """Read recent Markdown digests and extract the Top5 themes/URLs.

    The daily collector often sees the same high-engagement evergreen GitHub
    issues. This history is used to down-rank already-used opportunities before
    the LLM sees candidates, not only as a prompt hint.
    """
    current = parse_date(date)
    if current is None:
        return {"items": [], "urls": set(), "titles": [], "repos": set()}

    items: list[dict] = []
    for path in digest_history_paths():
        day = parse_date(path.name[:10])
        if day is None or day >= current or current - day > timedelta(days=days):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        sections = re.split(r"\n###\s+", text)
        for section in sections[1:6]:
            first_line = section.splitlines()[0].strip()
            title = re.sub(r"^\d+\.\s*", "", first_line)
            title = re.sub(r"\s*·\s*总分.*$", "", title).strip()
            urls = re.findall(r"https?://[^\s)）]+", section)
            items.append({"date": path.name[:10], "title": title, "urls": urls})

    urls = {url.rstrip(".,，。") for item in items for url in item["urls"]}
    titles = [item["title"] for item in items if item["title"]]
    repos = {repo_from_url(url) for url in urls if repo_from_url(url)}
    return {"items": items, "urls": urls, "titles": titles, "repos": repos}


def novelty_notes(item: dict, history: dict) -> tuple[float, list[str]]:
    notes: list[str] = []
    multiplier = 1.0
    url = (item.get("url") or "").rstrip(".,，。")
    title_tokens = token_set(item.get("title", ""))

    if url and url in history["urls"]:
        multiplier *= 0.08
        notes.append("recent_top_url")

    repo = (item.get("container") or repo_from_url(url) or "").lower()
    if repo and repo in history["repos"]:
        multiplier *= 0.45
        notes.append("recent_top_repo")

    best_similarity = 0.0
    for old_title in history["titles"]:
        best_similarity = max(best_similarity, jaccard(title_tokens, token_set(old_title)))
    if best_similarity >= 0.55:
        multiplier *= 0.35
        notes.append(f"similar_recent_title:{best_similarity:.2f}")
    elif best_similarity >= 0.35:
        multiplier *= 0.65
        notes.append(f"partly_similar_recent_title:{best_similarity:.2f}")

    if item.get("source") != "github":
        multiplier *= 1.12
        notes.append("non_github_fresh_source")

    return multiplier, notes


def rerank_for_novelty(candidates: list[dict], history: dict) -> list[dict]:
    ranked: list[dict] = []
    for item in candidates:
        base = rank_key(item)
        multiplier, notes = novelty_notes(item, history)
        enriched = dict(item)
        enriched["novelty_multiplier"] = round(multiplier, 3)
        enriched["novelty_notes"] = notes
        enriched["adjusted_rank_score"] = round(base * multiplier, 2)
        ranked.append(enriched)

    ranked.sort(key=lambda item: (item["adjusted_rank_score"], rank_key(item)), reverse=True)
    return ranked


def balanced_head(candidates: list[dict], minimum: int = 5, source_minimum: int = 3) -> list[dict]:
    """Keep the strongest signals while guaranteeing domestic/overseas breadth."""
    selected: list[dict] = []
    seen: set[str] = set()

    def key(item: dict) -> str:
        return item.get("url") or f"{item.get('source', '')}:{item.get('title', '')}"

    def add(item: dict) -> None:
        item_key = key(item)
        if item_key and item_key not in seen:
            selected.append(item)
            seen.add(item_key)

    for region in ("domestic", "overseas"):
        for item in (x for x in candidates if x.get("region") == region):
            if sum(1 for x in selected if x.get("region") == region) >= 2:
                break
            add(item)
    while len({x.get("source") for x in selected}) < source_minimum:
        sources = {x.get("source") for x in selected}
        candidate = next((x for x in candidates if x.get("source") not in sources and key(x) not in seen), None)
        if candidate is None:
            break
        add(candidate)
    for item in candidates:
        if len(selected) >= minimum:
            break
        add(item)
    selected.sort(key=lambda item: (item.get("adjusted_rank_score", 0), rank_key(item)), reverse=True)
    return selected + [item for item in candidates if key(item) not in seen]


def build_fallback_md(date: str, candidates: list[dict], top_n: int, minimum: int = 5, history: dict | None = None) -> str:
    if history is None:
        history = load_recent_top_history(date)
    from render_signals import choose
    display_candidates = choose(rerank_for_novelty(candidates, history), limit=top_n)
    lines = [
        f"# 🛰️ 抱怨雷达 · {date}",
        "",
        f"过去 **24 小时**采集到 **{len(candidates)}** 条候选。以下仅为原帖线索快照；模型分析未完成，未评分、未验证需求。",
        "",
    ]
    by_source: dict[str, int] = defaultdict(int)
    by_region: dict[str, int] = defaultdict(int)
    for it in candidates:
        by_source[it["source"]] += 1
        by_region[it.get("region", "unknown")] += 1
    if by_source:
        lines.append("**来源分布**: " + " · ".join(f"{s} {n}" for s, n in sorted(by_source.items(), key=lambda x: -x[1])))
        lines.append("")
    lines.append("**地域覆盖**: " + " · ".join(f"{s} {n}" for s, n in sorted(by_region.items())))
    lines.append("")

    if history.get("items"):
        recent = " / ".join(f"{x['date']} {x['title']}" for x in history["items"][-6:])
        lines.append(f"**近期 Top5 去重参照**: {recent}")
        lines.append("")

    for i, it in enumerate(display_candidates[:top_n], 1):
        vote_label = "反应" if it.get("source") == "github" else "积分" if it.get("source") in {"hackernews", "reddit"} else ""
        eng = f"{vote_label} {it.get('score', 0)} · " if vote_label else ""
        eng += f"评论 {it.get('num_comments', 0)}"
        container = f" · r/{it['container']}" if it.get("container") else ""
        region = "国内" if it.get("region") == "domestic" else "海外"
        confidence = "互动过筛选门槛" if it.get("signal_level") != "early" else "低互动"
        lines.append(f"### {i}. {it['title']} · {region}/{it['source']}")
        lines.append(f"- **原帖摘录**: {it.get('snippet', '')}")
        lines.append(f"- **证据**: {eng} · {confidence} · [原帖]({it.get('url', '')})")
        if it.get("novelty_notes"):
            lines.append(f"新鲜度标记: {', '.join(it['novelty_notes'])}；调整分 {it.get('adjusted_rank_score')}")
        lines.append("")
    return "\n".join(lines)


def build_codex_prompt(date: str, candidates: list[dict], profile: dict, top_n: int, minimum: int = 5, history: dict | None = None) -> str:
    if history is None:
        history = load_recent_top_history(date)
    ranked_candidates = balanced_head(rerank_for_novelty(candidates, history), minimum)
    # 精简候选喂给 codex(去掉冗长字段,控制 token)
    compact = [
        {
            "source": it["source"],
            "platform": it.get("platform", it["source"]),
            "region": it.get("region", "unknown"),
            "container": it.get("container", ""),
            "title": it["title"],
            "url": it.get("url", ""),
            "published_at": it.get("published_at", ""),
            "signal_level": it.get("signal_level", "validated"),
            "complaint_intent": it.get("complaint_intent", "strong"),
            "score": it.get("score", 0),
            "comments": it.get("num_comments", 0),
            "snippet": it.get("snippet", "")[:300],
            "top_comments": it.get("top_comments", [])[:2],
            "adjusted_rank_score": it.get("adjusted_rank_score"),
            "novelty_multiplier": it.get("novelty_multiplier"),
            "novelty_notes": it.get("novelty_notes", []),
        }
        for it in ranked_candidates[: max(top_n * 3, MAX_PROMPT_CANDIDATES)]
    ]
    profile_str = json.dumps(profile, ensure_ascii=False, indent=2)
    data_str = json.dumps(compact, ensure_ascii=False, indent=1)
    recent_top = "\n".join(
        f"- {item['date']}: {item['title']} ({', '.join(item['urls'][:1])})"
        for item in history.get("items", [])[-12:]
    ) or "- 无"
    products_block = ""
    ctx = os.environ.get("RADAR_PRODUCT_CONTEXT", "").strip()
    if ctx and Path(ctx).is_file():
        try:
            products = json.loads(Path(ctx).read_text(encoding="utf-8"))[:40]
        except (OSError, ValueError):
            products = []
        if products:
            products_block = (
                "\n\n【近 30 天机会库里的现成产品(名称/一句话/来源) — 用于痛点↔产品对照】\n"
                + "\n".join(f"- {x.get('name','')} — {x.get('desc','')} ({x.get('source','')})" for x in products)
                + "\n每个 Top 机会在“现有方案为何不够”后面加一行 `- **现成产品对照**: `,"
                "只从上面清单里挑名称确实做同一件事的产品,写“已有:产品名(差别)”;清单里没有就写“清单内无同类,空白待检索”。不许编造清单外的产品。\n"
            )
    seed = os.environ.get("RADAR_SEED_TOPIC", "").strip()
    seed_block = ""
    if seed:
        seed_block = (
            f"\n\n【按需种子 — 最高优先】用户当下的抱怨/诉求是:「{seed}」。"
            "请**紧扣这个主题**聚类与打分:与它直接相关的优先进 Top 并重点展开;"
            "与它明显无关的高互动噪声(即使分高)一律降权或塞进'其他值得关注',不要喧宾夺主。"
            "今日总览那句话也要扣住这个主题。\n"
        )
    return f"""你是一个产品机会分析师。下面是今天({date})从过去 **24 小时**的国内外公开平台采集到的真实用户抱怨、功能需求和改进建议(JSON)。来源包括国内 V2EX，以及海外 Reddit / Hacker News / GitHub。候选已按“新鲜度+互动量”预排序；`signal_level=early` 表示同一 24h 窗口内的早期信号，必须降低置信度而不能冒充热门。{seed_block}{products_block}

【近 {RECENT_HISTORY_DAYS} 天已进 Top5 的主题/链接 — 今天默认不要重复】
{recent_top}

去重硬规则:
- 今日 Top 5 尽量不要重复上面已出现的主题、URL、同一 GitHub repo 或高度相似的需求。
- 如果一个老主题互动量很高但最近已经入选,只能放到“其他值得关注/持续高热”,不要再进 Top 5。
- Top 5 优先选择能给这位开发者新启发的新问题、新人群、新场景或新产品切口。
- 每个 Top 机会补一行“**新鲜度**: 为什么今天值得看 / 和近期重复项有什么不同”。
- 严禁为凑数使用 24 小时以外的帖子，严禁编造互动数或链接。

覆盖硬规则:
- 详细输出 **至少 {minimum} 个机会**，不是只展开 Top 3。
- 前 {minimum} 个中至少 2 个国内信号、2 个海外信号，且总计覆盖至少 3 个平台。
- 如果早期信号进入前 {minimum} 个，在证据中明标“早期信号/需二次验证”。

请完成（只分析下方已采集快照，不调用工具或联网；访问未核查必须注明；总输出不超过3500字；剔除招聘规则、推广帖和非诉求噪声）:
1. 把相似的抱怨/需求**聚类**成恰好 {minimum} 个"机会主题"(去掉重复、合并同类)。
2. 每个主题用一句话点明"用户在抱怨/想要什么"(中文),并标注证据强度(引用的帖子互动量 👍/💬 之和)。
3. 结合下面这位开发者的画像,给每个主题打分(0-10):需求强度 / 单人可行性 / 利基契合 / 变现清晰度 / 竞争空白。给一个总分。
4. 按总分降序排列，**前 {minimum} 个全部重点展开**：痛点、现有方案为何不够、目标用户、可做产品、48 小时 MVP、变现假设/价格带、今日可执行验证动作、主要风险。
5. 全程用**中文**（产品名、平台名可保留英文），用完整短句提炼核心内容，合并重复，不丢独立事实、数字、条件、来源及风险；禁止省略号、半句话或用“等”代替未呈现的信息。每个字段言简意赅，便于完整排版。
6. 输出模板中的占位符必须替换为真实内容，禁止在最终摘要留下三个句点或省略号。

开发者画像:
{profile_str}

输出格式要求(严格,纯 Markdown,不要代码块包裹整体):
# 🛰️ 抱怨雷达 · {date}
> 一句话今日总览(共扫描 N 条达标抱怨/需求)

## 🔥 Top 机会(前 {minimum} 个均详细展开)
### 1. <主题标题> · 总分 X/10
- **用户在抱怨/想要**: ...
- **证据**: 国内/海外 · 平台 · 发布时间 · 👍N 💬M · 置信度(附原帖链接)
- **新鲜度**: ...
- **打分**: 需求 X · 可行 X · 利基 X · 变现 X · 空白 X
- **现有方案为何不够**: ...
- **现成产品对照**: ...
- **怎么做成产品**: ...
- **48 小时 MVP**: ...
- **卖给谁/怎么收费**: ...
- **今日验证**: ...
- **主要风险**: ...

### 2. ...
### {minimum}. ...

## 📋 其他值得关注
- <主题> — 一句话(👍N 💬M)
- ...

图片速读字段（每天必须生成）：
每个主题（含其他值得关注）在其段落末尾另起一行，严格输出：
- **速读**: 标题=短标题｜痛点=完整短句｜切口=一个具体产品切口｜验证=关键样本量及成功门槛｜风险=最关键限制｜填空=谁·场景·愿付·解决
填空是“填空题”：每个主题都要能填成“什么人，在什么场景下，愿意花多少钱，解决什么问题”，写成固定四段“谁·场景·愿付·解决”，段与段之间只用“·”，整条（含“·”）最多 42 个字。只用原帖和证据里已有的事实；某一段原帖或证据没写，就在该段填“待验证”，其中“愿付”只在引用的原帖明确表达了该用户对这个问题的付款意愿时才填，保留币种、周期和条件；竞品售价、既往消费、建议售价和检索到的行情都不算，没有就填“待验证”，不许编价格，也不许把变现假设当成已知。
标题不超过 14 个汉字，每项最多 42 个字；可用分号压缩，不用省略号，不截断数字、单位和关键条件。速读只提炼本主题已有事实，不新增结论。详细字段仍保留。验证是待执行计划，必须使用“计划/先找/测试”等措辞，不能写成已完成结果。评分是暂估且非市场验证；总分必须为五维等权平均。没有付费或竞争检索证据时，变现/空白评分必须保守并说明依据，不能批量填9。
其他主题标题也使用：- **主题 · 总分 X/10** — 简要说明，并提供五项打分。总分只能来自五项均值。

候选数据(JSON):
{data_str}
"""


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    profile = json.loads(PROFILE.read_text(encoding="utf-8"))
    top_n = int(cfg.get("digest_top_n", 10))
    minimum = int(cfg.get("minimum_opportunities", 5))

    if args:
        cand_path = Path(args[0])
    else:
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        cand_path = DIGEST_DIR / f"{date}-candidates.json"

    if not cand_path.exists():
        log(f"candidates 文件不存在: {cand_path}")
        return 1

    data = json.loads(cand_path.read_text(encoding="utf-8"))
    candidates = data.get("candidates", [])
    date = data.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    log(f"读入 {len(candidates)} 条候选")
    log("读取近期 Top5 历史(本地 + 归档)…")  # 阶段日志:再卡住时可区分历史读取与之后的导入/写盘
    history = load_recent_top_history(date)
    if history.get("items"):
        log(f"载入近 {RECENT_HISTORY_DAYS} 天 Top5 历史 {len(history['items'])} 条,用于去重降权")

    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    fallback_md = build_fallback_md(date, candidates, top_n, minimum, history)
    fallback_path = DIGEST_DIR / f"{date}-digest-fallback.md"
    fallback_path.write_text(fallback_md, encoding="utf-8")
    log(f"写入兜底 digest: {fallback_path}")

    prompt = build_codex_prompt(date, candidates, profile, top_n, minimum, history)
    prompt_path = DIGEST_DIR / f"{date}-codex-prompt.txt"
    prompt_path.write_text(prompt, encoding="utf-8")
    log(f"写入 codex prompt: {prompt_path}")

    # stdout 输出两个路径供编排器使用
    print(json.dumps({"fallback": str(fallback_path), "prompt": str(prompt_path), "date": date}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
