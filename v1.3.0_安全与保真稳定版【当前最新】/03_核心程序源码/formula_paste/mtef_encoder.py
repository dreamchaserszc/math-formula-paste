"""Clean-room MTEF v5 Binary Stream Encoder for MathType 7.x compatibility.

Fixes:
  - OUT-03A: Exact delimiter pair & interval encoding (covering (), [], {}, ||, ‖‖, ⟨⟩, ⌊⌋, ⌈⌉,
             single-sided fences, and all 5 TM_INTERVAL open/half-open interval variations [), (], ][, [[, ]]);
             rejects unrepresentable mismatched pairs via is_supported_fence_pair().
  - OUT-03B: Single-char embellishments (dot, ddot, prime) validated upfront so compound bases never silently drop dots.
  - OUT-03C: Styles 9 (TF_LCGREEK_BOLD = Symbol Bold+Italic) and 10 (TF_SYMBOL_BOLD = Symbol Bold) preserve bold Greek/operators.
  - OUT-03D: Per-column matrix alignment encoded via nested column PILEs when col_aligns has mixed left/center/right specs.
  - OUT-03E: BigOp variation bit 0x0040 driven directly by limits_mode (synchronizing \\int\\limits & \\sum\\nolimits with WMF).
  - OUT-03F: Explicit Space nodes encoded with distinct Unicode space MTCodes (U+2009, U+2005, U+2004, U+2003).
  - OUT-05: Resets self._colors at the start of every encode() call so encoder reuse never produces dangling color IDs.
"""

from __future__ import annotations
import struct
from typing import Optional

from .ast_nodes import (
    Accent,
    BigOp,
    ColorSpan,
    Fence,
    FormulaTooLargeError,
    Frac,
    MathNode,
    Matrix,
    Root,
    Row,
    Script,
    Space,
    Sym,
    UnsupportedMathStructureError,
    ensure_row,
)
from .symbols import TF_EXPAND, TF_TEXT, resolve_char

# Record Tags
END = 0
LINE = 1
CHAR = 2
TMPL = 3
PILE = 4
MATRIX = 5
EMBELL = 6
SIZE = 9
FULL = 10
SUB = 11
SUB2 = 12
SYM = 13
SUBSYM = 14
COLOR = 15
COLOR_DEF = 16
FONT_DEF = 17
EQN_PREFS = 18
ENCODING_DEF = 19

# Option flags
OPT_LINE_NULL = 0x01
OPT_CHAR_EMBELL = 0x01
OPT_CHAR_FUNC = 0x02
OPT_CHAR_ENC_8 = 0x04
OPT_CHAR_ENC_16 = 0x10

# Template Selectors
TM_ANGLE = 0
TM_PAREN = 1
TM_BRACE = 2
TM_BRACK = 3
TM_BAR = 4
TM_DBAR = 5
TM_FLOOR = 6
TM_CEILING = 7
TM_INTERVAL = 9
TM_ROOT = 10
TM_FRACT = 11
TM_UBAR = 12
TM_OBAR = 13
TM_INTOP = 21
TM_SUMOP = 22
TM_LIM = 23
TM_SUB = 27
TM_SUP = 28
TM_SUBSUP = 29
TM_VEC = 31
TM_TILDE = 32
TM_HAT = 33
TM_ARC = 34

# Exact matched fence pairs -> (selector, left_mtcode, right_mtcode)
MATCHED_FENCE_TEMPLATES: dict[tuple[str, str], tuple[int, int, int]] = {
    ("(", ")"): (TM_PAREN, 0x0028, 0x0029),
    ("[", "]"): (TM_BRACK, 0x005B, 0x005D),
    ("{", "}"): (TM_BRACE, 0x007B, 0x007D),
    ("|", "|"): (TM_BAR, 0x007C, 0x007C),
    ("‖", "‖"): (TM_DBAR, 0x2016, 0x2016),
    ("⟨", "⟩"): (TM_ANGLE, 0x2329, 0x232A),
    ("⌊", "⌋"): (TM_FLOOR, 0x230A, 0x230B),
    ("⌈", "⌉"): (TM_CEILING, 0x2308, 0x2309),
}

# Single-sided fences: (L, '.') or ('.', R)
LEFT_ONLY_FENCES: dict[str, tuple[int, int]] = {
    "(": (TM_PAREN, 0x0028),
    "[": (TM_BRACK, 0x005B),
    "{": (TM_BRACE, 0x007B),
    "|": (TM_BAR, 0x007C),
    "‖": (TM_DBAR, 0x2016),
    "⟨": (TM_ANGLE, 0x2329),
    "⌊": (TM_FLOOR, 0x230A),
    "⌈": (TM_CEILING, 0x2308),
}
RIGHT_ONLY_FENCES: dict[str, tuple[int, int]] = {
    ")": (TM_PAREN, 0x0029),
    "]": (TM_BRACK, 0x005D),
    "}": (TM_BRACE, 0x007D),
    "|": (TM_BAR, 0x007C),
    "‖": (TM_DBAR, 0x2016),
    "⟩": (TM_ANGLE, 0x232A),
    "⌋": (TM_FLOOR, 0x230B),
    "⌉": (TM_CEILING, 0x2309),
}

# All 5 MTEF v5 TM_INTERVAL variations: (L, R) -> (variation_code, left_mtcode, right_mtcode)
INTERVAL_FENCE_TEMPLATES: dict[tuple[str, str], tuple[int, int, int]] = {
    ("[", ")"): (0x0012, 0x005B, 0x0029),  # tvINTV_LBRP: [a, b)
    ("(", "]"): (0x0030, 0x0028, 0x005D),  # tvINTV_LPRB: (a, b]
    ("]", "["): (0x0023, 0x005D, 0x005B),  # tvINTV_RBLB: ]a, b[
    ("[", "["): (0x0022, 0x005B, 0x005B),  # tvINTV_LBLB: [a, b[
    ("]", "]"): (0x0033, 0x005D, 0x005D),  # tvINTV_RBRB: ]a, b]
}


def is_supported_fence_pair(left: str, right: str) -> bool:
    """Return True iff (left, right) can be encoded in MTEF v5 without losing either delimiter."""
    L = left or "."
    R = right or "."
    if L == "." and R == ".":
        return True
    if (L, R) in MATCHED_FENCE_TEMPLATES or (L, R) in INTERVAL_FENCE_TEMPLATES:
        return True
    if R == "." and L in LEFT_ONLY_FENCES:
        return True
    if L == "." and R in RIGHT_ONLY_FENCES:
        return True
    return False


# Exact 30 spacing parameters (in % or pt, unit=4 is %) for standard mathematical typography
DEFAULT_SPACES_30: list[tuple[int, str]] = [
    (4, "150"),   # 0 LineSpacing
    (4, "150"),   # 1 MatrixRowSpacing
    (4, "100"),   # 2 MatrixColSpacing
    (4, "45"),    # 3 SuperscriptHeight
    (4, "25"),    # 4 SubscriptDepth
    (4, "8"),     # 5 SubSupGap
    (4, "25"),    # 6 LimHeight
    (4, "100"),   # 7 LimDepth
    (4, "100"),   # 8 LimLineSpacing
    (4, "35"),    # 9 NumerHeight
    (4, "100"),   # 10 DenomDepth
    (4, "8"),     # 11 FractBarOver
    (4, "5"),     # 12 FractBarThick
    (4, "2.5"),   # 13 SubFractBarThick
    (4, "8"),     # 14 FractGap
    (4, "8"),     # 15 FenceOver
    (4, "100"),   # 16 OperSpacing
    (4, "100"),   # 17 NonOperSpacing
    (4, "0"),     # 18 CharWidth
    (4, "8"),     # 19 MinGap
    (4, "17"),    # 20 VertRadGap
    (4, "8"),     # 21 HorizRadGap
    (4, "100"),   # 22 RadWidth
    (4, "12.5"),  # 23 EmbellGap
    (4, "45"),    # 24 PrimeHeight
    (4, "5"),     # 25 BoxStrokeThick
    (4, "5"),     # 26 StrikeThruThick
    (4, "5"),     # 27 MatrixLineThick
    (4, "5"),     # 28 RadStrokeThick
    (4, "10"),    # 29 HorizFenceGap
]

# 12 Standard Styles: (font_def_index, style_bits: 0=plain, 1=bold, 2=italic, 3=bold+italic)
DEFAULT_STYLES_12: list[tuple[int, int]] = [
    (1, 0),  # 1 Text: Times New Roman
    (1, 0),  # 2 Function: Times New Roman
    (1, 2),  # 3 Variable: Times New Roman Italic
    (2, 2),  # 4 LCGreek: Symbol Italic
    (2, 0),  # 5 UCGreek: Symbol
    (2, 0),  # 6 Symbol: Symbol
    (1, 1),  # 7 Vector: Times New Roman Bold
    (1, 0),  # 8 Number: Times New Roman
    (2, 3),  # 9 LCGreekBold (User1): Symbol Bold+Italic (OUT-03C!)
    (2, 1),  # 10 SymbolBold (User2): Symbol Bold (OUT-03C!)
    (4, 0),  # 11 MTExtra: MT Extra
    (5, 0),  # 12 FarEast: SimSun (宋体)
]


def _pack_nibble_dims(dims: list[tuple[int, str]]) -> bytes:
    nibbles: list[int] = []
    for unit, val_str in dims:
        nibbles.append(unit & 0x0F)
        for ch in val_str:
            if "0" <= ch <= "9":
                nibbles.append(ord(ch) - 48)
            elif ch == ".":
                nibbles.append(0x0A)
            elif ch == "-":
                nibbles.append(0x0B)
            else:
                raise ValueError(f"Unsupported nibble character: {ch!r}")
        nibbles.append(0x0F)
    if len(nibbles) % 2 == 1:
        nibbles.append(0x00)
    return bytes((nibbles[i] << 4) | nibbles[i + 1] for i in range(0, len(nibbles), 2))


def _format_pt(val: float) -> str:
    return f"{val:g}"


def _encode_eqn_prefs(full_pt: float = 10.5, sub_pct: float = 58.0, sub2_pct: float = 42.0) -> bytes:
    out = bytearray([EQN_PREFS, 0x00])
    sizes = [
        (2, _format_pt(full_pt)),
        (4, _format_pt(sub_pct)),
        (4, _format_pt(sub2_pct)),
        (4, "150"),
        (4, "100"),
        (4, "75"),
        (4, "150"),
        (2, "1"),
    ]
    out.append(len(sizes))
    out.extend(_pack_nibble_dims(sizes))
    out.append(len(DEFAULT_SPACES_30))
    out.extend(_pack_nibble_dims(DEFAULT_SPACES_30))
    out.append(len(DEFAULT_STYLES_12))
    for fdef, fstyle in DEFAULT_STYLES_12:
        out.append(fdef)
        if fdef != 0:
            out.append(fstyle)
    return bytes(out)


def _encode_mt_uint(val: int) -> bytes:
    if val < 0xFF:
        return bytes([val])
    return bytes([0xFF, val & 0xFF, (val >> 8) & 0xFF])


def _encode_variation(var_code: int) -> bytes:
    if var_code < 0x80:
        return bytes([var_code])
    return bytes([(var_code & 0x7F) | 0x80, (var_code >> 8) & 0xFF])


class MTEFEncoder:
    """Compiles a MathNode AST into a bit-accurate MTEF v5 byte stream."""

    def __init__(
        self,
        full_pt: float = 10.5,
        sub_pct: float = 58.0,
        sub2_pct: float = 42.0,
        inline: bool = True,
        default_rgb: tuple[int, int, int] = (0, 0, 0),
    ):
        self.full_pt = full_pt
        self.sub_pct = sub_pct
        self.sub2_pct = sub2_pct
        self.inline = inline
        self.default_rgb = default_rgb
        self._colors: list[tuple[int, int, int]] = [default_rgb]

    def _color_index(self, rgb: tuple[int, int, int]) -> tuple[int, Optional[bytes]]:
        for idx, existing in enumerate(self._colors, 1):
            if existing == rgb:
                return idx, None
        self._colors.append(rgb)
        idx = len(self._colors)
        r1000 = round(rgb[0] * 1000 / 255)
        g1000 = round(rgb[1] * 1000 / 255)
        b1000 = round(rgb[2] * 1000 / 255)
        defn = bytes([COLOR_DEF, 0x00]) + struct.pack("<HHH", r1000, g1000, b1000)
        return idx, defn

    def encode(self, root: MathNode) -> bytes:
        # OUT-05 fix: Always reset color table per encode() call!
        self._colors = [self.default_rgb]
        row = ensure_row(root)
        buf = bytearray()

        # 1. MTEF v5 Stream Header: ver=5, platform=1(Win), product=0(MT), ver=7, sub=4, 'DSMT7\0', inline
        buf.extend([0x05, 0x01, 0x00, 0x07, 0x04])
        buf.extend(b"DSMT7\x00")
        buf.append(0x01 if self.inline else 0x00)

        # 2. Encoding & Font Definitions
        buf.append(ENCODING_DEF); buf.extend(b"WinAllBasicCodePages\x00")
        buf.append(FONT_DEF); buf.append(5); buf.extend(b"Times New Roman\x00")  # font 1
        buf.append(FONT_DEF); buf.append(3); buf.extend(b"Symbol\x00")           # font 2
        buf.append(FONT_DEF); buf.append(5); buf.extend(b"Courier New\x00")      # font 3
        buf.append(FONT_DEF); buf.append(4); buf.extend(b"MT Extra\x00")         # font 4
        buf.append(ENCODING_DEF); buf.extend(b"WinAllCodePages\x00")
        buf.append(FONT_DEF); buf.append(6); buf.extend("宋体".encode("gbk") + b"\x00")  # font 5

        # 3. EQN_PREFS
        buf.extend(_encode_eqn_prefs(self.full_pt, self.sub_pct, self.sub2_pct))

        # 4. Top-level FULL size + LINE record
        buf.append(FULL)
        body = self._encode_line_contents(row, script_depth=0, color_idx=1, emit_root_color_def=True)
        buf.extend([LINE, 0x00])
        buf.extend(body)
        buf.append(END)

        # 5. End of MTEF stream
        buf.append(END)
        return bytes(buf)

    def _null_line(self) -> bytes:
        return bytes([LINE, OPT_LINE_NULL])

    def _encode_line(self, row: Optional[Row], script_depth: int, color_idx: int) -> bytes:
        if row is None:
            return self._null_line()
        out = bytearray([LINE, 0x00])
        out.extend(self._encode_line_contents(row, script_depth, color_idx, emit_root_color_def=False))
        out.append(END)
        return bytes(out)

    def _encode_pile(self, lines: list[Row], halign: str, script_depth: int, color_idx: int) -> bytes:
        h_code = {"left": 1, "center": 2, "right": 3}.get(halign, 2)
        # PILE(4): options=0, halign=1..3, valign=1 (center_baseline)
        out = bytearray([PILE, 0x00, h_code, 1])
        for ln in lines:
            out.extend(self._encode_line(ln, script_depth, color_idx))
        out.append(END)
        return bytes(out)

    def _size_tag(self, depth: int) -> int:
        if depth <= 0:
            return FULL
        if depth == 1:
            return SUB
        return SUB2

    def _encode_char_raw(
        self,
        typeface: int,
        mt_code: int,
        font_pos: Optional[int] = None,
        enc_bits: int = 0,
        func_start: bool = False,
        embell_codes: Optional[list[int]] = None,
    ) -> bytes:
        if not (0 <= mt_code <= 0xFFFF):
            raise UnsupportedMathStructureError(f"MTCode 0x{mt_code:X} out of 16-bit MTEF range")
        opts = 0
        if func_start:
            opts |= OPT_CHAR_FUNC
        if enc_bits == 8 and font_pos is not None:
            opts |= OPT_CHAR_ENC_8
        elif enc_bits == 16 and font_pos is not None:
            opts |= OPT_CHAR_ENC_16
        if embell_codes:
            opts |= OPT_CHAR_EMBELL

        tf_byte = (typeface - 128) & 0xFF
        out = bytearray([CHAR, opts, tf_byte])
        out.extend(struct.pack("<H", mt_code))
        if enc_bits == 8 and font_pos is not None:
            out.append(font_pos & 0xFF)
        elif enc_bits == 16 and font_pos is not None:
            out.extend(struct.pack("<H", font_pos & 0xFFFF))
        if embell_codes:
            for code in embell_codes:
                out.extend([EMBELL, 0x00, code])
            out.append(END)
        return bytes(out)

    def _encode_expand_char(self, mt_code: int) -> bytes:
        return self._encode_char_raw(TF_EXPAND, mt_code)

    def _encode_tmpl(self, selector: int, variation: int, sub_bytes: bytes, tmpl_opts: int = 0) -> bytes:
        out = bytearray([TMPL, 0x00, selector & 0xFF])
        out.extend(_encode_variation(variation))
        out.append(tmpl_opts & 0xFF)
        out.extend(sub_bytes)
        out.append(END)
        return bytes(out)

    def _encode_line_contents(
        self,
        row: Row,
        script_depth: int,
        color_idx: int,
        emit_root_color_def: bool = False,
    ) -> bytes:
        out = bytearray()
        if emit_root_color_def:
            r0, g0, b0 = self.default_rgb
            out.extend([COLOR_DEF, 0x00])
            out.extend(struct.pack("<HHH", round(r0 * 1000 / 255), round(g0 * 1000 / 255), round(b0 * 1000 / 255)))
            out.extend([COLOR, 0x01])
        elif row.items:
            out.append(COLOR)
            out.extend(_encode_mt_uint(color_idx))

        for node in row.items:
            out.extend(self._encode_node(node, script_depth, color_idx))
        return bytes(out)

    def _encode_node(self, node: MathNode, depth: int, color_idx: int) -> bytes:
        out = bytearray()

        if isinstance(node, Row):
            for child in node.items:
                out.extend(self._encode_node(child, depth, color_idx))
            return bytes(out)

        if isinstance(node, ColorSpan):
            new_idx, def_bytes = self._color_index(node.rgb)
            if def_bytes:
                out.extend(def_bytes)
            out.append(COLOR)
            out.extend(_encode_mt_uint(new_idx))
            for child in node.inner.items:
                out.extend(self._encode_node(child, depth, new_idx))
            out.append(COLOR)
            out.extend(_encode_mt_uint(color_idx))
            return bytes(out)

        # OUT-03F fix: Distinct Unicode mathematical space MTCodes matching em widths!
        if isinstance(node, Space):
            em = node.em
            if em <= 0.02:
                return b""
            if em >= 1.75:  # \qquad (2 em) -> two U+2003 em-spaces
                sp = self._encode_char_raw(TF_TEXT, 0x2003)
                return sp + sp
            if em >= 0.80:  # \quad (1 em) -> U+2003 em-space
                return self._encode_char_raw(TF_TEXT, 0x2003)
            if em >= 0.45:  # 0.5 em -> U+2002 en-space
                return self._encode_char_raw(TF_TEXT, 0x2002)
            if em >= 0.25:  # \; (5/18 em ~ 0.28) -> U+2004 three-per-em thick space
                return self._encode_char_raw(TF_TEXT, 0x2004)
            if em >= 0.20:  # \: (4/18 em ~ 0.22) -> U+2005 four-per-em medium space
                return self._encode_char_raw(TF_TEXT, 0x2005)
            # \, (3/18 em ~ 0.17) -> U+2009 thin space
            return self._encode_char_raw(TF_TEXT, 0x2009)

        if isinstance(node, Sym):
            text = node.text
            if len(text) > 1 and node.role == "func":
                for i, ch in enumerate(text):
                    ce = resolve_char(ch, role="func")
                    out.extend(self._encode_char_raw(ce.typeface, ce.mt_code, ce.font_pos, ce.enc_bits, func_start=(i == 0)))
                return bytes(out)
            for ch in text:
                ce = resolve_char(ch, role=node.role)
                out.extend(self._encode_char_raw(ce.typeface, ce.mt_code, ce.font_pos, ce.enc_bits, func_start=node.func_start))
            return bytes(out)

        if isinstance(node, Frac):
            var = 0
            if node.small:
                var |= 0x01
            if node.slash:
                var |= 0x02
            sub = bytearray()
            sub.extend(self._encode_line(node.num, depth, color_idx))
            sub.extend(self._encode_line(node.den, depth, color_idx))
            return self._encode_tmpl(TM_FRACT, var, bytes(sub))

        if isinstance(node, Root):
            sub = bytearray()
            sub.extend(self._encode_line(node.radicand, depth, color_idx))
            sub.append(self._size_tag(depth + 1))
            if node.index is not None and node.index.items:
                sub.extend(self._encode_line(node.index, depth + 1, color_idx))
                out.extend(self._encode_tmpl(TM_ROOT, 1, bytes(sub)))
            else:
                sub.extend(self._null_line())
                out.extend(self._encode_tmpl(TM_ROOT, 0, bytes(sub)))
            out.append(self._size_tag(depth))
            return bytes(out)

        if isinstance(node, Script):
            if node.base is not None:
                out.extend(self._encode_node(node.base, depth, color_idx))
            has_sub = node.sub is not None and len(node.sub.items) > 0
            has_sup = node.sup is not None and len(node.sup.items) > 0
            if not has_sub and not has_sup:
                return bytes(out)
            sub = bytearray([self._size_tag(depth + 1)])
            if has_sub and has_sup:
                sub.extend(self._encode_line(node.sub, depth + 1, color_idx))
                sub.extend(self._encode_line(node.sup, depth + 1, color_idx))
                out.extend(self._encode_tmpl(TM_SUBSUP, 0, bytes(sub)))
            elif has_sup:
                sub.extend(self._null_line())
                sub.extend(self._encode_line(node.sup, depth + 1, color_idx))
                out.extend(self._encode_tmpl(TM_SUP, 0, bytes(sub)))
            else:
                sub.extend(self._encode_line(node.sub, depth + 1, color_idx))
                sub.extend(self._null_line())
                out.extend(self._encode_tmpl(TM_SUB, 0, bytes(sub)))
            out.append(self._size_tag(depth))
            return bytes(out)

        # OUT-03A fix: Exact delimiter encoding without conflating mismatched left/right characters!
        if isinstance(node, Fence):
            L = node.left or "."
            R = node.right or "."
            if L == "." and R == ".":
                return self._encode_line_contents(node.inner, depth, color_idx)

            if (L, R) in INTERVAL_FENCE_TEMPLATES:
                var_code, lcode, rcode = INTERVAL_FENCE_TEMPLATES[(L, R)]
                sub = (
                    self._encode_line(node.inner, depth, color_idx)
                    + self._encode_expand_char(lcode)
                    + self._encode_expand_char(rcode)
                )
                return self._encode_tmpl(TM_INTERVAL, var_code, sub)

            if (L, R) in MATCHED_FENCE_TEMPLATES:
                sel, lcode, rcode = MATCHED_FENCE_TEMPLATES[(L, R)]
                sub = (
                    self._encode_line(node.inner, depth, color_idx)
                    + self._encode_expand_char(lcode)
                    + self._encode_expand_char(rcode)
                )
                return self._encode_tmpl(sel, 0x03, sub)

            if R == "." and L in LEFT_ONLY_FENCES:
                sel, lcode = LEFT_ONLY_FENCES[L]
                sub = self._encode_line(node.inner, depth, color_idx) + self._encode_expand_char(lcode)
                return self._encode_tmpl(sel, 0x01, sub)

            if L == "." and R in RIGHT_ONLY_FENCES:
                sel, rcode = RIGHT_ONLY_FENCES[R]
                sub = self._encode_line(node.inner, depth, color_idx) + self._encode_expand_char(rcode)
                return self._encode_tmpl(sel, 0x02, sub)

            raise UnsupportedMathStructureError(f"Unsupported MTEF delimiter pair ({L!r}, {R!r})")

        # OUT-03D fix: Preserve per-column alignments in MTEF when col_aligns has mixed values!
        if isinstance(node, Matrix):
            nrows = len(node.rows)
            ncols = max((len(r) for r in node.rows), default=1)
            if nrows > 128 or ncols > 128:
                raise FormulaTooLargeError(f"Matrix dimensions ({nrows}x{ncols}) exceed MTEF limit (128)")

            eff_aligns = [
                (node.col_aligns[ci] if (node.col_aligns and ci < len(node.col_aligns)) else node.halign)
                for ci in range(ncols)
            ]
            if len(set(eff_aligns)) > 1 and nrows > 1:
                # Encode as 1 x ncols MATRIX where each column cell holds a PILE with that column's exact halign!
                out.extend([MATRIX, 0x00, 1, 2, 1, 1, ncols])
                out.extend(bytes((1 + 4) // 4))
                out.extend(bytes((ncols + 4) // 4))
                for c_idx in range(ncols):
                    col_lines = [r[c_idx] if c_idx < len(r) else Row([]) for r in node.rows]
                    cell_line = bytearray([LINE, 0x00])
                    if color_idx != 1:
                        cell_line.append(COLOR)
                        cell_line.extend(_encode_mt_uint(color_idx))
                    cell_line.extend(self._encode_pile(col_lines, eff_aligns[c_idx], depth, color_idx))
                    cell_line.append(END)
                    out.extend(cell_line)
                out.append(END)
                return bytes(out)

            h_code = {"left": 1, "center": 2, "right": 3}.get(eff_aligns[0] if eff_aligns else node.halign, 2)
            out.extend([MATRIX, 0x00, 1, h_code, 1, nrows, ncols])
            out.extend(bytes((nrows + 4) // 4))
            out.extend(bytes((ncols + 4) // 4))
            for r in node.rows:
                for c_idx in range(ncols):
                    cell = r[c_idx] if c_idx < len(r) else Row([])
                    out.extend(self._encode_line(cell, depth, color_idx))
            out.append(END)
            return bytes(out)

        # OUT-03E fix: Synchronize limits_mode with WMF layout via variation bit 0x40 (tvBO_SUM vs tvBO_INT)!
        if isinstance(node, BigOp):
            has_lo = node.lower is not None and len(node.lower.items) > 0
            has_hi = node.upper is not None and len(node.upper.items) > 0
            if node.op == "lim" or node.op.isalpha():
                var = (0x10 if has_lo else 0) | (0x20 if has_hi else 0)
                sub = bytearray()
                sub.extend(self._encode_line(Row([Sym(node.op, role="func")]), depth, color_idx))
                sub.append(self._size_tag(depth + 1))
                sub.extend(self._encode_line(node.lower, depth + 1, color_idx) if has_lo else self._null_line())
                sub.extend(self._encode_line(node.upper, depth + 1, color_idx) if has_hi else self._null_line())
                out.extend(self._encode_tmpl(TM_LIM, var, bytes(sub)))
                out.append(self._size_tag(depth))
                return bytes(out)

            is_int = node.op == "∫"
            use_underover = (
                True
                if node.limits_mode == "underover"
                else (False if node.limits_mode == "subsup" else (not is_int))
            )
            sel = TM_INTOP if is_int else TM_SUMOP
            var = (0x40 if use_underover else 0x00) | (0x10 if has_lo else 0) | (0x20 if has_hi else 0)
            sub = bytearray()
            sub.extend(self._null_line())
            sub.append(self._size_tag(depth + 1))
            sub.extend(self._encode_line(node.lower, depth + 1, color_idx) if has_lo else self._null_line())
            sub.extend(self._encode_line(node.upper, depth + 1, color_idx) if has_hi else self._null_line())
            sub.append(SYM if depth == 0 else SUBSYM)
            op_row = Row([Sym(node.op)])
            sub.extend(self._encode_line(op_row, depth, color_idx))
            out.extend(self._encode_tmpl(sel, var, bytes(sub)))
            out.append(self._size_tag(depth))
            return bytes(out)

        if isinstance(node, Accent):
            k = node.kind
            if k in ("dot", "ddot", "prime", "dprime"):
                if not (
                    len(node.base.items) == 1
                    and isinstance(node.base.items[0], Sym)
                    and len(node.base.items[0].text) == 1
                ):
                    raise UnsupportedMathStructureError(f"Multi-character \\{k} cannot be encoded in MTEF")
                emb_map = {"dot": 2, "ddot": 3, "prime": 5, "dprime": 6}
                ce = resolve_char(node.base.items[0].text, role=node.base.items[0].role)
                return self._encode_char_raw(ce.typeface, ce.mt_code, ce.font_pos, ce.enc_bits, embell_codes=[emb_map[k]])

            if k == "overline":
                return self._encode_tmpl(TM_OBAR, 0, self._encode_line(node.base, depth, color_idx))
            if k == "underline":
                return self._encode_tmpl(TM_UBAR, 0, self._encode_line(node.base, depth, color_idx))
            if k in ("vec", "lvec", "lrvec"):
                var = 2 if k == "vec" else (1 if k == "lvec" else 3)
                sub = self._encode_line(node.base, depth, color_idx) + self._encode_expand_char(0x20D7)
                return self._encode_tmpl(TM_VEC, var, sub)
            if k == "hat":
                sub = self._encode_line(node.base, depth, color_idx) + self._encode_expand_char(0x0302)
                return self._encode_tmpl(TM_HAT, 0, sub)
            if k == "arc":
                sub = self._encode_line(node.base, depth, color_idx) + self._encode_expand_char(0x2322)
                return self._encode_tmpl(TM_ARC, 0, sub)
            if k == "tilde":
                sub = self._encode_line(node.base, depth, color_idx) + self._encode_expand_char(0x0303)
                return self._encode_tmpl(TM_TILDE, 0, sub)
            raise UnsupportedMathStructureError(f"Unsupported Accent kind={k!r}")

        raise UnsupportedMathStructureError(f"Unsupported AST node in MTEFEncoder: {type(node).__name__}")
