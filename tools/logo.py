"""The AIO Ops logo in the AceMedia Kit pixel style, on a transparent background.

Everything is drawn on a small grid and scaled up by a whole number, so every pixel stays square. A charcoal
stroke with a pale stroke outside it goes round the main shapes, so the logo reads on a light page and on a dark one.

Usage: python3 tools/logo.py [FOLDER] [--preview FILE.png]

Writes aio-ops-logo.webp (the logo), aio-ops-logo-full.webp (with the sub line) and divider.webp into FOLDER,
which defaults to docs/wiki/img/app/ in this repository. --preview also writes all three on a light page and
on a dark one. Needs only Pillow. The font is tools/fonts/press-start-2p.ttf (SIL Open Font Licence).
"""
import argparse
import os
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "fonts", "press-start-2p.ttf")
OUT = os.path.join(os.path.dirname(HERE), "docs", "wiki", "img", "app")
NAMES = {"logo": "aio-ops-logo.webp", "full": "aio-ops-logo-full.webp", "divider": "divider.webp"}
# Kit social-card charcoal, paper and Controls orange, with the shared blue
# and Crawl-inspired green and pink accents for the individual rails.
INK, PALE = "#1b1d1e", "#edece8"
SURFACE, MUTED = "#303435", "#b0a9b6"
ORANGE = ("#ffc370", "#f39510", "#b7630b")
PAPER = ("#f2f1ef", "#edece8", "#b0a9b6")
RAILS = (("GPS", ("#b9f5b1", "#78cd83", "#387a49")),
         ("LORA", ("#ffc1dc", "#ef83b5", "#a54275")),
         ("SDR", ("#b7d5ec", "#7fa6cc", "#336699")),
         ("USB", ORANGE))
CELL, PAD, SCALE = 4, 8, 4
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))

# The A is the AceMedia Host mark, taken square for square from the site's own wordmark. O and S are from the
# same wordmark; I and P are drawn to match them.
GLYPHS = {
    "A": ("....#######", "...#######.", "..###...##.", "..##....##.", "..##....##.", "..########.", "..########.",
          ".###....##.", "#.##....##.", "#.##....###"),
    "I": ("######", "######", "..##..", "..##..", "..##..", "..##..", "..##..", "..##..", "######", "######"),
    "O": (".######.", "########", "##....##", "##....##", "##....##", "##....##", "##....##", "##....##",
          "########", ".######."),
    "P": ("#######.", "########", "##....##", "##....##", "########", "#######.", "##......", "##......",
          "##......", "##......"),
    "S": (".#######", "########", "##......", "##......", "#######.", ".#######", "......##", "......##",
          "########", "#######."),
}


def glyph_mask(text, cell, gap=1):
    cols = sum(len(GLYPHS[c][0]) for c in text) + gap * (len(text) - 1)
    m = Image.new("L", (cols * cell, 10 * cell), 0)
    d = ImageDraw.Draw(m)
    x = 0
    for c in text:
        for y, row in enumerate(GLYPHS[c]):
            for i, bit in enumerate(row):
                if bit == "#":
                    d.rectangle([(x + i) * cell, y * cell, (x + i + 1) * cell - 1, (y + 1) * cell - 1], fill=255)
        x += len(GLYPHS[c][0]) + gap
    return m


def dilate(m, r):
    return m.filter(ImageFilter.MaxFilter(2 * r + 1)) if r else m


def moved(m, dx, dy):
    out = Image.new("L", m.size, 0)
    out.paste(m, (dx, dy))
    return out


def dithered(mask, tones, block=2):
    """Blend successive pigments with a 4×4 Bayer matrix on whole square cells."""
    out = Image.new("RGBA", mask.size, (0, 0, 0, 0))
    box = mask.getbbox()
    if not box:
        return out
    colours = [Image.new("RGBA", (1, 1), tone).getpixel((0, 0)) for tone in tones]
    src, dst = mask.load(), out.load()
    top, height = box[1], box[3] - box[1]
    for y in range(box[1], box[3]):
        # Leave solid highlights and shadows at the ends of the ramp.
        level = max(0, min(len(tones) - 1, ((y - top) / max(1, height - 1) - .12) / .76 * (len(tones) - 1)))
        lower = int(level)
        for x in range(box[0], box[2]):
            if src[x, y]:
                threshold = (BAYER[(y - top) // block % 4][x // block % 4] + .5) / 16
                upper = lower + (level - lower > threshold)
                dst[x, y] = colours[upper]
    return out


def on(size, layer, xy):
    """`layer` placed on an empty canvas of `size`."""
    out = Image.new(layer.mode, size, 0)
    out.paste(layer, xy)
    return out


def monitor():
    """A linework terminal with a dithered display and the fixed Ace A mark."""
    w, h = 60, 47
    im = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(im)
    d.rectangle([2, 0, 57, 37], fill=INK)
    d.rectangle([0, 2, 59, 35], fill=INK)
    d.rectangle([2, 2, 57, 35], fill=SURFACE)
    d.line([(2, 2), (57, 2)], fill=MUTED)
    d.line([(2, 3), (2, 34)], fill=MUTED)
    d.rectangle([4, 4, 55, 30], fill=PALE)
    screen = Image.new("L", (w, h), 0)
    ImageDraw.Draw(screen).rectangle([5, 5, 54, 29], fill=255)
    im.alpha_composite(dithered(screen, (INK, SURFACE, "#625b68"), block=1))
    # Recessed screen and small diagnostic traces in the Kit linework style.
    for x in (8, 48):
        d.line([(x, 9), (x, 13), (x + 3, 13)], fill="#7fa6cc")
        d.line([(x, 23), (x + 3, 23), (x + 3, 26)], fill=MUTED)
    a = glyph_mask("A", 2)
    full = on((w, h), a, ((w - a.width) // 2, 7))
    im.paste(INK, (0, 0, w, h), moved(full, 1, 1))
    im.alpha_composite(dithered(full, ORANGE, block=1))
    d.rectangle([52, 33, 54, 34], fill=RAILS[0][1][1])
    d.line([(5, 33), (15, 33)], fill=MUTED)
    d.rectangle([26, 38, 33, 43], fill=SURFACE)
    d.line([(26, 38), (26, 43)], fill=MUTED)
    d.rectangle([13, 44, 46, 46], fill=SURFACE)
    d.line([(14, 44), (45, 44)], fill=PALE)
    return im


def small(text):
    font = ImageFont.truetype(FONT, 8)
    m = Image.new("1", (int(font.getlength(text)), 8), 0)
    ImageDraw.Draw(m).text((0, 0), text, font=font, fill=1)
    return m.convert("L")


def chip(name, tones, ink=INK):
    """A stepped mechanical key with a flat face and a checkerboard lip."""
    t = small(name)
    w, h = t.width + 8, 16
    im = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(im)
    d.rectangle([1, 0, w - 2, h - 1], fill=tones[2])
    d.rectangle([0, 1, w - 1, h - 2], fill=tones[2])
    d.rectangle([1, 1, w - 2, h - 5], fill=tones[1])
    d.line([(2, 1), (w - 3, 1)], fill=tones[0])
    for y in range(h - 4, h - 1):
        for x in range(1, w - 1):
            if (x + y) % 2 == 0:
                d.point((x, y), fill=INK)
    im.paste(ink, (4, 3, 4 + t.width, 3 + t.height), t)
    return im


def compose(size, parts):
    """`parts` is [(layer, (x, y), charcoal stroke, pale stroke, shadow)]. All the pale strokes go down first, then
    all the charcoal ones, then the parts, so no stroke ever covers a neighbour."""
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    ink_all, pale_all = Image.new("L", size, 0), Image.new("L", size, 0)
    placed = []
    for layer, xy, outline, pale, shadow in parts:
        full = on(size, layer, xy)
        sil = full.getchannel("A").point(lambda v: 255 if v else 0)
        n = dilate(sil, outline)
        if shadow:
            n = ImageChops.lighter(n, moved(n, shadow, shadow))
        ink_all = ImageChops.lighter(ink_all, n)
        pale_all = ImageChops.lighter(pale_all, dilate(n, pale))
        placed.append(full)
    canvas.paste(Image.new("RGBA", size, PALE), (0, 0), pale_all)
    canvas.paste(Image.new("RGBA", size, INK), (0, 0), ink_all)
    for full in placed:
        canvas.alpha_composite(full)
    return canvas


def logo(sub=False):
    aio, ops = glyph_mask("AIO", CELL, gap=3), glyph_mask("OPS", CELL, gap=3)
    mon = monitor()
    gap, space = 12, 4 * CELL
    w = PAD + mon.width + gap + aio.width + space + ops.width + PAD
    h = PAD + mon.height + PAD
    tx, ty = PAD + mon.width + gap, PAD + 1
    parts = [(mon, (PAD, PAD), 1, 1, 0),
             (dithered(aio, ORANGE), (tx, ty), 2, 1, 2),
             (dithered(ops, PAPER, block=1), (tx + aio.width + space, ty), 2, 1, 2)]
    if sub:
        y = h - 1
        h = y + 16 + PAD
        parts.append((chip("UCONSOLE AIO V2", (MUTED, SURFACE, INK), ink=PALE), (PAD, y), 1, 1, 0))
        chips = [chip(name, tones) for name, tones in RAILS]
        x = w - PAD - sum(c.width for c in chips) - 7 * (len(chips) - 1)
        for c in chips:
            parts.append((c, (x, y), 1, 1, 0))
            x += c.width + 7
    img = compose((w, h), parts)
    return img.resize((w * SCALE, h * SCALE), Image.NEAREST)


def divider():
    """A terminal rule with four coloured contact pads and a Bayer fade."""
    w, h = 320, 16
    img = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(img)
    # The thin double line dissolves into individual square pixels at each end.
    for x in range(4, w - 4):
        edge = min(x - 4, w - 5 - x)
        density = min(1, edge / 82)
        for y in range(4):
            if BAYER[y][x % 4] < density * 16:
                d.point((x, 6 + y), fill=(PALE, INK, ORANGE[1], INK)[y])
    keys = []
    x = w // 2 - 23
    for _, tones in RAILS:
        pad = Image.new("RGBA", (8, 8), tones[1])
        d = ImageDraw.Draw(pad)
        d.line([(0, 0), (7, 0)], fill=tones[0])
        for y in range(5, 8):
            for col in range(8):
                if (col + y) % 2 == 0:
                    d.point((col, y), fill=tones[2])
        keys.append((pad, (x, 4), 1, 1, 0))
        x += 12
    img.alpha_composite(compose((w, h), keys))
    return img.resize((w * SCALE, h * SCALE), Image.NEAREST)


def preview(images):
    """Show each image at three times its drawing grid on light and dark pages."""
    pad = 28
    scaled = [im.resize((im.width // SCALE * 3, im.height // SCALE * 3), Image.NEAREST) for im in images]
    bw = max(im.width for im in scaled)
    block = sum(s.height for s in scaled) + pad * (len(scaled) + 1)
    out = Image.new("RGBA", (bw + pad * 2, block * 2), "#ffffff")
    ImageDraw.Draw(out).rectangle([0, block, out.width, out.height], fill="#0d1117")
    for i in range(2):
        y = i * block + pad
        for s in scaled:
            out.alpha_composite(s, (pad + (bw - s.width) // 2, y))
            y += s.height + pad
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Draw the AIO Ops logo and divider.")
    ap.add_argument("folder", nargs="?", default=OUT, help="where to write the three WebP files (default: docs/wiki/img/app/)")
    ap.add_argument("--preview", metavar="FILE.png", help="also write all three on a light and a dark page")
    args = ap.parse_args()
    os.makedirs(args.folder, exist_ok=True)
    plain, full, rule = logo(), logo(sub=True), divider()
    for label, im in (("logo", plain), ("full", full), ("divider", rule)):
        im.save(os.path.join(args.folder, NAMES[label]), "WEBP", lossless=True, quality=100, method=6, exact=True)
    if args.preview:
        preview([plain, full, rule]).save(args.preview, optimize=True)
    for label, im in (("logo", plain), ("full", full), ("divider", rule)):
        alpha = im.getchannel("A")
        clear = sum(1 for v in alpha.getdata() if v == 0) * 100 // (im.width * im.height)
        print(NAMES[label], im.size, im.mode, f"{clear}% of it is see-through; corner alpha {alpha.getpixel((0, 0))}")
