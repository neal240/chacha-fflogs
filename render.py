"""Deterministic offline card renderer. No model, browser or remote assets."""
import json
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import threading

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .fflogs import Card

ROOT = Path(__file__).parent
REPOSITORY = json.loads((ROOT / "_manifest.json").read_text("utf-8"))["urls"]["repository"].removeprefix(
    "https://github.com/"
).rstrip("/")
ASSETS = ROOT / "design" / "assets"
FONT = ROOT / "fonts" / "NotoSansSC.ttf"
LOCK = threading.Lock()
JOBS = {
    "paladin": (19, "骑士"), "monk": (20, "武僧"), "warrior": (21, "战士"),
    "dragoon": (22, "龙骑士"), "bard": (23, "吟游诗人"), "whitemage": (24, "白魔法师"),
    "blackmage": (25, "黑魔法师"), "summoner": (27, "召唤师"), "scholar": (28, "学者"),
    "ninja": (30, "忍者"), "machinist": (31, "机工士"), "darkknight": (32, "暗黑骑士"),
    "astrologian": (33, "占星术士"), "samurai": (34, "武士"), "redmage": (35, "赤魔法师"),
    "bluemage": (36, "青魔法师"), "gunbreaker": (37, "绝枪战士"), "dancer": (38, "舞者"),
    "reaper": (39, "钐镰客"), "sage": (40, "贤者"), "viper": (41, "蝰蛇剑士"),
    "pictomancer": (42, "绘灵法师"),
}
WHITE, MUTED, GOLD = "#f1f3f8", "#bac3d2", "#f0d9a9"


@lru_cache(maxsize=24)
def font(size, weight):
    f = ImageFont.truetype(str(FONT), size)
    f.set_variation_by_axes([weight])
    return f


@lru_cache(maxsize=48)
def tile(asset, duty):
    path = ASSETS / f"{int(asset)}.png"
    if not path.is_file():
        return None
    with Image.open(path) as src:
        if not duty:
            return src.convert("RGBA").resize((42, 42), Image.Resampling.LANCZOS)
        pos = (0.73 if asset == 112658 else 0.5, 0.5)
        out = ImageOps.fit(src.convert("RGBA"), (124, 58), Image.Resampling.LANCZOS, centering=pos)
        shade = Image.new("RGBA", out.size, (6, 12, 23, 124))
        out = Image.alpha_composite(out, shade)
        mask = Image.new("L", out.size)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, 123, 57), 5, fill=255)
        out.putalpha(mask)
        return out


def grade(score):
    for threshold, color in [(100, "#edc563"), (99, "#ff81c9"), (95, "#ff963c"),
                             (75, "#bd82ff"), (50, "#569eff"), (25, "#4edb89")]:
        if score >= threshold:
            return color
    return "#adb4bf"


def render(card: Card, *, sample=False) -> bytes:
    # Only the worker thread touches cached FreeType font instances.
    with LOCK:
        return _render(card, sample)


def _render(card, sample):
    rows = card.savage + card.ultimate
    height = 145 + 2 * 79 + len(rows) * 79 + 20 + 82 + (36 if card.incomplete else 0)
    canvas = Image.new("RGB", (1000, height), "#10131a")
    draw = ImageDraw.Draw(canvas)

    def text(x, y, content, size, color=WHITE, weight=500, align="l", max_width=None):
        value = str(content)
        face = font(size, weight)
        if max_width and face.getlength(value) > max_width:
            size = max(16, int(size * max_width / face.getlength(value)))
            face = font(size, weight)
            if face.getlength(value) > max_width:
                while value and face.getlength(value + "…") > max_width:
                    value = value[:-1]
                value += "…"
        box = draw.textbbox((0, 0), value, font=face)
        width = box[2] - box[0]
        x -= {"l": 0, "r": width, "c": width / 2}[align]
        draw.text((round(x - box[0]), round(y - (box[1] + box[3]) / 2)), value, font=face, fill=color)
        return x + width

    def icon(asset, x, y, duty=False):
        t = tile(asset, duty)
        if t is not None:
            canvas.paste(t, (x, y - t.height // 2), t)

    end = text(32, 75, card.name, 54, weight=750, max_width=425)
    end = text(end + 17, 83, card.server, 29, MUTED, max_width=155)
    if sample:
        text(end + 18, 84, "模拟数据", 22, GOLD)
    scores = [r.score for r in card.savage if r.score is not None]
    average = sum(scores) / len(scores) if scores else None
    clears = sum(1 for r in card.ultimate if r.score is not None or r.kills)
    text(849, 50, "零式均分", 23, MUTED, align="r")
    text(965, 50, "绝本记录", 23, MUTED, align="r")
    text(849, 93, f"{average:.1f}" if scores else "—", 38, grade(average) if scores else MUTED, 750, "r")
    text(917, 93, clears, 38, WHITE, 750, "r")
    text(965, 96, f"/ {len(card.ultimate)}", 28, MUTED, 550, "r")
    y = 145
    for section, title, sub, image in ((card.savage, "当期零式", card.tier, 61802),
                                        (card.ultimate, "历代绝本", "历史最高", 61832)):
        icon(image, 31, y + 38)
        text(80, y + 38, title, 32, GOLD, 700)
        text(220, y + 40, sub, 24, MUTED, max_width=125)
        text(359, y + 40, "职业", 25, MUTED)
        text(548, y + 40, "Best %", 25, MUTED)
        text(880, y + 40, "rDPS", 25, MUTED, align="r")
        text(963, y + 40, "击杀", 25, MUTED, align="r")
        y += 79
        draw.line((32, y, 968, y), fill="#414756")
        for record in section:
            cy = y + 39
            duty = record.duty
            icon(duty.image, 32, cy, True)
            text(94, cy, duty.code, 26, WHITE, 750, "c", 116)
            text(169, cy, duty.title, 29, WHITE, 650, max_width=181)
            if record.score is None:
                reason = "数据不全" if record.partial else ("有击杀，暂无排名" if record.kills else "暂无公开记录")
                text(359, cy, reason, 25, GOLD if record.partial else MUTED)
            else:
                key = "".join(record.job.lower().split())
                job_id, label = JOBS.get(key, (None, record.job or "未知"))
                if job_id:
                    icon(62000 + job_id, 359, cy)
                text(408 if job_id else 359, cy, label, 27, max_width=126 if job_id else 157)
                score = record.score
                color = grade(score)
                text(612, cy, int(score), 38, color, 800, "r")
                draw.rounded_rectangle((626, cy - 3, 726, cy + 3), 3, fill="#343945")
                if score > 0:
                    draw.rounded_rectangle((626, cy - 3, 626 + max(1, round(score)), cy + 3), 3, fill=color)
                text(880, cy, "—" if record.rdps is None else f"{record.rdps:,.0f}", 30, WHITE, 650, "r", 133)
                text(963, cy, record.kills if record.kills is not None else "—", 29, MUTED, 550, "r", 72)
            if record.partial:
                text(979, cy, "*", 21, GOLD)
            y += 79
            draw.line((32, y, 968, y), fill="#2a303b")
        y += 20
    if card.incomplete:
        text(32, y + 5, "* 部分战绩未取到", 21, GOLD)
        y += 36
    text(32, y + 12, "插插你的罗格斯  ·  FF Logs", 22, MUTED)
    text(476, y + 12, "© SQUARE ENIX", 21, MUTED, align="c")
    text(968, y + 12, "GitHub  ·  " + REPOSITORY, 22, MUTED, align="r", max_width=370)
    output = BytesIO()
    canvas.save(output, format="PNG", compress_level=4)
    return output.getvalue()
