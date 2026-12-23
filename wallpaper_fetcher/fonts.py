"""Find a system font that can display a caption's text.

Pillow's built-in font only covers basic Western European letters, so names
like "Hamnøy" or Japanese titles would show up as empty boxes. Every desktop
ships fonts with far wider coverage; this module picks one of those and falls
back to the built-in font if none is found.
"""

import os
import subprocess
import sys
from functools import cache
from pathlib import Path

from PIL import ImageFont

from wallpaper_fetcher.logger import log

FontPath = tuple[str, int]  # font file and face index (for .ttc collections)


def load_font(text: str, size: int) -> ImageFont.FreeTypeFont:
    """Return a font of the given size that can display ``text``."""
    found = find_font(_charset(text))
    if found:
        path, index = found
        try:
            return ImageFont.truetype(path, size, index=index)
        except OSError as e:
            log.debug(f'Could not load font "{path}": {e}')
    return ImageFont.load_default(size=size)


def _charset(text: str) -> str:
    # sorted unique characters, so captions with the same letters share a lookup
    return "".join(sorted(set(text) - set(" \n")))


@cache
def find_font(chars: str) -> FontPath | None:
    try:
        if sys.platform == "win32":
            found = _windows(chars)
        elif sys.platform == "darwin":
            found = _mac(chars)
        else:
            found = _linux(chars)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.debug(f"Font lookup failed: {e}")
        found = None
    log.debug(f"Caption font: {found[0] if found else 'built-in'}")
    return found


def _linux(chars: str) -> FontPath | None:
    # ask fontconfig for a sans-serif font covering all characters
    charset = " ".join(f"{ord(c):x}" for c in chars)
    output = subprocess.run(
        ["fc-match", "-f", "%{file}\t%{index}", f"sans-serif:charset={charset}"],
        capture_output=True,
        text=True,
        timeout=5,
    ).stdout
    path, _, index = output.partition("\t")
    if path and Path(path).is_file():
        return path, int(index or 0)
    return None


def _windows(chars: str) -> FontPath | None:
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if _has_hangul(chars):
        names = ["malgun.ttf"]
    elif _has_kana(chars):
        names = ["YuGothM.ttc", "meiryo.ttc", "msgothic.ttc"]
    elif _has_han(chars):
        names = ["msyh.ttc", "simsun.ttc"]
    else:
        names = ["segoeui.ttf", "arial.ttf"]
    return _first_existing(fonts / name for name in names)


def _mac(chars: str) -> FontPath | None:
    fonts = Path("/System/Library/Fonts")
    if _has_hangul(chars):
        candidates = [fonts / "AppleSDGothicNeo.ttc"]
    elif _has_kana(chars) or _has_han(chars):
        candidates = [fonts / "Hiragino Sans GB.ttc"]
    else:
        candidates = [fonts / "SFNS.ttf", fonts / "Helvetica.ttc"]
    # wide coverage, used if nothing above exists
    candidates.append(fonts / "Supplemental" / "Arial Unicode.ttf")
    return _first_existing(candidates)


def _first_existing(paths) -> FontPath | None:
    for path in paths:
        if path.is_file():
            return str(path), 0
    return None


def _has_kana(chars: str) -> bool:
    return any(0x3040 <= ord(c) <= 0x30FF for c in chars)


def _has_hangul(chars: str) -> bool:
    return any(0xAC00 <= ord(c) <= 0xD7AF or 0x1100 <= ord(c) <= 0x11FF for c in chars)


def _has_han(chars: str) -> bool:
    return any(0x4E00 <= ord(c) <= 0x9FFF or 0x3400 <= ord(c) <= 0x4DBF for c in chars)
