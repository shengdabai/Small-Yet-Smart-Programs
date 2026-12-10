#!/usr/bin/env python3
"""collect.py — 多主题调用 last30days,合并出原始抱怨/需求/创意候选。

输出: data/raw/<DATE>.json  (合并去重后的 items 列表 + 元信息)
仅采集,不做基数过滤(过滤交给 filter.py)。
真实数据来源: Reddit / HackerNews / GitHub(last30days 免 key 即可拉 Reddit+HN)。
"""
from __future__ import annotations

import json
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 可用 RADAR_CONFIG 指向自定义主题配置(大任务 harvest 用),默认日常配置
CONFIG = Path(os.environ["RADAR_CONFIG"]) if os.environ.get("RADAR_CONFIG") else ROOT / "config" / "sources.json"
RAW_DIR = ROOT / "data" / "raw"


def last30days_script() -> Path:
    configured = os.environ.get("LAST30DAYS_SCRIPT")
    if configured:
        return Path(configured).expanduser()
    root = Path.home() / ".claude/plugins/cache/last30days-skill/last30days"
    matches = sorted(
        root.glob("*/skills/last30days/scripts/last30days.py"),
        key=lambda path: [int(part) if part.isdigit() else part for part in path.parts[-5].split(".")],
    )
    if matches:
        return matches[-1]
    # 11-02 起插件缓存目录被清理，cache 下没有任何版本；marketplace 里的克隆仍是同一个技能（3.21.1 实测 raw 档兼容）。
    marketplace = Path.home() / ".claude/plugins/marketplaces/last30days-skill/skills/last30days/scripts/last30days.py"
    if marketplace.exists():
        return marketplace
    return root / "3.3.1/skills/last30days/scripts/last30days.py"


LAST30 = last30days_script()

PER_QUERY_TIMEOUT = int(os.environ.get("COLLECT_QUERY_TIMEOUT", "150"))

OVERSEAS_SOURCES = {"reddit", "hackernews", "github"}


def log(msg: str) -> None:
    print(f"[collect] {msg}", file=sys.stderr, flush=True)


def ensure_ssl_ca() -> None:
    """关键:launchd/纯 python 环境下 urllib 默认找不到 CA,Reddit 会 SSL CERTIFICATE_VERIFY_FAILED 返回 0 条。
    用 certifi 的 bundle 显式设 SSL_CERT_FILE / REQUESTS_CA_BUNDLE,确保子进程能拉到真实数据。"""
    if os.environ.get("SSL_CERT_FILE") and os.path.exists(os.environ["SSL_CERT_FILE"]):
        return
    ca = None
    try:
        import certifi  # type: ignore

        ca = certifi.where()
    except Exception:
        for cand in ("/etc/ssl/cert.pem",):
            if os.path.exists(cand):
                ca = cand
                break
    if ca and os.path.exists(ca):
        os.environ["SSL_CERT_FILE"] = ca
        os.environ.setdefault("REQUESTS_CA_BUNDLE", ca)
        log(f"SSL_CERT_FILE={ca}")
    else:
        log("⚠ 未找到 CA bundle,Reddit/HN 可能 SSL 失败")


def load_config() -> dict:
    with CONFIG.open(encoding="utf-8") as fh:
        return json.load(fh)


def region_for_source(source: str) -> str:
    return "overseas" if source in OVERSEAS_SOURCES else "domestic"


def parse_published_at(value: str) -> datetime | None:
    """Parse exact timestamps when available; date-only values stay day-granular.

    last30days already applies its own rolling window before returning Reddit/HN
    results, but currently emits only YYYY-MM-DD for some sources. Exact sources
    (GitHub/V2EX) are checked again here against the real 24-hour cutoff.
    """
    value = (value or "").strip()
    if not value:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def within_window(item: dict, cutoff: datetime) -> bool:
    published = parse_published_at(item.get("published_at", ""))
    if published is None:
        return True
    precision = item.get("freshness_precision", "exact")
    if precision == "date":
        return published.date() >= cutoff.date()
    return published >= cutoff


def is_v2ex_product_signal(title: str, content: str, node_name: str) -> bool:
    """Reject promotions/lifestyle chatter; keep concrete software pain and asks."""
    blocked_nodes = {"推广", "promotions", "酷工作", "jobs", "二手交易", "电影", "movie", "生活"}
    if node_name.strip().lower() in {value.lower() for value in blocked_nodes}:
        return False
    text = f"{title} {content}".lower()
    hard_promotional_markers = (
        "有没有人需要", "邀请码", "邀请", "名额", "留下邮箱", "注册就送", "抽奖", "优惠", "活动",
        "价格", "开户", "中转站", "车友", "招聘", "永久码", "送永久码",
    )
    soft_promotional_markers = ("版本升级", "方法分享", "发布新版", "上线了")
    unmet_need_markers = ("最终还是自己写", "不得不自己写", "找不到合适", "没有合适")
    if any(marker in text for marker in hard_promotional_markers):
        return False
    if any(marker in text for marker in soft_promotional_markers) and not any(marker in text for marker in unmet_need_markers):
        return False
    pain_markers = (
        "不好用", "用不了", "不支持", "连不上", "写不出", "无法", "不能", "失败", "问题",
        "崩了", "崩", "烂了", "烂吗", "吐槽", "希望", "需要", "缺少", "有没有", "求推荐", "求个", "被黑", "自查",
        "怎么", "如何", "为什么", "自查", "bug", "error", "failed", "feature request", "missing",
    )
    tech_context = (
        "ai", "agent", "codex", "claude", "qwen", "github", "gitlab", "tailscale", "vps", "api", "模型", "输入法",
        "客户端", "工具", "软件", "程序", "服务", "网络", "宽带", "部署", "登录", "配置", "额度",
    )
    technical_nodes = {"程序员", "github", "apple", "claude", "问与答", "宽带症候群", "vps", "java", "python", "javascript"}
    has_pain = any(marker in text for marker in pain_markers)
    has_context = any(marker in text for marker in tech_context) or node_name.strip().lower() in {x.lower() for x in technical_nodes}
    return has_pain and has_context


def _output_tail(value, limit: int = 400) -> str:
    """取子进程输出尾部并压成一行。TimeoutExpired 的 stdout/stderr 在 POSIX 上恒为 bytes
    (即使 text=True),也可能是 str 或 None;last30days 的进度行带 ANSI 颜色码,一并剥掉。"""
    if not value:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    value = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", value.strip()[-limit:])
    return " | ".join(line.strip() for line in value.splitlines() if line.strip())


def run_last30(topic_cfg: dict, lookback: int, use_mock: bool) -> tuple[dict, str]:
    """跑一次 last30days。返回 (data, outcome)。
    outcome='ok' 表示调用真正跑通(哪怕 0 条);'timeout' 表示超时被杀;'failed' 表示其它失败
    (脚本缺失/空输出/无法解析)——用于区分'真没数据'和'采集器挂了',避免 cron 静默误报空白日。"""
    if not LAST30.exists():
        log(f"last30days 脚本不存在: {LAST30}")
        return {}, "failed"
    cmd = [
        sys.executable,
        str(LAST30),
        "--emit",
        "json",
        # last30days 3.x 默认输出 agent 档(顶层 results,无 items_by_source),normalize_items 会把条目全部丢掉;必须 raw 档。
        "--json-profile",
        "raw",
        "--days",
        str(lookback),
        "--search",
        topic_cfg.get("search", "reddit,hackernews"),
    ]
    if topic_cfg.get("subreddits"):
        cmd += ["--subreddits", topic_cfg["subreddits"]]
    if use_mock:
        cmd.append("--mock")
    cmd.append(topic_cfg["topic"])
    started = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=PER_QUERY_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        log(f"超时跳过: {topic_cfg['topic']!r} 已耗时 {time.monotonic() - started:.0f}s (上限 {PER_QUERY_TIMEOUT}s)")
        stderr_tail, stdout_tail = _output_tail(exc.stderr), _output_tail(exc.stdout)
        if stderr_tail:
            log(f"  stderr 尾部: {stderr_tail}")
        if stdout_tail:
            log(f"  stdout 尾部: {stdout_tail}")
        if not (stderr_tail or stdout_tail):
            log("  超时前 stdout/stderr 均无输出")
        return {}, "timeout"
    log(f"  last30days 耗时 {time.monotonic() - started:.0f}s (上限 {PER_QUERY_TIMEOUT}s)")
    if proc.returncode != 0:
        log(f"非零退出({proc.returncode}): {topic_cfg['topic']!r} :: {proc.stderr[:200]}")
        # last30days 偶尔退出码非零但 stdout 仍有 JSON,尝试解析
    out = proc.stdout.strip()
    if not out:
        return {}, "failed"
    try:
        return json.loads(out), "ok"
    except json.JSONDecodeError:
        # 容错:截取首个 { 到末尾 } 之间
        start, end = out.find("{"), out.rfind("}")
        if 0 <= start < end:
            try:
                return json.loads(out[start : end + 1]), "ok"
            except json.JSONDecodeError:
                pass
        log(f"JSON 解析失败: {topic_cfg['topic']!r}")
        return {}, "failed"


def schema_mismatch(data) -> bool:
    """顶层不是带 items_by_source 对象的 JSON,就算格式不符,normalize_items 会把条目全部丢掉。
    典型是 last30days 3.x 默认的 agent 档(顶层 results 列表,--json-profile raw 才有 items_by_source);
    顶层既没有 items_by_source 也没有非空 results(空对象、非对象)同样算:last30days 的 raw 档即使
    0 条也会输出 items_by_source: {}(3.21.1 源码推导),所以缺这个键不是「今天没数据」。"""
    return not (isinstance(data, dict) and isinstance(data.get("items_by_source"), dict))


def _status_text(value) -> str:
    """source_status 的值:raw 档是 {state, detail, ...},agent 档是纯字符串。"""
    if isinstance(value, dict):
        state, detail = str(value.get("state") or "unknown"), str(value.get("detail") or "")
        return f"{state}: {detail}"[:120] if detail else state
    return str(value)[:120]


def summarize_last30(results: list[tuple[dict, str]]) -> dict:
    """汇总所有 last30days 调用:成功/超时/其它失败次数、实际进入管线的各来源条数、
    各来源被跳过的坏条目数、各来源状态(次数)、格式不符被丢弃的调用数。
    条数按 parse_items 的结果算,即真正被采集到的。这里不写日志(逐条警告由 normalize_items 在采集时写过)。"""
    items_by_source: dict[str, int] = {}
    malformed_by_source: dict[str, int] = {}
    source_states: dict[str, dict[str, int]] = {}
    mismatched = 0
    ok = sum(1 for _, outcome in results if outcome == "ok")
    timeout = sum(1 for _, outcome in results if outcome == "timeout")
    for data, outcome in results:
        if outcome != "ok":
            continue
        items, malformed, _ = parse_items(data, "")
        for item in items:
            items_by_source[item["source"]] = items_by_source.get(item["source"], 0) + 1
        for source, count in malformed.items():
            items_by_source.setdefault(source, 0)
            malformed_by_source[source] = malformed_by_source.get(source, 0) + count
        mismatched += int(schema_mismatch(data))
        statuses = data.get("source_status") if isinstance(data, dict) else None
        for source, value in (statuses.items() if isinstance(statuses, dict) else []):
            counts = source_states.setdefault(source, {})
            text = _status_text(value)
            counts[text] = counts.get(text, 0) + 1
    return {
        "total": len(results),
        "ok": ok,
        "timeout": timeout,
        "failed": len(results) - ok - timeout,
        "timeout_seconds": PER_QUERY_TIMEOUT,
        "schema_mismatch": mismatched,
        "items_by_source": items_by_source,
        "malformed_by_source": malformed_by_source,
        "source_states": source_states,
    }


def _ok_text(ok: bool | None) -> str:
    return "跳过" if ok is None else ("正常" if ok else "失败")


def build_source_health(
    last30_results: list[tuple[dict, str]], *, hn_ok: bool | None, github_ok: bool | None, v2ex_ok: bool | None
) -> dict:
    """各来源健康度,写进采集结果 JSON。ok=None 表示本次没有尝试(mock / 未配置)。
    summary 是一行人话汇总,run_daily.sh 直接打印。"""
    last30 = summarize_last30(last30_results)
    health = {
        "last30days": last30,
        "v2ex": {"ok": v2ex_ok},
        "github": {"ok": github_ok},
        "hn": {"ok": hn_ok},
    }
    parts = [f"last30days 成功 {last30['ok']}/{last30['total']} 超时 {last30['timeout']} 失败 {last30['failed']}"]
    if last30["schema_mismatch"]:
        parts.append(f"⚠ {last30['schema_mismatch']} 次成功调用的 JSON 格式不符(顶层无 items_by_source 对象),条目被全部丢弃")
    sources = []
    for source in sorted(set(last30["items_by_source"]) | set(last30["source_states"]) | set(last30["malformed_by_source"])):
        notes = [f"{text} x{n}" for text, n in last30["source_states"].get(source, {}).items() if text != "ok"]
        if last30["malformed_by_source"].get(source):
            notes.append(f"坏条目 {last30['malformed_by_source'][source]}")
        note = f"({'; '.join(notes)})" if notes else ""
        sources.append(f"{source} {last30['items_by_source'].get(source, 0)}条{note}")
    if sources:
        parts.append(" ".join(sources))
    parts += [f"v2ex {_ok_text(v2ex_ok)}", f"github {_ok_text(github_ok)}", f"hn {_ok_text(hn_ok)}"]
    health["summary"] = " | ".join(parts)
    return health


MAX_MALFORMED_LOGGED = 5  # 一次 normalize_items 最多逐条列出几条坏条目,其余只报总数


class MalformedItem(ValueError):
    """raw 档里的一条条目不能用。只丢这一条,message 就是写进日志的原因。"""


def _text(value, label: str) -> str:
    """文本字段:空值当空串,非字符串拒收(published_at 是数字会在新鲜度过滤里让整个采集崩掉)。"""
    if not value:
        return ""
    if not isinstance(value, str):
        raise MalformedItem(f"{label} 不是字符串({type(value).__name__})")
    return value


def _count(value, label: str) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        raise MalformedItem(f"{label} 无法转成整数({repr(value)[:30]})") from None


def _top_comments(it: dict) -> list[str]:
    """热评只是附带信息:类型不对就当没有,不因此丢掉整条抱怨。"""
    metadata = it.get("metadata")
    comments = metadata.get("top_comments") if isinstance(metadata, dict) else None
    if not isinstance(comments, list):
        return []
    return [
        c["excerpt"] for c in comments if isinstance(c, dict) and isinstance(c.get("excerpt"), str) and c["excerpt"]
    ][:3]


def _parse_item(source: str, it, topic: str) -> dict:
    """把一条 raw 档条目转成统一 item;缺标题、缺 URL、engagement 或分数类型不对就抛 MalformedItem。"""
    if not isinstance(it, dict):
        raise MalformedItem(f"条目不是对象({type(it).__name__})")
    title = _text(it.get("title"), "title").strip()
    url = _text(it.get("url"), "url")
    if not title:
        raise MalformedItem("缺少标题")
    if not url.strip():
        raise MalformedItem("缺少 URL")
    eng = it.get("engagement") or {}
    if not isinstance(eng, dict):
        raise MalformedItem(f"engagement 不是对象({type(eng).__name__})")
    return {
        "source": source,
        "region": region_for_source(source),
        "platform": source,
        "topic": topic,
        "title": title,
        "url": url,
        "snippet": _text(it.get("snippet") or it.get("body"), "snippet").strip()[:600],
        "container": _text(it.get("container"), "container"),
        "published_at": _text(it.get("published_at"), "published_at"),
        "freshness_precision": "date",
        "score": _count(eng.get("score") or eng.get("points"), "score"),
        "num_comments": _count(eng.get("num_comments"), "num_comments"),
        "engagement_score": _count(it.get("engagement_score"), "engagement_score"),
        "top_comments": _top_comments(it),
    }


def parse_items(data, topic: str) -> tuple[list[dict], dict[str, int], list[str]]:
    """逐条解析 last30days raw 档的 items_by_source。返回 (有效条目, 各来源坏条目数, 坏条目说明)。
    一条坏条目(缺标题/URL、engagement 或分数类型不对、不是对象)只计数、记说明、跳过,
    不影响同来源的其它条目和其它来源;整个来源的值不是列表时按 1 条坏条目算。
    新增的未知字段忽略。顶层结构不对返回空结果,由 schema_mismatch 单独报告。"""
    items: list[dict] = []
    malformed: dict[str, int] = {}
    problems: list[str] = []
    by_source = data.get("items_by_source") if isinstance(data, dict) else None
    if not isinstance(by_source, dict):
        return items, malformed, problems
    for source, entries in by_source.items():
        malformed[source] = 0
        if not entries:
            continue
        if not isinstance(entries, list):
            malformed[source] += 1
            problems.append(f"{source}: 条目列表不是数组({type(entries).__name__})")
            continue
        for index, entry in enumerate(entries):
            try:
                items.append(_parse_item(source, entry, topic))
            except Exception as exc:  # 输入是外部 JSON:任何意外类型都只丢这一条,不能中断其它条目和来源
                malformed[source] += 1
                reason = str(exc) if isinstance(exc, MalformedItem) else f"{type(exc).__name__}: {exc}"
                problems.append(f"{source} #{index}: {reason[:120]}")
    return items, malformed, problems


def normalize_items(data, topic: str) -> list[dict]:
    """把 last30days 的 items_by_source 拍平成统一 item 列表。坏条目逐条跳过并告警(最多列 MAX_MALFORMED_LOGGED 条)。"""
    items, malformed, problems = parse_items(data, topic)
    for line in problems[:MAX_MALFORMED_LOGGED]:
        log(f"  ⚠ 坏条目已跳过: {line}")
    if len(problems) > MAX_MALFORMED_LOGGED:
        per_source = ", ".join(f"{source} {n}" for source, n in malformed.items() if n)
        log(f"  ⚠ 坏条目共 {len(problems)} 条({per_source}),其余 {len(problems) - MAX_MALFORMED_LOGGED} 条未逐条列出")
    return items


def collect_v2ex(config: dict, cutoff: datetime, use_mock: bool) -> tuple[list[dict], bool]:
    """Collect fresh domestic product pain signals from V2EX's public API."""
    if use_mock:
        now = datetime.now(timezone.utc).isoformat()
        return [
            {
                "source": "v2ex", "region": "domestic", "platform": "V2EX",
                "topic": "domestic product feedback", "title": "国内用户需要更稳定的 AI 工具工作流",
                "url": "https://www.v2ex.com/go/ai", "snippet": "工具切换频繁，配置、记忆和产物难以连续。",
                "container": "AI", "published_at": now, "freshness_precision": "exact",
                "score": 0, "num_comments": 32, "engagement_score": 32, "top_comments": [],
            },
            {
                "source": "v2ex", "region": "domestic", "platform": "V2EX",
                "topic": "domestic product feedback", "title": "独立开发者想要更轻量的用户反馈分析",
                "url": "https://www.v2ex.com/go/create", "snippet": "反馈分散在群聊、工单和应用商店，优先级难判断。",
                "container": "创造者", "published_at": now, "freshness_precision": "exact",
                "score": 0, "num_comments": 24, "engagement_score": 24, "top_comments": [],
            },
        ], True

    v2ex = config.get("v2ex") or {}
    if not v2ex.get("enabled", True):
        return [], True
    endpoints = v2ex.get("endpoints") or []
    if not endpoints:
        return [], False

    merged: list[dict] = []
    any_ok = False
    ssl_context = ssl.create_default_context()
    for endpoint in endpoints:
        request = urllib.request.Request(
            endpoint,
            headers={"User-Agent": "ComplaintRadar/1.0 (+daily public-signal digest)"},
        )
        try:
            with urllib.request.urlopen(request, timeout=20, context=ssl_context) as response:
                topics = json.load(response)
            any_ok = True
        except Exception as exc:
            log(f"V2EX 采集失败: {endpoint} :: {exc}")
            continue
        for topic in topics or []:
            created = datetime.fromtimestamp(int(topic.get("created") or 0), tz=timezone.utc)
            if created < cutoff:
                continue
            node = topic.get("node") or {}
            content = re.sub(r"\s+", " ", topic.get("content") or "").strip()
            node_name = node.get("title") or node.get("name") or "V2EX"
            if not is_v2ex_product_signal(topic.get("title") or "", content, node_name):
                continue
            replies = int(topic.get("replies") or 0)
            merged.append(
                {
                    "source": "v2ex",
                    "region": "domestic",
                    "platform": "V2EX",
                    "topic": "domestic product feedback",
                    "title": (topic.get("title") or "").strip(),
                    "url": topic.get("url") or "",
                    "snippet": content[:600],
                    "container": node_name,
                    "published_at": created.isoformat(),
                    "freshness_precision": "exact",
                    "score": 0,
                    "num_comments": replies,
                    "engagement_score": replies,
                    "top_comments": [],
                }
            )
    return merged, any_ok


def mock_overseas_items() -> list[dict]:
    """Stable offline fixtures so --dry-run --mock tests the cross-region gate."""
    now = datetime.now(timezone.utc).isoformat()
    return [
        {
            "source": "reddit", "region": "overseas", "platform": "Reddit",
            "topic": "mock overseas feedback", "title": "Users want a simpler subscription cancellation tracker",
            "url": "https://www.reddit.com/r/AppIdeas/mock-cancellation", "snippet": "Users cannot see renewal dates and cancellation steps in one place.",
            "container": "AppIdeas", "published_at": now, "freshness_precision": "exact",
            "score": 120, "num_comments": 36, "engagement_score": 120, "top_comments": [],
        },
        {
            "source": "github", "region": "overseas", "platform": "GitHub",
            "topic": "mock overseas feedback", "title": "Feature request: explain CI failures in plain language",
            "url": "https://github.com/example/ci-helper/issues/1", "snippet": "Small teams need actionable explanations instead of raw CI logs.",
            "container": "example/ci-helper", "published_at": now, "freshness_precision": "exact",
            "score": 45, "num_comments": 18, "engagement_score": 45, "top_comments": [],
        },
        {
            "source": "hackernews", "region": "overseas", "platform": "Hacker News",
            "topic": "mock overseas feedback", "title": "Teams need a local-first handoff checklist",
            "url": "https://news.ycombinator.com/item?id=1", "snippet": "Project context is lost when the maintainer becomes unavailable.",
            "container": "Hacker News", "published_at": now, "freshness_precision": "exact",
            "score": 88, "num_comments": 27, "engagement_score": 88, "top_comments": [],
        },
    ]


def _repo_from_url(html_url: str) -> str:
    # https://github.com/owner/repo/issues/123 → owner/repo
    try:
        parts = html_url.split("github.com/", 1)[1].split("/")
        return f"{parts[0]}/{parts[1]}"
    except Exception:
        return ""


def collect_github(searches: list[str], max_items: int, cutoff: datetime) -> tuple[list[dict], bool]:
    """用 gh api(REST search/issues)拉高 reaction 的 open feature-request issues。
    REST 返回真实 reactions.total_count → 能做真实基数过滤。返回 (items, ok)。
    gh 缺失/未登录/全失败 → ok=False(不致命,有其它源即可)。"""
    import re
    import shutil

    gh = shutil.which("gh") or next((str(p) for p in (Path("/opt/homebrew/bin/gh"), Path("/usr/local/bin/gh")) if p.is_file() and os.access(p, os.X_OK)), None)
    if not gh:
        log("gh 未安装,跳过 GitHub 源")
        return [], False
    out_items: list[dict] = []
    any_ok = False
    for raw_q in searches:
        # 剥掉内联 sort: 限定词(REST 用独立 sort/order 参数)
        q = re.sub(r"\bsort:[^\s]+", "", raw_q).strip()
        q = f"{q} created:>={cutoff.strftime('%Y-%m-%d')}"
        cmd = [
            gh, "api", "-X", "GET", "search/issues",
            "-f", f"q={q}",
            "-f", "sort=reactions-+1",
            "-f", "order=desc",
            "-f", f"per_page={min(max_items, 30)}",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            log(f"gh api 超时: {q!r}")
            continue
        if proc.returncode != 0:
            log(f"gh api 失败({proc.returncode}): {proc.stderr[:160]}")
            continue
        any_ok = True
        try:
            data = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError:
            continue
        for r in data.get("items", []) or []:
            if r.get("pull_request"):
                continue
            reactions = int((r.get("reactions") or {}).get("total_count", 0))
            created_at = parse_published_at(r.get("created_at") or "")
            if created_at is not None and created_at < cutoff:
                continue
            html_url = r.get("html_url") or ""
            repo = _repo_from_url(html_url)
            out_items.append(
                {
                    "source": "github",
                    "region": "overseas",
                    "platform": "GitHub",
                    "topic": "github feature requests",
                    "title": (r.get("title") or "").strip(),
                    "url": html_url,
                    "snippet": (r.get("body") or f"GitHub issue in {repo}").strip()[:400],
                    "container": repo,
                    "published_at": r.get("created_at") or "",
                    "freshness_precision": "exact",
                    "score": reactions,
                    "num_comments": int(r.get("comments") or 0),
                    "engagement_score": reactions,
                    "top_comments": [],
                }
            )
    return out_items, any_ok


def collect_hn_direct(cutoff: datetime) -> tuple[list[dict], bool]:
    """Independent public Ask HN feed; retain exact timestamps and real metrics."""
    from urllib.parse import urlencode
    params = urlencode({"tags": "ask_hn", "hitsPerPage": 100,
                        "numericFilters": f"created_at_i>{int(cutoff.timestamp())}"})
    request = urllib.request.Request(
        "https://hn.algolia.com/api/v1/search_by_date?" + params,
        headers={"User-Agent": "ComplaintRadar/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.load(response)
    except Exception as exc:
        log(f"HN direct failed: {type(exc).__name__}: {exc}")
        return [], False
    items = []
    for hit in data.get("hits", []):
        title = hit.get("title") or ""
        body = re.sub(r"<[^>]+>", " ", hit.get("story_text") or "")
        if not re.search(r"(?i)(need|wish|problem|fail|can't|cannot|alternative|missing|how do|does .*anyone|frustrat|why|pain)", title + " " + body):
            continue
        published = parse_published_at(hit.get("created_at") or "")
        if not published or published < cutoff or not hit.get("objectID"):
            continue
        points, comments = int(hit.get("points") or 0), int(hit.get("num_comments") or 0)
        items.append({"source": "hackernews", "region": "overseas", "platform": "Hacker News",
            "topic": "Ask HN product feedback", "title": title,
            "url": "https://news.ycombinator.com/item?id=" + str(hit["objectID"]),
            "snippet": body[:600], "container": "Ask HN", "published_at": hit["created_at"],
            "freshness_precision": "exact", "score": points, "num_comments": comments,
            "engagement_score": points, "top_comments": []})
    return items, True


def parse_topic_arg(argv: list[str]) -> str | None:
    """解析 `--topic "<用户抱怨>"`(按需模式种子)。"""
    if "--topic" in argv:
        i = argv.index("--topic")
        if i + 1 < len(argv):
            return argv[i + 1]
    return None


def main() -> int:
    use_mock = "--mock" in sys.argv
    if not use_mock:
        ensure_ssl_ca()
    cfg = load_config()
    lookback_hours = int(cfg.get("lookback_hours", 24))
    lookback = max(1, int(cfg.get("lookback_days", 1)))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    max_per = int(cfg.get("max_items_per_source", 40))

    # 按需模式:--topic 把用户当下的抱怨当种子,只跑这一个主题 + 同义 github 搜索,马上出结果。
    on_demand_topic = parse_topic_arg(sys.argv)
    if on_demand_topic:
        log(f"按需模式 topic={on_demand_topic!r}")
        topics = [{"topic": on_demand_topic, "search": "reddit,hackernews"}]
        # github 用种子文本搜真实 issue/已有产品
        cfg = {**cfg, "github_searches": [f"{on_demand_topic} is:issue is:open"]}
        lookback = max(lookback, 30)  # 按需放宽时间窗,提高召回
    else:
        topics = cfg.get("last30days_topics", [])

    all_items: list[dict] = []
    per_topic_counts: dict[str, int] = {}
    ok_calls = 0
    failed_calls = 0
    last30_results: list[tuple[dict, str]] = []
    for tcfg in topics:
        topic = tcfg["topic"]
        log(f"采集: {topic!r} (mock={use_mock})")
        data, outcome = run_last30(tcfg, lookback, use_mock)
        last30_results.append((data, outcome))
        ok = outcome == "ok"
        ok_calls += 1 if ok else 0
        failed_calls += 0 if ok else 1
        items = normalize_items(data, topic)
        per_topic_counts[topic] = len(items)
        all_items.extend(items)
        log(f"  → {len(items)} 条 (ok={ok})")
        if ok and schema_mismatch(data):
            log("  ⚠ last30days JSON 顶层无 items_by_source 对象(默认 agent 档、空输出或非对象),条目被丢弃;命令需带 --json-profile raw")

    if use_mock and not all_items:
        fixtures = mock_overseas_items()
        all_items.extend(fixtures)
        per_topic_counts["mock overseas feedback"] = len(fixtures)
        log(f"  → 注入 {len(fixtures)} 条离线海外验收样本")

    hn_ok: bool | None = None
    if not use_mock:
        hn_items, hn_ok = collect_hn_direct(cutoff)
        all_items.extend(hn_items)
        per_topic_counts["Ask HN direct"] = len(hn_items)
        ok_calls += int(hn_ok)
        failed_calls += int(not hn_ok)
        log(f"HN direct: {len(hn_items)} items (ok={hn_ok})")

    # GitHub 源(真实实现 github_searches,非 mock 时)
    gh_ok: bool | None = None
    if not use_mock and cfg.get("github_searches"):
        log("采集: GitHub feature requests")
        gh_items, gh_ok = collect_github(cfg["github_searches"], max_per, cutoff)
        per_topic_counts["github feature requests"] = len(gh_items)
        all_items.extend(gh_items)
        ok_calls += 1 if gh_ok else 0
        failed_calls += 0 if gh_ok else 1  # codex round2 修:GitHub 失败也计入,failed_calls 元数据才真实
        log(f"  → {len(gh_items)} 条 (ok={gh_ok})")

    # 国内源:V2EX 公开 API，使用秒级时间戳确保 24 小时窗口。
    log("采集: V2EX domestic product feedback")
    v2ex_items, v2ex_ok = collect_v2ex(cfg, cutoff, use_mock)
    per_topic_counts["v2ex domestic product feedback"] = len(v2ex_items)
    all_items.extend(v2ex_items)
    ok_calls += 1 if v2ex_ok else 0
    failed_calls += 0 if v2ex_ok else 1
    log(f"  → {len(v2ex_items)} 条 (ok={v2ex_ok})")

    before_freshness = len(all_items)
    all_items = [item for item in all_items if within_window(item, cutoff)]
    log(f"24h 新鲜度过滤: {len(all_items)} 条 (剔除 {before_freshness - len(all_items)} 条过期)")

    # 去重(按 url,无 url 用 title)
    seen: set[str] = set()
    deduped: list[dict] = []
    for it in all_items:
        key = it["url"] or it["title"].lower()
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(it)

    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # 按需模式用 RADAR_TAG 给产物命名空间隔离,避免覆盖每日 8:10 的产物
    tag = os.environ.get("RADAR_TAG", "").strip()
    if tag:
        date = f"{date}-{tag}"
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    out_path = RAW_DIR / f"{date}.json"
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "date": date,
        "mock": use_mock,
        "lookback_days": lookback,
        "lookback_hours": lookback_hours,
        "window_started_at": cutoff.isoformat(),
        "per_topic_counts": per_topic_counts,
        "ok_calls": ok_calls,
        "failed_calls": failed_calls,
        "source_health": build_source_health(last30_results, hn_ok=hn_ok, github_ok=gh_ok, v2ex_ok=v2ex_ok),
        "total_raw": len(all_items),
        "total_deduped": len(deduped),
        "items": deduped,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"写入 {out_path} ({len(deduped)} 条去重后, ok_calls={ok_calls} failed={failed_calls})")

    # 关键(修 codex#1):若**没有任何一次采集调用成功**,这是采集器故障而非'真没数据'。
    # 退出码 2 让编排器报失败 + 不落幂等戳,下一个 launchd tick 会重试,而不是静默误报空白日。
    if not use_mock and ok_calls == 0:
        log("✗ 所有采集调用均失败(SSL/网络/脚本故障),退出码 2 触发重试")
        print(str(out_path))
        return 2

    # stdout 输出路径供编排器读取
    print(str(out_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
