#!/usr/bin/env python3
"""把早报卡片 JSON 排成一张竖版 PNG(确定性排版,文字与数字逐字来自 JSON)。

用法: python3 scripts/render-morning.py <card.json> <out.png>
卡片高度按实际文字量计算,不截断、不加省略号以外的改写。
"""
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = [
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
]

# design tokens
W = 1242
PAD = 48
GAP = 20
CARD_PAD = 28
RADIUS = 18
C = {
    "bg": "#0b1324", "card": "#131f38", "line": "#24345a", "text": "#e8eefc",
    "muted": "#93a3c4", "pain": "#ff8a5b", "prod": "#4fd1c5", "ok": "#5ad18a",
    "warn": "#f5c451", "bar_bg": "#22304f",
}
BAR_COLORS = ["#ff8a5b", "#f5c451", "#5ad18a", "#4fd1c5", "#8fa8ff"]
DIMS = ["需求", "可行", "利基", "变现", "空白"]


def font_path() -> str:
    for p in FONT_CANDIDATES:
        if Path(p).is_file():
            return p
    raise SystemExit("no CJK font found")


FP = font_path()
_cache: dict = {}


def F(size: int):
    if size not in _cache:
        _cache[size] = ImageFont.truetype(FP, size)
    return _cache[size]


EMOJI = {"👍": "赞", "💬": " 评论", "⭐": "★", "🔥": "", "🛰️": "", "✅": "", "⚠️": ""}


def clean(text: str) -> str:
    text = text or ""
    for k, v in EMOJI.items():
        text = text.replace(k, v)
    return text.replace("`", "")


def wrap(draw, text: str, size: int, width: int) -> list[str]:
    lines, cur = [], ""
    for ch in clean(text).replace("\n", " "):
        if draw.textlength(cur + ch, font=F(size)) <= width:
            cur += ch
        else:
            lines.append(cur)
            cur = ch.lstrip()
    if cur:
        lines.append(cur)
    return lines


class Canvas:
    """两遍排版:第一遍 dry=True 只量高度,第二遍真正绘制。"""

    def __init__(self, draw, dry: bool):
        self.d, self.dry, self.y = draw, dry, PAD

    def text(self, x, s, size, color, width, spacing=8):
        for line in wrap(self.d, s, size, width):
            if not self.dry:
                self.d.text((x, self.y), line, font=F(size), fill=color)
            self.y += size + spacing
        return self

    def card(self, body, accent):
        top = self.y
        self.y += CARD_PAD
        body()
        self.y += CARD_PAD - 8
        if not self.dry:
            self.d.rounded_rectangle((PAD, top, W - PAD, self.y), RADIUS, outline=C["line"], width=2)
            self.d.rounded_rectangle((PAD, top, PAD + 8, self.y), 4, fill=accent)
        self.y += GAP


def layout(cv: Canvas, card: dict, base: Image.Image | None):
    d = cv.d
    inner_x = PAD + CARD_PAD + 8
    inner_w = W - inner_x - PAD - CARD_PAD

    # header
    cv.text(PAD, "早报 · 抱怨雷达 + 产品机会", 52, C["text"], W - 2 * PAD, 14)
    cv.text(PAD, card["date"], 30, C["muted"], W - 2 * PAD, 18)

    # source health chips
    x, chip_h = PAD, 44
    for h in card["health"]:
        label = ("● " if h["ok"] else "▲ ") + h["name"]
        w = int(d.textlength(label, font=F(22))) + 28
        if x + w > W - PAD:
            x, cv.y = PAD, cv.y + chip_h + 10
        if not cv.dry:
            col = C["ok"] if h["ok"] else C["warn"]
            d.rounded_rectangle((x, cv.y, x + w, cv.y + chip_h), 10, outline=col, width=2)
            d.text((x + 14, cv.y + 9), label, font=F(22), fill=col)
        x += w + 10
    cv.y += chip_h + 30

    # pains
    cv.text(PAD, "一、今日痛点", 36, C["pain"], W - 2 * PAD, 18)
    if not card["pains"]:
        cv.card(lambda: cv.text(inner_x, "本期抱怨雷达未产出,原因见上方来源状态。", 26, C["muted"], inner_w), C["pain"])
    for i, p in enumerate(card["pains"], 1):
        def body(p=p, i=i):
            bar_w = 230
            text_w = inner_w - bar_w - 24
            top = cv.y
            cv.text(inner_x, f"{i}. {p['title']}  ·  {p['total']}/10", 32, C["text"], text_w, 12)
            cv.text(inner_x, "痛点:" + p["pain"], 24, C["text"], text_w)
            cv.text(inner_x, "切口:" + p["idea"], 24, C["text"], text_w)
            if p.get("match"):
                cv.text(inner_x, "现成产品:" + p["match"], 24, C["prod"], text_w)
            cv.text(inner_x, "验证:" + p["verify"], 22, C["muted"], text_w)
            cv.text(inner_x, p["evidence"], 20, C["muted"], text_w)
            # score bars on the right
            bx, by = W - PAD - CARD_PAD - bar_w, top + 6
            for j, k in enumerate(DIMS):
                v = float(p["scores"].get(k, 0))
                if not cv.dry:
                    d.text((bx, by), f"{k} {v:g}", font=F(20), fill=C["muted"])
                    d.rounded_rectangle((bx + 90, by + 6, bx + bar_w, by + 20), 7, fill=C["bar_bg"])
                    d.rounded_rectangle((bx + 90, by + 6, bx + 90 + int((bar_w - 90) * v / 10), by + 20), 7, fill=BAR_COLORS[j])
                by += 34
            cv.y = max(cv.y, by)
        cv.card(body, C["pain"])

    # products
    cv.y += 10
    cv.text(PAD, "二、产品机会", 36, C["prod"], W - 2 * PAD, 18)

    def prod_body():
        cv.text(inner_x, "值得长期推进", 26, C["prod"], inner_w, 12)
        if not card["top"]:
            cv.text(inner_x, "近 30 天暂无 ★★ 以上候选", 24, C["muted"], inner_w)
        for t in card["top"]:
            cv.text(inner_x, f"{t['name']} · {t['tier']} {t['total']}/35 · {t['source']}", 26, C["text"], inner_w, 6)
            cv.text(inner_x, t["line"], 22, C["muted"], inner_w)
        cv.y += 10
        cv.text(inner_x, "今日新产品", 26, C["prod"], inner_w, 12)
        if not card["fresh"]:
            cv.text(inner_x, "今日无新增", 24, C["muted"], inner_w)
        for f in card["fresh"]:
            cv.text(inner_x, f"{f['name']} · {f['source']}", 24, C["text"], inner_w, 4)
            if f["line"]:
                cv.text(inner_x, f["line"], 21, C["muted"], inner_w)
    cv.card(prod_body, C["prod"])

    cv.text(PAD, f"完整版:GitHub 仓库 daily/{card['date']}.md", 22, C["muted"], W - 2 * PAD)
    cv.y += PAD - 20


def main():
    card = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = Path(sys.argv[2])
    probe = ImageDraw.Draw(Image.new("RGB", (W, 10)))
    cv = Canvas(probe, dry=True)
    layout(cv, card, None)
    img = Image.new("RGB", (W, cv.y), C["bg"])
    cv = Canvas(ImageDraw.Draw(img), dry=False)
    layout(cv, card, img)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "PNG", optimize=True)
    print(json.dumps({"image": str(out), "width": W, "height": img.height}))


if __name__ == "__main__":
    main()
