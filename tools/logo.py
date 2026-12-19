"""Draw the AIO Ops header artwork in the Ace Kit style.

Usage: python3 tools/logo.py [FOLDER] [--preview FILE.png]

Writes three lossless WebP assets to FOLDER (default ./logo/).
The optional preview shows all three on light and dark pages. Needs Pillow
and the bundled Ace Pixel font, with Press Start 2P as a fallback.
"""
import argparse
import math
import os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "fonts", "AcePixel.ttf")
FALLBACK_FONT = os.path.join(HERE, "fonts", "press-start-2p.ttf")
OUT = "logo"
NAMES = {"logo": "aio-ops-logo.webp", "full": "aio-ops-logo-full.webp", "divider": "divider.webp"}

INK, PAPER, ORANGE = "#1b1d1e", "#edece8", "#f39510"
SCALE = 2
WIDTH = 640
PAD = 32


def text_mask(text, size, face=FONT):
    """Rasterise the bundled pixel face without introducing intermediate colours."""
    try:
        font = ImageFont.truetype(face, size)
    except OSError:
        font = ImageFont.truetype(FALLBACK_FONT, round(size * 0.38))
    left, top, right, bottom = font.getbbox(text)
    mask = Image.new("1", (right - left, bottom - top))
    ImageDraw.Draw(mask).text((-left, -top), text, font=font, fill=1)
    return mask


def paint_text(image, mask, xy, colour=PAPER):
    x, y = xy
    image.paste(colour, (x, y, x + mask.width, y + mask.height), mask)


def bayer(x, y):
    """Match the nested ordered-dither threshold in the Kit card renderer."""
    def b2(a, b):
        return (a * 0.5 + b * b * 0.75) % 1

    return (b2(x // 4, y // 4) * 0.25 + b2(x // 2, y // 2)) * 0.25 + b2(x, y)


def dither_band(image, top, bottom, strength=0.4):
    """Fade paper dots into ink using the Kit's bottom-edge density ramp."""
    draw = ImageDraw.Draw(image)
    pitch = 3
    columns = image.width // pitch
    rows = (bottom - top) // pitch
    for row in range(rows):
        ramp = (row + 1) / rows
        for column in range(columns):
            density = ramp ** 1.8 * strength * (0.6 + 0.4 * math.sin(column / columns * 9 + 1))
            if bayer(column, row) < density:
                x, y = column * pitch, top + row * pitch
                draw.rectangle((x, y, x + 1, y + 1), fill=PAPER)


def signal_art(draw, x, y):
    """Four inputs join a single connection through crisp, outlined traces."""
    for offset in (0, 22, 54, 76):
        start = y + offset
        draw.rectangle((x, start, x + 8, start + 8), outline=PAPER, width=2)
        draw.line((x + 8, start + 4, x + 42, start + 4), fill=PAPER, width=2)

    draw.line((x + 42, y + 4, x + 42, y + 80), fill=PAPER, width=2)
    draw.line((x + 42, y + 42, x + 64, y + 42), fill=PAPER, width=2)

    draw.rectangle((x + 64, y + 32, x + 84, y + 52), outline=PAPER, width=2)
    draw.line((x + 84, y + 42, x + 100, y + 42), fill=PAPER, width=2)
    draw.line((x + 100, y + 36, x + 100, y + 48), fill=PAPER, width=2)


def logo(sub=False):
    height = 228 if sub else 174
    image = Image.new("RGB", (WIDTH, height), INK)
    draw = ImageDraw.Draw(image)

    title = text_mask("AIO OPS", 150)
    draw.line((PAD, 20, PAD + 30, 20), fill=ORANGE, width=2)
    paint_text(image, title, (PAD, 34))
    signal_art(draw, WIDTH - PAD - 100, 46)

    if sub:
        draw.line((PAD, 155, WIDTH - PAD, 155), fill=PAPER, width=2)
        subtitle = text_mask("UCONSOLE AIO V2", 14, FALLBACK_FONT)
        paint_text(image, subtitle, (PAD, 173))

        labels = [text_mask(name, 11, FALLBACK_FONT) for name in ("GPS", "LoRa", "SDR", "USB")]
        gap = 16
        x = WIDTH - PAD - sum(label.width for label in labels) - gap * (len(labels) - 1)
        for label in labels:
            paint_text(image, label, (x, 173 + (subtitle.height - label.height) // 2))
            x += label.width + gap

    dither_band(image, height - 30, height)
    return image.resize((WIDTH * SCALE, height * SCALE), Image.NEAREST)


def divider():
    """A fine paper rule above a narrow ordered-dither band."""
    height = 24
    image = Image.new("RGB", (WIDTH, height), INK)
    draw = ImageDraw.Draw(image)
    draw.line((PAD, 5, WIDTH - PAD, 5), fill=PAPER, width=2)
    draw.line((PAD, 5, PAD + 30, 5), fill=ORANGE, width=2)
    dither_band(image, 9, height, strength=0.4)
    return image.resize((WIDTH * SCALE, height * SCALE), Image.NEAREST)


def preview(images):
    """Show each image at its native drawing grid on light and dark pages."""
    pad = 28
    scaled = [im.resize((im.width // SCALE, im.height // SCALE), Image.NEAREST) for im in images]
    bw = max(im.width for im in scaled)
    block = sum(s.height for s in scaled) + pad * (len(scaled) + 1)
    out = Image.new("RGBA", (bw + pad * 2, block * 2), "#ffffff")
    ImageDraw.Draw(out).rectangle([0, block, out.width, out.height], fill="#0d1117")
    for i in range(2):
        y = i * block + pad
        for s in scaled:
            out.alpha_composite(s.convert("RGBA"), (pad + (bw - s.width) // 2, y))
            y += s.height + pad
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Draw the AIO Ops logo and divider.")
    ap.add_argument("folder", nargs="?", default=OUT, help="where to write the three WebP files (default: ./logo/)")
    ap.add_argument("--preview", metavar="FILE.png", help="also write all three on a light and a dark page")
    args = ap.parse_args()
    os.makedirs(args.folder, exist_ok=True)
    plain, full, rule = logo(), logo(sub=True), divider()
    for label, im in (("logo", plain), ("full", full), ("divider", rule)):
        path = os.path.join(args.folder, NAMES[label])
        im.save(path, "WEBP", lossless=True, quality=100, method=6, exact=True)
        print(NAMES[label], im.size, f"{os.path.getsize(path):,} bytes")
    if args.preview:
        preview([plain, full, rule]).save(args.preview, optimize=True)
