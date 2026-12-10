#!/bin/bash
# analyze.sh — 调用本机当前 Codex 模型把候选聚类+机会打分,产出当日中文 digest。
# codex 不可用/失败时退回 analyze.py 的确定性兜底 digest。
# 用法: analyze.sh <candidates.json>   (省略则用今天日期)
# 产出: data/digest/<DATE>-digest.md   stdout 打印该路径
set -uo pipefail

# Internal stages must never emit their own Feishu completion notifications.
export AI_TASK_NOTIFY_DISABLE=1
export CODEX_NOTIFY_DISABLE=1

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CAND="${1:-}"
CODEX="${CODEX_BIN:-$(command -v codex 2>/dev/null || true)}"
CODEX_TIMEOUT="${ANALYZE_CODEX_TIMEOUT:-300}"
CODEX_MODEL="${ANALYZE_CODEX_MODEL:-}"
TIMEOUT_BIN="${TIMEOUT_BIN:-$(command -v timeout 2>/dev/null || true)}"
[ -n "$TIMEOUT_BIN" ] || TIMEOUT_BIN="/opt/homebrew/bin/timeout"

log() { echo "[analyze.sh] $*" >&2; }

# 1. 跑 analyze.py 生成 fallback + prompt
meta="$(python3 "$ROOT/bin/analyze.py" "$CAND")" || { log "analyze.py 失败"; exit 1; }
prompt="$(echo "$meta" | python3 -c 'import json,sys;print(json.load(sys.stdin)["prompt"])')"
date="$(echo "$meta" | python3 -c 'import json,sys;print(json.load(sys.stdin)["date"])')"
digest="$ROOT/data/digest/${date}-digest.md"

# 2. 调 codex(stdout 捕获,read-only sandbox 足够——只读 prompt 文件、输出走 stdout)
codex_ok=0
if [ -x "$CODEX" ] && [ "${ANALYZE_SKIP_CODEX:-0}" != "1" ]; then
  log "调 codex 分析 (timeout ${CODEX_TIMEOUT}s)…"
  # Isolate automation from interactive plugins/hooks; bound the whole process group.
  last="${digest}.analysis-result"
  err="$ROOT/logs/analysis-${date}.log"
  args=(exec --ephemeral --ignore-user-config --ignore-rules
    --disable plugins --disable apps --disable multi_agent --disable shell_tool
    --disable computer_use --disable browser_use --disable in_app_browser
    --disable memories --disable tool_search --disable image_generation
    -c 'web_search="disabled"' -c 'model_reasoning_effort="low"'
    -s read-only --skip-git-repo-check --output-last-message "$last")
  [ -z "$CODEX_MODEL" ] || args+=(-m "$CODEX_MODEL")
  if "$TIMEOUT_BIN" --signal=TERM --kill-after=5s "$CODEX_TIMEOUT" "$CODEX" "${args[@]}" - < "$prompt" > "$err" 2>&1; then
    out="$(cat "$last" 2>/dev/null)"
  else
    out=""
    log "分析调用失败或达到时间上限，使用已生成的确定性摘要；详见 $err"
  fi
  # codex 输出需含 digest 标题且足够长才算成功
  if [ -n "$out" ] && [ "${#out}" -gt 200 ] && grep -q "抱怨雷达" <<<"$out"; then
    candidate="${digest}.pending.md"
    printf '%s\n' "$out" > "$candidate"
    if python3 "$ROOT/bin/prepare_share.py" --digest "$candidate" --date "$date" --candidates "$CAND" --out "$ROOT/logs/analysis-${date}-checked.md" >&2; then
      mv "$candidate" "$digest"
      codex_ok=1
    fi
    log "codex digest 写入 $digest (${#out} 字符)"
  else
    log "codex 输出不合格(空/过短/无标题),退回兜底"
  fi
else
  log "codex 不可用或被跳过,用兜底"
fi

# 3. 兜底
if [ "$codex_ok" != 1 ]; then
  log "评分或速读字段未通过；保留原始线索，不发送未评分替代图"
  exit 1
fi

echo "$digest"
