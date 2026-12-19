"""Draw the AIO Ops header artwork in the AceMedia pixel style.

Usage: python3 tools/logo.py [FOLDER] [--preview FILE.png]

Writes three lossless WebP assets to FOLDER (default docs/wiki/img/app/).
The optional preview shows all three on light and dark pages. Needs Pillow
and the bundled Ace Pixel font, with Press Start 2P as a fallback.
"""
import argparse
import os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "fonts", "AcePixel.ttf")
FALLBACK_FONT = os.path.join(HERE, "fonts", "press-start-2p.ttf")
OUT = os.path.join(os.path.dirname(HERE), "docs", "wiki", "img", "app")
NAMES = {"logo": "aio-ops-logo.webp", "full": "aio-ops-logo-full.webp", "divider": "divider.webp"}

# Controls' plum ground, neutral keyway and orange, with the four rail accents.
INK, SEAT, FRAME = "#090909", "#1c1a20", "#313131"
SURFACE, DITHER = "#24212a", "#2a252e"
RIM_TOP, RIM_SIDE, RIM_BOTTOM = "#585858", "#717171", "#9e9e9e"
PALE, MUTED = "#f0ebf1", "#b0a9b6"
ORANGE = ("#ffc370", "#f39510", "#b7630b")
RAILS = (("GPS", ("#b9f5b1", "#78cd83", "#387a49")),
         ("LoRa", ("#ffc1dc", "#ef83b5", "#a54275")),
         ("SDR", ("#b7d5ec", "#7fa6cc", "#336699")),
         ("USB", ORANGE))
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))
SCALE, PAD = 2, 22


def text_mask(text, multiple=1):
    """Rasterise at the font's native grid, then keep the pixels binary."""
    try:
        font = ImageFont.truetype(FONT, 50 * multiple)
        factor = 1
    except OSError:
        font = ImageFont.truetype(FALLBACK_FONT, 8)
        factor = 4 * multiple
    left, top, right, bottom = font.getbbox(text)
    mask = Image.new("1", (right - left, bottom - top))
    ImageDraw.Draw(mask).text((-left, -top), text, font=font, fill=1)
    mask = mask.convert("L")
    if factor != 1:
        mask = mask.resize((mask.width * factor, mask.height * factor), Image.NEAREST)
    return mask


def paint_text(image, mask, xy, colour):
    x, y = xy
    image.paste(colour, (x, y, x + mask.width, y + mask.height), mask)


def stepped_mask(size, inset, unit):
    """Controls' three-step square-pixel corner profile."""
    w, h = size
    mask = Image.new("L", size)
    draw = ImageDraw.Draw(mask)
    for row in range(inset, h - inset):
        edge = min(row - inset, h - inset - 1 - row)
        step = (3 if edge < unit else 2 if edge < 2 * unit
                else 1 if edge < 4 * unit else 0) * unit
        draw.line((inset + step, row, w - inset - step - 1, row), fill=255)
    return mask


def divot(size, unit=2):
    """A fixed outer ring surrounding an inset, ordered-dither socket."""
    w, h = size
    im = Image.new("RGBA", size)
    # The two-tone outline remains visible against both wiki page colours.
    outer = stepped_mask(size, unit, unit)
    im.paste(RIM_BOTTOM, (0, 0, w, h), outer)
    im.paste(INK, (0, 0, w, h), stepped_mask(size, 2 * unit, unit))

    # Dark upper wall and light-reflecting lower wall of the stationary rim.
    rim = stepped_mask(size, 3 * unit, unit)
    bevel = Image.new("RGBA", size, RIM_SIDE)
    draw = ImageDraw.Draw(bevel)
    draw.rectangle((0, 0, w - 1, 7 * unit - 1), fill=RIM_TOP)
    draw.rectangle((0, h - 7 * unit, w - 1, h - 1), fill=RIM_BOTTOM)
    im.paste(bevel, (0, 0), rim)
    im.paste(FRAME, (0, 0, w, h), stepped_mask(size, 5 * unit, unit))
    im.paste(INK, (0, 0, w, h), stepped_mask(size, 6 * unit, unit))

    # Recessed floor: a dark Bayer ramp at the back, a checker of plum greys
    # through the middle and a reflected catchlight along the front edge.
    floor = Image.new("RGBA", size, SURFACE)
    draw = ImageDraw.Draw(floor)
    for y in range(0, h, unit):
        edge = min(y, h - y - 1)
        for x in range(0, w, unit):
            threshold = BAYER[(y // unit) % 4][(x // unit) % 4]
            if y < 14 * unit:
                density = max(0, 16 - (y // unit - 7) * 3)
                colour = SEAT if threshold < density else SURFACE
            elif edge < 11 * unit:
                colour = DITHER if threshold < 8 else SURFACE
            else:
                colour = DITHER if threshold < 4 else SURFACE
            draw.rectangle((x, y, x + unit - 1, y + unit - 1), fill=colour)
    im.paste(floor, (0, 0), stepped_mask(size, 7 * unit, unit))
    return im


def terminal():
    """A small pixel terminal carrying the Ace A letterform."""
    im = Image.new("RGBA", (112, 112))
    draw = ImageDraw.Draw(im)
    draw.rectangle((4, 0, 107, 91), fill=INK)
    draw.rectangle((0, 4, 111, 87), fill=INK)
    draw.rectangle((4, 4, 107, 87), fill=FRAME)
    draw.line((4, 4, 107, 4), fill=MUTED, width=2)
    draw.line((4, 4, 4, 87), fill=MUTED, width=2)
    draw.rectangle((8, 8, 103, 75), fill=SEAT)
    draw.rectangle((10, 10, 101, 73), fill=SURFACE)
    for y in range(10, 74, 2):
        for x in range(10, 102, 2):
            if (x // 2 + y // 2) % 2 == 0:
                draw.rectangle((x, y, x + 1, y + 1), fill=DITHER)
    mark = text_mask("A")
    paint_text(im, mark, ((112 - mark.width) // 2, (84 - mark.height) // 2), ORANGE[1])
    for x, direction in ((18, 1), (94, -1)):
        draw.line((x, 21, x, 30, x + direction * 8, 30), fill=RAILS[2][1][1], width=2)
        draw.line((x, 52, x, 60, x + direction * 8, 60), fill=MUTED, width=2)
    draw.rectangle((90, 80, 97, 83), fill=RAILS[0][1][1])
    draw.rectangle((12, 80, 30, 81), fill=MUTED)
    draw.rectangle((47, 92, 64, 103), fill=FRAME)
    draw.rectangle((24, 104, 87, 111), fill=FRAME)
    draw.line((24, 104, 87, 104), fill=MUTED, width=2)
    return im


def chip(label, tones):
    """A rail key sitting above a checkerboard depth strip."""
    mask = text_mask(label)
    w, h = mask.width + 24, 56
    im = Image.new("RGBA", (w, h))
    outer = stepped_mask(im.size, 0, 2)
    im.paste(INK, (0, 0, w, h), outer)
    face = Image.new("RGBA", im.size, tones[1])
    draw = ImageDraw.Draw(face)
    draw.rectangle((0, 0, w - 1, 5), fill=tones[0])
    draw.rectangle((0, h - 10, w - 1, h - 1), fill=tones[2])
    for y in range(h - 10, h, 2):
        for x in range(0, w, 2):
            if (x // 2 + y // 2) % 2 == 0:
                draw.rectangle((x, y, x + 1, y + 1), fill=INK)
    im.paste(face, (0, 0), stepped_mask(im.size, 2, 2))
    paint_text(im, mask, (12, (h - 6 - mask.height) // 2), INK)
    return im


def logo(sub=False):
    aio, ops = text_mask("AIO", 4), text_mask("OPS", 4)
    subtitle = text_mask("UCONSOLE AIO V2")
    chips = [chip(name, tones) for name, tones in RAILS]
    mon = terminal()
    gap, space = 18, 40
    title_width = mon.width + gap + aio.width + space + ops.width
    rail_width = sum(c.width for c in chips) + gap * (len(chips) - 1)
    w = max(title_width, subtitle.width + gap + rail_width) + PAD * 2
    title_height = max(mon.height, aio.height, ops.height)
    h = title_height + PAD * 2
    if sub:
        h += chips[0].height + 16
    im = divot((w, h))
    x = (w - title_width) // 2
    im.alpha_composite(mon, (x, PAD + (title_height - mon.height) // 2))
    x += mon.width + gap
    paint_text(im, aio, (x, PAD), ORANGE[1])
    paint_text(im, ops, (x + aio.width + space, PAD), PALE)
    if sub:
        y = PAD + title_height + 16
        draw = ImageDraw.Draw(im)
        draw.line((PAD, y - 8, w - PAD - 1, y - 8), fill=FRAME, width=2)
        paint_text(im, subtitle, (PAD, y + (chips[0].height - subtitle.height) // 2), MUTED)
        x = w - PAD - rail_width
        for key in chips:
            im.alpha_composite(key, (x, y))
            x += key.width + gap
    return im.resize((w * SCALE, h * SCALE), Image.NEAREST)


def divider():
    """A narrow recessed rail with four coloured contact pads."""
    w, h = 640, 36
    img = divot((w, h), unit=1)
    draw = ImageDraw.Draw(img)
    for x in range(18, w - 18, 2):
        density = min(16, min(x - 18, w - 19 - x) // 6)
        if BAYER[0][(x // 2) % 4] < density:
            draw.rectangle((x, 17, x + 1, 18), fill=ORANGE[2])
    x = w // 2 - 46
    for _, tones in RAILS:
        draw.rectangle((x, 10, x + 19, 25), fill=INK)
        draw.rectangle((x + 2, 12, x + 17, 23), fill=tones[1])
        draw.line((x + 2, 12, x + 17, 12), fill=tones[0], width=2)
        for col in range(x + 2, x + 18, 2):
            if ((col - x) // 2) % 2 == 1:
                draw.rectangle((col, 22, col + 1, 23), fill=tones[2])
        x += 24
    return img.resize((w * SCALE, h * SCALE), Image.NEAREST)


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
        path = os.path.join(args.folder, NAMES[label])
        im.save(path, "WEBP", lossless=True, quality=100, method=6, exact=True)
        print(NAMES[label], im.size, f"{os.path.getsize(path):,} bytes")
    if args.preview:
        preview([plain, full, rule]).save(args.preview, optimize=True)
