"""Show a wallpaper's title and copyright as a caption on the desktop.

The caption is drawn onto a fresh copy of the photo each time the wallpaper is
set, so the photos in the wallpaper folder never get a caption. The copy is
written to ``.captioned/`` in that folder, alternating between two file names:
some desktops (GNOME, macOS) don't reload the wallpaper if its path stays the
same. Each copy gets a small caption with the title, location and © credit,
one per line, in the bottom-right corner of the part of the image that is
visible on the main screen and not covered by a taskbar or dock, plus the
same metadata as the original.
"""

import json
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from wallpaper_fetcher.fonts import load_font
from wallpaper_fetcher.logger import log
from wallpaper_fetcher.metadata import build_exif, build_xmp, split_copyright
from wallpaper_fetcher.screen import Insets, get_screen_size, get_work_area_insets
from wallpaper_fetcher.wallpaper import get_json_path

CAPTION_FOLDER = ".captioned"
POSITIONS = ("bottom-right", "bottom-left", "top-right", "top-left")
DEFAULT_POSITION = "bottom-right"
# two-letter short forms: br, bl, tr, tl
POSITION_ALIASES = {
    "".join(part[0] for part in position.split("-")): position for position in POSITIONS
}
_OUTPUT_NAMES = ("wallpaper-a.jpg", "wallpaper-b.jpg")

# RGBA text colors on the caption background, brightest = most important
_TITLE_COLOR = (255, 255, 255, 240)
_LOCATION_COLOR = (255, 255, 255, 200)
_CREDIT_COLOR = (255, 255, 255, 140)
# font sizes relative to the location line
_TITLE_SCALE = 1.3
_CREDIT_SCALE = 0.85
# longest line, relative to the screen's shorter side; longer text gets "…"
_MAX_LINE_WIDTH = 0.32
# a long location wraps onto this many lines before it gets "…"
_LOCATION_MAX_LINES = 2

# Without a known screen size, keep the caption visible on any screen shape
# from 4:3 up to 21:9 ultrawide.
_FALLBACK_ASPECTS = (4 / 3, 21 / 9)


def visible_area(
    size: tuple[int, int], screen: tuple[int, int] | None
) -> tuple[float, float, float, float]:
    """Part of the image (left, top, right, bottom) that stays visible when it
    is scaled to fill the screen and centered, as desktops do by default."""
    width, height = size
    aspects = [screen[0] / screen[1]] if screen else _FALLBACK_ASPECTS
    left, top, right, bottom = 0.0, 0.0, float(width), float(height)
    for aspect in aspects:
        if width / height > aspect:
            # screen is narrower than the image: the sides get cropped
            crop = (width - height * aspect) / 2
            left, right = max(left, crop), min(right, width - crop)
        else:
            # screen is wider than the image: top and bottom get cropped
            crop = (height - width / aspect) / 2
            top, bottom = max(top, crop), min(bottom, height - crop)
    return left, top, right, bottom


def free_area(size: tuple[int, int]) -> tuple[float, float, float, float]:
    """Part of the image that is visible on the main screen and not covered
    by taskbars, docks or panels (as far as they can be detected)."""
    screen = get_screen_size()
    area = visible_area(size, screen)
    insets = get_work_area_insets() if screen else None
    return shrink(area, insets) if insets else area


def shrink(
    area: tuple[float, float, float, float], insets: Insets
) -> tuple[float, float, float, float]:
    """Cut the given fractions (left, top, right, bottom) off an area."""
    left, top, right, bottom = area
    width, height = right - left, bottom - top
    return (
        left + width * insets[0],
        top + height * insets[1],
        right - width * insets[2],
        bottom - height * insets[3],
    )


def make_captioned(
    path: Path,
    title: str | None = None,
    copyright: str | None = None,
    position: str = DEFAULT_POSITION,
) -> Path:
    """Draw the caption onto a copy of ``path`` and return the copy's path.

    If title and copyright are not given, they are read from the wallpaper's
    saved metadata. Falls back to the original path if anything goes wrong.
    """
    if title is None or copyright is None:
        json_path = get_json_path(path)
        if not json_path or not json_path.is_file():
            log.warning(f'No metadata found for "{path}", using it without caption.')
            return path
        raw = json.loads(json_path.read_text())
        title = raw.get("title", "")
        copyright = raw.get("copyright", "")

    out = _next_output_path(path.parent / CAPTION_FOLDER)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(path) as image:
            icc_profile = image.info.get("icc_profile")
            captioned = draw_caption(
                image.convert("RGB"),
                title,
                copyright,
                area=free_area(image.size),
                position=position,
            )
        captioned.save(
            out,
            "JPEG",
            quality=95,
            icc_profile=icc_profile,
            exif=build_exif(title, copyright),
            xmp=build_xmp(title, copyright),
        )
    except OSError as e:
        log.error(f'Failed to add a caption to "{path}": {e}')
        return path

    log.debug(f'Saved captioned wallpaper to "{out}"')
    return out


def _next_output_path(folder: Path) -> Path:
    """Alternate between two file names, overwriting the older one, so the
    wallpaper's path changes on every update."""
    paths = [folder / name for name in _OUTPUT_NAMES]
    existing = [p for p in paths if p.is_file()]
    if len(existing) < len(paths):
        return next(p for p in paths if p not in existing)
    return min(existing, key=lambda p: p.stat().st_mtime_ns)


def draw_caption(
    image: Image.Image,
    title: str,
    copyright: str,
    area: tuple[float, float, float, float] | None = None,
    position: str = DEFAULT_POSITION,
) -> Image.Image:
    """Draw a small caption in a corner of ``area`` (left, top, right,
    bottom), by default the whole image. ``position`` is one of POSITIONS;
    the text is aligned to the side of that corner. Bottom-right:

                  **Title**
                Location
                © Credit

    The title is bold and larger, the credit smaller and dimmest. A long
    location wraps onto a second line; anything still too long ends in "…". The box
    behind the text is frosted glass: the photo is blurred and darkened
    there, so the text stays readable on busy photos. Empty lines are left
    out.
    """
    area_left, area_top, area_right, area_bottom = area or (0, 0, *image.size)
    width, height = area_right - area_left, area_bottom - area_top
    # scale with the shorter side so portrait resolutions look the same
    unit = min(width, height)

    location, credit = split_copyright(copyright)
    # text, font scale, bold, color, max lines (the location may wrap)
    specs = [
        spec
        for spec in [
            (title, _TITLE_SCALE, True, _TITLE_COLOR, 1),
            (location, 1.0, False, _LOCATION_COLOR, _LOCATION_MAX_LINES),
            (credit, _CREDIT_SCALE, False, _CREDIT_COLOR, 1),
        ]
        if spec[0]
    ]
    if not specs:
        return image

    # system fonts that have every character, "…" included for shortened lines
    all_text = "".join(text for text, *_ in specs) + "…"
    base_size = unit * 0.0115
    padding_x = round(unit * 0.011)
    padding_y = round(unit * 0.007)
    line_gap = round(unit * 0.002)
    # same distance to the right and bottom edge of the screen
    margin = round(unit * 0.015)
    max_text_width = min(width - 2 * margin - 2 * padding_x, unit * _MAX_LINE_WIDTH)

    lines = []
    for text, scale, bold, fill, max_lines in specs:
        font = load_font(all_text, size=max(10, round(base_size * scale)), bold=bold)
        for part in _wrap(text, font, max_text_width, max_lines):
            lines.append((part, font, fill))
    line_heights = [sum(font.getmetrics()) for _, font, _ in lines]
    text_width = max(font.getlength(text) for text, font, _ in lines)

    box_width = text_width + 2 * padding_x
    box_height = sum(line_heights) + (len(lines) - 1) * line_gap + 2 * padding_y
    vertical, horizontal = position.split("-")
    if horizontal == "right":
        right = area_right - margin
        left = right - box_width
    else:
        left = area_left + margin
        right = left + box_width
    if vertical == "bottom":
        bottom = area_bottom - margin
        top = bottom - box_height
    else:
        top = area_top + margin
        bottom = top + box_height
    box = tuple(round(v) for v in (left, top, right, bottom))
    # fully round ends for a single line, softer corners for more
    radius = round(
        (bottom - top) / 2 if len(lines) == 1 else line_heights[-1] * 0.6
    )

    # frosted glass: blur only the area of the box (plus a margin, so the blur
    # doesn't pull in the box's own edges), then darken it slightly
    result = image.convert("RGBA")
    blur = unit * 0.012
    pad = round(blur * 3)
    region = (
        max(0, box[0] - pad),
        max(0, box[1] - pad),
        min(image.width, box[2] + pad),
        min(image.height, box[3] + pad),
    )
    blurred = result.crop(region).filter(ImageFilter.GaussianBlur(blur))
    mask = Image.new("L", blurred.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (box[0] - region[0], box[1] - region[1], box[2] - region[0], box[3] - region[1]),
        radius=radius,
        fill=255,
    )
    result.paste(blurred, region[:2], mask)

    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.rounded_rectangle(box, radius=radius, fill=(0, 0, 0, 90))
    y = top + padding_y
    for (text, font, fill), line_height in zip(lines, line_heights):
        if horizontal == "right":
            draw.text((right - padding_x, y), text, font=font, fill=fill, anchor="ra")
        else:
            draw.text((left + padding_x, y), text, font=font, fill=fill, anchor="la")
        y += line_height + line_gap

    return Image.alpha_composite(result, overlay).convert("RGB")


def _wrap(
    text: str, font: ImageFont.FreeTypeFont, max_width: float, max_lines: int
) -> list[str]:
    """Break text into at most max_lines lines that fit into max_width,
    between words where possible. The last line gets an ellipsis if text is
    left over."""
    # text without spaces (e.g. Japanese) can break between any characters
    tokens = re.findall(r"\S+\s*", text) if " " in text else list(text)
    lines = []
    while tokens and len(lines) < max_lines - 1:
        line = ""
        while tokens and font.getlength((line + tokens[0]).rstrip()) <= max_width:
            line += tokens.pop(0)
        if not line:
            # a single word that is too long by itself: let _fit shorten it
            break
        lines.append(line.rstrip())
    rest = "".join(tokens).strip()
    if rest:
        lines.append(_fit(rest, font, max_width))
    return lines


def _fit(text: str, font: ImageFont.FreeTypeFont, max_width: float) -> str:
    """Shorten text with an ellipsis until it fits into max_width."""
    if font.getlength(text) <= max_width:
        return text
    while text and font.getlength(text + "…") > max_width:
        text = text[:-1]
    return text.rstrip() + "…"
