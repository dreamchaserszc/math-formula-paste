"""MathType v5 typeface, encoding, and glyph mapping tables (Times New Roman, Symbol, MT Extra, SimSun).

Standard mathematical symbol slot and character mapping tables:
  - Fixes OUT-R01: '⊙' -> 0x65 (circledot), '⋱' -> 0x4F (downslopeellipsis), '▱' -> 0x59 (parallelogram), '□' -> 0x57 (box).
  - Fixes PAR-07 / OUT-02: Native '∓' -> MT Extra 0x6D (minusplus), Blackboard Bold ℝ,ℤ,ℂ,ℚ,ℕ -> MT Extra 0xA1..0xA5,
    controlled U+1D400..U+1D7FF Mathematical Alphanumeric mapping, and strict UnsupportedSymbolError (zero '?' or &0xFFFF truncation).
  - Fixes OUT-03C: Dedicated bold Greek & bold Symbol style slots (TF_LCGREEK_BOLD=9, TF_SYMBOL_BOLD=10) so MTEF & WMF match.
"""

from __future__ import annotations
from dataclasses import dataclass
from typing import Optional

from .ast_nodes import UnsupportedSymbolError

# MTEF v5 Typeface IDs (1-indexed styles in EQN_PREFS)
TF_TEXT = 1            # Times New Roman, regular
TF_FUNCTION = 2        # Times New Roman, regular (sin, cos, lim, etc.)
TF_VARIABLE = 3        # Times New Roman, italic (Latin variables)
TF_LCGREEK = 4         # Symbol, italic (lowercase Greek)
TF_UCGREEK = 5         # Symbol, regular (uppercase Greek)
TF_SYMBOL = 6          # Symbol, regular (operators, relations, arrows)
TF_VECTOR = 7          # Times New Roman, bold (vectors / bold Latin & digits)
TF_NUMBER = 8          # Times New Roman, regular (digits & decimal point)
TF_LCGREEK_BOLD = 9    # Symbol, bold+italic (bold lowercase Greek: \boldsymbol{\alpha})
TF_SYMBOL_BOLD = 10    # Symbol, bold (bold uppercase Greek & operators: \boldsymbol{\Delta})
TF_MTEXTRA = 11        # MT Extra, regular
TF_FAR_EAST = 12       # SimSun (宋体), regular (Chinese / CJK)
TF_EXPAND = 22         # Special MTEF expandable template slot typeface


@dataclass(frozen=True)
class CharEncoding:
    """Resolved MTEF + WMF font encoding for a single character."""
    char: str
    typeface: int
    mt_code: int
    font_pos: Optional[int]  # 8-bit position for Symbol / MT Extra, or 16-bit GBK for Far East
    enc_bits: int            # 0, 8, or 16
    wmf_face: str            # 'Times New Roman', 'Symbol', 'MT Extra', '宋体'
    wmf_byte: bytes          # Raw ANSI/Symbol/GBK byte(s) for META_EXTTEXTOUT
    italic: bool
    bold: bool
    atom_kind: str           # 'ORD', 'BIN', 'REL', 'OPEN', 'CLOSE', 'PUNCT'


# Lowercase Greek -> (mt_code, symbol_font_byte)
# Note: Symbol 0x66 ('f') is curly varphi φ (U+03C6); Symbol 0x6A ('j') is straight phi ϕ (U+03D5).
LC_GREEK_INFO: dict[str, tuple[int, int]] = {
    "α": (0x03B1, 0x61),
    "β": (0x03B2, 0x62),
    "γ": (0x03B3, 0x67),
    "δ": (0x03B4, 0x64),
    "ε": (0x03B5, 0x65),
    "ϵ": (0x03F5, 0x65),  # Note: Adobe Symbol has single epsilon glyph at 0x65; mt_code preserves U+03F5 vs U+03B5
    "ζ": (0x03B6, 0x7A),
    "η": (0x03B7, 0x68),
    "θ": (0x03B8, 0x71),
    "ϑ": (0x03D1, 0x4A),
    "ι": (0x03B9, 0x69),
    "κ": (0x03BA, 0x6B),
    "λ": (0x03BB, 0x6C),
    "μ": (0x03BC, 0x6D),
    "ν": (0x03BD, 0x6E),
    "ξ": (0x03BE, 0x78),
    "ο": (0x03BF, 0x6F),
    "π": (0x03C0, 0x70),
    "ϖ": (0x03D6, 0x76),
    "ρ": (0x03C1, 0x72),
    "ς": (0x03C2, 0x56),
    "σ": (0x03C3, 0x73),
    "τ": (0x03C4, 0x74),
    "υ": (0x03C5, 0x75),
    "φ": (0x03C6, 0x66),
    "ϕ": (0x03D5, 0x6A),
    "χ": (0x03C7, 0x63),
    "ψ": (0x03C8, 0x79),
    "ω": (0x03C9, 0x77),
}
LC_GREEK_MAP: dict[str, int] = {k: pos for k, (_, pos) in LC_GREEK_INFO.items()}

# Uppercase Greek -> Symbol font byte position
UC_GREEK_MAP: dict[str, int] = {
    "Α": 0x41, "Β": 0x42, "Γ": 0x47, "Δ": 0x44, "∆": 0x44, "Ε": 0x45,
    "Ζ": 0x5A, "Η": 0x48, "Θ": 0x51, "Ι": 0x49, "Κ": 0x4B, "Λ": 0x4C,
    "Μ": 0x4D, "Ν": 0x4E, "Ξ": 0x58, "Ο": 0x4F, "Π": 0x50, "Ρ": 0x52,
    "Σ": 0x53, "Τ": 0x54, "Υ": 0x55, "Φ": 0x46, "Χ": 0x43, "Ψ": 0x59,
    "Ω": 0x57,
}

# Symbol font operators & relations: char -> (mt_code, symbol_font_byte, atom_kind)
SYMBOL_FONT_MAP: dict[str, tuple[int, int, str]] = {
    "+": (0x002B, 0x2B, "BIN"),
    "-": (0x2212, 0x2D, "BIN"),
    "−": (0x2212, 0x2D, "BIN"),
    "±": (0x00B1, 0xB1, "BIN"),
    "×": (0x00D7, 0xB4, "BIN"),
    "÷": (0x00F7, 0xB8, "BIN"),
    "·": (0x22C5, 0xD7, "BIN"),
    "⋅": (0x22C5, 0xD7, "BIN"),
    "•": (0x2022, 0xB7, "BIN"),
    "∗": (0x2217, 0x2A, "BIN"),
    "*": (0x002A, 0x2A, "BIN"),
    "⊕": (0x2295, 0xC5, "BIN"),
    "⊗": (0x2297, 0xC4, "BIN"),
    "∪": (0x222A, 0xC8, "BIN"),
    "∩": (0x2229, 0xC7, "BIN"),
    "=": (0x003D, 0x3D, "REL"),
    "≠": (0x2260, 0xB9, "REL"),
    "<": (0x003C, 0x3C, "REL"),
    ">": (0x003E, 0x3E, "REL"),
    "≤": (0x2264, 0xA3, "REL"),
    "⩽": (0x2264, 0xA3, "REL"),
    "≥": (0x2265, 0xB3, "REL"),
    "⩾": (0x2265, 0xB3, "REL"),
    "≈": (0x2248, 0xBB, "REL"),
    "≡": (0x2261, 0xBA, "REL"),
    "∝": (0x221D, 0xB5, "REL"),
    "∈": (0x2208, 0xCE, "REL"),
    "∉": (0x2209, 0xCF, "REL"),
    "⊂": (0x2282, 0xCC, "REL"),
    "⊃": (0x2283, 0xC9, "REL"),
    "⊆": (0x2286, 0xCD, "REL"),
    "⊇": (0x2287, 0xCA, "REL"),
    "⊄": (0x2284, 0xCB, "REL"),
    "→": (0x2192, 0xAE, "REL"),
    "←": (0x2190, 0xAC, "REL"),
    "↔": (0x2194, 0xAB, "REL"),
    "↑": (0x2191, 0xAD, "REL"),
    "↓": (0x2193, 0xAF, "REL"),
    "⇒": (0x21D2, 0xDE, "REL"),
    "⇐": (0x21D0, 0xDC, "REL"),
    "⇔": (0x21D4, 0xDB, "REL"),
    "⊥": (0x22A5, 0x5E, "REL"),
    "∣": (0x007C, 0x7C, "REL"),
    "∴": (0x2234, 0x5C, "REL"),
    "∼": (0x223C, 0x7E, "REL"),
    "∽": (0x223C, 0x7E, "REL"),
    "≅": (0x2245, 0x40, "REL"),
    "≌": (0x2245, 0x40, "REL"),
    "°": (0x00B0, 0xB0, "ORD"),
    "′": (0x2032, 0xA2, "ORD"),
    "″": (0x2033, 0xB2, "ORD"),
    "∞": (0x221E, 0xA5, "ORD"),
    "∠": (0x2220, 0xD0, "ORD"),
    "∅": (0x2205, 0xC6, "ORD"),
    "∀": (0x2200, 0x22, "ORD"),
    "∃": (0x2203, 0x24, "ORD"),
    "∂": (0x2202, 0xB6, "ORD"),
    "∇": (0x2207, 0xD1, "ORD"),
    "¬": (0x00AC, 0xD8, "ORD"),
    "∑": (0x2211, 0xE5, "ORD"),
    "∏": (0x220F, 0xD5, "ORD"),
    "∫": (0x222B, 0xF2, "ORD"),
    "⟨": (0x2329, 0xE1, "OPEN"),
    "⟩": (0x232A, 0xF1, "CLOSE"),
    "⌊": (0x230A, 0xEB, "OPEN"),
    "⌋": (0x230B, 0xFB, "CLOSE"),
    "⌈": (0x2308, 0xE9, "OPEN"),
    "⌉": (0x2309, 0xF9, "CLOSE"),
}

# MT Extra font symbols: char -> (mt_code, mtextra_byte, atom_kind)
# Standard mathematical symbol slot table
MTEXTRA_FONT_MAP: dict[str, tuple[int, int, str]] = {
    "∵": (0x2235, 0x51, "REL"),   # C 81: because
    "∥": (0x2225, 0x50, "REL"),   # C 80: parallelto
    "‖": (0x2016, 0x50, "ORD"),   # Double vertical bar norm (paired with vector WMF)
    "△": (0x25B3, 0x56, "ORD"),   # C 86: triangle
    "□": (0x25A1, 0x57, "ORD"),   # C 87: box
    "▱": (0x25B1, 0x59, "ORD"),   # C 89: parallelogram (FIXED from 0x57!)
    "⊙": (0x2299, 0x65, "ORD"),   # C 101: circledot (FIXED from 0x4F!)
    "∘": (0x2218, 0x6F, "BIN"),   # C 111: ringoperator (avoids colliding with ° 0xB0 in Symbol!)
    "∓": (0x2213, 0x6D, "BIN"),   # C 109: minusplus
    "…": (0x2026, 0x4B, "PUNCT"), # C 75: ellipsis
    "⋯": (0x22EF, 0x4C, "PUNCT"), # C 76: midhorizellipsis
    "⋮": (0x22EE, 0x4D, "ORD"),   # C 77: vertellipsis
    "⋰": (0x22F0, 0x4E, "ORD"),   # C 78: upslopeellipsis
    "⋱": (0x22F1, 0x4F, "ORD"),   # C 79: downslopeellipsis
    "ℓ": (0x2113, 0x6C, "ORD"),   # C 108: lscript
    "ℏ": (0x210F, 0x68, "ORD"),   # C 104: planckover2pi
    "↦": (0x21A6, 0x61, "REL"),   # C 97: arrowbarright
    "≪": (0x226A, 0x3D, "REL"),   # C 61: lessmuch
    "≫": (0x226B, 0x3F, "REL"),   # C 63: greatermuch
    "ℝ": (0x211D, 0xA1, "ORD"),   # C 161: Rbb
    "ℤ": (0x2124, 0xA2, "ORD"),   # C 162: Zbb
    "ℂ": (0x2102, 0xA3, "ORD"),   # C 163: Cbb
    "ℚ": (0x211A, 0xA4, "ORD"),   # C 164: Qbb
    "ℕ": (0x2115, 0xA5, "ORD"),   # C 165: Nbb
}

# Explicit allowed glyph equivalences sharing an 8-bit slot (e.g. ASCII '*' and '∗' in Symbol 0x2A, '∥' and '‖' in MT Extra 0x50)
_ALLOWED_SLOT_EQUIVS = {
    ("Symbol", 0x2D), ("Symbol", 0xD7), ("Symbol", 0x2A), ("Symbol", 0xA3),
    ("Symbol", 0xB3), ("Symbol", 0x7E), ("Symbol", 0x40), ("MT Extra", 0x50),
}


def _verify_no_accidental_slot_collisions() -> None:
    for fname, fmap in (("Symbol", SYMBOL_FONT_MAP), ("MT Extra", MTEXTRA_FONT_MAP)):
        seen: dict[int, int] = {}
        for ch, (mtc, pos, _) in fmap.items():
            if pos in seen and seen[pos] != mtc and (fname, pos) not in _ALLOWED_SLOT_EQUIVS:
                raise AssertionError(
                    f"Font slot collision in {fname} at 0x{pos:02X}: 0x{seen[pos]:04X} vs 0x{mtc:04X} ({ch!r})"
                )
            seen[pos] = mtc


_verify_no_accidental_slot_collisions()

DOUBLE_STRUCK_SUPPORTED: dict[str, str] = {
    "R": "ℝ",
    "Z": "ℤ",
    "C": "ℂ",
    "Q": "ℚ",
    "N": "ℕ",
}

KNOWN_FUNCTIONS = {
    "sin", "cos", "tan", "cot", "sec", "csc",
    "arcsin", "arccos", "arctan",
    "sinh", "cosh", "tanh",
    "log", "lg", "ln", "exp",
    "lim", "max", "min", "sup", "inf", "det", "gcd", "lcm", "mod",
    "Rt",
}

# Unicode Mathematical Greek sequences (U+1D6A8..U+1D7CB)
_MATH_UC_GREEK_SEQ = "ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΘΣΤΥΦΧΨΩ∇"
_MATH_LC_GREEK_SEQ = "αβγδεζηθικλμνξοπρςστυφχψω∂ϵϑϰϕϱϖ"


def normalize_math_unicode_char(ch: str) -> Optional[tuple[str, str]]:
    """Map Unicode Mathematical Alphanumeric Symbols (U+1D400..U+1D7FF) & Letterlike symbols
    to ``(canonical_char, semantic_role)`` without flattening superscripts/subscripts!

    Returns ``None`` if ``ch`` is not a Mathematical Alphanumeric / Letterlike variant.
    Raises ``UnsupportedSymbolError`` for unsupported double-struck letters (e.g. 𝕏).
    """
    cp = ord(ch)

    # Letterlike symbols block (U+2100..U+214F)
    if ch in ("ℝ", "ℤ", "ℂ", "ℚ", "ℕ"):
        return (ch, "bb")
    if ch in ("ℍ", "ℙ"):
        raise UnsupportedSymbolError(f"Double-struck letter {ch!r} is not available in MathType MT Extra")
    if ch == "ℎ":  # U+210E Planck constant italic h
        return ("h", "var")

    if not (0x1D400 <= cp <= 0x1D7FF):
        return None

    # 1. Mathematical Bold A-Z / a-z (U+1D400..U+1D433)
    if 0x1D400 <= cp <= 0x1D419:
        return (chr(ord("A") + (cp - 0x1D400)), "vec_bold")
    if 0x1D41A <= cp <= 0x1D433:
        return (chr(ord("a") + (cp - 0x1D41A)), "vec_bold")

    # 2. Mathematical Italic A-Z / a-z (U+1D434..U+1D467)
    if 0x1D434 <= cp <= 0x1D44D:
        return (chr(ord("A") + (cp - 0x1D434)), "var")
    if 0x1D44E <= cp <= 0x1D467:
        return (chr(ord("a") + (cp - 0x1D44E)), "var")

    # 3. Mathematical Bold Italic A-Z / a-z (U+1D468..U+1D49B)
    if 0x1D468 <= cp <= 0x1D481:
        return (chr(ord("A") + (cp - 0x1D468)), "vec_bold")
    if 0x1D482 <= cp <= 0x1D49B:
        return (chr(ord("a") + (cp - 0x1D482)), "vec_bold")

    # 4. Double-Struck A-Z / a-z (U+1D538..U+1D56B)
    if 0x1D538 <= cp <= 0x1D551:
        asc = chr(ord("A") + (cp - 0x1D538))
        if asc in DOUBLE_STRUCK_SUPPORTED:
            return (DOUBLE_STRUCK_SUPPORTED[asc], "bb")
        raise UnsupportedSymbolError(f"Double-struck {ch!r} (\\mathbb{{{asc}}}) is not supported in MTEF")
    if 0x1D552 <= cp <= 0x1D56B:
        raise UnsupportedSymbolError(f"Lowercase double-struck {ch!r} is not supported in MTEF")

    # 5. Sans-Serif / Monospace A-Z / a-z
    for base_cp, role in (
        (0x1D5A0, "func"),      # Sans-serif regular
        (0x1D5D4, "vec_bold"),  # Sans-serif bold
        (0x1D608, "var"),       # Sans-serif italic
        (0x1D63C, "vec_bold"),  # Sans-serif bold italic
        (0x1D670, "func"),      # Monospace
    ):
        if base_cp <= cp <= base_cp + 25:
            return (chr(ord("A") + (cp - base_cp)), role)
        if base_cp + 26 <= cp <= base_cp + 51:
            return (chr(ord("a") + (cp - (base_cp + 26))), role)

    # 6. Mathematical Greek blocks (Bold, Italic, Bold-Italic, Sans-Bold, Sans-Bold-Italic)
    for g_base, g_role in (
        (0x1D6A8, "vec_bold"),
        (0x1D6E2, "auto"),
        (0x1D71C, "vec_bold"),
        (0x1D756, "vec_bold"),
        (0x1D790, "vec_bold"),
    ):
        if g_base <= cp < g_base + 26:
            return (_MATH_UC_GREEK_SEQ[cp - g_base], g_role)
        if g_base + 26 <= cp < g_base + 58:
            gch = _MATH_LC_GREEK_SEQ[cp - (g_base + 26)]
            if gch == "ϰ":
                gch = "κ"
            elif gch == "ϱ":
                gch = "ρ"
            return (gch, g_role)

    # 7. Mathematical Digits (Bold, Double-struck, Sans, Sans-Bold, Monospace: U+1D7CE..U+1D7FF)
    if 0x1D7CE <= cp <= 0x1D7D7:
        return (chr(ord("0") + (cp - 0x1D7CE)), "vec_bold")
    if 0x1D7D8 <= cp <= 0x1D7E1:
        raise UnsupportedSymbolError(f"Double-struck digit {ch!r} is not supported in MTEF")
    if 0x1D7E2 <= cp <= 0x1D7EB:
        return (chr(ord("0") + (cp - 0x1D7E2)), "num")
    if 0x1D7EC <= cp <= 0x1D7F5:
        return (chr(ord("0") + (cp - 0x1D7EC)), "vec_bold")
    if 0x1D7F6 <= cp <= 0x1D7FF:
        return (chr(ord("0") + (cp - 0x1D7F6)), "num")

    raise UnsupportedSymbolError(f"Unsupported Mathematical Alphanumeric symbol {ch!r} (U+{cp:04X})")


def resolve_char(ch: str, role: str = "auto") -> CharEncoding:
    """Resolve a single character + semantic role to exact MTEF v5 and WMF font attributes.

    Raises ``UnsupportedSymbolError`` if ``ch`` cannot be represented faithfully (never emits '?'
    or truncates non-BMP codepoints with ``& 0xFFFF``).
    """
    if not ch:
        raise UnsupportedSymbolError("Empty character")
    if len(ch) > 1:
        raise UnsupportedSymbolError(f"resolve_char expects a single character, got {ch!r}")

    # Normalize box-drawing vertical bar '│' (U+2502) occasionally used in Chinese worksheets to '|'
    if ch == "│":
        ch = "|"

    # Handle Unicode Mathematical Alphanumerics & Double-Struck symbols first!
    norm = normalize_math_unicode_char(ch)
    if norm is not None:
        norm_ch, norm_role = norm
        ch = norm_ch
        if role in ("auto", "var", "num"):
            role = norm_role
        elif norm_role == "bb":
            role = "bb"
        elif norm_role == "vec_bold":
            role = "vec_bold"

    cp = ord(ch)
    if cp > 0xFFFF:
        raise UnsupportedSymbolError(f"Non-BMP character {ch!r} (U+{cp:04X}) cannot be encoded in 16-bit MTEF")

    is_bold = (role == "vec_bold")

    # 0. Blackboard Bold ℝ, ℤ, ℂ, ℚ, ℕ
    if role == "bb" or ch in ("ℝ", "ℤ", "ℂ", "ℚ", "ℕ"):
        if ch in DOUBLE_STRUCK_SUPPORTED:
            ch = DOUBLE_STRUCK_SUPPORTED[ch]
        if ch in MTEXTRA_FONT_MAP:
            mt_code, pos, ak = MTEXTRA_FONT_MAP[ch]
            return CharEncoding(ch, TF_MTEXTRA, mt_code, pos, 8, "MT Extra", bytes([pos]), False, False, ak)
        raise UnsupportedSymbolError(f"Unsupported Blackboard Bold character {ch!r}")

    # 1. Explicit text mode: printable ASCII in Times New Roman, non-ASCII in GBK SimSun
    if role == "text":
        if 32 <= cp <= 126:
            tf = TF_VECTOR if is_bold else TF_TEXT
            return CharEncoding(ch, tf, cp, None, 0, "Times New Roman", bytes([cp]), False, is_bold, "ORD")
        try:
            gbk = ch.encode("gbk")
            if len(gbk) == 2:
                font_pos = (gbk[0] << 8) | gbk[1]
                return CharEncoding(ch, TF_FAR_EAST, cp, font_pos, 16, "宋体", gbk, False, is_bold, "ORD")
        except UnicodeEncodeError:
            pass
        # Allow standard math symbols inside \text{...} if present in Symbol/MT Extra
        if ch in SYMBOL_FONT_MAP:
            mt_code, pos, ak = SYMBOL_FONT_MAP[ch]
            return CharEncoding(ch, TF_SYMBOL_BOLD if is_bold else TF_SYMBOL, mt_code, pos, 8, "Symbol", bytes([pos]), False, is_bold, ak)
        if ch in MTEXTRA_FONT_MAP:
            mt_code, pos, ak = MTEXTRA_FONT_MAP[ch]
            return CharEncoding(ch, TF_MTEXTRA, mt_code, pos, 8, "MT Extra", bytes([pos]), False, is_bold, ak)
        raise UnsupportedSymbolError(f"Text character {ch!r} (U+{cp:04X}) is not supported in GBK/Symbol")

    # 2. Pure 7-bit ASCII fast paths for 'func' and 'vec_bold'
    if 32 <= cp <= 126:
        if ch == " ":
            return CharEncoding(" ", TF_TEXT, 0x0020, None, 0, "Times New Roman", b" ", False, False, "ORD")
        if role == "func" and (("a" <= ch <= "z") or ("A" <= ch <= "Z") or ("0" <= ch <= "9")):
            return CharEncoding(ch, TF_FUNCTION, cp, None, 0, "Times New Roman", bytes([cp]), False, False, "ORD")
        if role == "vec_bold" and (("a" <= ch <= "z") or ("A" <= ch <= "Z") or ("0" <= ch <= "9")):
            return CharEncoding(ch, TF_VECTOR, cp, None, 0, "Times New Roman", bytes([cp]), False, True, "ORD")

    # 3. ASCII Digits and decimal point
    if ("0" <= ch <= "9") or (ch == "." and role in ("auto", "num")):
        tf = TF_VECTOR if is_bold else TF_NUMBER
        return CharEncoding(ch, tf, cp, None, 0, "Times New Roman", bytes([cp]), False, is_bold, "ORD")

    # 4. ASCII Latin letters -> Variable italic
    if ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
        if is_bold:
            return CharEncoding(ch, TF_VECTOR, cp, None, 0, "Times New Roman", bytes([cp]), False, True, "ORD")
        return CharEncoding(ch, TF_VARIABLE, cp, None, 0, "Times New Roman", bytes([cp]), True, False, "ORD")

    # 5. Greek letters (with synchronized bold style TF_LCGREEK_BOLD / TF_SYMBOL_BOLD!)
    if ch in LC_GREEK_INFO:
        mt_code, pos = LC_GREEK_INFO[ch]
        if is_bold:
            tf = TF_SYMBOL_BOLD if role == "func" else TF_LCGREEK_BOLD
            return CharEncoding(ch, tf, mt_code, pos, 8, "Symbol", bytes([pos]), role != "func", True, "ORD")
        tf = TF_UCGREEK if role == "func" else TF_LCGREEK
        return CharEncoding(ch, tf, mt_code, pos, 8, "Symbol", bytes([pos]), role != "func", False, "ORD")

    if ch in UC_GREEK_MAP:
        pos = UC_GREEK_MAP[ch]
        mt_code = 0x0394 if ch == "∆" else cp
        tf = TF_SYMBOL_BOLD if is_bold else TF_UCGREEK
        return CharEncoding(ch, tf, mt_code, pos, 8, "Symbol", bytes([pos]), False, is_bold, "ORD")

    # 6. MT Extra & Symbol font math operators/relations (checked BEFORE GBK!)
    if ch in MTEXTRA_FONT_MAP:
        mt_code, pos, ak = MTEXTRA_FONT_MAP[ch]
        return CharEncoding(ch, TF_MTEXTRA, mt_code, pos, 8, "MT Extra", bytes([pos]), False, False, ak)

    if ch in SYMBOL_FONT_MAP:
        mt_code, pos, ak = SYMBOL_FONT_MAP[ch]
        tf = TF_SYMBOL_BOLD if is_bold else TF_SYMBOL
        return CharEncoding(ch, tf, mt_code, pos, 8, "Symbol", bytes([pos]), False, is_bold, ak)

    # 7. ASCII Punctuation & delimiters in upright Times New Roman
    if ch in (",", ";", ":", "!", "?", "."):
        tf = TF_VECTOR if is_bold else TF_FUNCTION
        return CharEncoding(ch, tf, cp, None, 0, "Times New Roman", bytes([cp]), False, is_bold, "PUNCT")

    if ch in ("(", "[", "{"):
        tf = TF_VECTOR if is_bold else TF_FUNCTION
        return CharEncoding(ch, tf, cp, None, 0, "Times New Roman", bytes([cp]), False, is_bold, "OPEN")

    if ch in (")", "]", "}"):
        tf = TF_VECTOR if is_bold else TF_FUNCTION
        return CharEncoding(ch, tf, cp, None, 0, "Times New Roman", bytes([cp]), False, is_bold, "CLOSE")

    if 33 <= cp <= 126:
        tf = TF_VECTOR if is_bold else TF_FUNCTION
        return CharEncoding(ch, tf, cp, None, 0, "Times New Roman", bytes([cp]), False, is_bold, "ORD")

    # 8. BMP CJK / Chinese characters & fullwidth punctuation in GBK SimSun
    if cp > 127:
        try:
            gbk = ch.encode("gbk")
            if len(gbk) == 2:
                font_pos = (gbk[0] << 8) | gbk[1]
                return CharEncoding(ch, TF_FAR_EAST, cp, font_pos, 16, "宋体", gbk, False, False, "ORD")
        except UnicodeEncodeError:
            pass

    raise UnsupportedSymbolError(f"Unsupported math character {ch!r} (U+{cp:04X})")
