#!/usr/bin/env python3
"""filter.py — 对 raw 候选做"基数门槛"过滤 + 排序 + 截断。

核心需求: 只保留**有一定基数**的真实抱怨/需求,过滤掉个别/小众低互动条目。
门槛来自 config/sources.json.thresholds,按来源(reddit/hackernews/github/default)匹配。
任一指标(score 或 comments)达标即保留。

输入:  data/raw/<DATE>.json
输出:  data/digest/<DATE>-candidates.json  (过滤+排序后的候选,供 analyze 使用)
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import os

ROOT = Path(__file__).resolve().parent.parent
CONFIG = Path(os.environ["RADAR_CONFIG"]) if os.environ.get("RADAR_CONFIG") else ROOT / "config" / "sources.json"
RAW_DIR = ROOT / "data" / "raw"
DIGEST_DIR = ROOT / "data" / "digest"


def log(msg: str) -> None:
    print(f"[filter] {msg}", file=sys.stderr, flush=True)


def load_config() -> dict:
    with CONFIG.open(encoding="utf-8") as fh:
        return json.load(fh)


def passes_threshold(item: dict, thresholds: dict) -> bool:
    src = item.get("source", "default")
    th = thresholds.get(src) or thresholds.get("default", {})
    # 显式 min_score=None/0 表示关闭 score；仅在键缺失时兼容旧名 min_reactions。
    min_score = th["min_score"] if "min_score" in th else th.get("min_reactions")
    min_comments = th.get("min_comments")
    score = item.get("score", 0)
    comments = item.get("num_comments", 0)
    # 0/缺失表示该指标不参与判断，而不是“任何条目都达标”。
    # 任一启用的指标达标即保留；若没有启用指标则 fail closed。
    checks = []
    if min_score is not None and min_score > 0:
        checks.append(score >= min_score)
    if min_comments is not None and min_comments > 0:
        checks.append(comments >= min_comments)
    return any(checks)


def complaint_intent(item: dict) -> str:
    """Lightweight anti-news/noise gate before the LLM performs deeper judging."""
    text = f"{item.get('title', '')} {item.get('snippet', '')}".lower()
    markers = (
        "want", "wish", "need", "problem", "issue", "bug", "broken", "fail", "down", "outage", "missing",
        "feature request", "frustrat", "annoy", "hate", "difficult", "unable", "can't", "cannot", "doesn't",
        "requires", "stopping me", "why", "how do", "support", "alternative", "too old", "wont", "won't",
        "disable", "avoid", "intrusive", "privacy", "surveillance", "too expensive", "hate",
        "不好用", "用不了", "不支持", "连不上", "写不出", "无法", "不能", "失败", "问题",
        "崩", "烂", "吐槽", "希望", "需要", "缺少", "有没有", "求推荐", "求个", "怎么", "如何", "为什么", "被黑", "自查",
    )
    news_noise = ("leaks cover", "will reportedly acquire", "seeds sixth", "to launch in", "will comply with")
    if any(noise in text for noise in news_noise) and not any(marker in text for marker in markers):
        return "weak"
    return "strong" if any(marker in text for marker in markers) else "weak"


def rank_key(item: dict) -> float:
    # 综合排序:engagement_score 优先,其次 score + 评论加权
    base = float(item.get("engagement_score", 0)) * 2 + item.get("score", 0) + item.get("num_comments", 0) * 1.5
    return base * (1.0 if item.get("complaint_intent") == "strong" else 0.18)


def item_key(item: dict) -> str:
    return item.get("url") or f"{item.get('source', '')}:{item.get('title', '')}"


def select_with_coverage(items: list[dict], region_minimums: dict, source_minimum: int, minimum: int) -> list[dict]:
    """Build a high-signal head that still represents China and overseas platforms."""
    selected: list[dict] = []
    seen: set[str] = set()

    def add(item: dict) -> None:
        key = item_key(item)
        if key and key not in seen:
            selected.append(item)
            seen.add(key)

    for region, required in region_minimums.items():
        for item in (x for x in items if x.get("region") == region):
            if sum(1 for x in selected if x.get("region") == region) >= int(required):
                break
            add(item)

    while len({x.get("source") for x in selected if x.get("source")}) < source_minimum:
        existing = {x.get("source") for x in selected}
        candidate = next((x for x in items if x.get("source") not in existing and item_key(x) not in seen), None)
        if candidate is None:
            break
        add(candidate)

    for item in items:
        if len(selected) >= minimum:
            break
        add(item)

    for item in items:
        add(item)
    return selected


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    cfg = load_config()
    thresholds = cfg.get("thresholds", {})
    max_candidates = int(cfg.get("max_candidates", 60))
    minimum = int(cfg.get("minimum_opportunities", 5))
    region_minimums = cfg.get("minimum_region_counts") or {"domestic": 1, "overseas": 1}
    source_minimum = int(cfg.get("minimum_distinct_sources", 3))

    if args:
        raw_path = Path(args[0])
    else:
        date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        raw_path = RAW_DIR / f"{date}.json"

    if not raw_path.exists():
        log(f"raw 文件不存在: {raw_path}")
        return 1

    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    items = raw.get("items", [])
    log(f"读入 {len(items)} 条原始候选")

    for item in items:
        item["complaint_intent"] = complaint_intent(item)
    ranked = sorted(items, key=rank_key, reverse=True)
    validated_keys = {item_key(it) for it in ranked if passes_threshold(it, thresholds)}
    for item in ranked:
        item["signal_level"] = "validated" if item_key(item) in validated_keys else "early"
    validated = [it for it in ranked if it["signal_level"] == "validated"]
    log(f"过基数门槛: {len(validated)} 条 (低互动观察池 {len(items) - len(validated)} 条)")

    # 不用旧数据凑数。过门槛数量不足时，仅从同一 24h 窗口内补充早期信号，并显式标记。
    pool = validated + [it for it in ranked if it["signal_level"] == "early"]
    kept = select_with_coverage(pool, region_minimums, source_minimum, minimum)[:max_candidates]

    region_counts = Counter(it.get("region", "unknown") for it in kept[:minimum])
    source_counts = Counter(it.get("source", "unknown") for it in kept[:minimum])
    missing_regions = {
        region: required - region_counts.get(region, 0)
        for region, required in region_minimums.items()
        if region_counts.get(region, 0) < int(required)
    }
    if len(kept) < minimum or missing_regions or len(source_counts) < source_minimum:
        log(
            "✗ 24h 信号不足，禁止生成低价值日报: "
            f"opportunities={len(kept)}/{minimum} regions={dict(region_counts)} "
            f"sources={dict(source_counts)} missing_regions={missing_regions}"
        )
        return 3

    date = raw.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    out_path = DIGEST_DIR / f"{date}-candidates.json"
    payload = {
        "date": date,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mock": raw.get("mock", False),
        "total_in": len(items),
        "total_kept": len(kept),
        "validated_count": len(validated),
        "minimum_opportunities": minimum,
        "minimum_region_counts": region_minimums,
        "minimum_distinct_sources": source_minimum,
        "top_region_counts": dict(region_counts),
        "top_source_counts": dict(source_counts),
        "thresholds": thresholds,
        "candidates": kept,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"写入 {out_path}")
    print(str(out_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
