"""Pure-Python Placeable Vector WMF (Windows Metafile) Renderer for MathType Equations.

Fixes:
  - OUT-01: Standard META_HEADER packed with exact Microsoft [MS-WMF] 2.3.2.2 field widths '<HHHIHIH'
            (Type:H, HeaderSize:H, Version:H, Size:I, NumberOfObjects:H, MaxRecord:I, NumberOfMembers:H).
  - OUT-04: Proportional logical-DPI coordinate scaling when wide equations exceed 16-bit signed WMF
            bounds (> 30,000 units), keeping exact physical pt dimensions without struct.error crashes,
            and raising FormulaTooLargeError on extreme unrenderable dimensions.
"""

from __future__ import annotations
import struct

from .ast_nodes import FormulaTooLargeError
from .layout import GlyphCmd, LineCmd, PolyCmd, PositionedScene

# WMF Record Function Numbers
META_EOF = 0x0000
META_SETBKCOLOR = 0x0201
META_SETBKMODE = 0x0102
META_SETMAPMODE = 0x0103
META_SETPOLYFILLMODE = 0x0106
META_SETTEXTCOLOR = 0x0209
META_SETWINDOWORG = 0x020B
META_SETWINDOWEXT = 0x020C
META_SELECTOBJECT = 0x012D
META_SETTEXTALIGN = 0x012E
META_DELETEOBJECT = 0x01F0
META_CREATEPENINDIRECT = 0x02FA
META_CREATEFONTINDIRECT = 0x02FB
META_CREATEBRUSHINDIRECT = 0x02FC
META_POLYGON = 0x0324
META_ESCAPE = 0x0626
META_EXTTEXTOUT = 0x0A32

WMF_INCH = 2304  # Default: 32 units per pt * 72 pt per inch
STD_META_HEADER_FMT = "<HHHIHIH"  # MS-WMF 2.3.2.2 exact 18-byte layout!
MAX_SAFE_WMF_COORD = 30000


def _colorref(rgb: tuple[int, int, int]) -> int:
    r, g, b = rgb
    return (r & 0xFF) | ((g & 0xFF) << 8) | ((b & 0xFF) << 16)


def _clamp_i16(val: float) -> int:
    iv = round(val)
    if iv < -32767 or iv > 32767:
        raise FormulaTooLargeError(f"WMF 16-bit coordinate overflow ({iv})")
    return iv


class _WmfBuilder:
    def __init__(self, units_per_pt: float = 32.0, wmf_inch: int = WMF_INCH) -> None:
        self.units_per_pt = units_per_pt
        self.wmf_inch = wmf_inch
        self.records: list[bytes] = []
        self.max_record_words: int = 3
        self._slots: list[bool] = []
        self.max_objects: int = 0

    def add_record(self, fn: int, payload: bytes = b"") -> None:
        if len(payload) % 2 == 1:
            payload += b"\x00"
        words = 3 + len(payload) // 2
        if words > self.max_record_words:
            self.max_record_words = words
        self.records.append(struct.pack("<IH", words, fn) + payload)

    def alloc_slot(self) -> int:
        for idx, used in enumerate(self._slots):
            if not used:
                self._slots[idx] = True
                return idx
        idx = len(self._slots)
        self._slots.append(True)
        if len(self._slots) > self.max_objects:
            self.max_objects = len(self._slots)
        return idx

    def free_slot(self, slot: int) -> None:
        self.add_record(META_DELETEOBJECT, struct.pack("<H", slot))
        self._slots[slot] = False

    def create_font(self, face: str, size_pt: float, italic: bool, bold: bool) -> int:
        lf_height = -max(4, round(size_pt * self.units_per_pt))
        lf_weight = 700 if bold else 400
        lf_italic = 1 if italic else 0
        if face in ("Symbol", "MT Extra"):
            charset = 2  # SYMBOL_CHARSET
            pitch = 0x02
        elif face in ("宋体", "SimSun"):
            charset = 134  # GB2312_CHARSET
            pitch = 0x02
        else:
            charset = 0  # ANSI_CHARSET
            pitch = 0x12
        face_bytes = face.encode("gbk")[:31]
        face_buf = face_bytes + b"\x00" * (32 - len(face_bytes))
        payload = struct.pack(
            "<hhhhhBBBBBBBB",
            _clamp_i16(lf_height),
            0,
            0,
            0,
            lf_weight,
            lf_italic,
            0,
            0,
            charset,
            0,
            0,
            4,
            pitch,
        ) + face_buf
        slot = self.alloc_slot()
        self.add_record(META_CREATEFONTINDIRECT, payload)
        return slot

    def create_pen(self, style: int, width: int, rgb: tuple[int, int, int]) -> int:
        payload = struct.pack("<HhhI", style, _clamp_i16(max(0, width)), 0, _colorref(rgb))
        slot = self.alloc_slot()
        self.add_record(META_CREATEPENINDIRECT, payload)
        return slot

    def create_brush(self, style: int, rgb: tuple[int, int, int]) -> int:
        payload = struct.pack("<HIH", style, _colorref(rgb), 0)
        slot = self.alloc_slot()
        self.add_record(META_CREATEBRUSHINDIRECT, payload)
        return slot

    def select(self, slot: int) -> None:
        self.add_record(META_SELECTOBJECT, struct.pack("<H", slot))

    def finish(self, width: int, height: int) -> bytes:
        self.add_record(META_EOF)
        body = b"".join(self.records)
        total_words = 9 + len(body) // 2
        num_objects = max(1, self.max_objects)
        if num_objects > 0xFFFF:
            raise FormulaTooLargeError("WMF GDI object count exceeds 16-bit limit")

        # OUT-01 fix: Exact '<HHHIHIH' layout for MS-WMF META_HEADER!
        std_hdr = struct.pack(
            STD_META_HEADER_FMT,
            1,
            9,
            0x0300,
            total_words,
            num_objects,
            self.max_record_words,
            0,
        )

        # 22-byte Aldus Placeable Metafile Header (key=0x9AC6CDD7)
        placeable_20 = struct.pack(
            "<IHhhhhHI", 0x9AC6CDD7, 0, 0, 0, _clamp_i16(width), _clamp_i16(height), self.wmf_inch, 0
        )
        words_10 = struct.unpack("<10H", placeable_20)
        checksum = 0
        for w in words_10:
            checksum ^= w
        placeable_hdr = placeable_20 + struct.pack("<H", checksum)
        return placeable_hdr + std_hdr + body


def render_wmf(scene: PositionedScene) -> bytes:
    """Render a PositionedScene into a spec-compliant Placeable Vector WMF byte stream."""
    # OUT-04 fix: Check peak coordinate and scale logical DPI cleanly if > 30,000 units!
    peak = float(max(scene.width, scene.height, 1))
    for cmd in scene.cmds:
        if isinstance(cmd, GlyphCmd):
            peak = max(peak, abs(cmd.x), abs(cmd.y))
        elif isinstance(cmd, LineCmd):
            peak = max(peak, abs(cmd.x1), abs(cmd.y1), abs(cmd.x2), abs(cmd.y2))
        elif isinstance(cmd, PolyCmd):
            for px, py in cmd.points:
                peak = max(peak, abs(px), abs(py))

    scale = 1.0
    wmf_inch = WMF_INCH
    if peak > MAX_SAFE_WMF_COORD:
        # Scale down to an exact integer DPI >= 72 so physical pt size (coord * 72 / wmf_inch) stays exact!
        raw_inch = int(WMF_INCH * (MAX_SAFE_WMF_COORD / peak))
        if raw_inch < 72:
            raise FormulaTooLargeError(
                f"Formula physical dimensions ({scene.width_pt:.1f}pt x {scene.height_pt:.1f}pt) exceed WMF limits"
            )
        wmf_inch = raw_inch
        scale = wmf_inch / float(WMF_INCH)

    units_per_pt = 32.0 * scale
    w_scaled = max(8, round(scene.width * scale))
    h_scaled = max(8, round(scene.height * scale))

    b = _WmfBuilder(units_per_pt=units_per_pt, wmf_inch=wmf_inch)

    b.add_record(META_SETMAPMODE, struct.pack("<h", 8))  # MM_ANISOTROPIC
    b.add_record(META_SETWINDOWORG, struct.pack("<hh", 0, 0))
    b.add_record(META_SETWINDOWEXT, struct.pack("<hh", _clamp_i16(h_scaled), _clamp_i16(w_scaled)))
    b.add_record(META_SETBKMODE, struct.pack("<H", 1))  # TRANSPARENT
    b.add_record(META_SETBKCOLOR, struct.pack("<I", 0x00FFFFFF))
    b.add_record(META_SETPOLYFILLMODE, struct.pack("<H", 2))  # WINDING
    b.add_record(META_SETTEXTALIGN, struct.pack("<H", 0x0018))  # TA_BASELINE | TA_LEFT | TA_NOUPDATECP

    # MathType baseline MFCOMMENT escape is always in physical 1/16 pt (= unscaled descent_units / 2)
    baseline_16pt = max(0, min(0xFFFF, round(scene.descent_units / 2)))
    mt_comment = b"MathType\x00\x00" + struct.pack("<H", baseline_16pt)
    b.add_record(META_ESCAPE, struct.pack("<HH", 15, len(mt_comment)) + mt_comment)

    cur_color: tuple[int, int, int] | None = None
    cur_font_key: tuple[str, int, bool, bool] | None = None
    cur_font_slot: int | None = None
    cur_brush_rgb: tuple[int, int, int] | None = None
    cur_brush_slot: int | None = None

    null_pen_slot = b.create_pen(5, 0, (0, 0, 0))
    b.select(null_pen_slot)

    def ensure_brush(rgb: tuple[int, int, int]) -> None:
        nonlocal cur_brush_rgb, cur_brush_slot
        if cur_brush_rgb != rgb:
            new_b = b.create_brush(0, rgb)
            b.select(new_b)
            if cur_brush_slot is not None:
                b.free_slot(cur_brush_slot)
            cur_brush_slot = new_b
            cur_brush_rgb = rgb

    min_half_stroke = max(1.0, 7.0 * scale)

    for cmd in scene.cmds:
        if isinstance(cmd, GlyphCmd):
            if cur_color != cmd.rgb:
                b.add_record(META_SETTEXTCOLOR, struct.pack("<I", _colorref(cmd.rgb)))
                cur_color = cmd.rgb
            fkey = (cmd.face, round(cmd.size_pt * units_per_pt), cmd.italic, cmd.bold)
            if fkey != cur_font_key:
                new_slot = b.create_font(cmd.face, cmd.size_pt, cmd.italic, cmd.bold)
                b.select(new_slot)
                if cur_font_slot is not None:
                    b.free_slot(cur_font_slot)
                cur_font_slot = new_slot
                cur_font_key = fkey

            slen = len(cmd.raw_bytes)
            padded_str = cmd.raw_bytes + (b"\x00" if slen % 2 == 1 else b"")
            payload = struct.pack("<hhhH", _clamp_i16(cmd.y * scale), _clamp_i16(cmd.x * scale), slen, 0) + padded_str
            b.add_record(META_EXTTEXTOUT, payload)

        elif isinstance(cmd, LineCmd):
            x1, y1 = cmd.x1 * scale, cmd.y1 * scale
            x2, y2 = cmd.x2 * scale, cmd.y2 * scale
            dx = x2 - x1
            dy = y2 - y1
            length = (dx * dx + dy * dy) ** 0.5
            if length < 0.25:
                continue
            half_t = max(min_half_stroke, (cmd.thickness * scale) / 2.0)
            nx = -dy / length * half_t
            ny = dx / length * half_t
            pts = [
                (_clamp_i16(x1 + nx), _clamp_i16(y1 + ny)),
                (_clamp_i16(x2 + nx), _clamp_i16(y2 + ny)),
                (_clamp_i16(x2 - nx), _clamp_i16(y2 - ny)),
                (_clamp_i16(x1 - nx), _clamp_i16(y1 - ny)),
            ]
            ensure_brush(cmd.rgb)
            pts_bytes = b"".join(struct.pack("<hh", px, py) for px, py in pts)
            b.add_record(META_POLYGON, struct.pack("<H", len(pts)) + pts_bytes)

        elif isinstance(cmd, PolyCmd):
            if len(cmd.points) < 3:
                continue
            ensure_brush(cmd.rgb)
            pts_bytes = b"".join(struct.pack("<hh", _clamp_i16(px * scale), _clamp_i16(py * scale)) for px, py in cmd.points)
            b.add_record(META_POLYGON, struct.pack("<H", len(cmd.points)) + pts_bytes)

    return b.finish(w_scaled, h_scaled)
