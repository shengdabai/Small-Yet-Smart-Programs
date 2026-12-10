#!/usr/bin/env python3
"""_strip_codex.py — 从 codex exec stdout 中抽出纯 digest markdown。

codex exec 的 stdout 可能夹带框架/前言行。策略:从第一处 digest 标题
("# 🛰️ 抱怨雷达" 或 "# " 开头含"抱怨雷达")截到结尾;找不到则原样返回(去首尾空白)。
也剥掉可能的 ```markdown 代码块包裹。
"""
import re
import sys

text = sys.stdin.read()

# 剥外层代码块包裹
fence = re.match(r"^\s*```[a-zA-Z]*\s*\n(.*)\n```\s*$", text, re.DOTALL)
if fence:
    text = fence.group(1)

idx = text.find("# 🛰️ 抱怨雷达")
if idx < 0:
    # 退而求其次:任意含"抱怨雷达"的标题行
    m = re.search(r"^#.*抱怨雷达.*$", text, re.MULTILINE)
    if m:
        idx = m.start()
if idx >= 0:
    text = text[idx:]

sys.stdout.write(text.strip() + "\n")
