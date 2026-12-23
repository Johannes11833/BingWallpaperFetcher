"""Detect the resolution of the main screen.

Only the aspect ratio really matters: desktops scale wallpapers to fill the
screen by default (GNOME "zoom", Windows "Fill", macOS "Fill Screen"), which
crops whatever doesn't fit the screen's shape.
"""

import re
import subprocess
import sys
from functools import cache

from wallpaper_fetcher.logger import log


@cache
def get_screen_size() -> tuple[int, int] | None:
    """Return (width, height) of the main screen, or None if unknown."""
    try:
        if sys.platform == "win32":
            size = _windows()
        elif sys.platform == "darwin":
            size = _mac()
        else:
            size = _linux()
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.debug(f"Could not detect the screen size: {e}")
        size = None

    if size and size[0] > 0 and size[1] > 0:
        log.debug(f"Detected screen size {size[0]}x{size[1]}")
        return size
    log.debug("Screen size unknown")
    return None


def _windows() -> tuple[int, int]:
    import ctypes

    user32 = ctypes.windll.user32
    # SM_CXSCREEN / SM_CYSCREEN: size of the primary monitor
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def _mac() -> tuple[int, int] | None:
    output = subprocess.run(
        ["system_profiler", "SPDisplaysDataType"],
        capture_output=True,
        text=True,
        timeout=15,
    ).stdout
    # one block per display; prefer the one marked as main display
    blocks = re.split(r"\n(?=\s{8}\S[^\n]*:\n)", output)
    resolutions = []
    for block in blocks:
        match = re.search(r"Resolution:\s*(\d+)\s*x\s*(\d+)", block)
        if match:
            size = (int(match[1]), int(match[2]))
            if "Main Display: Yes" in block:
                return size
            resolutions.append(size)
    return resolutions[0] if resolutions else None


def _linux() -> tuple[int, int] | None:
    # works on X11 and, through XWayland, on most Wayland desktops
    output = subprocess.run(
        ["xrandr", "--current"],
        capture_output=True,
        text=True,
        timeout=5,
    ).stdout
    outputs = re.findall(
        r"^\S+ connected (primary )?(\d+)x(\d+)\+\d+\+\d+", output, re.MULTILINE
    )
    if not outputs:
        return None
    primary = [o for o in outputs if o[0]] or outputs
    return int(primary[0][1]), int(primary[0][2])
