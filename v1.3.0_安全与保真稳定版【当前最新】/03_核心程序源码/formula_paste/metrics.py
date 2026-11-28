"""High-precision 2304-DPI (1/32 pt) Glyph Metrics & Ink Bounding Box Engine.

Uses Win32 GDI GetGlyphOutlineW / GetTextMetricsW when available on Windows for exact
parity with Word/MathType rendering, with deterministic typographic fallback metrics
so the engine also runs cleanly in headless non-Windows environments.

Fixes OUT-R03:
  - Explicit Win32 ABI prototypes set BEFORE calling CreateCompatibleDC.
  - Thread-safe RLock around shared HDC selection & measurement.
  - Bounded OrderedDict font handle cache with DeleteObject eviction and atexit DeleteDC cleanup.
"""

from __future__ import annotations
import atexit
from collections import OrderedDict
import ctypes as C
from dataclasses import dataclass
from functools import lru_cache
import sys
import threading

UNITS_PER_PT = 32  # 2304 units per inch = 32 units per typographic point
MAX_CACHED_FONTS = 128
HGDI_ERROR = 0xFFFFFFFFFFFFFFFF if C.sizeof(C.c_void_p) == 8 else 0xFFFFFFFF


@dataclass(frozen=True)
class GlyphMetrics:
    advance: int     # Horizontal advance width (> 0)
    ascent: int      # Font typographic ascent above baseline
    descent: int     # Font typographic descent below baseline
    ink_left: int    # Leftmost inked pixel x relative to origin
    ink_right: int   # Rightmost inked pixel x relative to origin
    ink_top: int     # Highest inked y ABOVE baseline (positive = above baseline)
    ink_bottom: int  # Lowest inked y BELOW baseline (positive = below baseline)


class _Win32GdiMeasurer:
    """Thread-safe bounded Win32 GDI font measurer in 1/32 pt logical space."""

    def __init__(self) -> None:
        from ctypes import wintypes as W

        class LOGFONTW(C.Structure):
            _fields_ = [
                ("lfHeight", C.c_long),
                ("lfWidth", C.c_long),
                ("lfEscapement", C.c_long),
                ("lfOrientation", C.c_long),
                ("lfWeight", C.c_long),
                ("lfItalic", C.c_byte),
                ("lfUnderline", C.c_byte),
                ("lfStrikeOut", C.c_byte),
                ("lfCharSet", C.c_byte),
                ("lfOutPrecision", C.c_byte),
                ("lfClipPrecision", C.c_byte),
                ("lfQuality", C.c_byte),
                ("lfPitchAndFamily", C.c_byte),
                ("lfFaceName", C.c_wchar * 32),
            ]

        class TEXTMETRICW(C.Structure):
            _fields_ = [
                ("tmHeight", C.c_long),
                ("tmAscent", C.c_long),
                ("tmDescent", C.c_long),
                ("tmInternalLeading", C.c_long),
                ("tmExternalLeading", C.c_long),
                ("tmAveCharWidth", C.c_long),
                ("tmMaxCharWidth", C.c_long),
                ("tmWeight", C.c_long),
                ("tmOverhang", C.c_long),
                ("tmDigitizedAspectX", C.c_long),
                ("tmDigitizedAspectY", C.c_long),
                ("tmFirstChar", C.c_wchar),
                ("tmLastChar", C.c_wchar),
                ("tmDefaultChar", C.c_wchar),
                ("tmBreakChar", C.c_wchar),
                ("tmItalic", C.c_byte),
                ("tmUnderlined", C.c_byte),
                ("tmStruckOut", C.c_byte),
                ("tmPitchAndFamily", C.c_byte),
                ("tmCharSet", C.c_byte),
            ]

        class POINTL(C.Structure):
            _fields_ = [("x", C.c_long), ("y", C.c_long)]

        class GLYPHMETRICS(C.Structure):
            _fields_ = [
                ("gmBlackBoxX", C.c_uint),
                ("gmBlackBoxY", C.c_uint),
                ("gmptGlyphOrigin", POINTL),
                ("gmCellIncX", C.c_short),
                ("gmCellIncY", C.c_short),
            ]

        class FIXED(C.Structure):
            _fields_ = [("fract", C.c_ushort), ("value", C.c_short)]

        class MAT2(C.Structure):
            _fields_ = [("eM11", FIXED), ("eM12", FIXED), ("eM21", FIXED), ("eM22", FIXED)]

        self.gdi = C.WinDLL("gdi32", use_last_error=True)
        # Set ALL prototypes BEFORE calling CreateCompatibleDC!
        self.gdi.CreateCompatibleDC.argtypes = [W.HDC]
        self.gdi.CreateCompatibleDC.restype = W.HDC
        self.gdi.DeleteDC.argtypes = [W.HDC]
        self.gdi.DeleteDC.restype = W.BOOL
        self.gdi.CreateFontIndirectW.argtypes = [C.POINTER(LOGFONTW)]
        self.gdi.CreateFontIndirectW.restype = W.HANDLE
        self.gdi.SelectObject.argtypes = [W.HDC, W.HANDLE]
        self.gdi.SelectObject.restype = W.HANDLE
        self.gdi.DeleteObject.argtypes = [W.HANDLE]
        self.gdi.DeleteObject.restype = W.BOOL
        self.gdi.GetTextMetricsW.argtypes = [W.HDC, C.POINTER(TEXTMETRICW)]
        self.gdi.GetTextMetricsW.restype = W.BOOL
        self.gdi.GetGlyphOutlineW.argtypes = [
            W.HDC, C.c_uint, C.c_uint, C.POINTER(GLYPHMETRICS), W.DWORD, C.c_void_p, C.POINTER(MAT2)
        ]
        self.gdi.GetGlyphOutlineW.restype = W.DWORD

        self._lock = threading.RLock()
        self.hdc = self.gdi.CreateCompatibleDC(None)
        if not self.hdc:
            raise RuntimeError("CreateCompatibleDC failed")

        self.LOGFONTW = LOGFONTW
        self.TEXTMETRICW = TEXTMETRICW
        self.GLYPHMETRICS = GLYPHMETRICS
        self.mat2 = MAT2(FIXED(0, 1), FIXED(0, 0), FIXED(0, 0), FIXED(0, 1))
        self._font_handles: OrderedDict[tuple[str, int, bool, bool], tuple[int, int, int]] = OrderedDict()

    def close(self) -> None:
        with self._lock:
            while self._font_handles:
                _, (hfont, _, _) = self._font_handles.popitem()
                if hfont:
                    self.gdi.DeleteObject(hfont)
            if self.hdc:
                self.gdi.DeleteDC(self.hdc)
                self.hdc = None

    def _get_font(self, face: str, em_units: int, italic: bool, bold: bool) -> tuple[int, int, int]:
        key = (face, em_units, italic, bold)
        if key in self._font_handles:
            self._font_handles.move_to_end(key)
            return self._font_handles[key]

        lf = self.LOGFONTW()
        lf.lfHeight = -max(16, em_units)
        lf.lfWeight = 700 if bold else 400
        lf.lfItalic = 1 if italic else 0
        if face in ("Symbol", "MT Extra"):
            lf.lfCharSet = 2  # SYMBOL_CHARSET
        elif face in ("宋体", "SimSun"):
            lf.lfCharSet = 134  # GB2312_CHARSET
        else:
            lf.lfCharSet = 0  # ANSI_CHARSET
        lf.lfQuality = 4  # ANTIALIASED_QUALITY
        lf.lfFaceName = face[:31]

        hfont = self.gdi.CreateFontIndirectW(C.byref(lf))
        if not hfont:
            return 0, round(em_units * 0.72), round(em_units * 0.22)

        old = self.gdi.SelectObject(self.hdc, hfont)
        if not old or int(old) == HGDI_ERROR:
            self.gdi.DeleteObject(hfont)
            return 0, round(em_units * 0.72), round(em_units * 0.22)

        try:
            tm = self.TEXTMETRICW()
            if self.gdi.GetTextMetricsW(self.hdc, C.byref(tm)):
                asc = max(1, tm.tmAscent - tm.tmInternalLeading)
                desc = max(1, tm.tmDescent)
            else:
                asc = round(em_units * 0.72)
                desc = round(em_units * 0.22)
        finally:
            self.gdi.SelectObject(self.hdc, old)

        while len(self._font_handles) >= MAX_CACHED_FONTS:
            _, (evicted_hfont, _, _) = self._font_handles.popitem(last=False)
            if evicted_hfont:
                self.gdi.DeleteObject(evicted_hfont)

        self._font_handles[key] = (int(hfont), asc, desc)
        return int(hfont), asc, desc

    def measure(self, face: str, em_units: int, italic: bool, bold: bool, query_code: int) -> GlyphMetrics:
        with self._lock:
            if not self.hdc:
                return _fallback_metrics(face, em_units, italic, query_code)
            hfont, asc, desc = self._get_font(face, em_units, italic, bold)
            if not hfont:
                return _fallback_metrics(face, em_units, italic, query_code)
            old = self.gdi.SelectObject(self.hdc, hfont)
            if not old or int(old) == HGDI_ERROR:
                return _fallback_metrics(face, em_units, italic, query_code)
            try:
                gm = self.GLYPHMETRICS()
                res = self.gdi.GetGlyphOutlineW(self.hdc, query_code, 0, C.byref(gm), 0, None, C.byref(self.mat2))
                if res != 0xFFFFFFFF and gm.gmCellIncX > 0:
                    adv = int(gm.gmCellIncX)
                    if gm.gmBlackBoxX > 0 and gm.gmBlackBoxY > 0:
                        ink_l = int(gm.gmptGlyphOrigin.x)
                        ink_r = ink_l + int(gm.gmBlackBoxX)
                        ink_t = int(gm.gmptGlyphOrigin.y)
                        ink_b = int(gm.gmBlackBoxY) - ink_t
                    else:
                        ink_l, ink_r, ink_t, ink_b = 0, adv, 0, 0
                    if italic and ink_r > adv:
                        adv = ink_r + max(4, em_units // 48)
                    return GlyphMetrics(adv, asc, desc, ink_l, ink_r, max(0, ink_t), max(0, ink_b))
            finally:
                self.gdi.SelectObject(self.hdc, old)
        return _fallback_metrics(face, em_units, italic, query_code)


def _fallback_metrics(face: str, em_units: int, italic: bool, query_code: int) -> GlyphMetrics:
    asc = round(em_units * 0.72)
    desc = round(em_units * 0.22)
    if face in ("宋体", "SimSun") or query_code > 0x2E80:
        adv = em_units
        return GlyphMetrics(
            adv, round(em_units * 0.82), round(em_units * 0.18), 0, adv, round(em_units * 0.80), round(em_units * 0.15)
        )
    ch = chr(query_code & 0xFF) if query_code < 0x100 else ""
    if ch == " ":
        w = round(em_units * 0.28)
        return GlyphMetrics(w, asc, desc, 0, w, 0, 0)
    if ch in "il1.,:;!|'":
        w = round(em_units * 0.30)
    elif ch in "mwMW":
        w = round(em_units * 0.82)
    elif ch.isupper():
        w = round(em_units * 0.68)
    elif ch.isdigit():
        w = round(em_units * 0.50)
    else:
        w = round(em_units * 0.52)
    if italic:
        w += round(em_units * 0.04)
    return GlyphMetrics(w, asc, desc, 0, w, round(em_units * 0.66), round(em_units * 0.05))


_GDI_INSTANCE: _Win32GdiMeasurer | None = None
if sys.platform == "win32":
    try:
        _GDI_INSTANCE = _Win32GdiMeasurer()
        atexit.register(_GDI_INSTANCE.close)
    except Exception:
        _GDI_INSTANCE = None


@lru_cache(maxsize=4096)
def measure_glyph(face: str, size_pt: float, italic: bool, bold: bool, char: str, wmf_byte: bytes) -> GlyphMetrics:
    """Measure exact glyph advance, ascent, descent, and ink bounds in 1/32-pt units."""
    em_units = max(32, round(size_pt * UNITS_PER_PT))
    if face in ("Symbol", "MT Extra") and len(wmf_byte) == 1:
        query_code = 0xF000 | wmf_byte[0]
    else:
        query_code = ord(char[0]) if char else 0x0020

    if _GDI_INSTANCE is not None:
        return _GDI_INSTANCE.measure(face, em_units, italic, bold, query_code)
    return _fallback_metrics(face, em_units, italic, query_code)
