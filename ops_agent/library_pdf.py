"""
PDF pages for the offline library (#537), drawn by poppler's own tools: `pdfinfo` to count and measure the pages and
`pdftoppm` to draw one. Each is run with a list of arguments and never through a shell, with a time limit, and the
picture comes back through a pipe, so nothing is written to disk. Neither tool runs a PDF's scripts or follows its
links.
"""
import math
import os
import re
import shutil
import subprocess
from typing import NamedTuple

from .library import BookError, title_of

PACKAGE = "poppler-utils"
MISSING = f"PDF pages need the package {PACKAGE}. Add \"Offline library\" in Settings > Features."
TIMEOUT = 40
MAX_PIXELS = 12_000_000                 # about 48 MB once drawn, whatever size the PDF says its page is
MAX_SIDE = 8000
ZOOMS = (1.0, 1.25, 1.5, 2.0, 2.5, 3.0, 4.0)


class PageSize(NamedTuple):
    width: float
    height: float


def available(which=shutil.which):
    return bool(which("pdftoppm") and which("pdfinfo"))


def step_zoom(zoom, up):
    """The next zoom in or out, stopping at the ends."""
    if up:
        return next((z for z in ZOOMS if z > zoom + 0.01), ZOOMS[-1])
    return next((z for z in reversed(ZOOMS) if z < zoom - 0.01), ZOOMS[0])


def pixel_size(page, width, zoom):
    """(width, height) in pixels for a page drawn `width` wide at zoom 1, held under the limits. A page may state
    any size at all, so the limits are what keep a hostile one from filling the memory."""
    w = max(1.0, width * zoom)
    h = w * page.height / page.width
    shrink = min(1.0, MAX_SIDE / w, MAX_SIDE / h, math.sqrt(MAX_PIXELS / (w * h)))
    return max(1, round(w * shrink)), max(1, round(h * shrink))


def parse_info(text, page):
    """(number of pages, size of `page` as it is shown) from what pdfinfo printed."""
    count = re.search(r"(?m)^Pages:\s+(\d+)\s*$", text)
    if not count or not int(count.group(1)):
        raise BookError("This PDF has no pages that can be read.")
    size = re.search(rf"(?m)^Page\s+{page}\s+size:\s+([\d.]+) x ([\d.]+) pts", text)
    turned = re.search(rf"(?m)^Page\s+{page}\s+rot:\s+(\d+)", text)
    try:
        w, h = (float(size.group(1)), float(size.group(2))) if size else (595.0, 842.0)
    except ValueError:
        w, h = 595.0, 842.0
    if not (0 < w < 1e6 and 0 < h < 1e6):
        w, h = 595.0, 842.0
    if turned and int(turned.group(1)) % 180:
        w, h = h, w
    return int(count.group(1)), PageSize(w, h)


def info_argv(path, page):
    return ["pdfinfo", "-f", str(page), "-l", str(page), path]


def draw_argv(path, page, size):
    # With no name to write to, pdftoppm sends its one page to standard output.
    return ["pdftoppm", "-png", "-singlefile", "-f", str(page), "-l", str(page),
            "-scale-to-x", str(size[0]), "-scale-to-y", str(size[1]), path]


class PdfBook:
    form = "pages"
    contents = ()

    def __init__(self, path, run=subprocess.run, found=available):
        if not found():
            raise BookError(MISSING)
        self.path = os.path.abspath(path)                   # starts with '/', so it can never be read as an option
        self.title = title_of(path)
        self.run = run
        self.count, _ = self.measure(1)

    def __len__(self):
        return self.count

    def _call(self, argv):
        try:
            done = self.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=TIMEOUT, env=dict(os.environ, LC_ALL="C"))
        except subprocess.TimeoutExpired as exc:
            raise BookError("This page took too long to draw.") from exc
        except OSError as exc:
            raise BookError(MISSING) from exc
        if done.returncode or not done.stdout:
            if b"password" in (done.stderr or b"").lower():
                raise BookError("This PDF is locked with a password.")
            raise BookError("This PDF page could not be read. The file may be damaged.")
        return done.stdout

    def measure(self, page):
        return parse_info(self._call(info_argv(self.path, page)).decode("utf-8", "replace"), page)

    def draw(self, index, width, zoom=1.0):
        """The page (counted from 0) as PNG bytes, `width` pixels wide at zoom 1."""
        page = max(0, min(self.count - 1, index)) + 1
        _, size = self.measure(page)
        return self._call(draw_argv(self.path, page, pixel_size(size, width, zoom)))

    def close(self):
        pass
