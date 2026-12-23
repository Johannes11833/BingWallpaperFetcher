"""Show a wallpaper's title and copyright as a caption on the desktop.

The caption is drawn onto a fresh copy of the photo each time the wallpaper is
set, so the photos in the wallpaper folder never get a caption. The copy is
written to ``.captioned/`` in that folder, alternating between two file names:
some desktops (GNOME, macOS) don't reload the wallpaper if its path stays the
same. Each copy gets a small caption with the title, location and © credit,
one per line, in the bottom-right corner of the part of the image that is
visible on the main screen, plus the same metadata as the original.
"""

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from wallpaper_fetcher.fonts import load_font
from wallpaper_fetcher.logger import log
from wallpaper_fetcher.metadata import build_exif, build_xmp, split_copyright
from wallpaper_fetcher.screen import get_screen_size
from wallpaper_fetcher.wallpaper import get_json_path

CAPTION_FOLDER = ".captioned"
_OUTPUT_NAMES = ("wallpaper-a.jpg", "wallpaper-b.jpg")

# RGBA text colors on the dark caption background, brightest = most important
_TITLE_COLOR = (255, 255, 255, 235)
_LOCATION_COLOR = (255, 255, 255, 195)
_CREDIT_COLOR = (255, 255, 255, 140)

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


def make_captioned(
    path: Path,
    title: str | None = None,
    copyright: str | None = None,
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
                area=visible_area(image.size, get_screen_size()),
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
) -> Image.Image:
    """Draw a small caption in the bottom-right corner of ``area``
    (left, top, right, bottom), by default the whole image:

                   Title
                Location
                © Credit

    Each line is a bit dimmer than the one above it, as it's less important.
    Empty lines are left out.
    """
    area_left, area_top, area_right, area_bottom = area or (0, 0, *image.size)
    width, height = area_right - area_left, area_bottom - area_top
    # scale with the shorter side so portrait resolutions look the same
    unit = min(width, height)

    location, credit = split_copyright(copyright)
    lines = [
        (text, fill)
        for text, fill in [
            (title, _TITLE_COLOR),
            (location, _LOCATION_COLOR),
            (credit, _CREDIT_COLOR),
        ]
        if text
    ]
    if not lines:
        return image

    # a system font that has every character, "…" included for shortened lines
    font = load_font(
        "".join(text for text, _ in lines) + "…", size=max(10, round(unit * 0.0115))
    )
    padding_x = round(unit * 0.011)
    padding_y = round(unit * 0.006)
    line_gap = round(unit * 0.002)
    # same distance to the right and bottom edge of the screen
    margin = round(unit * 0.015)

    max_text_width = width - 2 * margin - 2 * padding_x
    lines = [(_fit(text, font, max_text_width), fill) for text, fill in lines]
    line_height = sum(font.getmetrics())
    text_width = max(font.getlength(text) for text, _ in lines)

    right = area_right - margin
    bottom = area_bottom - margin
    left = right - text_width - 2 * padding_x
    top = bottom - len(lines) * line_height - (len(lines) - 1) * line_gap - 2 * padding_y
    # fully round ends for a single line, softer corners for more
    radius = (bottom - top) / 2 if len(lines) == 1 else line_height * 0.6

    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    draw.rounded_rectangle(
        (left, top, right, bottom), radius=radius, fill=(0, 0, 0, 105)
    )
    y = top + padding_y
    for text, fill in lines:
        draw.text((right - padding_x, y), text, font=font, fill=fill, anchor="ra")
        y += line_height + line_gap

    return Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")


def _fit(text: str, font: ImageFont.FreeTypeFont, max_width: float) -> str:
    """Shorten text with an ellipsis until it fits into max_width."""
    if font.getlength(text) <= max_width:
        return text
    while text and font.getlength(text + "…") > max_width:
        text = text[:-1]
    return text.rstrip() + "…"
