#!/bin/bash
# radar/run-stage.sh — 早报的「抱怨雷达」阶段:采集 → 基数过滤 → Codex 聚类打分。
# 只产出当日 digest,不出图、不推送;推送由 daily-scan.sh 统一做。
# 输出(stdout 最后一行):digest 路径;失败返回非 0,raw 来源健康仍写在 radar/data/raw/<DATE>.json。
set -uo pipefail
export AI_TASK_NOTIFY_DISABLE=1 CODEX_NOTIFY_DISABLE=1
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="$ROOT/bin"
TIMEOUT_BIN="$(command -v gtimeout || command -v timeout || true)"
[ -n "$TIMEOUT_BIN" ] || { echo "[radar] timeout/gtimeout 不存在" >&2; exit 2; }
PY="${RADAR_PYTHON:-python3}"
DATE="$(TZ=Asia/Shanghai date +%Y-%m-%d)"
mkdir -p "$ROOT/data/raw" "$ROOT/data/digest" "$ROOT/logs"
log() { echo "[radar] $*" >&2; }

digest="$ROOT/data/digest/$DATE-digest.md"
cand="$ROOT/data/digest/$DATE-candidates.json"
# 补跑时复用当天已通过校验的分析,不重复采集
if [ -s "$digest" ] && [ -s "$cand" ] && "$PY" "$BIN/prepare_share.py" --digest "$digest" --date "$DATE" --candidates "$cand" --out "$ROOT/logs/$DATE-recheck.md" >/dev/null 2>&1; then
  log "复用今日已完成分析"
  echo "$digest"; exit 0
fi

log "① 采集"
raw="$("$TIMEOUT_BIN" --signal=TERM --kill-after=5s 600s "$PY" "$BIN/collect.py" "$@")" || { log "采集失败"; exit 1; }
log "② 过滤"
cand="$("$TIMEOUT_BIN" --signal=TERM --kill-after=5s 60s "$PY" "$BIN/filter.py" "$raw")" || { log "过滤失败"; exit 1; }
n="$("$PY" -c 'import json,sys;print(len(json.load(open(sys.argv[1]))["candidates"]))' "$cand" 2>/dev/null || echo 0)"
min="$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1])).get("minimum_opportunities",5))' "$cand" 2>/dev/null || echo 5)"
if [ "$n" -lt "$min" ]; then log "24h 候选不足 ${n}/${min}"; exit 3; fi
log "③ 分析(codex)"
digest="$("$TIMEOUT_BIN" --signal=TERM --kill-after=5s 420s bash "$BIN/analyze.sh" "$cand")" || { log "分析失败"; exit 1; }
echo "$digest"
