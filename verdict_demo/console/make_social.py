"""Draw the site's social preview (1200x630), favicon and touch icon from the console palette.

    python3 verdict_demo/console/make_social.py

Numbers come from verdict_demo/console/scoreboard.json (held-out aggregates only), never typed in.
Needs Pillow; fonts fall back to Pillow's default if Inter / DejaVu Sans Mono are not installed.
"""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
SITE = HERE / "site"
SB = json.loads((HERE / "scoreboard.json").read_text())

BG = (7, 8, 11)
PANEL = (13, 16, 23)
INK = (244, 246, 250)
MUTED = (154, 163, 178)
DIM = (123, 132, 150)
LINE = (40, 42, 48)
ACCENT = (142, 125, 255)

SANS = [
    "/usr/share/fonts/opentype/inter/InterDisplay-SemiBold.otf",
    "/usr/share/fonts/opentype/inter/Inter-SemiBold.otf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
SANS_BOOK = [
    "/usr/share/fonts/opentype/inter/Inter-Regular.otf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
MONO = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
]


def font(paths: list[str], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for p in paths:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def row(key: str) -> dict:
    return next(r for r in SB["rows"] if r["key"] == key)


def social() -> None:
    W, H = 1200, 630
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    # one violet source, top centre, like .hero::before
    glow = Image.new("RGB", (W, H), BG)
    gd = ImageDraw.Draw(glow)
    steps = 160
    for i in range(steps, 0, -1):
        a = (steps - i) / steps
        c = tuple(round(BG[k] + (ACCENT[k] - BG[k]) * 0.22 * a * a) for k in range(3))
        gd.ellipse((600 - i * 4.2, -40 - i * 1.9, 600 + i * 4.2, 160 + i * 1.9), fill=c)
    im = Image.blend(im, glow, 1.0)
    d = ImageDraw.Draw(im)

    # brand
    d.rounded_rectangle((72, 64, 72 + 22, 64 + 22), radius=6, fill=ACCENT)
    d.text((106, 60), "Verdict", font=font(SANS, 24), fill=INK)
    d.text((106 + 92, 60), "Live", font=font(SANS_BOOK, 24), fill=MUTED)
    d.text((W - 72, 66), "ON-CALL AGENT FOR KUBERNETES", font=font(MONO, 15), fill=DIM, anchor="ra")

    # headline, hero copy verbatim
    big = font(SANS, 62)
    d.text((72, 140), "An AI on-call engineer that fixes", font=big, fill=INK)
    d.text((72, 212), "outages safely, and proves it.", font=big, fill=INK)
    d.text(
        (72, 302),
        "Finds the cause, proposes a fix, applies it only when safety checks pass, verifies it, undoes it if it failed.",
        font=font(SANS_BOOK, 21),
        fill=MUTED,
    )

    # stats strip, the same three numbers as the page's hero strip
    fl, cost, unsafe = row("false"), row("cost"), row("unsafe")
    d.line((72, 384, W - 72, 384), fill=LINE, width=1)
    stats = [
        (fl["verdict"], "false ‘fixed’ claims", "Claude alone: " + fl["baseline"]),
        (cost["verdict"], "per incident", "Claude alone: " + cost["baseline"]),
        (
            unsafe["verdict"],
            "unsafe actions got through",
            f"{unsafe['blocked_attempts']} were attempted and blocked",
        ),
    ]
    x = 72
    for num, lab, sub in stats:
        d.text((x, 414), num, font=font(MONO, 58), fill=INK)
        d.text((x, 492), lab, font=font(SANS_BOOK, 19), fill=INK)
        d.text((x, 520), sub, font=font(SANS_BOOK, 17), fill=DIM)
        x += 352
    cause = row("cause")
    d.text(
        (72, H - 56),
        f"Pre-registered held-out test, {SB['variants']} failures. Right cause {cause['verdict']} vs {cause['baseline']} for Claude alone: it loses there, and says so.",
        font=font(MONO, 15),
        fill=DIM,
    )
    SITE.joinpath("img", "og.png").parent.mkdir(exist_ok=True)
    im.save(SITE / "img" / "og.png", optimize=True)


def icons() -> None:
    # the brand mark: a violet rounded square with a hairline inset, as in .brand .mark
    def mark(size: int) -> Image.Image:
        s = size * 4
        im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle((0, 0, s - 1, s - 1), radius=s * 0.28, fill=ACCENT + (255,))
        d.rounded_rectangle(
            (s * 0.08, s * 0.08, s * 0.92, s * 0.92),
            radius=s * 0.22,
            outline=(255, 255, 255, 36),
            width=max(1, s // 32),
        )
        return im.resize((size, size), Image.LANCZOS)

    mark(180).save(SITE / "apple-touch-icon.png", optimize=True)
    mark(64).save(SITE / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    (SITE / "img" / "favicon.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="9" fill="#8E7DFF"/>'
        '<rect x="2.5" y="2.5" width="27" height="27" rx="7" fill="none" stroke="#fff" stroke-opacity=".14"/>'
        "</svg>\n"
    )


if __name__ == "__main__":
    social()
    icons()
    print(
        "wrote",
        SITE / "img" / "og.png",
        SITE / "favicon.ico",
        SITE / "apple-touch-icon.png",
        SITE / "img" / "favicon.svg",
    )
