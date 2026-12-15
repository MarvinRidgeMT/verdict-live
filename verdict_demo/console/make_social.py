"""Draw the site's favicon and touch icon (and, with --og-fallback, a plain social preview).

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

BG = (9, 12, 16)
PANEL = (17, 23, 30)
INK = (243, 246, 250)
MUTED = (173, 185, 200)
DIM = (135, 148, 165)
LINE = (40, 42, 48)
ACCENT = (121, 184, 255)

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
    # the v10 mark: a signal line that branches and folds into a V (geometry from site/img/favicon.svg,
    # which is the source of truth and is not rewritten here)
    def mark(size: int, pad: bool) -> Image.Image:
        s = size * 4
        im = Image.new("RGBA", (s, s), BG + (255,) if pad else (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        if not pad:
            d.rounded_rectangle((0, 0, s - 1, s - 1), radius=s * 0.22, fill=BG + (255,))
        k = s / 32  # the svg draws a 24-unit mark inside a 32-unit square, offset by 4
        w = max(2, round(2.4 * k))

        def pt(x: float, y: float) -> tuple[float, float]:
            return ((x + 4) * k, (y + 4) * k)

        def stroke(points: list[tuple[float, float]]) -> None:
            pts = [pt(x, y) for x, y in points]
            d.line(pts, fill=ACCENT + (255,), width=w, joint="curve")
            for x, y in (pts[0], pts[-1]):
                d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=ACCENT + (255,))

        stroke([(3.2, 7), (8, 7), (12.4, 17.6), (18.2, 4.6)])
        stroke([(15.2, 11.6), (19.8, 11.6)])
        for x, y in ((3.2, 7), (20.6, 11.6)):
            cx, cy = pt(x, y)
            r = 1.7 * k
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=ACCENT + (255,))
        return im.resize((size, size), Image.LANCZOS)

    mark(180, True).save(SITE / "apple-touch-icon.png", optimize=True)
    mark(64, False).save(SITE / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])


if __name__ == "__main__":
    import sys

    icons()
    written = [SITE / "favicon.ico", SITE / "apple-touch-icon.png"]
    if "--og-fallback" in sys.argv:
        # img/og.png is normally a 1200x630 browser capture of the first screen (see DESIGN.md);
        # this draws a plain fallback from scoreboard.json when no browser is available.
        social()
        written.append(SITE / "img" / "og.png")
    print("wrote", *written)
