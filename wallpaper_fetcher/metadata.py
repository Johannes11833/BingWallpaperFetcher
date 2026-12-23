"""Store a wallpaper's title and copyright as image metadata (EXIF and XMP).

Downloaded wallpapers get this metadata written straight into the JPEG header,
so the image data itself stays byte-for-byte unchanged.
"""

import re
import struct
import unicodedata
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image

from wallpaper_fetcher.logger import log

SOFTWARE_NAME = "wallpaper-fetcher"

# Bing copyright strings look like "Boneyard Beach, South Carolina (© Frances/Adobe Stock)"
_COPYRIGHT_RE = re.compile(r"^(?P<description>.*?)\s*\((?P<credit>©[^)]*)\)\s*$")

# EXIF tag ids
_IMAGE_DESCRIPTION = 0x010E
_SOFTWARE = 0x0131
_COPYRIGHT = 0x8298
_XP_TITLE = 0x9C9B  # UTF-16, shown as "Title" in Windows Explorer
_XP_COMMENT = 0x9C9C  # UTF-16, shown as "Comments" in Windows Explorer

# JPEG markers
_SOI = b"\xff\xd8"
_APP0 = 0xE0
_APP1 = 0xE1
_SOS = 0xDA
_EOI = 0xD9
_EXIF_HEADER = b"Exif\x00\x00"
_XMP_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"


def split_copyright(copyright: str) -> tuple[str, str]:
    """Split a Bing copyright string into (description, credit)."""
    match = _COPYRIGHT_RE.match(copyright or "")
    if match:
        return match["description"], match["credit"]
    return copyright or "", ""


def build_exif(title: str, copyright: str) -> Image.Exif:
    description, credit = split_copyright(copyright)
    exif = Image.Exif()
    exif[_IMAGE_DESCRIPTION] = _to_ascii(
        f"{title} - {description}" if description else title
    )
    exif[_COPYRIGHT] = _to_ascii(credit or copyright)
    exif[_SOFTWARE] = SOFTWARE_NAME
    # Unicode variants that keep accents and the © sign
    exif[_XP_TITLE] = title.encode("utf-16-le") + b"\0\0"
    exif[_XP_COMMENT] = copyright.encode("utf-16-le") + b"\0\0"
    return exif


def build_xmp(title: str, copyright: str) -> bytes:
    description, credit = split_copyright(copyright)

    def alt(tag: str, value: str) -> str:
        return (
            f"<dc:{tag}><rdf:Alt>"
            f'<rdf:li xml:lang="x-default">{escape(value)}</rdf:li>'
            f"</rdf:Alt></dc:{tag}>"
        )

    fields = "".join(
        alt(tag, value)
        for tag, value in [
            ("title", title),
            ("description", description),
            ("rights", credit or copyright),
        ]
        if value
    )
    return (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"{fields}"
        "</rdf:Description></rdf:RDF></x:xmpmeta>"
        '<?xpacket end="w"?>'
    ).encode("utf-8")


def has_metadata(path: Path) -> bool:
    """True if the file already carries metadata written by this program."""
    try:
        with Image.open(path) as image:
            return image.getexif().get(_SOFTWARE) == SOFTWARE_NAME
    except OSError:
        return False


def ensure_metadata(path: Path, title: str, copyright: str) -> None:
    """Write title and copyright into the JPEG at ``path`` unless it already
    has them. Never raises: a failure only costs the metadata."""
    if not path or has_metadata(path):
        return
    try:
        embed_metadata(path, title, copyright)
        log.debug(f'Wrote title and copyright metadata to "{path}"')
    except (OSError, ValueError) as e:
        log.warning(f'Could not write metadata to "{path}": {e}')


def embed_metadata(path: Path, title: str, copyright: str) -> None:
    """Insert EXIF and XMP segments into a JPEG without re-encoding it.

    Existing EXIF and XMP segments are replaced; everything else, including
    the compressed image data, is copied unchanged.
    """
    data = path.read_bytes()
    if not data.startswith(_SOI):
        raise ValueError("not a JPEG file")

    new_segments = _segment(_APP1, build_exif(title, copyright).tobytes()) + _segment(
        _APP1, _XMP_HEADER + build_xmp(title, copyright)
    )

    out = bytearray(_SOI)
    inserted = False
    pos = len(_SOI)
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            raise ValueError(f"unexpected JPEG structure at byte {pos}")
        marker = data[pos + 1]
        if marker in (_SOS, _EOI):
            break
        (length,) = struct.unpack(">H", data[pos + 2 : pos + 4])
        segment = data[pos : pos + 2 + length]
        payload = segment[4:]

        # keep the JFIF header (APP0) first, put the metadata right after it
        if not inserted and marker != _APP0:
            out += new_segments
            inserted = True
        is_old_metadata = marker == _APP1 and (
            payload.startswith(_EXIF_HEADER) or payload.startswith(_XMP_HEADER)
        )
        if not is_old_metadata:
            out += segment
        pos += 2 + length

    if not inserted:
        out += new_segments
    out += data[pos:]

    # write to a temporary file first so a failure can't corrupt the wallpaper
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(out)
    tmp.replace(path)


def _segment(marker: int, payload: bytes) -> bytes:
    if len(payload) > 0xFFFF - 2:
        raise ValueError("metadata too large for a JPEG segment")
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def _to_ascii(text: str) -> str:
    """Plain EXIF text fields only allow ASCII: "Café ©" -> "Cafe (c)"."""
    text = text.replace("©", "(c)")
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
