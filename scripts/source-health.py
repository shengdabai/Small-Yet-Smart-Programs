#!/usr/bin/env python3
"""汇总早报各来源健康度,写成 [{name, ok, note}] JSON。

输入:机会简报本次采集输出(scan log)与抱怨雷达当日 raw JSON(可缺)。
只认固定日志行与 raw 里的 source_health 字段,不猜测。
"""
import json
import re
import sys
from pathlib import Path


def from_scan(text: str) -> list[dict]:
    out = []
    hn = re.search(r"^\[hackernews\] fetched=(\d+)\s+new=(\d+)", text, re.M)
    out.append({"name": "Hacker News · Show HN", "ok": bool(hn),
                "note": f"抓到 {hn[1]} 条,新增 {hn[2]}" if hn else "本次未返回"})
    ph = re.search(r"^\[producthunt\] fetched=(\d+)\s+new=(\d+)", text, re.M)
    out.append({"name": "Product Hunt", "ok": bool(ph) and int(ph[1]) > 0,
                "note": f"抓到 {ph[1]} 条,新增 {ph[2]}" if ph else "本次未返回"})
    tf = re.search(r"^\[toolify\] tools_found=(\d+)\s+new=(\d+)", text, re.M)
    if tf:
        out.append({"name": "Toolify", "ok": int(tf[1]) > 0, "note": f"榜单 {tf[1]} 个,新增 {tf[2]}"})
    else:
        out.append({"name": "Toolify", "ok": False, "note": "不可达(Cloudflare 拦截)"})
    return out


def from_radar(raw_path: str, radar_ok: bool) -> list[dict]:
    p = Path(raw_path) if raw_path else None
    if not p or not p.is_file():
        out = [{"name": "抱怨雷达采集", "ok": False, "note": "本次没有采集结果"}]
        if not radar_ok:
            out.append({"name": "抱怨雷达分析", "ok": False, "note": "候选不足或 Codex 分析失败"})
        return out
    h = json.loads(p.read_text(encoding="utf-8")).get("source_health", {})
    l30 = h.get("last30days", {})
    by = l30.get("items_by_source", {})
    states = l30.get("source_states", {})
    out = []
    reddit_err = [k for k in states.get("reddit", {}) if k != "ok"]
    out.append({"name": "Reddit(last30days)", "ok": by.get("reddit", 0) > 0,
                "note": f"{by.get('reddit', 0)} 条" + (f";部分查询 {reddit_err[0].split(':')[0]}" if reddit_err else "")})
    out.append({"name": "HN 讨论(last30days)", "ok": by.get("hackernews", 0) > 0, "note": f"{by.get('hackernews', 0)} 条"})
    if l30.get("total"):
        out.append({"name": "last30days 查询", "ok": l30.get("ok", 0) == l30.get("total"),
                    "note": f"成功 {l30.get('ok', 0)}/{l30['total']},超时 {l30.get('timeout', 0)}"})
    for key, name in (("v2ex", "V2EX"), ("github", "GitHub Issues")):
        ok = bool((h.get(key) or {}).get("ok"))
        out.append({"name": name, "ok": ok, "note": "正常" if ok else "失败"})
    if not radar_ok:
        out.append({"name": "抱怨雷达分析", "ok": False, "note": "候选不足或 Codex 分析失败"})
    return out


def main():
    scan_log, raw, radar_ok, out = sys.argv[1:5]
    text = Path(scan_log).read_text(encoding="utf-8", errors="replace") if Path(scan_log).is_file() else ""
    items = from_scan(text) + from_radar(raw, radar_ok == "1")
    Path(out).write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    bad = [i["name"] for i in items if not i["ok"]]
    print("；".join(bad))


if __name__ == "__main__":
    main()
