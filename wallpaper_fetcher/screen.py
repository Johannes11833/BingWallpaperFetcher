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
    monitor = _linux_primary_monitor()
    return (monitor[2], monitor[3]) if monitor else None


def _linux_primary_monitor() -> tuple[int, int, int, int] | None:
    """(x, y, width, height) of the primary monitor."""
    # works on X11 and, through XWayland, on most Wayland desktops
    output = subprocess.run(
        ["xrandr", "--current"],
        capture_output=True,
        text=True,
        timeout=5,
    ).stdout
    outputs = re.findall(
        r"^\S+ connected (primary )?(\d+)x(\d+)\+(\d+)\+(\d+)", output, re.MULTILINE
    )
    if not outputs:
        return None
    _, width, height, x, y = ([o for o in outputs if o[0]] or outputs)[0]
    return int(x), int(y), int(width), int(height)


Insets = tuple[float, float, float, float]

# ignore implausible results, e.g. a "taskbar" covering half the screen
_MAX_INSET = 0.3


@cache
def get_work_area_insets() -> Insets | None:
    """How much of the main screen taskbars, docks and panels cover, as
    fractions of the screen size: (left, top, right, bottom).

    Auto-hiding bars count as 0. Returns None if unknown.
    """
    try:
        if sys.platform == "win32":
            insets = _windows_insets()
        elif sys.platform == "darwin":
            insets = _mac_insets()
        else:
            insets = _linux_insets()
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.debug(f"Could not detect taskbars and docks: {e}")
        insets = None

    if insets and all(0 <= i <= _MAX_INSET for i in insets):
        log.debug(
            "Screen edges covered by bars (left, top, right, bottom): "
            + ", ".join(f"{i:.1%}" for i in insets)
        )
        return insets
    log.debug("Screen edges covered by bars: unknown")
    return None


def _insets(
    screen: tuple[float, float, float, float], free: tuple[float, float, float, float]
) -> Insets:
    """Insets from a screen and its free area, both (x, y, width, height)
    with y growing downwards."""
    sx, sy, sw, sh = screen
    fx, fy, fw, fh = free
    # only the part of the free area that lies on this screen counts
    left = max(fx, sx) - sx
    top = max(fy, sy) - sy
    right = sx + sw - min(fx + fw, sx + sw)
    bottom = sy + sh - min(fy + fh, sy + sh)
    return left / sw, top / sh, right / sw, bottom / sh


def _windows_insets() -> Insets | None:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    rect = wintypes.RECT()
    SPI_GETWORKAREA = 0x0030  # work area of the primary monitor
    if not user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return None
    width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    return _insets(
        (0, 0, width, height),
        (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top),
    )


def _mac_insets() -> Insets | None:
    # the first screen is the one with the menu bar
    script = (
        'ObjC.import("AppKit");'
        "var s = $.NSScreen.screens.objectAtIndex(0), f = s.frame, v = s.visibleFrame;"
        "[f.origin.x, f.origin.y, f.size.width, f.size.height,"
        " v.origin.x, v.origin.y, v.size.width, v.size.height].join(',')"
    )
    output = subprocess.run(
        ["osascript", "-l", "JavaScript", "-e", script],
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout
    fx, fy, fw, fh, vx, vy, vw, vh = (float(v) for v in output.strip().split(","))
    # macOS counts y upwards from the bottom: flip it
    return _insets((fx, 0, fw, fh), (vx, fh - (vy - fy) - vh, vw, vh))


def _linux_insets() -> Insets | None:
    monitor = _linux_primary_monitor()
    if not monitor:
        return None
    output = subprocess.run(
        ["xprop", "-root", "_GTK_WORKAREAS_D0", "_NET_WORKAREA"],
        capture_output=True,
        text=True,
        timeout=5,
    ).stdout
    properties = {}
    for line in output.splitlines():
        name, sep, values = line.partition("=")
        if sep:
            properties[name.split("(")[0].strip()] = [
                int(n) for n in re.findall(r"\d+", values)
            ]

    # GNOME lists one free area per monitor: use the one on the primary monitor
    rects = _groups_of_four(properties.get("_GTK_WORKAREAS_D0", []))
    if rects:
        free = max(rects, key=lambda rect: _overlap(rect, monitor))
        if _overlap(free, monitor):
            return _insets(monitor, free)

    # otherwise a single free area for the whole desktop, one per virtual
    # desktop: use the first. With several monitors this can't describe bars
    # between them, but it's the best that is available.
    rects = _groups_of_four(properties.get("_NET_WORKAREA", []))
    return _insets(monitor, rects[0]) if rects else None


def _groups_of_four(numbers: list[int]) -> list[tuple[int, int, int, int]]:
    return [tuple(numbers[i : i + 4]) for i in range(0, len(numbers) - 3, 4)]


def _overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> int:
    """Overlapping area of two (x, y, width, height) rectangles."""
    width = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    height = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return max(0, width) * max(0, height)
