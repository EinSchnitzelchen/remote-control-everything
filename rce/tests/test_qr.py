"""QR helper: SVG structure, the terminal rendering decodes back to segno's matrix, graceful degradation."""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET

import pytest

from rce import qr

URL60 = "http://192.168.178.23:8765/remote?token=abcdef0123456789abcdef0123"[:60]
URL120 = "http://192.168.178.23:8765/remote?token=" + "abcdef0123456789" * 5          # 40 + 80 characters
BLOCKS = set("\u2588\u2580\u2584 ")


def _matrix(text):
    return [[bool(v) for v in row] for row in qr.make(text).matrix]


def _decode_terminal(rendered: str, border: int = qr.QUIET_ZONE):
    """Rebuild the dark-module matrix from the characters (full block / upper / lower = light, space = dark)."""
    grid = []
    for line in rendered.split("\n"):
        upper = [ch in "\u2588\u2580" for ch in line]       # light?
        lower = [ch in "\u2588\u2584" for ch in line]
        grid.append([not v for v in upper])
        grid.append([not v for v in lower])
    inner = [row[border:len(row) - border] for row in grid[border:]]
    return inner


@pytest.mark.parametrize("url", [URL60, URL120, "x"], ids=["60", "120", "tiny"])
def test_svg_is_valid_xml_with_the_right_size(url):
    doc = qr.svg(url)
    root = ET.fromstring(doc)
    assert root.tag.endswith("svg")
    modules = len(_matrix(url))
    assert modules == 17 + 4 * qr.make(url).version                    # segno's chosen version fixes the side
    side = (modules + 2 * qr.QUIET_ZONE) * 8
    assert root.get("width") == str(side) and root.get("height") == str(side)
    assert "#15171c" in doc and ("#fff" in doc.lower())                 # dark modules on white


def test_svg_scale_and_save(tmp_path):
    root = ET.fromstring(qr.svg(URL60, scale=3))
    modules = len(_matrix(URL60))
    assert root.get("width") == str((modules + 8) * 3)
    out = qr.save_svg(URL60, tmp_path / "sub" / "remote.svg")
    assert out.exists() and ET.parse(out).getroot().tag.endswith("svg")
    with pytest.raises(ValueError):
        qr.svg(URL60, scale=0)


@pytest.mark.parametrize("url", [URL60, URL120], ids=["60", "120"])
def test_terminal_is_rectangular_and_uses_only_block_characters(url):
    text = qr.terminal(url)
    lines = text.split("\n")
    assert len({len(line) for line in lines}) == 1
    assert set(text) - {"\n"} <= BLOCKS
    assert len(lines) < 35
    assert len(lines[0]) == len(_matrix(url)) + 2 * qr.QUIET_ZONE


@pytest.mark.parametrize("url", [URL60, URL120], ids=["60", "120"])
def test_terminal_decodes_back_to_the_segno_matrix(url):
    rendered = qr.terminal(url)
    modules = len(_matrix(url))
    assert _decode_terminal(rendered)[:modules] == _matrix(url)


def test_terminal_margin_is_light_so_it_scans_on_any_theme():
    lines = qr.terminal(URL60).split("\n")
    assert set(lines[0]) == {"\u2588"} and set(lines[1]) == {"\u2588"}          # quiet zone rows: full blocks
    assert all(line[:qr.QUIET_ZONE] == "\u2588" * qr.QUIET_ZONE for line in lines)
    assert all(line[-qr.QUIET_ZONE:] == "\u2588" * qr.QUIET_ZONE for line in lines)


def test_60_character_url_is_compact():
    lines = qr.terminal(URL60).split("\n")
    assert len(URL60) == 60 and len(lines) <= 25 and len(lines[0]) <= 50


def test_empty_text_is_rejected():
    with pytest.raises(ValueError):
        qr.terminal("")


def test_qr_unavailable_when_segno_is_blocked(monkeypatch):
    for mod in [m for m in sys.modules if m == "segno" or m.startswith("segno.")]:
        monkeypatch.delitem(sys.modules, mod)

    class Blocker:
        @staticmethod
        def find_spec(fullname, path=None, target=None):
            if fullname == "segno" or fullname.startswith("segno."):
                raise ImportError(f"No module named '{fullname}' (blocked by test)")
            return None
    monkeypatch.setattr(sys, "meta_path", [Blocker, *sys.meta_path])
    for call in (lambda: qr.terminal(URL60), lambda: qr.svg(URL60), lambda: qr.save_svg(URL60, "unused.svg")):
        with pytest.raises(qr.QrUnavailable) as err:
            call()
        assert "segno" in str(err.value) and "URL" in str(err.value)
