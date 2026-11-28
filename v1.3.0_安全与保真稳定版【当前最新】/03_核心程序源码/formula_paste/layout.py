"""2D Mathematical Box-and-Glue Layout Engine for mathematical equation layout.

Fixes:
  - OUT-R02: 100% pure-vector WMF rendering for EVERY symbol in MTEXTRA_FONT_MAP (including △, □, ▱, ⊙, ∘,
             ∓, ∥, ‖, ∵, ∴, …, ⋯, ⋮, ⋰, ⋱, ℓ, ℏ, ↦, ≪, ≫, ℝ, ℤ, ℂ, ℚ, ℕ, ≌, ≅, ∽), verified by an
             import-time assertion so WMF NEVER depends on MT Extra being installed on Windows!
  - OUT-03E: Synchronized limits_mode handling for \\int\\limits and \\sum\\nolimits with MTEFEncoder.
"""

from __future__ import annotations
from dataclasses import dataclass, field
import math

from .ast_nodes import (
    Accent,
    BigOp,
    ColorSpan,
    Fence,
    Frac,
    MathNode,
    Matrix,
    Root,
    Row,
    Script,
    Space,
    Sym,
    ensure_row,
)
from .metrics import UNITS_PER_PT, measure_glyph
from .symbols import MTEXTRA_FONT_MAP, resolve_char


@dataclass
class GlyphCmd:
    x: float
    y: float  # baseline y
    face: str
    size_pt: float
    italic: bool
    bold: bool
    raw_bytes: bytes
    advance: int
    rgb: tuple[int, int, int]


@dataclass
class LineCmd:
    x1: float
    y1: float
    x2: float
    y2: float
    thickness: float
    rgb: tuple[int, int, int]


@dataclass
class PolyCmd:
    points: list[tuple[float, float]]
    rgb: tuple[int, int, int]


DrawCmd = GlyphCmd | LineCmd | PolyCmd


@dataclass
class LayoutBox:
    width: float
    ascent: float     # distance above baseline (y = -ascent)
    descent: float    # distance below baseline (y = +descent)
    ink_top: float    # tight ink height above baseline
    ink_bottom: float # tight ink depth below baseline
    cmds: list[DrawCmd] = field(default_factory=list)
    atom_kind: str = "ORD"
    italic_corr: float = 0.0

    def shifted(self, dx: float, dy: float) -> list[DrawCmd]:
        out: list[DrawCmd] = []
        for c in self.cmds:
            if isinstance(c, GlyphCmd):
                out.append(GlyphCmd(c.x + dx, c.y + dy, c.face, c.size_pt, c.italic, c.bold, c.raw_bytes, c.advance, c.rgb))
            elif isinstance(c, LineCmd):
                out.append(LineCmd(c.x1 + dx, c.y1 + dy, c.x2 + dx, c.y2 + dy, c.thickness, c.rgb))
            elif isinstance(c, PolyCmd):
                out.append(PolyCmd([(px + dx, py + dy) for px, py in c.points], c.rgb))
        return out


@dataclass
class PositionedScene:
    width: int            # Total WMF width in 1/32 pt
    height: int           # Total WMF height in 1/32 pt
    baseline_y: int       # Main equation baseline y from top (0..height)
    descent_units: int    # height - baseline_y (in 1/32 pt)
    width_pt: float
    height_pt: float
    baseline_drop_pt: float
    cmds: list[DrawCmd]


# Complete pure-vector symbol set covering 100% of MT Extra + geometric symbols (OUT-R02!)
VECTOR_ONLY_CHARS = {
    "△", "□", "⊙", "▱", "∘", "∓", "∥", "‖", "∵", "∴",
    "⋯", "…", "⋮", "⋰", "⋱", "≌", "≅", "∽",
    "ℓ", "ℏ", "↦", "≪", "≫",
    "ℝ", "ℤ", "ℂ", "ℚ", "ℕ",
}
assert set(MTEXTRA_FONT_MAP.keys()) <= VECTOR_ONLY_CHARS, (
    f"Missing vector drawer for MT Extra symbols: {set(MTEXTRA_FONT_MAP.keys()) - VECTOR_ONLY_CHARS}"
)


class MathLayoutEngine:
    """Implements MathType's 30-parameter proportional box layout rules."""

    def __init__(
        self,
        full_pt: float = 10.5,
        sub_pct: float = 62.0,
        sub2_pct: float = 48.0,
        sym_pct: float = 150.0,
        default_rgb: tuple[int, int, int] = (0, 0, 0),
    ):
        self.full_pt = full_pt
        self.sub_pct = sub_pct
        self.sub2_pct = sub2_pct
        self.sym_pct = sym_pct
        self.default_rgb = default_rgb

    def _pt_for_depth(self, depth: int) -> float:
        if depth <= 0:
            return self.full_pt
        if depth == 1:
            return self.full_pt * (self.sub_pct / 100.0)
        return self.full_pt * (self.sub2_pct / 100.0)

    def _em(self, depth: int) -> float:
        return self._pt_for_depth(depth) * UNITS_PER_PT

    def _axis(self, depth: int) -> float:
        return self._em(depth) * 0.255

    def layout_scene(self, root: MathNode) -> PositionedScene:
        box = self._layout_row(ensure_row(root), depth=0, rgb=self.default_rgb, frac_depth=0)
        em0 = self._em(0)
        pad_x = round(em0 * 0.04)
        pad_y = round(em0 * 0.04)

        asc = max(round(em0 * 0.68), math.ceil(box.ascent))
        desc = max(round(em0 * 0.16), math.ceil(box.descent))

        baseline_y = asc + pad_y
        raw_w = max(48, math.ceil(box.width) + 2 * pad_x)
        raw_h = max(48, asc + desc + 2 * pad_y)
        width = ((raw_w + 7) // 8) * 8
        height = ((raw_h + 7) // 8) * 8
        descent_units = height - baseline_y

        cmds = box.shifted(pad_x, baseline_y)
        return PositionedScene(
            width=width,
            height=height,
            baseline_y=baseline_y,
            descent_units=descent_units,
            width_pt=width / UNITS_PER_PT,
            height_pt=height / UNITS_PER_PT,
            baseline_drop_pt=descent_units / UNITS_PER_PT,
            cmds=cmds,
        )

    def _inter_atom_space(self, left_kind: str, right_kind: str, depth: int) -> float:
        if depth > 0:
            if right_kind == "ORD" and left_kind == "PUNCT":
                return self._em(depth) * 0.10
            return 0.0
        em = self._em(depth)
        if left_kind == "REL" or right_kind == "REL":
            if left_kind == "REL" and right_kind == "REL":
                return 0.0
            if left_kind == "OPEN" or right_kind == "CLOSE" or right_kind == "PUNCT":
                return 0.0
            return em * 0.22
        if left_kind == "BIN" or right_kind == "BIN":
            if left_kind == "OPEN" or right_kind == "CLOSE" or right_kind == "PUNCT":
                return 0.0
            return em * 0.17
        if left_kind == "PUNCT":
            return em * 0.16
        return 0.0

    def _layout_row(self, row: Row, depth: int, rgb: tuple[int, int, int], frac_depth: int) -> LayoutBox:
        em = self._em(depth)
        if not row.items:
            return LayoutBox(0.0, em * 0.70, em * 0.20, 0.0, 0.0, [], "ORD")

        boxes: list[LayoutBox] = []
        for item in row.items:
            b = self._layout_node(item, depth, rgb, frac_depth)
            if b.atom_kind == "BIN":
                prev_kind = boxes[-1].atom_kind if boxes else "OPEN"
                if prev_kind in ("OPEN", "REL", "BIN", "PUNCT"):
                    b.atom_kind = "ORD"
            boxes.append(b)

        x = 0.0
        max_asc = em * 0.70
        max_desc = em * 0.18
        max_ink_t = 0.0
        max_ink_b = 0.0
        cmds: list[DrawCmd] = []

        for i, b in enumerate(boxes):
            if i > 0:
                x += self._inter_atom_space(boxes[i - 1].atom_kind, b.atom_kind, depth)
            cmds.extend(b.shifted(x, 0.0))
            x += b.width
            max_asc = max(max_asc, b.ascent)
            max_desc = max(max_desc, b.descent)
            max_ink_t = max(max_ink_t, b.ink_top)
            max_ink_b = max(max_ink_b, b.ink_bottom)

        kind = boxes[0].atom_kind if len(boxes) == 1 else "ORD"
        return LayoutBox(x, max_asc, max_desc, max_ink_t, max_ink_b, cmds, kind, boxes[-1].italic_corr)

    def _arc_segments(
        self, cx: float, cy: float, rx: float, ry: float, a0: float, a1: float, stroke: float, rgb: tuple[int, int, int], steps: int = 16
    ) -> list[DrawCmd]:
        pts = [(cx + rx * math.cos(a0 + (a1 - a0) * k / steps), cy + ry * math.sin(a0 + (a1 - a0) * k / steps)) for k in range(steps + 1)]
        return [LineCmd(pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1], stroke, rgb) for k in range(steps)]

    def _layout_vector_symbol(self, ch: str, depth: int, rgb: tuple[int, int, int]) -> LayoutBox:
        """Crisp pure-vector geometric rendering so WMF never depends on MT Extra installation."""
        em = self._em(depth)
        stroke = max(14.0, em * 0.052)
        asc = em * 0.72
        desc = em * 0.18
        axis = self._axis(depth)

        if ch == "△":
            w, h, pad = em * 0.80, em * 0.66, em * 0.06
            cx = (w + 2 * pad) / 2.0
            xL, xR, yT, yB = pad, pad + w, -h, 0.0
            cmds: list[DrawCmd] = [
                LineCmd(cx, yT, xL, yB, stroke, rgb),
                LineCmd(xL, yB, xR, yB, stroke, rgb),
                LineCmd(xR, yB, cx, yT, stroke, rgb),
            ]
            return LayoutBox(w + 2 * pad, max(asc, h), desc, h, 0.0, cmds, "ORD")

        if ch == "□":
            s, pad = em * 0.58, em * 0.06
            x0, x1, y0, y1 = pad, pad + s, -s, 0.0
            cmds = [
                LineCmd(x0, y0, x1, y0, stroke, rgb),
                LineCmd(x1, y0, x1, y1, stroke, rgb),
                LineCmd(x1, y1, x0, y1, stroke, rgb),
                LineCmd(x0, y1, x0, y0, stroke, rgb),
            ]
            return LayoutBox(s + 2 * pad, asc, desc, s, 0.0, cmds, "ORD")

        if ch == "⊙":
            r_outer, pad = em * 0.31, em * 0.06
            cx, cy = pad + r_outer, -em * 0.31
            cmds = self._arc_segments(cx, cy, r_outer, r_outer, 0.0, 2 * math.pi, stroke * 0.9, rgb, steps=24)
            cmds.append(self._circle_poly(cx, cy, max(14.0, stroke * 0.95), rgb))
            return LayoutBox(2 * (r_outer + pad), asc, desc, em * 0.64, 0.0, cmds, "ORD")

        if ch == "∘":
            r_ring, pad = em * 0.14, em * 0.06
            cx, cy = pad + r_ring, -axis
            cmds = self._arc_segments(cx, cy, r_ring, r_ring, 0.0, 2 * math.pi, stroke * 0.85, rgb, steps=18)
            return LayoutBox(2 * (r_ring + pad), asc, desc, axis + r_ring, max(0.0, r_ring - axis), cmds, "BIN")

        if ch == "∓":
            # Minus on top, Plus below (exact vertical mirror of ±)
            w, pad = em * 0.54, em * 0.06
            x0, x1 = pad, pad + w
            xm = (x0 + x1) / 2.0
            y_minus = -axis - em * 0.22
            y_plus_mid = -axis + em * 0.10
            half_v = em * 0.22
            cmds = [
                LineCmd(x0, y_minus, x1, y_minus, stroke, rgb),
                LineCmd(x0, y_plus_mid, x1, y_plus_mid, stroke, rgb),
                LineCmd(xm, y_plus_mid - half_v, xm, y_plus_mid + half_v, stroke, rgb),
            ]
            return LayoutBox(w + 2 * pad, asc, desc, -y_minus + stroke, max(0.0, y_plus_mid + half_v), cmds, "BIN")

        if ch == "▱":
            w, h, slant, pad = em * 0.84, em * 0.56, em * 0.18, em * 0.05
            p1, p2, p3, p4 = (pad + slant, -h), (pad + w, -h), (pad + w - slant, 0.0), (pad, 0.0)
            cmds = [
                LineCmd(p1[0], p1[1], p2[0], p2[1], stroke, rgb),
                LineCmd(p2[0], p2[1], p3[0], p3[1], stroke, rgb),
                LineCmd(p3[0], p3[1], p4[0], p4[1], stroke, rgb),
                LineCmd(p4[0], p4[1], p1[0], p1[1], stroke, rgb),
            ]
            return LayoutBox(w + 2 * pad, asc, desc, h, 0.0, cmds, "ORD")

        if ch == "∥":
            w = em * 0.46
            yT, yB = -em * 0.70, em * 0.12
            cmds = [
                LineCmd(em * 0.14, yB, em * 0.24, yT, stroke, rgb),
                LineCmd(em * 0.30, yB, em * 0.40, yT, stroke, rgb),
            ]
            return LayoutBox(w + em * 0.08, asc, desc, em * 0.70, em * 0.12, cmds, "REL")

        if ch == "‖":
            w = em * 0.38
            yT, yB = -em * 0.72, em * 0.16
            cmds = [
                LineCmd(w * 0.32, yT, w * 0.32, yB, stroke, rgb),
                LineCmd(w * 0.68, yT, w * 0.68, yB, stroke, rgb),
            ]
            return LayoutBox(w, asc, desc, em * 0.72, em * 0.16, cmds, "ORD")

        if ch in ("∵", "∴"):
            w = em * 0.68
            r = max(16.0, em * 0.055)
            dots = (
                [(em * 0.16, -em * 0.50), (em * 0.52, -em * 0.50), (em * 0.34, -em * 0.12)]
                if ch == "∵"
                else [(em * 0.34, -em * 0.52), (em * 0.16, -em * 0.12), (em * 0.52, -em * 0.12)]
            )
            cmds = [self._circle_poly(cx, cy, r, rgb) for cx, cy in dots]
            return LayoutBox(w, asc, desc, em * 0.58, 0.0, cmds, "REL")

        if ch in ("⋯", "…"):
            w = em * 0.88
            r = max(13.0, em * 0.045)
            cy = -axis if ch == "⋯" else -em * 0.05
            cmds = [self._circle_poly(em * (0.16 + 0.28 * k), cy, r, rgb) for k in range(3)]
            return LayoutBox(w, asc, desc, abs(cy) + r, r, cmds, "PUNCT")

        if ch == "⋮":
            w = em * 0.36
            r = max(13.0, em * 0.045)
            cmds = [self._circle_poly(w / 2, -em * (0.08 + 0.26 * k), r, rgb) for k in range(3)]
            return LayoutBox(w, asc, desc, em * 0.68, 0.0, cmds, "ORD")

        if ch in ("⋱", "⋰"):
            w = em * 0.76
            r = max(13.0, em * 0.045)
            cmds = [
                self._circle_poly(
                    em * (0.14 + 0.24 * k),
                    -em * ((0.58 - 0.24 * k) if ch == "⋱" else (0.10 + 0.24 * k)),
                    r,
                    rgb,
                )
                for k in range(3)
            ]
            return LayoutBox(w, asc, desc, em * 0.65, 0.0, cmds, "ORD")

        if ch in ("≪", "≫"):
            w = em * 0.78
            ym = -axis
            dy = em * 0.23
            dx = em * 0.28
            cmds = []
            for off_x in (em * 0.06, em * 0.34):
                if ch == "≪":
                    cmds.append(LineCmd(off_x + dx, ym - dy, off_x, ym, stroke, rgb))
                    cmds.append(LineCmd(off_x, ym, off_x + dx, ym + dy, stroke, rgb))
                else:
                    cmds.append(LineCmd(off_x, ym - dy, off_x + dx, ym, stroke, rgb))
                    cmds.append(LineCmd(off_x + dx, ym, off_x, ym + dy, stroke, rgb))
            return LayoutBox(w, asc, desc, -ym + dy, max(0.0, ym + dy), cmds, "REL")

        if ch == "↦":
            w = em * 0.86
            ym = -axis
            x0, x1 = em * 0.06, w - em * 0.06
            head_l, head_h = em * 0.22, em * 0.13
            cmds = [
                LineCmd(x0, ym - em * 0.16, x0, ym + em * 0.16, stroke, rgb),
                LineCmd(x0, ym, x1 - head_l * 0.6, ym, stroke, rgb),
                PolyCmd([(x1, ym), (x1 - head_l, ym - head_h), (x1 - head_l * 0.7, ym), (x1 - head_l, ym + head_h)], rgb),
            ]
            return LayoutBox(w, asc, desc, axis + em * 0.18, 0.0, cmds, "REL")

        if ch == "ℓ":
            # Smooth cursive loop script l (\ell)
            w = em * 0.42
            pts = [
                (em * 0.08, -em * 0.14),
                (em * 0.28, -em * 0.42),
                (em * 0.33, -em * 0.62),
                (em * 0.26, -em * 0.69),
                (em * 0.18, -em * 0.58),
                (em * 0.14, -em * 0.24),
                (em * 0.16, -em * 0.03),
                (em * 0.24, 0.0),
                (em * 0.34, -em * 0.09),
            ]
            cmds = [LineCmd(pts[k][0], pts[k][1], pts[k + 1][0], pts[k + 1][1], stroke * 0.92, rgb) for k in range(len(pts) - 1)]
            return LayoutBox(w, asc, desc, em * 0.70, 0.0, cmds, "ORD")

        if ch == "ℏ":
            # Reduced Planck constant italic h with horizontal slash (\hbar)
            w = em * 0.54
            cmds = [
                LineCmd(em * 0.18, -em * 0.69, em * 0.10, 0.0, stroke, rgb),
                LineCmd(em * 0.06, -em * 0.53, em * 0.34, -em * 0.57, stroke * 0.85, rgb),
                LineCmd(em * 0.14, -em * 0.30, em * 0.28, -em * 0.42, stroke * 0.92, rgb),
                LineCmd(em * 0.28, -em * 0.42, em * 0.40, -em * 0.38, stroke * 0.92, rgb),
                LineCmd(em * 0.40, -em * 0.38, em * 0.36, 0.0, stroke, rgb),
            ]
            return LayoutBox(w, asc, desc, em * 0.70, 0.0, cmds, "ORD")

        if ch in ("ℝ", "ℤ", "ℂ", "ℚ", "ℕ"):
            h = em * 0.68
            pad = em * 0.06
            th = stroke * 0.88
            gap = em * 0.09
            if ch == "ℕ":
                w = em * 0.64
                xL, xR = pad, pad + w
                cmds = [
                    LineCmd(xL, 0.0, xL, -h, th, rgb),
                    LineCmd(xL, -h, xR - gap, 0.0, th, rgb),
                    LineCmd(xL + gap, -h, xR, 0.0, th, rgb),
                    LineCmd(xR, 0.0, xR, -h, th, rgb),
                ]
                return LayoutBox(w + 2 * pad, asc, desc, h, 0.0, cmds, "ORD")
            if ch == "ℤ":
                w = em * 0.58
                xL, xR = pad, pad + w
                cmds = [
                    LineCmd(xL, -h, xR, -h, th, rgb),
                    LineCmd(xR - gap, -h, xL, 0.0, th, rgb),
                    LineCmd(xR, -h, xL + gap, 0.0, th, rgb),
                    LineCmd(xL, 0.0, xR, 0.0, th, rgb),
                ]
                return LayoutBox(w + 2 * pad, asc, desc, h, 0.0, cmds, "ORD")
            if ch == "ℝ":
                w = em * 0.64
                xL = pad
                xL2 = pad + gap
                ym = -h * 0.48
                cmds = [
                    LineCmd(xL, 0.0, xL, -h, th, rgb),
                    LineCmd(xL2, 0.0, xL2, -h, th, rgb),
                    LineCmd(xL, -h, xL2 + em * 0.22, -h, th, rgb),
                    LineCmd(xL2, ym, xL2 + em * 0.22, ym, th, rgb),
                    *self._arc_segments(xL2 + em * 0.22, (-h + ym) / 2.0, em * 0.20, (h + ym) / 2.0, -math.pi / 2, math.pi / 2, th, rgb, 12),
                    LineCmd(xL2 + em * 0.16, ym, pad + w - gap * 0.5, 0.0, th, rgb),
                    LineCmd(xL2 + em * 0.25, ym, pad + w + gap * 0.4, 0.0, th, rgb),
                ]
                return LayoutBox(w + 2 * pad, asc, desc, h, 0.0, cmds, "ORD")
            if ch == "ℂ":
                w = em * 0.62
                cx, cy = pad + em * 0.33, -h / 2.0
                cmds = [
                    *self._arc_segments(cx, cy, em * 0.30, h / 2.0, 0.45, 2 * math.pi - 0.45, th, rgb, 20),
                    LineCmd(pad + em * 0.14, -h * 0.86, pad + em * 0.14, -h * 0.14, th, rgb),
                ]
                return LayoutBox(w + 2 * pad, asc, desc, h, 0.0, cmds, "ORD")
            if ch == "ℚ":
                w = em * 0.66
                cx, cy = pad + em * 0.32, -h / 2.0
                cmds = [
                    *self._arc_segments(cx, cy, em * 0.30, h / 2.0, 0.0, 2 * math.pi, th, rgb, 24),
                    LineCmd(pad + em * 0.14, -h * 0.85, pad + em * 0.14, -h * 0.15, th, rgb),
                    LineCmd(cx + em * 0.04, -em * 0.14, pad + w, em * 0.10, th, rgb),
                ]
                return LayoutBox(w + 2 * pad, asc, max(desc, em * 0.12), h, em * 0.10, cmds, "ORD")

        if ch in ("≌", "≅", "∽"):
            w = em * 0.66
            x0, x1 = em * 0.06, em * 0.60
            wave_y = -axis - (em * 0.14 if ch != "∽" else 0.0)
            amp = em * 0.075
            pts_top, pts_bot = [], []
            steps = 16
            for k in range(steps + 1):
                t = k / steps
                px = x0 + (x1 - x0) * t
                py = wave_y - amp * math.sin(2 * math.pi * t)
                pts_top.append((px, py - stroke * 0.5))
                pts_bot.append((px, py + stroke * 0.5))
            cmds = [PolyCmd(pts_top + list(reversed(pts_bot)), rgb)]
            if ch in ("≌", "≅"):
                cmds.append(LineCmd(x0, -axis + em * 0.03, x1, -axis + em * 0.03, stroke, rgb))
                cmds.append(LineCmd(x0, -axis + em * 0.16, x1, -axis + em * 0.16, stroke, rgb))
            return LayoutBox(w, asc, desc, em * 0.55, 0.0, cmds, "REL")

        return LayoutBox(em * 0.5, asc, desc, em * 0.5, 0.0, [], "ORD")

    def _circle_poly(self, cx: float, cy: float, r: float, rgb: tuple[int, int, int], n: int = 12) -> PolyCmd:
        pts = [(cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n)) for i in range(n)]
        return PolyCmd(pts, rgb)

    def _layout_single_char(self, ch: str, role: str, size_pt: float, rgb: tuple[int, int, int], depth: int) -> LayoutBox:
        if ch in VECTOR_ONLY_CHARS and role != "text":
            return self._layout_vector_symbol(ch, depth, rgb)
        ce = resolve_char(ch, role=role)
        if ce.char in VECTOR_ONLY_CHARS and role != "text":
            return self._layout_vector_symbol(ce.char, depth, rgb)
        gm = measure_glyph(ce.wmf_face, size_pt, ce.italic, ce.bold, ce.char, ce.wmf_byte)
        cmd = GlyphCmd(0.0, 0.0, ce.wmf_face, size_pt, ce.italic, ce.bold, ce.wmf_byte, gm.advance, rgb)
        icorr = max(0.0, gm.ink_right - gm.advance + (size_pt * UNITS_PER_PT * 0.04 if ce.italic else 0.0))
        return LayoutBox(
            width=float(gm.advance),
            ascent=float(max(gm.ascent, gm.ink_top)),
            descent=float(max(gm.descent, gm.ink_bottom)),
            ink_top=float(gm.ink_top),
            ink_bottom=float(gm.ink_bottom),
            cmds=[cmd],
            atom_kind=ce.atom_kind,
            italic_corr=icorr,
        )

    def _layout_node(self, node: MathNode, depth: int, rgb: tuple[int, int, int], frac_depth: int) -> LayoutBox:
        em = self._em(depth)
        pt = self._pt_for_depth(depth)

        if isinstance(node, Row):
            return self._layout_row(node, depth, rgb, frac_depth)

        if isinstance(node, ColorSpan):
            return self._layout_row(node.inner, depth, node.rgb, frac_depth)

        if isinstance(node, Space):
            w = max(0.0, node.em * em)
            return LayoutBox(w, em * 0.70, em * 0.18, 0.0, 0.0, [], "ORD")

        if isinstance(node, Sym):
            if len(node.text) == 1:
                return self._layout_single_char(node.text, node.role, pt, rgb, depth)
            sub_boxes = [self._layout_single_char(ch, node.role, pt, rgb, depth) for ch in node.text]
            x = 0.0
            cmds: list[DrawCmd] = []
            max_asc = em * 0.70
            max_desc = em * 0.18
            max_it = 0.0
            max_ib = 0.0
            for sb in sub_boxes:
                cmds.extend(sb.shifted(x, 0.0))
                x += sb.width
                max_asc = max(max_asc, sb.ascent)
                max_desc = max(max_desc, sb.descent)
                max_it = max(max_it, sb.ink_top)
                max_ib = max(max_ib, sb.ink_bottom)
            return LayoutBox(x, max_asc, max_desc, max_it, max_ib, cmds, "ORD", sub_boxes[-1].italic_corr if sub_boxes else 0.0)

        if isinstance(node, Frac):
            if node.slash:
                return self._layout_row(Row([node.num, Sym("/", role="func"), node.den]), depth, rgb, frac_depth)

            sub_d = depth + 1 if node.small else depth
            n_box = self._layout_row(node.num, sub_d, rgb, frac_depth + 1)
            d_box = self._layout_row(node.den, sub_d, rgb, frac_depth + 1)

            axis = self._axis(depth)
            bar_thick = max(14.0, em * (0.040 if frac_depth > 0 else 0.050))
            overhang = em * 0.08
            min_gap = max(bar_thick * 1.15, em * 0.08)

            content_w = max(n_box.width, d_box.width)
            bar_w = content_w + 2 * overhang
            outer_margin = em * 0.04
            total_w = bar_w + 2 * outer_margin

            num_base_y = min(
                -axis - bar_thick * 0.5 - min_gap - max(n_box.ink_bottom, n_box.descent * 0.35),
                -em * 0.35,
            )
            den_base_y = max(
                -axis + bar_thick * 0.5 + min_gap + max(d_box.ink_top, d_box.ascent * 0.72),
                em * 0.62,
            )

            nx = outer_margin + (bar_w - n_box.width) / 2.0
            dx = outer_margin + (bar_w - d_box.width) / 2.0

            cmds = []
            cmds.extend(n_box.shifted(nx, num_base_y))
            cmds.extend(d_box.shifted(dx, den_base_y))
            cmds.append(LineCmd(outer_margin, -axis, outer_margin + bar_w, -axis, bar_thick, rgb))

            asc = max(-num_base_y + n_box.ascent, axis + bar_thick)
            desc = max(den_base_y + d_box.descent, 0.0)
            ink_t = max(-num_base_y + n_box.ink_top, axis + bar_thick * 0.5)
            ink_b = max(den_base_y + d_box.ink_bottom, 0.0)
            return LayoutBox(total_w, asc, desc, ink_t, ink_b, cmds, "ORD")

        if isinstance(node, Root):
            rad = self._layout_row(node.radicand, depth, rgb, frac_depth)
            stroke = max(15.0, em * 0.052)
            v_gap = max(stroke * 1.5, em * 0.14)
            h_pad = em * 0.08

            rad_top = max(rad.ink_top, rad.ascent * 0.82)
            rad_bot = max(rad.ink_bottom, rad.descent * 0.65)
            bar_y = -(rad_top + v_gap + stroke * 0.5)
            bottom_y = max(rad_bot + em * 0.06, em * 0.10)
            total_rad_h = bottom_y - bar_y

            hook_w = max(em * 0.56, min(em * 0.78, total_rad_h * 0.46))
            x_left = em * 0.04
            if node.index is not None and node.index.items:
                idx_box = self._layout_row(node.index, depth + 1, rgb, frac_depth)
                idx_x = em * 0.04
                hook_start_x = max(x_left, idx_x + idx_box.width - hook_w * 0.36)
            else:
                idx_box = None
                hook_start_x = x_left

            p_x0 = hook_start_x
            p_x1 = hook_start_x + hook_w * 0.22
            p_x2 = hook_start_x + hook_w * 0.56
            p_x3 = hook_start_x + hook_w
            rad_x = p_x3 + h_pad * 0.6
            bar_end_x = rad_x + rad.width + h_pad

            knee_y = bar_y + total_rad_h * 0.58
            tick_y = knee_y + total_rad_h * 0.07

            poly_pts = [
                (p_x0, tick_y - stroke * 0.4),
                (p_x1, knee_y - stroke * 0.7),
                (p_x2, bottom_y - stroke * 2.1),
                (p_x3 - stroke * 0.35, bar_y - stroke * 0.5),
                (bar_end_x, bar_y - stroke * 0.5),
                (bar_end_x, bar_y + stroke * 0.5),
                (p_x3 + stroke * 0.35, bar_y + stroke * 0.5),
                (p_x2 + stroke * 0.45, bottom_y),
                (p_x2 - stroke * 0.35, bottom_y),
                (p_x1 - stroke * 0.45, knee_y + stroke * 0.6),
                (p_x0 + stroke * 0.25, tick_y + stroke * 0.45),
            ]
            cmds = [PolyCmd(poly_pts, rgb)]
            cmds.extend(rad.shifted(rad_x, 0.0))

            asc = max(rad.ascent, -bar_y + stroke)
            desc = max(rad.descent, bottom_y)
            if idx_box is not None:
                idx_y = knee_y - em * 0.12 - idx_box.descent
                cmds.extend(idx_box.shifted(em * 0.04, idx_y))
                asc = max(asc, -idx_y + idx_box.ascent)

            total_w = bar_end_x + em * 0.05
            return LayoutBox(total_w, asc, desc, asc, desc, cmds, "ORD")

        if isinstance(node, Script):
            if node.base is not None:
                base_box = self._layout_node(node.base, depth, rgb, frac_depth)
            else:
                base_box = LayoutBox(0.0, em * 0.70, em * 0.15, em * 0.50, 0.0, [], "ORD")

            has_sub = node.sub is not None and len(node.sub.items) > 0
            has_sup = node.sup is not None and len(node.sup.items) > 0
            if not has_sub and not has_sup:
                return base_box

            sub_box = self._layout_row(node.sub, depth + 1, rgb, frac_depth) if has_sub else None
            sup_box = self._layout_row(node.sup, depth + 1, rgb, frac_depth) if has_sup else None

            is_tall_base = (base_box.ink_top > em * 0.94) or (base_box.ink_bottom > em * 0.35)
            sup_y = 0.0
            sub_y = 0.0

            if sup_box is not None:
                if is_tall_base:
                    sup_y = -(base_box.ink_top - sup_box.ascent * 0.55)
                else:
                    sup_y = -max(em * 0.44, base_box.ink_top * 0.62)
                sup_y = min(sup_y, -em * 0.36 - sup_box.ink_bottom * 0.5)

            if sub_box is not None:
                if is_tall_base:
                    sub_y = max(em * 0.25, base_box.ink_bottom - sub_box.descent * 0.35)
                else:
                    sub_y = max(em * 0.24, base_box.ink_bottom + sub_box.ink_top * 0.25)

            if sup_box is not None and sub_box is not None:
                sup_bottom = sup_y + max(sup_box.ink_bottom, sup_box.descent * 0.5)
                sub_top = sub_y - max(sub_box.ink_top, sub_box.ascent * 0.75)
                min_sep = em * 0.12
                if sub_top - sup_bottom < min_sep:
                    push = (min_sep - (sub_top - sup_bottom)) / 2.0
                    sup_y -= push
                    sub_y += push

            cmds = list(base_box.cmds)
            sup_x = base_box.width + max(em * 0.045, base_box.italic_corr * 0.6)
            sub_x = base_box.width + em * 0.02
            right_edge = base_box.width

            asc = base_box.ascent
            desc = base_box.descent
            ink_t = base_box.ink_top
            ink_b = base_box.ink_bottom

            if sup_box is not None:
                cmds.extend(sup_box.shifted(sup_x, sup_y))
                right_edge = max(right_edge, sup_x + sup_box.width)
                asc = max(asc, -sup_y + sup_box.ascent)
                ink_t = max(ink_t, -sup_y + sup_box.ink_top)

            if sub_box is not None:
                cmds.extend(sub_box.shifted(sub_x, sub_y))
                right_edge = max(right_edge, sub_x + sub_box.width)
                desc = max(desc, sub_y + sub_box.descent)
                ink_b = max(ink_b, sub_y + sub_box.ink_bottom)

            return LayoutBox(right_edge + em * 0.03, asc, desc, ink_t, ink_b, cmds, "ORD")

        if isinstance(node, Fence):
            inner = self._layout_row(node.inner, depth, rgb, frac_depth)
            L = node.left if node.left and node.left != "." else ""
            R = node.right if node.right and node.right != "." else ""

            axis = self._axis(depth)
            top_reach = max(inner.ink_top, inner.ascent * 0.82, em * 0.68)
            bot_reach = max(inner.ink_bottom, inner.descent * 0.80, em * 0.18)
            half_span = max(top_reach - axis, bot_reach + axis) + em * 0.08

            is_tall = (
                half_span > em * 0.76
                or L in ("{", "}", "⟨", "⟩", "⌊", "⌈", "‖")
                or R in ("{", "}", "⟨", "⟩", "⌋", "⌉", "‖")
            )
            if not is_tall:
                parts: list[LayoutBox] = []
                if L:
                    lb = self._layout_single_char(L, "func", pt, rgb, depth)
                    lb.atom_kind = "OPEN"
                    parts.append(lb)
                parts.append(inner)
                if R:
                    rb = self._layout_single_char(R, "func", pt, rgb, depth)
                    rb.atom_kind = "CLOSE"
                    parts.append(rb)
                x = 0.0
                cmds = []
                asc, desc, it, ib = inner.ascent, inner.descent, inner.ink_top, inner.ink_bottom
                for p in parts:
                    cmds.extend(p.shifted(x, 0.0))
                    x += p.width
                    asc = max(asc, p.ascent)
                    desc = max(desc, p.descent)
                    it = max(it, p.ink_top)
                    ib = max(ib, p.ink_bottom)
                return LayoutBox(x, asc, desc, it, ib, cmds, "ORD")

            y_top = -axis - half_span
            y_bot = -axis + half_span
            cmds = []
            x = 0.0
            if L:
                lw, lcmds = self._draw_stretchy_delim(L, y_top, y_bot, em, rgb)
                cmds.extend(self._shift_cmds(lcmds, x, 0.0))
                x += lw + em * 0.05
            cmds.extend(inner.shifted(x, 0.0))
            x += inner.width
            if R:
                x += em * 0.05
                rw, rcmds = self._draw_stretchy_delim(R, y_top, y_bot, em, rgb)
                cmds.extend(self._shift_cmds(rcmds, x, 0.0))
                x += rw

            asc = max(inner.ascent, -y_top + em * 0.04)
            desc = max(inner.descent, y_bot + em * 0.04)
            return LayoutBox(x, asc, desc, -y_top, max(0.0, y_bot), cmds, "ORD")

        if isinstance(node, Matrix):
            nrows = len(node.rows)
            ncols = max((len(r) for r in node.rows), default=1)
            if nrows == 0:
                return LayoutBox(0.0, em * 0.7, em * 0.2, 0.0, 0.0, [], "ORD")

            grid: list[list[LayoutBox]] = []
            col_widths = [0.0] * ncols
            row_ascs = [em * 0.70] * nrows
            row_descs = [em * 0.22] * nrows

            for ri, r in enumerate(node.rows):
                g_row: list[LayoutBox] = []
                for ci in range(ncols):
                    cell = r[ci] if ci < len(r) else Row([])
                    cb = self._layout_row(cell, depth, rgb, frac_depth)
                    g_row.append(cb)
                    col_widths[ci] = max(col_widths[ci], cb.width)
                    row_ascs[ri] = max(row_ascs[ri], cb.ascent)
                    row_descs[ri] = max(row_descs[ri], cb.descent)
                grid.append(g_row)

            row_gap = em * 0.32
            col_gap = em * (0.28 if (node.col_aligns and ncols >= 3) else 0.92)

            total_h = sum(row_ascs) + sum(row_descs) + max(0, nrows - 1) * row_gap
            axis = self._axis(depth)
            top_y = -axis - total_h / 2.0

            col_xs = [0.0] * ncols
            cur_x = 0.0
            for ci in range(ncols):
                col_xs[ci] = cur_x
                cur_x += col_widths[ci] + (col_gap if ci + 1 < ncols else 0.0)
            total_w = cur_x

            cmds = []
            cur_y = top_y
            for ri in range(nrows):
                base_y = cur_y + row_ascs[ri]
                for ci in range(ncols):
                    cb = grid[ri][ci]
                    align = (
                        node.col_aligns[ci]
                        if (node.col_aligns and ci < len(node.col_aligns))
                        else node.halign
                    )
                    if align == "left":
                        dx = col_xs[ci]
                    elif align == "right":
                        dx = col_xs[ci] + (col_widths[ci] - cb.width)
                    else:
                        dx = col_xs[ci] + (col_widths[ci] - cb.width) / 2.0
                    cmds.extend(cb.shifted(dx, base_y))
                cur_y += row_ascs[ri] + row_descs[ri] + row_gap

            asc = max(em * 0.70, -top_y)
            desc = max(em * 0.20, top_y + total_h)
            return LayoutBox(total_w, asc, desc, asc, desc, cmds, "ORD")

        if isinstance(node, BigOp):
            has_lo = node.lower is not None and len(node.lower.items) > 0
            has_hi = node.upper is not None and len(node.upper.items) > 0
            lo_box = self._layout_row(node.lower, depth + 1, rgb, frac_depth) if has_lo else None
            hi_box = self._layout_row(node.upper, depth + 1, rgb, frac_depth) if has_hi else None

            if node.op == "lim" or node.op.isalpha():
                op_box = self._layout_node(Sym(node.op, role="func"), depth, rgb, frac_depth)
                use_underover = True
            else:
                sym_pt = pt * (self.sym_pct / 100.0)
                raw_op = self._layout_single_char(node.op, "auto", sym_pt, rgb, depth)
                axis = self._axis(depth)
                op_mid = (raw_op.ink_bottom - raw_op.ink_top) / 2.0
                shift_y = -axis - op_mid
                op_box = LayoutBox(
                    raw_op.width,
                    max(em * 0.75, raw_op.ink_top - shift_y + em * 0.06),
                    max(em * 0.25, raw_op.ink_bottom + shift_y + em * 0.06),
                    raw_op.ink_top - shift_y,
                    max(0.0, raw_op.ink_bottom + shift_y),
                    raw_op.shifted(0.0, shift_y),
                    "ORD",
                )
                # OUT-03E: Exact same limits_mode formula as MTEFEncoder!
                use_underover = (
                    True
                    if node.limits_mode == "underover"
                    else (False if node.limits_mode == "subsup" else (node.op != "∫"))
                )

            if not use_underover:
                cmds = list(op_box.cmds)
                right_edge = op_box.width
                asc, desc = op_box.ascent, op_box.descent
                if hi_box is not None:
                    hx = op_box.width + em * 0.06
                    hy = -op_box.ink_top + hi_box.ascent * 0.55
                    cmds.extend(hi_box.shifted(hx, hy))
                    right_edge = max(right_edge, hx + hi_box.width)
                    asc = max(asc, -hy + hi_box.ascent)
                if lo_box is not None:
                    lx = max(op_box.width * 0.72, op_box.width - em * 0.04)
                    ly = op_box.ink_bottom + lo_box.ascent * 0.35
                    cmds.extend(lo_box.shifted(lx, ly))
                    right_edge = max(right_edge, lx + lo_box.width)
                    desc = max(desc, ly + lo_box.descent)
                return LayoutBox(right_edge + em * 0.08, asc, desc, asc, desc, cmds, "ORD")

            total_w = max(
                op_box.width,
                lo_box.width if lo_box else 0.0,
                hi_box.width if hi_box else 0.0,
            )
            cmds = []
            cmds.extend(op_box.shifted((total_w - op_box.width) / 2.0, 0.0))
            asc, desc = op_box.ascent, op_box.descent
            gap = em * 0.10
            if hi_box is not None:
                hy = -op_box.ink_top - gap - hi_box.descent
                cmds.extend(hi_box.shifted((total_w - hi_box.width) / 2.0, hy))
                asc = max(asc, -hy + hi_box.ascent)
            if lo_box is not None:
                ly = op_box.ink_bottom + gap + lo_box.ascent
                cmds.extend(lo_box.shifted((total_w - lo_box.width) / 2.0, ly))
                desc = max(desc, ly + lo_box.descent)
            return LayoutBox(total_w + em * 0.08, asc, desc, asc, desc, cmds, "ORD")

        if isinstance(node, Accent):
            base = self._layout_row(node.base, depth, rgb, frac_depth)
            cmds = list(base.cmds)
            stroke = max(14.0, em * 0.048)
            gap = em * 0.11
            top_y = -max(base.ink_top, em * 0.48) - gap
            w = max(base.width, em * 0.35)
            x0, x1 = em * 0.02, w - em * 0.02

            k = node.kind
            if k == "overline":
                cmds.append(LineCmd(x0, top_y, x1, top_y, stroke, rgb))
                return LayoutBox(w, max(base.ascent, -top_y + stroke * 2), base.descent, -top_y + stroke, base.ink_bottom, cmds, "ORD")

            if k == "underline":
                uy = max(base.ink_bottom, em * 0.08) + gap
                cmds.append(LineCmd(x0, uy, x1, uy, stroke, rgb))
                return LayoutBox(w, base.ascent, max(base.descent, uy + stroke * 2), base.ink_top, uy + stroke, cmds, "ORD")

            if k in ("vec", "lvec", "lrvec"):
                ay = top_y - stroke * 1.2
                head_len = min(em * 0.28, max(em * 0.18, (x1 - x0) * 0.38))
                head_h = em * 0.11
                shaft_l = x0 + (head_len * 0.6 if k in ("lvec", "lrvec") else 0.0)
                shaft_r = x1 - (head_len * 0.6 if k in ("vec", "lrvec") else 0.0)
                cmds.append(LineCmd(shaft_l, ay, shaft_r, ay, stroke, rgb))
                if k in ("vec", "lrvec"):
                    cmds.append(PolyCmd([
                        (x1, ay),
                        (x1 - head_len, ay - head_h),
                        (x1 - head_len * 0.72, ay),
                        (x1 - head_len, ay + head_h),
                    ], rgb))
                if k in ("lvec", "lrvec"):
                    cmds.append(PolyCmd([
                        (x0, ay),
                        (x0 + head_len, ay - head_h),
                        (x0 + head_len * 0.72, ay),
                        (x0 + head_len, ay + head_h),
                    ], rgb))
                new_asc = max(base.ascent, -ay + head_h + stroke)
                return LayoutBox(w, new_asc, base.descent, new_asc, base.ink_bottom, cmds, "ORD")

            if k == "hat":
                peak_y = top_y - em * 0.15
                cx = (x0 + x1) / 2.0
                poly = [
                    (x0, top_y + stroke * 0.4),
                    (cx, peak_y - stroke * 0.6),
                    (x1, top_y + stroke * 0.4),
                    (x1, top_y + stroke * 1.2),
                    (cx, peak_y + stroke * 0.5),
                    (x0, top_y + stroke * 1.2),
                ]
                cmds.append(PolyCmd(poly, rgb))
                new_asc = max(base.ascent, -peak_y + stroke * 2)
                return LayoutBox(w, new_asc, base.descent, new_asc, base.ink_bottom, cmds, "ORD")

            if k == "arc":
                arch_h = em * 0.15
                steps = 16
                pts_top, pts_bot = [], []
                for s in range(steps + 1):
                    t = s / steps
                    px = x0 + (x1 - x0) * t
                    py = top_y - arch_h * (1.0 - (2.0 * t - 1.0) ** 2)
                    th = stroke * (0.45 + 0.55 * (1.0 - (2.0 * t - 1.0) ** 2))
                    pts_top.append((px, py - th * 0.5))
                    pts_bot.append((px, py + th * 0.5))
                cmds.append(PolyCmd(pts_top + list(reversed(pts_bot)), rgb))
                new_asc = max(base.ascent, -(top_y - arch_h) + stroke * 2)
                return LayoutBox(w, new_asc, base.descent, new_asc, base.ink_bottom, cmds, "ORD")

            if k == "tilde":
                amp = em * 0.055
                steps = 16
                pts_top, pts_bot = [], []
                for s in range(steps + 1):
                    t = s / steps
                    px = x0 + (x1 - x0) * t
                    py = top_y - amp - amp * math.sin(2 * math.pi * t)
                    pts_top.append((px, py - stroke * 0.5))
                    pts_bot.append((px, py + stroke * 0.5))
                cmds.append(PolyCmd(pts_top + list(reversed(pts_bot)), rgb))
                new_asc = max(base.ascent, -(top_y - 2 * amp) + stroke * 2)
                return LayoutBox(w, new_asc, base.descent, new_asc, base.ink_bottom, cmds, "ORD")

            if k in ("dot", "ddot"):
                r = max(14.0, em * 0.048)
                cy = top_y - r
                if k == "dot":
                    cmds.append(self._circle_poly(w / 2.0, cy, r, rgb))
                else:
                    cmds.append(self._circle_poly(w / 2.0 - em * 0.12, cy, r, rgb))
                    cmds.append(self._circle_poly(w / 2.0 + em * 0.12, cy, r, rgb))
                new_asc = max(base.ascent, -cy + r * 2)
                return LayoutBox(w, new_asc, base.descent, new_asc, base.ink_bottom, cmds, "ORD")

            return base

        return LayoutBox(0.0, em * 0.70, em * 0.18, 0.0, 0.0, [], "ORD")

    def _shift_cmds(self, cmds: list[DrawCmd], dx: float, dy: float) -> list[DrawCmd]:
        return LayoutBox(0, 0, 0, 0, 0, cmds).shifted(dx, dy)

    def _draw_stretchy_delim(
        self, delim: str, y_top: float, y_bot: float, em: float, rgb: tuple[int, int, int]
    ) -> tuple[float, list[DrawCmd]]:
        """Render smooth vector stretchy delimiters (), [], {}, |, ||, <>, floor/ceil."""
        h = max(em * 0.8, y_bot - y_top)
        stroke = max(15.0, em * 0.052)

        if delim == "|":
            w = em * 0.24
            cx = w / 2.0
            return w, [LineCmd(cx, y_top, cx, y_bot, stroke, rgb)]

        if delim == "‖":
            w = em * 0.38
            return w, [
                LineCmd(w * 0.30, y_top, w * 0.30, y_bot, stroke, rgb),
                LineCmd(w * 0.70, y_top, w * 0.70, y_bot, stroke, rgb),
            ]

        if delim in ("[", "]", "⌊", "⌋", "⌈", "⌉"):
            w = max(em * 0.28, min(em * 0.38, h * 0.16))
            spine_x = stroke * 0.8 if delim in ("[", "⌊", "⌈") else w - stroke * 0.8
            tip_x = w - em * 0.02 if delim in ("[", "⌊", "⌈") else em * 0.02
            cmds: list[DrawCmd] = [LineCmd(spine_x, y_top, spine_x, y_bot, stroke * 1.15, rgb)]
            if delim in ("[", "]", "⌈", "⌉"):
                cmds.append(LineCmd(spine_x, y_top + stroke * 0.5, tip_x, y_top + stroke * 0.5, stroke, rgb))
            if delim in ("[", "]", "⌊", "⌋"):
                cmds.append(LineCmd(spine_x, y_bot - stroke * 0.5, tip_x, y_bot - stroke * 0.5, stroke, rgb))
            return w, cmds

        if delim in ("⟨", "⟩"):
            w = max(em * 0.34, min(em * 0.52, h * 0.22))
            ym = (y_top + y_bot) / 2.0
            x_tip, x_end = (em * 0.04, w - em * 0.04) if delim == "⟨" else (w - em * 0.04, em * 0.04)
            return w, [
                LineCmd(x_end, y_top, x_tip, ym, stroke, rgb),
                LineCmd(x_tip, ym, x_end, y_bot, stroke, rgb),
            ]

        if delim in ("(", ")"):
            w = max(em * 0.30, min(em * 0.52, h * 0.17 + em * 0.12))
            steps = 24
            outer_pts, inner_pts = [], []
            for k in range(steps + 1):
                t = k / steps
                u = 2.0 * t - 1.0
                py = y_top + h * t
                arch = 1.0 - u * u
                thick = stroke * (0.38 + 1.25 * arch)
                if delim == "(":
                    x_mid = w - em * 0.04 - (w - em * 0.10) * (arch ** 0.82)
                    outer_pts.append((x_mid - thick * 0.5, py))
                    inner_pts.append((x_mid + thick * 0.5, py))
                else:
                    x_mid = em * 0.04 + (w - em * 0.10) * (arch ** 0.82)
                    outer_pts.append((x_mid + thick * 0.5, py))
                    inner_pts.append((x_mid - thick * 0.5, py))
            return w, [PolyCmd(outer_pts + list(reversed(inner_pts)), rgb)]

        if delim in ("{", "}"):
            w = max(em * 0.40, min(em * 0.58, h * 0.15 + em * 0.20))
            ym = (y_top + y_bot) / 2.0
            hook_h = min(h * 0.20, em * 0.26)
            cusp_h = min(h * 0.18, em * 0.24)
            stem_th = stroke * 1.20
            is_open = delim == "{"

            def map_x(nx: float) -> float:
                margin = em * 0.03
                span = w - 2 * margin
                return (margin + nx * span) if is_open else (w - margin - nx * span)

            half_samples: list[tuple[float, float, float]] = []
            for s in range(11):
                ang = (s / 10.0) * (math.pi / 2.0)
                nx = 0.94 - 0.44 * math.sin(ang)
                py = y_top + hook_h * (1.0 - math.cos(ang))
                th = stroke * (0.42 + 0.78 * math.sin(ang))
                half_samples.append((nx, py, th))
            stem_end_y = ym - cusp_h
            if stem_end_y > y_top + hook_h + 4:
                half_samples.append((0.50, stem_end_y, stem_th))
            c_start_y = max(y_top + hook_h, stem_end_y)
            for s in range(1, 11):
                ang = (s / 10.0) * (math.pi / 2.0)
                nx = 0.06 + 0.44 * math.cos(ang)
                py = c_start_y + (ym - c_start_y) * math.sin(ang)
                th = stem_th * (1.0 - 0.48 * (math.sin(ang) ** 1.6))
                half_samples.append((nx, py, th))

            full_samples = list(half_samples)
            for nx, py, th in reversed(half_samples[:-1]):
                full_samples.append((nx, ym + (ym - py), th))

            left_side, right_side = [], []
            n_pts = len(full_samples)
            for idx in range(n_pts):
                cx = map_x(full_samples[idx][0])
                cy = full_samples[idx][1]
                th = full_samples[idx][2]
                p_prev = full_samples[max(0, idx - 1)]
                p_next = full_samples[min(n_pts - 1, idx + 1)]
                tx = map_x(p_next[0]) - map_x(p_prev[0])
                ty = p_next[1] - p_prev[1]
                tlen = math.hypot(tx, ty) or 1.0
                ox = -ty / tlen * (th * 0.5)
                oy = tx / tlen * (th * 0.5)
                left_side.append((cx + ox, cy + oy))
                right_side.append((cx - ox, cy - oy))
            return w, [PolyCmd(left_side + list(reversed(right_side)), rgb)]

        return em * 0.25, []
