"""QR codes for the phone remote: print one in the terminal, or save one as an SVG file.

Uses the pure-Python package `segno` (MIT, no dependencies, in requirements-core.txt). If it is not
importable every function raises QrUnavailable, so callers can fall back to printing the URL.

    terminal(text) -> str     compact code made of Unicode half blocks, ready to print
    svg(text, scale=8) -> str standalone SVG document (dark modules #15171c on white, quiet zone 4)
    save_svg(text, path) -> Path

Terminal rendering: two module rows per text line. LIGHT modules, and the quiet zone around the code,
are drawn as full/half blocks (foreground colour) and DARK modules as spaces (background colour).
On a dark terminal the foreground is light, so this is a normal QR code; on a light terminal it is an
inverted one (light modules on a dark field with a dark margin), which current phone cameras read as
well. A block-drawn margin is part of the picture, so it survives any terminal theme.
"""
from __future__ import annotations

import io
from pathlib import Path

DARK = "#15171c"
LIGHT = "#ffffff"
QUIET_ZONE = 4
ERROR_LEVEL = "m"            # enough redundancy for a screen scan, small enough to stay compact

# (upper module light?, lower module light?) -> character
HALF_BLOCKS = {(True, True): "\u2588", (True, False): "\u2580", (False, True): "\u2584", (False, False): " "}


class QrUnavailable(RuntimeError):
    """The `segno` package is missing. Install it with: scripts/.venv/.../python -m pip install "segno>=1.6,<2"."""


def _segno():
    try:
        import segno
    except ImportError as exc:
        raise QrUnavailable("QR codes need the 'segno' package (not installed). Run 'python scripts/bootstrap.py' "
                            "or 'pip install \"segno>=1.6,<2\"'; the URL itself still works without a QR code.") from exc
    return segno


def make(text: str):
    """The segno QRCode for `text` (error level M, smallest version that fits)."""
    if not isinstance(text, str) or not text:
        raise ValueError("QR text must be a non-empty string")
    return _segno().make(text, error=ERROR_LEVEL, micro=False)


def matrix_with_border(text: str, border: int = QUIET_ZONE) -> list[list[bool]]:
    """Module grid including the quiet zone; True = dark module."""
    rows = [[bool(v) for v in row] for row in make(text).matrix]
    width = len(rows[0]) + 2 * border
    blank = [False] * width
    return [blank[:] for _ in range(border)] + [[False] * border + r + [False] * border for r in rows] \
        + [blank[:] for _ in range(border)]


def terminal(text: str) -> str:
    """Compact QR code as text (see the module docstring for the polarity)."""
    grid = matrix_with_border(text)
    if len(grid) % 2:                                   # pair up rows; the extra row is quiet zone (light)
        grid.append([False] * len(grid[0]))
    lines = []
    for top, bottom in zip(grid[0::2], grid[1::2]):
        lines.append("".join(HALF_BLOCKS[(not t, not b)] for t, b in zip(top, bottom)))
    return "\n".join(lines)


def svg(text: str, scale: int = 8) -> str:
    """Standalone SVG: dark modules #15171c on white, quiet zone of 4 modules, `scale` pixels per module."""
    if scale < 1:
        raise ValueError("scale must be at least 1")
    buf = io.BytesIO()
    make(text).save(buf, kind="svg", scale=scale, border=QUIET_ZONE, dark=DARK, light=LIGHT, xmldecl=False,
                    svgns=True, title="QR code")
    return buf.getvalue().decode("utf-8")


def save_svg(text: str, path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(svg(text), encoding="utf-8")
    return path
