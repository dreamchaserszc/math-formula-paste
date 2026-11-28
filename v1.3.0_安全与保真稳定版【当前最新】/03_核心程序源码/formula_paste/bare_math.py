"""First-Principles Plain-Text Math Compiler Frontend (Lexer + Pratt Parser -> MathNode AST).

Fixes:
  - PAR-01: Line-start decimals ('0.5/2', '3.14²', '1.5x+2') are NEVER mistaken for question numbers ('1. 计算').
  - PAR-02: Integer denominator scripts ('3/2²', '3/2^2', '3/2^{-2}') attach to denominator '2' -> 3/(2²),
            while preserving rational coefficient '1/2x²' -> (1/2)x²!
  - PAR-06: Rejects double superscripts/subscripts ('x^2^3') in bare math.
  - RTF-01 / DOC-06: Shared syntax-aware Markdown table splitter respecting '|---|---|' column counts,
            backslash escapes '\\|', inline code '`...`', and '$...$' math spans without truncating answer columns.
  - Preserves exact original source spans (multiple spaces / Tabs never collapse in unconverted text),
    fixes standalone coordinate/interval detection '(1, 2)' / '[1, 2]', relaxes multi-hyphen serial exclusion so
    'a-b-c' / 'x-y-z=0' parse as math, and completes ast_to_latex across all AST node types.
"""

from __future__ import annotations
from dataclasses import dataclass
import re
from typing import Optional, Union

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
    UnsupportedMathStructureError,
    ensure_row,
)
from .latex_parser import _has_tall_content
from .symbols import normalize_math_unicode_char

# ---------------------------------------------------------------------------
# Segment Types for Direct AST Integration (Zero LaTeX String Round-Trip)
# ---------------------------------------------------------------------------

@dataclass
class TextSeg:
    text: str


@dataclass
class ExplicitLatexSeg:
    raw: str
    is_display: bool = False


@dataclass
class BareMathSeg:
    ast: Row
    raw: str


InlineSegment = Union[TextSeg, ExplicitLatexSeg, BareMathSeg]


# ---------------------------------------------------------------------------
# Character & Vocabulary Tables
# ---------------------------------------------------------------------------

SUP_MAP = str.maketrans({
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
    "⁺": "+", "⁻": "-", "ⁿ": "n", "ⁱ": "i",
})
SUB_MAP = str.maketrans({
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4",
    "₅": "5", "₆": "6", "₇": "7", "₈": "8", "₉": "9",
    "₊": "+", "₋": "-",
    "ₐ": "a", "ₑ": "e", "ₒ": "o", "ₓ": "x",
    "ₕ": "h", "ₖ": "k", "ₗ": "l", "ₘ": "m", "ₙ": "n", "ₚ": "p", "ₛ": "s", "ₜ": "t",
    "ᵢ": "i", "ᵣ": "r", "ᵤ": "u", "ᵥ": "v", "ⱼ": "j",
})
SUP_CHARS = set("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻ⁿⁱ")
SUB_CHARS = set("₀₁₂₃₄₅₆₇⁸⁹₊₋ₐₑₒₓₕₖₗₘₙₚₛₜᵢᵣᵤᵥⱼ")

GREEK_CHARS = set("αβγδεϵζηθϑικλμνξοπϖρςστυφϕχψωΑΒΓΔ∆ΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ")

MATH_FUNCTIONS = (
    "arcsin", "arccos", "arctan",
    "sinh", "cosh", "tanh",
    "sin", "cos", "tan", "cot", "sec", "csc",
    "log", "lg", "ln", "lim", "max", "min", "gcd", "lcm", "mod",
)

MULTI_CHAR_UNITS = (
    "km/h", "m/s", "cm/s", "dm/s", "g/cm³", "g/cm3", "kg/m³", "kg/m3",
    "kWh", "GHz", "MHz", "kHz", "MPa", "kPa",
    "mm²", "cm²", "dm²", "km²", "mm2", "cm2", "dm2", "km2", "m2", "cm3", "m3",
    "mm", "cm", "dm", "km", "mg", "kg", "mL", "ms", "Hz", "kW", "Pa",
    "GB", "MB", "KB", "TB",
)
SINGLE_CHAR_UNITS_AFTER_NUM = set("℃Ω")
UPPER_UNITS_AFTER_MULTIDIGIT = set("AVWJNB")

NON_MATH_UPPER_ACRONYMS = {
    "PDF", "PPT", "PPTX", "DOC", "DOCX", "WPS", "XLS", "VIP", "APP",
    "URL", "HTTP", "HTTPS", "WIFI", "USB", "CPU", "GPU", "RAM", "ROM",
    "DNA", "RNA", "GDP", "CBA", "NBA", "OCR", "API", "RGB",
}
ENGLISH_STOPWORDS = {
    "in", "on", "at", "to", "of", "or", "is", "it", "as", "by", "be",
    "we", "he", "me", "no", "so", "up", "go", "do", "an", "if", "my",
    "and", "the", "for", "not", "are", "but", "can", "all", "one", "out",
}

EXPLICIT_MATH_RE = re.compile(
    r"(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$(?!\s)(?:\\.|[^$\\\n])+?(?<!\s)\$|\$[^$\s]\$)"
)
DISPLAY_BLOCK_RE = re.compile(r"(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\])")

# PAR-01 + Real-World Word Exam Anchors:
#   - Tabs (\t) and fullwidth spaces (\u3000) are hard column/option layout separators in Word!
#   - Empty answer/judgment brackets '(    )' / '（　　）' stay untouched prose.
#   - Option labels cover 'A.', 'B.1/2' (tight digit after A-D!), 'A、', 'A．', '(A)', '（A）'.
#   - Sub-question numbers '(1)' / '（2）' match both at line start AND mid-line after ';', '；', '。', '．', or 2+ spaces!
#   - Leading decimals '0.5/2', '3.14²' are NEVER mistaken for question numbers '1. 计算'!
STRUCTURAL_ANCHOR_RE = re.compile(
    r"(?:"
    r"https?://\S+"                                                                        # URI
    r"|[\t\u3000]+"                                                                        # Hard Tab / fullwidth space layout separators
    r"|(?<!\^)(?<!_)[（\(][ ]*[）\)]"                                                      # Empty answer/judgment bracket (    ) / （  ）
    r"|_{2,}"                                                                              # Blank ______
    r"|(?:^|(?<=[\s\u3000；;。！？：:，,）\)\n]))[A-D][\.\、．]\s*"                        # Option label A. / B.1/2 / C、 / D．
    r"|(?:^|(?<=[\s\u3000；;。．！？：:，,\n]))[（\(][A-D][）\)]\s*"                       # Bracketed option (A) / （B）
    r"|^\s*\d+(?:[\、．]\s*|\.(?=\s+|[\u4e00-\u9fff（\(]|$)\s*)"                           # Question number 1. / 12、 (NEVER 0.5!)
    r"|(?:^|(?<=[；;。．！？\n])|(?<=  ))\s*[（\(]\d{1,2}[）\)]\s*"                        # Line-start or mid-line sub-question (1) / （2）
    r")",
    re.MULTILINE,
)

# Morphological non-math real-world codes/identifiers (restricted so 'a-b-c' / 'x-y-z=0' stay math!)
MORPH_ENTITY_RE = re.compile(
    r"(?:"
    r"\b\d{4}/\d{1,2}(?:/\d{1,2})?\b"                                                      # Date 2026/11/26
    r"|\b(?:19|20)\d{2}-\d{4}\b(?![=<>≤⩽≥⩾≠])"                                             # Year range 2020-2026
    r"|(?<![=<>≤⩽≥⩾≠:])(?<![=<>≤⩽≥⩾≠:]\s)\b(?:(?:[01]\d|2[0-3]):[0-5]\d|\d:[0-5][05])(?::[0-5]\d)?\b(?![:∶0-9A-Za-z√=])(?!\s*[:∶=])"  # Clock time 14:30, 08:30, 8:30 (not 1:20 = x:40 or = 4:25!)
    r"|\b0\d{1,4}(?:-\d{2,})+\b"                                                           # Phone / leading-zero code 021-65432100
    r"|\b\d{4}-\d{1,2}-\d{1,2}\b"                                                          # ISO Date 2026-11-26
    r"|\b(?:[A-Za-z]{2,}\d*|[A-Za-z]*\d{2,})(?:-[A-Za-z0-9]+)+(?![=<>≤⩽≥⩾≠])\b"            # Serial/model Wi-Fi, Type-C, GPT-4o, A-2026-08
    r"|\b[A-Za-z0-9]{2,}_[A-Za-z0-9_]+\b"                                                  # Snake_case identifier S3_616, file_v1
    r"|\b[A-Za-z]\d+-[A-Za-z]?\d+(?![=<>≤⩽≥⩾≠])\b"                                         # Page/cell range P12-P15, A1-B5
    r"|\b[A-Za-z]+'[a-z]+\b"                                                               # English contraction don't, it's
    r")"
)

VULGAR_FRACS: dict[str, tuple[str, str]] = {
    "½": ("1", "2"), "⅓": ("1", "3"), "⅔": ("2", "3"),
    "¼": ("1", "4"), "¾": ("3", "4"),
    "⅕": ("1", "5"), "⅖": ("2", "5"), "⅗": ("3", "5"), "⅘": ("4", "5"),
    "⅙": ("1", "6"), "⅚": ("5", "6"),
    "⅛": ("1", "8"), "⅜": ("3", "8"), "⅝": ("5", "8"), "⅞": ("7", "8"),
}

_FW_ASCII_MAP: dict[int, int] = (
    {0xFF10 + d: ord("0") + d for d in range(10)}
    | {0xFF21 + c: ord("A") + c for c in range(26)}
    | {0xFF41 + c: ord("a") + c for c in range(26)}
    | {
        ord("−"): ord("-"),
        ord("＾"): ord("^"),
        ord("｜"): ord("|"),
        ord("＜"): ord("<"),
        ord("＞"): ord(">"),
    }
)

REL_OPS = {"=", "≠", "<", ">", "≤", "⩽", "≥", "⩾", "≈", "≡", "∽", "∼", "≌", "≅", "⊥", "∥", "∈", "∉", "⊂", "⊃", "⊆", "⊇", "⊄", "→"}
LOGIC_OPS = {"⇔", "⇒", "∵", "∴"}
SET_OPS = {"∩", "∪"}
ADD_OPS = {"+", "-", "±", "∓"}
MUL_OPS = {"×", "÷", "·", "*"}
GEOM_PREFIXES = {"△", "▱", "⊙", "∠", "□"}
ARC_PREFIXES = {"⌒", "︵"}


# ---------------------------------------------------------------------------
# Layer 2: Span-Exact Morphological Lexer
# ---------------------------------------------------------------------------

@dataclass
class LexToken:
    kind: str
    val: str
    raw: str
    start: int       # Exact start index in original chunk (after preceding ws if math token)
    end: int         # Exact end index in original chunk
    spaced: bool = False


def _normalize_ocr_chars(s: str) -> str:
    """Strictly 1-to-1 length-preserving OCR, Word-AutoCorrect & Chinese-IME math normalization."""
    # 1. Fullwidth digits/letters (Shift+Space!), minus, caret, pipe, <, >, mathematical ratio ∶
    w = s.translate(_FW_ASCII_MAP)
    # 2. Word AutoCorrect en-dash '–' (U+2013) inside math expressions (e.g. 'y = x² – 2x – 3')
    w = re.sub(r"(?<=[A-Za-z0-9\)\]'²³₁₂½¼¾⅓⅔=])(\s*)–(\s*)(?=[A-Za-z0-9\(\[√∛½¼¾⅓⅔])", r"\1-\2", w)
    # 3. Fullwidth math operators ＝ ＋ － ／ and ratio ： when adjacent to math tokens
    w = re.sub(r"(?<=[A-Za-z0-9\)\]'²³₁₂½¼¾⅓⅔）］])(\s*)[＝](\s*)(?=[A-Za-z0-9\(\[\-\+√∛½¼¾⅓⅔（［－＋])", r"\1=\2", w)
    w = re.sub(r"(?<=[A-Za-z0-9\)\]'²³₁₂½¼¾⅓⅔）］])(\s*)[＋](\s*)(?=[A-Za-z0-9\(\[\-\+√∛½¼¾⅓⅔（［])", r"\1+\2", w)
    w = re.sub(r"(?<=[A-Za-z0-9\)\]'²³₁₂½¼¾⅓⅔=＝<≤>≥（［,，])(\s*)[－](\s*)(?=[A-Za-z0-9\(\[√∛½¼¾⅓⅔（［])", r"\1-\2", w)
    w = re.sub(r"(?<=[A-Za-z0-9\)\]'²³₁₂）］])(\s*)[／](\s*)(?=[A-Za-z0-9\(\[√∛（［\-])", r"\1/\2", w)
    w = re.sub(
        r"(?<![图例题表式法步空问第卷页组号类况种][0-9])"
        r"(?<![图例题表式法步空问第卷页组号类况种][0-9]{2})"
        r"(?<![选项][A-D])"
        r"(?<=[A-Za-z0-9\)\]'²³₁₂])(\s*)[：](\s*)(?=[A-Za-z0-9\(\[√∛△▱∠S])",
        r"\1:\2",
        w,
    )
    # 4. Fullwidth brackets （...） / ［...） / （...］ / ［...］ containing pure math tokens (no CJK!)
    def _norm_fw_interval(m: re.Match) -> str:
        l_map = {"（": "(", "［": "[", "(": "(", "[": "["}
        r_map = {"）": ")", "］": "]", ")": ")", "]": "]"}
        body = m.group(2).replace("，", ",").replace("－", "-").replace("＋", "+").replace("／", "/").replace("–", "-")
        return l_map[m.group(1)] + body + r_map[m.group(3)]

    w = re.sub(
        r"([（［\(\[])([A-Za-z0-9\s\+\-−–＋－\*×÷/／\^²³⁴⁵⁶⁷⁸⁹⁰¹₁₂₃½¼¾⅓⅔,，\.√∛π∞]+?)([）］\)\]])",
        _norm_fw_interval,
        w,
    )
    w = re.sub(r"(?<=[A-Za-z0-9\)])’(?![a-z])", "'", w)
    assert len(w) == len(s)
    return w


def _lex_plain_chunk(chunk: str) -> list[LexToken]:
    """Scan a plain-text chunk into typed tokens carrying exact [start:end] source indices."""
    s = _normalize_ocr_chars(chunk)
    n = len(s)
    pos = 0
    tokens: list[LexToken] = []
    pending_ws_start: Optional[int] = None

    def flush_text_until(end_pos: int) -> None:
        nonlocal pending_ws_start
        st = pending_ws_start if pending_ws_start is not None else pos
        pending_ws_start = None
        if end_pos <= st:
            return
        orig_slice = chunk[st:end_pos]
        if tokens and tokens[-1].kind == "TEXT" and tokens[-1].end == st:
            tokens[-1].val += orig_slice
            tokens[-1].raw += orig_slice
            tokens[-1].end = end_pos
        else:
            tokens.append(LexToken("TEXT", orig_slice, orig_slice, st, end_pos, False))

    def emit(kind: str, val: str, tok_start: int, tok_end: int) -> None:
        nonlocal pending_ws_start
        sp = pending_ws_start is not None
        # Keep exact leading whitespace in a separate TEXT token if needed?
        # Wait: if we store pending_ws_start by emitting whitespace only when transitioning from TEXT,
        # OR even cleaner: record exact ws span in TEXT if preceding is TEXT, else track ws_start on token!
        pending_ws_start = None
        tokens.append(LexToken(kind, val, chunk[tok_start:tok_end], tok_start, tok_end, sp))

    while pos < n:
        ch = s[pos]

        if ch in " \t":
            if pending_ws_start is None:
                pending_ws_start = pos
            while pos < n and s[pos] in " \t":
                pos += 1
            continue

        # 1. Check morphological non-math entities
        m_ent = MORPH_ENTITY_RE.match(s, pos)
        if m_ent:
            flush_text_until(m_ent.end())
            pos = m_ent.end()
            continue

        # 2. Check compound units like km/h, m/s, g/cm³
        matched_unit = ""
        for u in MULTI_CHAR_UNITS:
            if s.startswith(u, pos):
                end_u = pos + len(u)
                if end_u >= n or not s[end_u].isalpha():
                    if pos == 0 or not s[pos - 1].isalpha():
                        matched_unit = u
                        break
        if matched_unit and (
            "/" in matched_unit
            or matched_unit[-1] in ("²", "³", "2", "3")
            or (tokens and tokens[-1].kind in ("NUM", "CLOSE", "SUP_UNI"))
        ):
            flush_text_until(pos + len(matched_unit))
            pos += len(matched_unit)
            continue

        # 3. Ellipsis: ... or … or ⋯
        if s.startswith("...", pos):
            end_d = pos + 3
            while end_d < n and s[end_d] == ".":
                end_d += 1
            emit("DOTS", "⋯", pos, end_d)
            pos = end_d
            continue
        if ch in ("…", "⋯"):
            emit("DOTS", "⋯", pos, pos + 1)
            pos += 1
            continue

        # 4. Double-slash parallel symbol //
        if s.startswith("//", pos):
            emit("REL", "∥", pos, pos + 2)
            pos += 2
            continue

        # 5. Numbers (ASCII '0'..'9' ONLY)
        if "0" <= ch <= "9":
            start = pos
            while pos < n and ("0" <= s[pos] <= "9"):
                pos += 1
            int_part = s[start:pos]
            if len(int_part) > 1 and int_part[0] == "0" and not (pos < n and s[pos] == "."):
                flush_text_until(pos)
                continue
            if pos < n and s[pos] == "." and pos + 1 < n and ("0" <= s[pos + 1] <= "9"):
                pos += 1
                while pos < n and ("0" <= s[pos] <= "9"):
                    pos += 1
            if pos < n and s[pos] == "%":
                pos += 1
            num_val = s[start:pos]
            emit("NUM", num_val, start, pos)

            # Decouple physical/measurement units immediately following a number into TEXT
            u_pos = pos
            while u_pos < n and s[u_pos] == " ":
                u_pos += 1
            has_u_ws = u_pos > pos
            unit_hit = ""
            for u in MULTI_CHAR_UNITS:
                if s.startswith(u, u_pos):
                    end_u = u_pos + len(u)
                    if end_u >= n or not (s[end_u].isalpha() or ("0" <= s[end_u] <= "9")):
                        unit_hit = u
                        break
            if not unit_hit and u_pos < n:
                c_u = s[u_pos]
                after_u = s[u_pos + 1] if u_pos + 1 < n else ""
                if c_u in SINGLE_CHAR_UNITS_AFTER_NUM and not (after_u.isalnum() or after_u in SUP_CHARS):
                    unit_hit = c_u
                elif len(int_part) >= 2 and c_u in UPPER_UNITS_AFTER_MULTIDIGIT and not (
                    after_u.isalnum() or after_u in "'′″" or after_u in SUP_CHARS or after_u in SUB_CHARS
                ):
                    unit_hit = c_u
                elif has_u_ws and c_u in ("m", "s", "g", "h", "L") and not (
                    after_u.isalnum() or after_u in SUP_CHARS or after_u in SUB_CHARS
                ):
                    rest_after = s[u_pos + 1 :].lstrip(" ")
                    if not rest_after or rest_after[0] not in "+-*/=<>≤⩽≥⩾≠^_":
                        unit_hit = c_u
            if unit_hit:
                pending_ws_start = pos if has_u_ws else None
                pos = u_pos
                flush_text_until(u_pos + len(unit_hit))
                pos = u_pos + len(unit_hit)
            continue

        # 6. Geometric area prefix: S△ABC or S_△ABC or S▱ABCD
        if ch == "S":
            if pos + 1 < n and s[pos + 1] in ("△", "∆", "▱"):
                emit("AREA_PREFIX", "△" if s[pos + 1] == "∆" else s[pos + 1], pos, pos + 2)
                pos += 2
                continue
            if pos + 2 < n and s[pos + 1] == "_" and s[pos + 2] in ("△", "∆", "▱"):
                emit("AREA_PREFIX", "△" if s[pos + 2] == "∆" else s[pos + 2], pos, pos + 3)
                pos += 3
                continue

        # 7. Rt△ prefix
        if s.startswith("Rt△", pos) or s.startswith("Rt∆", pos):
            emit("GEOM", "Rt△", pos, pos + 3)
            pos += 3
            continue

        # 8. ASCII Letters
        if ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
            fn_hit = ""
            for fn in MATH_FUNCTIONS:
                if s.startswith(fn, pos):
                    after_fn = s[pos + len(fn)] if pos + len(fn) < n else ""
                    if not ("a" <= after_fn <= "z"):
                        fn_hit = fn
                        break
            if fn_hit:
                emit("FUNC", fn_hit, pos, pos + len(fn_hit))
                pos += len(fn_hit)
                continue

            start = pos
            while pos < n and (("a" <= s[pos] <= "z") or ("A" <= s[pos] <= "Z")):
                pos += 1
            word = s[start:pos]

            if len(word) == 1:
                emit("VAR", word, start, pos)
                continue

            if word.isupper() and len(word) <= 4 and word not in NON_MATH_UPPER_ACRONYMS:
                for idx_c, c_var in enumerate(word):
                    c_st = start + idx_c
                    if idx_c == 0:
                        emit("VAR", c_var, c_st, c_st + 1)
                    else:
                        tokens.append(LexToken("VAR", c_var, chunk[c_st : c_st + 1], c_st, c_st + 1, False))
                continue

            if word.islower() and len(word) <= 3 and word not in ENGLISH_STOPWORDS:
                for idx_c, c_var in enumerate(word):
                    c_st = start + idx_c
                    if idx_c == 0:
                        emit("VAR", c_var, c_st, c_st + 1)
                    else:
                        tokens.append(LexToken("VAR", c_var, chunk[c_st : c_st + 1], c_st, c_st + 1, False))
                continue

            flush_text_until(pos)
            continue

        # 9. Greek letters & Webpage drag-copied Mathematical Alphanumeric Unicode (𝑥, 𝑦, 𝑎, 𝑏, ℝ...)
        if ch in GREEK_CHARS:
            norm_g = "Δ" if ch == "∆" else ch
            emit("GREEK", norm_g, pos, pos + 1)
            pos += 1
            continue

        # 9b. Ratio colon ':' or '∶' (e.g. AD:DB = 2:3, S△ADE∶S△ABC = 4∶25, 1 : √3 : 2)
        if ch in (":", "∶"):
            emit("RATIO", ":", pos, pos + 1)
            pos += 1
            continue

        if ord(ch) >= 0x2100:
            try:
                u_norm = normalize_math_unicode_char(ch)
            except Exception:
                u_norm = None
            if u_norm is not None:
                base_c, u_role = u_norm
                if u_role == "num" or ("0" <= base_c <= "9"):
                    emit("NUM", base_c, pos, pos + 1)
                elif base_c in GREEK_CHARS:
                    emit("GREEK", base_c, pos, pos + 1)
                elif ("a" <= base_c <= "z") or ("A" <= base_c <= "Z"):
                    emit("VAR", base_c, pos, pos + 1)
                else:
                    emit("SYM", base_c, pos, pos + 1)
                pos += 1
                continue

        # 9c. Word AutoCorrect vulgar fractions (½, ¼, ¾, ⅓, ⅔...)
        if ch in VULGAR_FRACS:
            emit("VFRAC", ch, pos, pos + 1)
            pos += 1
            continue

        # 10. Radicals, Superscripts, Subscripts, Operators, Delimiters
        if ch in ("√", "∛"):
            emit("ROOT", ch, pos, pos + 1)
            pos += 1
            continue

        if ch in SUP_CHARS:
            start = pos
            while pos < n and s[pos] in SUP_CHARS:
                pos += 1
            raw_sup = s[start:pos]
            emit("SUP_UNI", raw_sup.translate(SUP_MAP), start, pos)
            if pos + 1 < n and s[pos] == " " and s[pos + 1] in ("m", "s", "g", "h", "L"):
                after_si = s[pos + 2] if pos + 2 < n else ""
                if not (after_si.isalnum() or after_si in SUP_CHARS or after_si in SUB_CHARS):
                    rest_si = s[pos + 2 :].lstrip(" ")
                    if not rest_si or rest_si[0] not in "+-*/=<>≤⩽≥⩾≠^_":
                        pending_ws_start = pos
                        pos = pos + 1
                        flush_text_until(pos + 1)
                        pos += 1
            continue

        if ch in SUB_CHARS:
            start = pos
            while pos < n and s[pos] in SUB_CHARS:
                pos += 1
            raw_sub = s[start:pos]
            emit("SUB_UNI", raw_sub.translate(SUB_MAP), start, pos)
            continue

        if ch == "^":
            emit("CARET", "^", pos, pos + 1)
            pos += 1
            continue
        if ch == "_":
            emit("UNDER", "_", pos, pos + 1)
            pos += 1
            continue

        if ch == "/":
            emit("SLASH", "/", pos, pos + 1)
            pos += 1
            continue

        if ch in ADD_OPS:
            emit("OP", ch, pos, pos + 1)
            pos += 1
            continue
        if ch in MUL_OPS:
            norm_m = "·" if ch == "*" else ch
            emit("MUL", norm_m, pos, pos + 1)
            pos += 1
            continue
        if ch in REL_OPS:
            norm_r = {"⩽": "≤", "⩾": "≥", "∼": "∽", "≅": "≌"}.get(ch, ch)
            emit("REL", norm_r, pos, pos + 1)
            pos += 1
            continue
        if ch in LOGIC_OPS:
            emit("LOGIC", ch, pos, pos + 1)
            pos += 1
            continue
        if ch in SET_OPS:
            emit("SET", ch, pos, pos + 1)
            pos += 1
            continue

        if ch in ("(", "[", "{"):
            emit("OPEN", ch, pos, pos + 1)
            pos += 1
            continue
        if ch in (")", "]", "}"):
            emit("CLOSE", ch, pos, pos + 1)
            pos += 1
            continue
        if ch == "|":
            emit("PIPE", "|", pos, pos + 1)
            pos += 1
            continue

        if ch in ("'", "′", "″"):
            emit("PRIME", "″" if ch == "″" else "′", pos, pos + 1)
            pos += 1
            continue
        if ch == "°":
            emit("DEG", "°", pos, pos + 1)
            pos += 1
            continue

        if ch in GEOM_PREFIXES or ch == "∆":
            emit("GEOM", "△" if ch == "∆" else ch, pos, pos + 1)
            pos += 1
            continue
        if ch in ARC_PREFIXES:
            emit("ARC", ch, pos, pos + 1)
            pos += 1
            continue

        if ch in ("∅", "∞"):
            emit("SYM", ch, pos, pos + 1)
            pos += 1
            continue

        if ch == ",":
            emit("COMMA", ",", pos, pos + 1)
            pos += 1
            continue

        flush_text_until(pos + 1)
        pos += 1

    if pending_ws_start is not None:
        flush_text_until(n)
    return tokens


# ---------------------------------------------------------------------------
# Layer 3: Pratt Operator-Precedence Parser -> Direct MathNode AST
# ---------------------------------------------------------------------------

@dataclass
class _ParenGroup(MathNode):
    inner: Row
    left: str
    right: str


class _ParseFailure(Exception):
    pass


def _make_num_node(num_str: str) -> MathNode:
    if len(num_str) == 1:
        return Sym(num_str, role="num")
    return Row([Sym(c, role="num" if c != "%" else "func") for c in num_str])


def _is_pure_integer_token(tok: LexToken) -> bool:
    return tok.kind == "NUM" and tok.val.isdigit()


def _is_pure_integer_ast(node: MathNode) -> bool:
    if isinstance(node, Sym):
        return node.role == "num" and node.text.isdigit()
    if isinstance(node, Row) and node.items:
        return all(isinstance(it, Sym) and it.role == "num" and it.text.isdigit() for it in node.items)
    return False


def _unwrap_group(node: MathNode, *, for_fraction: bool = False) -> Row:
    if isinstance(node, _ParenGroup):
        inner_clean = _finalize_ast_groups(node.inner)
        if for_fraction and node.left == "(" and node.right == ")":
            return inner_clean
        if node.left == "{" or node.right == "}" or (node.left, node.right) in (("[", ")"), ("(", "]")) or _has_tall_content(inner_clean):
            return Row([Fence(inner_clean, left=node.left, right=node.right)])
        return Row([Sym(node.left, role="func"), *inner_clean.items, Sym(node.right, role="func")])
    return _finalize_ast_groups(ensure_row(node))


def _finalize_ast_groups(row: Row) -> Row:
    out: list[MathNode] = []
    for item in row.items:
        if isinstance(item, _ParenGroup):
            out.extend(_unwrap_group(item, for_fraction=False).items)
        elif isinstance(item, Row):
            out.extend(_finalize_ast_groups(item).items)
        elif isinstance(item, Frac):
            out.append(Frac(_finalize_ast_groups(item.num), _finalize_ast_groups(item.den), item.slash, item.small))
        elif isinstance(item, Root):
            idx_r = _finalize_ast_groups(item.index) if item.index else None
            out.append(Root(_finalize_ast_groups(item.radicand), index=idx_r))
        elif isinstance(item, Script):
            b = None
            if item.base is not None:
                br = _unwrap_group(item.base, for_fraction=False)
                b = br.items[0] if len(br.items) == 1 else br
            sub_r = _finalize_ast_groups(item.sub) if item.sub else None
            sup_r = _finalize_ast_groups(item.sup) if item.sup else None
            out.append(Script(base=b, sub=sub_r, sup=sup_r))
        elif isinstance(item, Fence):
            out.append(Fence(_finalize_ast_groups(item.inner), item.left, item.right))
        elif isinstance(item, Accent):
            out.append(Accent(_finalize_ast_groups(item.base), item.kind))
        else:
            out.append(item)
    return Row(out)


def _flatten_into_row(a: MathNode, b: MathNode, op: Optional[MathNode] = None) -> Row:
    items: list[MathNode] = []
    for part in (a, op, b):
        if part is None:
            continue
        if isinstance(part, Row):
            items.extend(part.items)
        else:
            items.append(part)
    return Row(items)


class _PrattMathParser:
    VALID_BRACKET_PAIRS = {
        ("(", ")"), ("[", "]"), ("{", "}"),
        ("(", "]"), ("[", ")"),
    }

    def __init__(self, tokens: list[LexToken], depth: int = 0):
        if depth > 32:
            raise _ParseFailure("Nesting depth exceeded")
        self.toks = tokens
        self.n = len(tokens)
        self.pos = 0
        self.open_pipe_depth = 0
        self.brace_depth = 0
        self.delim_depth = 0
        self._rec_depth = depth

    def peek(self) -> Optional[LexToken]:
        return self.toks[self.pos] if self.pos < self.n else None

    def consume(self) -> LexToken:
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def parse_full(self) -> Row:
        if self.n == 0:
            raise _ParseFailure("Empty")
        node = self.parse_expr(0)
        if self.pos < self.n:
            raise _ParseFailure(f"Unconsumed token: {self.toks[self.pos]}")
        return _finalize_ast_groups(ensure_row(node))

    def _parse_mini_string(self, mini: str) -> Row:
        sub_toks = [t for t in _lex_plain_chunk(mini) if t.kind != "TEXT"]
        if not sub_toks:
            return Row([Sym(c) for c in mini])
        p = _PrattMathParser(sub_toks, depth=self._rec_depth + 1)
        return p.parse_full()

    def _read_tight_vertices(self) -> Row:
        v_items: list[MathNode] = []
        while self.pos < self.n:
            tk = self.toks[self.pos]
            if tk.spaced and v_items:
                break
            if tk.kind == "VAR" and tk.val.isupper():
                self.pos += 1
                base: MathNode = Sym(tk.val, role="var")
                primes: list[MathNode] = []
                while self.pos < self.n and not self.toks[self.pos].spaced and self.toks[self.pos].kind == "PRIME":
                    ptk = self.consume()
                    primes.append(Sym(ptk.val))
                if primes:
                    base = Script(base=base, sup=Row(primes))
                v_items.append(base)
            else:
                break
        if not v_items:
            raise _ParseFailure("Missing geometric vertices")
        return Row(v_items)

    def _nud(self, tok: LexToken) -> MathNode:
        k, v = tok.kind, tok.val

        if k == "NUM":
            return _make_num_node(v)
        if k == "VFRAC":
            n_s, d_s = VULGAR_FRACS[v]
            return Frac(ensure_row(_make_num_node(n_s)), ensure_row(_make_num_node(d_s)))
        if k == "VAR":
            return Sym(v, role="var")
        if k == "GREEK":
            return Sym(v)
        if k in ("SYM", "DOTS"):
            return Sym(v)

        if k == "FUNC":
            fn_sym: MathNode = Sym(v, role="func", func_start=True)
            fn_sym = self._attach_scripts(fn_sym)
            nxt = self.peek()
            if nxt and nxt.kind in ("NUM", "VAR", "GREEK", "OPEN", "PIPE", "ROOT", "FUNC"):
                arg = self.parse_expr(55)
                return _flatten_into_row(fn_sym, arg)
            return fn_sym

        if k == "GEOM":
            g_node: MathNode = (
                Row([Sym("Rt", role="func", func_start=True), Sym("△")])
                if v == "Rt△"
                else Sym(v)
            )
            verts = self._read_tight_vertices()
            return _flatten_into_row(g_node, verts)

        if k == "ARC":
            verts = self._read_tight_vertices()
            return Accent(verts, "arc")

        if k == "AREA_PREFIX":
            verts = self._read_tight_vertices()
            sub_row = _flatten_into_row(Sym(v), verts)
            return Script(base=Sym("S", role="var"), sub=sub_row)

        if k == "ROOT":
            idx_row = Row([Sym("3", role="num")]) if v == "∛" else None
            nxt = self.peek()
            if nxt is None:
                raise _ParseFailure("Dangling radical")
            if nxt.kind == "OPEN" and nxt.val == "(":
                self.consume()
                self.delim_depth += 1
                rad_node = self.parse_expr(0)
                self.delim_depth -= 1
                cl = self.peek()
                if cl is None or cl.kind != "CLOSE" or cl.val != ")":
                    raise _ParseFailure("Unclosed radical '('")
                self.consume()
                return Root(_finalize_ast_groups(ensure_row(rad_node)), index=idx_row)
            rad_node = self.parse_expr(82)
            return Root(_finalize_ast_groups(ensure_row(rad_node)), index=idx_row)

        if k == "OPEN":
            if self.delim_depth > 48:
                raise _ParseFailure("Bracket nesting too deep")
            self.delim_depth += 1
            if v == "{":
                self.brace_depth += 1
            inner_node = self.parse_expr(0)
            if v == "{":
                self.brace_depth -= 1
            self.delim_depth -= 1
            cl = self.peek()
            if cl is None or cl.kind != "CLOSE" or (v, cl.val) not in self.VALID_BRACKET_PAIRS:
                raise _ParseFailure(f"Unmatched '{v}'")
            self.consume()
            return _ParenGroup(ensure_row(inner_node), left=v, right=cl.val)

        if k == "PIPE":
            self.open_pipe_depth += 1
            inner_node = self.parse_expr(7)
            self.open_pipe_depth -= 1
            cl = self.peek()
            if cl is None or cl.kind != "PIPE":
                raise _ParseFailure("Unclosed '|'")
            self.consume()
            inner_clean = _finalize_ast_groups(ensure_row(inner_node))
            if _has_tall_content(inner_clean):
                return Fence(inner_clean, left="|", right="|")
            return Row([Sym("|", role="func"), *inner_clean.items, Sym("|", role="func")])

        if k == "OP" and v in ("+", "-", "±", "∓"):
            rhs = self.parse_expr(55)
            return _flatten_into_row(Sym(v), rhs)

        if k == "LOGIC" and v in ("∵", "∴"):
            if self.peek() is None:
                return Sym(v)
            rhs = self.parse_expr(8)
            return _flatten_into_row(Sym(v), rhs)

        raise _ParseFailure(f"Unexpected prefix token: {tok}")

    def _attach_scripts(self, base: MathNode) -> MathNode:
        """Consume tight postfix primes, degrees, subscripts, and superscripts at bp=85."""
        sub_row: Optional[Row] = None
        sup_row: Optional[Row] = None
        primes: list[MathNode] = []

        while self.pos < self.n:
            nxt = self.toks[self.pos]
            if nxt.kind == "PRIME" and not nxt.spaced:
                self.consume()
                primes.append(Sym(nxt.val))
                continue
            if nxt.kind == "DEG" and not nxt.spaced and not primes and sub_row is None and sup_row is None:
                self.consume()
                base = _flatten_into_row(base, Sym("°"))
                if self.pos < self.n and self.toks[self.pos].kind == "NUM" and not self.toks[self.pos].spaced:
                    min_tok = self.consume()
                    base = _flatten_into_row(base, _make_num_node(min_tok.val))
                    if self.pos < self.n and self.toks[self.pos].kind == "PRIME" and not self.toks[self.pos].spaced:
                        p_tok = self.consume()
                        base = _flatten_into_row(base, Sym(p_tok.val))
                continue
            if nxt.kind == "SUP_UNI" and not nxt.spaced:
                if sup_row is not None:
                    raise _ParseFailure("Double superscript")
                self.consume()
                sup_row = self._parse_mini_string(nxt.val)
                continue
            if nxt.kind == "SUB_UNI" and not nxt.spaced:
                if sub_row is not None:
                    raise _ParseFailure("Double subscript")
                self.consume()
                sub_row = self._parse_mini_string(nxt.val)
                continue
            if nxt.kind in ("CARET", "UNDER") and not nxt.spaced:
                is_sup = nxt.kind == "CARET"
                if is_sup and sup_row is not None:
                    raise _ParseFailure("Double superscript '^'")
                if not is_sup and sub_row is not None:
                    raise _ParseFailure("Double subscript '_'")
                self.consume()
                arg_tok = self.peek()
                if arg_tok is None:
                    raise _ParseFailure("Dangling ^ or _")
                if arg_tok.kind == "OPEN" and arg_tok.val in ("(", "{"):
                    open_c = self.consume().val
                    close_c = ")" if open_c == "(" else "}"
                    self.delim_depth += 1
                    inner_s = self.parse_expr(0)
                    self.delim_depth -= 1
                    if self.peek() is None or self.peek().kind != "CLOSE" or self.peek().val != close_c:  # type: ignore[union-attr]
                        raise _ParseFailure("Unclosed script group")
                    self.consume()
                    arg_r = _finalize_ast_groups(ensure_row(inner_s))
                elif arg_tok.kind == "OP" and arg_tok.val in ("+", "-"):
                    sign_tok = self.consume()
                    val_tok = self.peek()
                    if val_tok is None:
                        raise _ParseFailure("Dangling sign in script")
                    atom_s = self._nud(self.consume())
                    arg_r = _flatten_into_row(Sym(sign_tok.val), _finalize_ast_groups(ensure_row(atom_s)))
                else:
                    atom_s = self._nud(self.consume())
                    arg_r = _finalize_ast_groups(ensure_row(atom_s))
                if is_sup:
                    sup_row = arg_r
                else:
                    sub_row = arg_r
                continue
            break

        if primes:
            sup_row = Row(primes + (sup_row.items if sup_row else []))
        if sub_row is None and sup_row is None:
            return base
        return Script(base=base, sub=sub_row, sup=sup_row)

    def _can_juxtapose(self, nxt: LexToken) -> bool:
        return nxt.kind in ("NUM", "VFRAC", "VAR", "GREEK", "FUNC", "ROOT", "OPEN", "GEOM", "ARC", "AREA_PREFIX", "SYM")

    def _next_lbp(self, left: MathNode) -> int:
        nxt = self.peek()
        if nxt is None:
            return 0
        k = nxt.kind

        if k in ("PRIME", "DEG", "SUP_UNI", "SUB_UNI", "CARET", "UNDER") and not nxt.spaced:
            return 85
        if k == "SLASH":
            return 60
        if k == "PIPE":
            if self.open_pipe_depth > 0:
                return 0
            if self.brace_depth > 0:
                return 6
            return 0
        if self._can_juxtapose(nxt):
            if not nxt.spaced:
                return 70
            if _is_pure_integer_ast(left) and nxt.kind == "NUM":
                return 0
            return 48
        if k == "MUL":
            return 50
        if k == "OP":
            return 30
        if k == "RATIO":
            return 25
        if k == "SET":
            return 20
        if k == "REL":
            return 12
        if k == "LOGIC":
            return 8
        if k == "COMMA":
            return 4 if self.delim_depth > 0 else 0
        return 0

    def parse_expr(self, min_bp: int) -> MathNode:
        first = self.peek()
        if first is None:
            raise _ParseFailure("Unexpected EOF")
        self.consume()
        left = self._nud(first)
        left = self._attach_scripts(left)

        while True:
            lbp = self._next_lbp(left)
            if lbp <= min_bp or lbp == 0:
                break

            nxt = self.peek()
            assert nxt is not None

            if nxt.kind in ("PRIME", "DEG", "SUP_UNI", "SUB_UNI", "CARET", "UNDER") and not nxt.spaced:
                if isinstance(left, Script) and nxt.kind in ("SUP_UNI", "CARET") and left.sup is not None:
                    raise _ParseFailure("Double superscript")
                if isinstance(left, Script) and nxt.kind in ("SUB_UNI", "UNDER") and left.sub is not None:
                    raise _ParseFailure("Double subscript")
                left = self._attach_scripts(left)
                continue

            if nxt.kind == "SLASH":
                self.consume()
                r_tok = self.peek()
                if r_tok is None:
                    raise _ParseFailure("Dangling '/'")
                # PAR-02 FIX: Attach postfix scripts (e.g. ² / ^2 / ^{-2}) directly onto the denominator
                # integer BEFORE stopping tight variable multiplication!
                # Thus '3/2²' -> 3/(2²), while '1/2x²' -> (1/2)x²!
                if _is_pure_integer_ast(left) and _is_pure_integer_token(r_tok):
                    int_tok = self.consume()
                    den_atom = self._attach_scripts(_make_num_node(int_tok.val))
                    den_row = ensure_row(den_atom)
                else:
                    rhs = self.parse_expr(65)
                    den_row = _unwrap_group(rhs, for_fraction=True)
                num_row = _unwrap_group(left, for_fraction=True)
                left = Frac(num_row, den_row)
                continue

            if nxt.kind == "PIPE" and self.brace_depth > 0 and self.open_pipe_depth == 0:
                self.consume()
                rhs = self.parse_expr(6)
                left = _flatten_into_row(left, rhs, op=Sym("∣"))
                continue

            if self._can_juxtapose(nxt):
                rbp = 70 if not nxt.spaced else 48
                rhs = self.parse_expr(rbp)
                left = _flatten_into_row(left, rhs)
                continue

            if nxt.kind in ("MUL", "OP", "RATIO", "SET", "REL", "LOGIC"):
                op_tok = self.consume()
                rhs = self.parse_expr(lbp)
                op_sym = Sym(":", role="func") if op_tok.kind == "RATIO" else Sym(op_tok.val)
                left = _flatten_into_row(left, rhs, op=op_sym)
                continue

            if nxt.kind == "COMMA" and self.delim_depth > 0:
                self.consume()
                rhs = self.parse_expr(4)
                left = _flatten_into_row(left, rhs, op=Sym(",", role="func"))
                continue

            break

        return left


# ---------------------------------------------------------------------------
# Layer 4: AST Structural Complexity Gate & Exact-Span Segmentation
# ---------------------------------------------------------------------------

MATH_OPS_AND_SYMS = (
    REL_OPS | LOGIC_OPS | SET_OPS | ADD_OPS | MUL_OPS | GEOM_PREFIXES
    | {"∣", "∅", "∞", "°", "′", "″", "⋯", ":"}
)


def is_nontrivial_math_ast(node: MathNode) -> bool:
    """True iff the AST represents genuine mathematical structure (including tuples '(1, 2)' / '[0, 1]')."""
    has_template_or_op = False
    has_num = False
    has_var_or_greek = False
    has_bracketed_comma = False

    def walk(n: MathNode, inside_brackets: bool = False) -> None:
        nonlocal has_template_or_op, has_num, has_var_or_greek, has_bracketed_comma
        if isinstance(n, (Frac, Root, Script, Accent, Matrix, BigOp)):
            has_template_or_op = True
            return
        if isinstance(n, ColorSpan):
            walk(n.inner, inside_brackets=inside_brackets)
            return
        if isinstance(n, Fence):
            if n.left in ("|", "‖", "{") or (n.left, n.right) in (("[", ")"), ("(", "]")):
                has_template_or_op = True
                return
            for it in n.inner.items:
                walk(it, inside_brackets=True)
            return
        if isinstance(n, Row):
            items = n.items
            b_depth = 1 if inside_brackets else 0
            for idx, it in enumerate(items):
                if isinstance(it, Sym) and it.text in ("(", "["):
                    if idx > 0 and isinstance(items[idx - 1], Sym) and items[idx - 1].role == "var":
                        has_template_or_op = True
                    b_depth += 1
                    continue
                if isinstance(it, Sym) and it.text in (")", "]"):
                    b_depth = max(0, b_depth - 1)
                    continue
                walk(it, inside_brackets=(b_depth > 0))
            return
        if isinstance(n, Sym):
            if n.role == "func" and n.text in MATH_FUNCTIONS:
                has_template_or_op = True
            elif n.text in MATH_OPS_AND_SYMS or n.text in GREEK_CHARS:
                if n.text in GREEK_CHARS:
                    has_var_or_greek = True
                else:
                    has_template_or_op = True
            elif n.role == "num":
                has_num = True
            elif n.role == "var":
                has_var_or_greek = True
            elif n.text == "," and inside_brackets:
                has_bracketed_comma = True
            elif n.text in ("{", "}", "|"):
                has_template_or_op = True

    walk(node)
    if has_template_or_op:
        if isinstance(node, Row) and len(node.items) >= 2:
            if isinstance(node.items[0], Sym) and node.items[0].text in ("+", "-"):
                if all(isinstance(x, Sym) and (x.role == "num" or x.text in (".", "%")) for x in node.items[1:]):
                    return False
        return True
    if has_num and has_var_or_greek:
        return True
    if has_bracketed_comma:
        return True
    return False


def _slice_orig(chunk: str, toks: list[LexToken]) -> str:
    if not toks:
        return ""
    return chunk[toks[0].start : toks[-1].end]


def _parse_math_token_run(chunk: str, run: list[LexToken]) -> list[InlineSegment]:
    """Split a contiguous run of math-eligible tokens at top-level commas while preserving exact source slices."""
    sub_runs: list[Union[list[LexToken], tuple[int, int]]] = []
    depth = 0
    cur: list[LexToken] = []
    for t in run:
        if t.kind == "OPEN":
            depth += 1
            cur.append(t)
        elif t.kind == "CLOSE":
            depth = max(0, depth - 1)
            cur.append(t)
        elif t.kind == "COMMA" and depth == 0:
            if cur:
                sub_runs.append(cur)
                cur = []
            sub_runs.append((t.start, t.end))
        else:
            cur.append(t)
    if cur:
        sub_runs.append(cur)

    segs: list[InlineSegment] = []
    cursor_pos = run[0].start

    def append_text(s: str) -> None:
        if not s:
            return
        if segs and isinstance(segs[-1], TextSeg):
            segs[-1].text += s
        else:
            segs.append(TextSeg(s))

    for item in sub_runs:
        if isinstance(item, tuple):
            c_st, c_end = item
            if c_st > cursor_pos:
                append_text(chunk[cursor_pos:c_st])
            append_text(chunk[c_st:c_end])
            cursor_pos = c_end
            continue

        if item[0].start > cursor_pos:
            append_text(chunk[cursor_pos : item[0].start])

        # Normalize leading spaced flag on first token of sub-run
        work = [LexToken(item[0].kind, item[0].val, item[0].raw, item[0].start, item[0].end, False), *item[1:]]
        full_end = work[-1].end
        trailing_slice = ""

        # Peel off leading ':' (e.g. after English label 'Note: x = 1')
        leading_end = item[0].start
        while work and work[0].kind == "RATIO":
            popped_l = work.pop(0)
            leading_end = work[0].start if work else popped_l.end
        if leading_end > item[0].start:
            append_text(chunk[item[0].start : leading_end])
        if not work:
            cursor_pos = full_end
            continue
        work = [LexToken(work[0].kind, work[0].val, work[0].raw, work[0].start, work[0].end, False), *work[1:]]

        # Peel off trailing '=' or ':' when dangling right before a blank '______' or prose
        if len(work) >= 2 and (
            (work[-1].kind == "REL" and work[-1].val == "=") or work[-1].kind == "RATIO"
        ):
            work.pop()
            trailing_slice = chunk[work[-1].end : full_end]

        if not work or (
            work[0].kind in ("SLASH", "MUL", "REL", "RATIO", "SET", "CARET", "UNDER")
            or work[-1].kind in ("SLASH", "MUL", "OP", "REL", "RATIO", "SET", "CARET", "UNDER", "ROOT")
        ):
            append_text(chunk[work[0].start : full_end])
            cursor_pos = full_end
            continue

        try:
            parser = _PrattMathParser(work)
            ast = parser.parse_full()
            if is_nontrivial_math_ast(ast):
                raw_sub = _slice_orig(chunk, work)
                segs.append(BareMathSeg(ast=ast, raw=raw_sub))
                append_text(trailing_slice)
            else:
                append_text(chunk[item[0].start : full_end])
        except _ParseFailure:
            append_text(chunk[item[0].start : full_end])
        cursor_pos = full_end

    return segs


def _segment_plain_chunk(chunk: str) -> list[InlineSegment]:
    if not chunk:
        return []
    lex_toks = _lex_plain_chunk(chunk)
    segs: list[InlineSegment] = []
    cursor_pos = 0

    def append_text(s: str) -> None:
        if not s:
            return
        if segs and isinstance(segs[-1], TextSeg):
            segs[-1].text += s
        else:
            segs.append(TextSeg(s))

    i = 0
    n = len(lex_toks)
    while i < n:
        t = lex_toks[i]
        if t.start > cursor_pos:
            append_text(chunk[cursor_pos : t.start])

        if t.kind == "TEXT":
            append_text(chunk[t.start : t.end])
            cursor_pos = t.end
            i += 1
            continue

        j = i
        while j < n and lex_toks[j].kind != "TEXT":
            j += 1
        run = lex_toks[i:j]
        for seg in _parse_math_token_run(chunk, run):
            if isinstance(seg, TextSeg):
                append_text(seg.text)
            else:
                segs.append(seg)
        cursor_pos = run[-1].end
        i = j

    if cursor_pos < len(chunk):
        append_text(chunk[cursor_pos:])

    return segs


def segment_inline_math(line: str, *, auto_bare_math: bool = True) -> list[InlineSegment]:
    """Segment a single inline line into TextSeg, ExplicitLatexSeg, and BareMathSeg (exact source spans!)."""
    if not line:
        return []

    if not auto_bare_math:
        out_basic: list[InlineSegment] = []
        for tok in EXPLICIT_MATH_RE.split(line):
            if not tok:
                continue
            if EXPLICIT_MATH_RE.fullmatch(tok):
                is_d = (tok.startswith("$$") and tok.endswith("$$")) or (tok.startswith(r"\[") and tok.endswith(r"\]"))
                out_basic.append(ExplicitLatexSeg(tok, is_display=is_d))
            else:
                out_basic.append(TextSeg(tok))
        return out_basic

    unescaped_dollars = len(re.findall(r"(?<!\\)\$", line))
    allow_bare = (unescaped_dollars % 2 == 0)

    out: list[InlineSegment] = []

    def append_seg(seg: InlineSegment) -> None:
        if isinstance(seg, TextSeg):
            if not seg.text:
                return
            if out and isinstance(out[-1], TextSeg):
                out[-1].text += seg.text
                return
        out.append(seg)

    for part in EXPLICIT_MATH_RE.split(line):
        if not part:
            continue
        if EXPLICIT_MATH_RE.fullmatch(part):
            is_d = (part.startswith("$$") and tok_end_ok(part))
            append_seg(ExplicitLatexSeg(part, is_display=is_d))
            continue

        if not allow_bare:
            append_seg(TextSeg(part))
            continue

        last_idx = 0
        for m in STRUCTURAL_ANCHOR_RE.finditer(part):
            if m.start() > last_idx:
                for s_seg in _segment_plain_chunk(part[last_idx : m.start()]):
                    append_seg(s_seg)
            append_seg(TextSeg(m.group(0)))
            last_idx = m.end()
        if last_idx < len(part):
            for s_seg in _segment_plain_chunk(part[last_idx:]):
                append_seg(s_seg)

    return out


def tok_end_ok(tok: str) -> bool:
    return (tok.startswith("$$") and tok.endswith("$$")) or (tok.startswith(r"\[") and tok.endswith(r"\]"))


# ---------------------------------------------------------------------------
# Complete Deterministic AST -> LaTeX Serializer
# ---------------------------------------------------------------------------

SYM_TO_LATEX: dict[str, str] = {
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "δ": r"\delta",
    "ϵ": r"\epsilon", "ε": r"\varepsilon", "ζ": r"\zeta", "η": r"\eta",
    "θ": r"\theta", "ϑ": r"\vartheta", "ι": r"\iota", "κ": r"\kappa",
    "λ": r"\lambda", "μ": r"\mu", "ν": r"\nu", "ξ": r"\xi",
    "π": r"\pi", "ϖ": r"\varpi", "ρ": r"\rho", "ς": r"\varsigma", "σ": r"\sigma",
    "τ": r"\tau", "υ": r"\upsilon", "ϕ": r"\phi", "φ": r"\varphi", "χ": r"\chi", "ψ": r"\psi", "ω": r"\omega",
    "Γ": r"\Gamma", "Δ": r"\Delta", "Θ": r"\Theta", "Λ": r"\Lambda", "Ξ": r"\Xi",
    "Π": r"\Pi", "Σ": r"\Sigma", "Υ": r"\Upsilon", "Φ": r"\Phi", "Ψ": r"\Psi", "Ω": r"\Omega",
    "±": r"\pm", "∓": r"\mp", "×": r"\times", "÷": r"\div", "·": r"\cdot", "∗": r"\ast",
    "≠": r"\neq", "≤": r"\leq", "≥": r"\geq", "≈": r"\approx", "≡": r"\equiv",
    "∽": r"\sim", "≌": r"\cong", "⊥": r"\perp", "∥": r"\parallel",
    "∵": r"\because", "∴": r"\therefore",
    "∈": r"\in", "∉": r"\notin", "⊂": r"\subset", "⊃": r"\supset",
    "⊆": r"\subseteq", "⊇": r"\supseteq", "⊄": r"\nsubset", "⊈": r"\nsubseteq",
    "∪": r"\cup", "∩": r"\cap", "∅": r"\varnothing", "∞": r"\infty",
    "→": r"\to", "←": r"\leftarrow", "↔": r"\leftrightarrow",
    "⇒": r"\Rightarrow", "⇐": r"\Leftarrow", "⇔": r"\Leftrightarrow", "↦": r"\mapsto",
    "△": r"\triangle", "□": r"\square", "▱": r"\parallelogram", "⊙": r"\odot", "∠": r"\angle",
    "∣": r"\mid", "⋯": r"\cdots", "…": r"\ldots", "⋮": r"\vdots", "⋱": r"\ddots",
    "°": r"^\circ", "′": "'", "″": "''",
    "ℝ": r"\mathbb{R}", "ℤ": r"\mathbb{Z}", "ℂ": r"\mathbb{C}", "ℚ": r"\mathbb{Q}", "ℕ": r"\mathbb{N}",
    "{": r"\{", "}": r"\}", "%": r"\%",
}

ACCENT_TO_LATEX: dict[str, str] = {
    "vec": r"\overrightarrow",
    "lvec": r"\overleftarrow",
    "lrvec": r"\overleftrightarrow",
    "overline": r"\overline",
    "underline": r"\underline",
    "hat": r"\widehat",
    "arc": r"\wideparen",
    "tilde": r"\widetilde",
    "dot": r"\dot",
    "ddot": r"\ddot",
}

BIGOP_TO_LATEX: dict[str, str] = {
    "∑": r"\sum",
    "∏": r"\prod",
    "∫": r"\int",
    "∪": r"\bigcup",
    "∩": r"\bigcap",
    "lim": r"\lim",
}


def ast_to_latex(node: MathNode) -> str:
    """Deterministically serialize any MathNode AST to canonical LaTeX."""
    if isinstance(node, Sym):
        if node.role == "text":
            return f"\\text{{{node.text}}}"
        if node.role == "func" and node.text in MATH_FUNCTIONS:
            return "\\" + node.text
        if node.role == "func" and node.text == "Rt":
            return r"\text{Rt}"
        if node.text in SYM_TO_LATEX:
            return SYM_TO_LATEX[node.text]
        if node.role == "vec_bold":
            return f"\\boldsymbol{{{node.text}}}"
        return node.text

    if isinstance(node, Space):
        if node.em >= 1.8:
            return r"\qquad "
        if node.em >= 0.8:
            return r"\quad "
        if node.em >= 0.24:
            return r"\; "
        if node.em > 0.05:
            return r"\, "
        return ""

    if isinstance(node, Row):
        parts: list[str] = []
        for it in node.items:
            s = ast_to_latex(it)
            if parts:
                prev = parts[-1]
                if prev.startswith("\\") and prev[-1].isalpha() and s and (s[0].isalpha() or s[0].isdigit()):
                    parts.append(" ")
            parts.append(s)
        return "".join(parts)

    if isinstance(node, Frac):
        cmd = r"\tfrac" if node.small else r"\frac"
        return f"{cmd}{{{ast_to_latex(node.num)}}}{{{ast_to_latex(node.den)}}}"

    if isinstance(node, Root):
        if node.index is not None and node.index.items:
            return f"\\sqrt[{ast_to_latex(node.index)}]{{{ast_to_latex(node.radicand)}}}"
        return f"\\sqrt{{{ast_to_latex(node.radicand)}}}"

    if isinstance(node, Script):
        base_s = ast_to_latex(node.base) if node.base is not None else "{}"
        if isinstance(node.base, (Frac, Script)):
            base_s = f"{{{base_s}}}"
        sub_s = f"_{{{ast_to_latex(node.sub)}}}" if (node.sub and node.sub.items) else ""
        sup_s = ""
        if node.sup and node.sup.items:
            if all(isinstance(x, Sym) and x.text in ("′", "″") for x in node.sup.items):
                sup_s = "".join("''" if x.text == "″" else "'" for x in node.sup.items if isinstance(x, Sym))
            else:
                sup_s = f"^{{{ast_to_latex(node.sup)}}}"
        return f"{base_s}{sub_s}{sup_s}"

    if isinstance(node, Fence):
        dmap = {
            "{": r"\{", "}": r"\}", "|": "|", "‖": r"\|",
            "⟨": r"\langle", "⟩": r"\rangle",
            "⌊": r"\lfloor", "⌋": r"\rfloor",
            "⌈": r"\lceil", "⌉": r"\rceil",
            "(": "(", ")": ")", "[": "[", "]": "]", ".": ".",
        }
        L = dmap.get(node.left, node.left or ".")
        R = dmap.get(node.right, node.right or ".")
        return f"\\left{L} {ast_to_latex(node.inner)} \\right{R}"

    if isinstance(node, Accent):
        macro = ACCENT_TO_LATEX.get(node.kind)
        if not macro:
            raise UnsupportedMathStructureError(f"Cannot serialize Accent kind={node.kind!r} to LaTeX")
        return f"{macro}{{{ast_to_latex(node.base)}}}"

    if isinstance(node, Matrix):
        ncols = max((len(r) for r in node.rows), default=1)
        if node.col_aligns:
            spec = "".join({"left": "l", "center": "c", "right": "r"}.get(a, "c") for a in node.col_aligns)
        else:
            ch = {"left": "l", "center": "c", "right": "r"}.get(node.halign, "c")
            spec = ch * ncols
        row_strs = [" & ".join(ast_to_latex(cell) for cell in r) for r in node.rows]
        return f"\\begin{{array}}{{{spec}}} " + r" \\ ".join(row_strs) + r" \end{array}"

    if isinstance(node, BigOp):
        op_s = BIGOP_TO_LATEX.get(node.op, f"\\operatorname{{{node.op}}}")
        lim_mod = ""
        if node.limits_mode == "underover" and node.op == "∫":
            lim_mod = r"\limits"
        elif node.limits_mode == "subsup" and node.op != "∫":
            lim_mod = r"\nolimits"
        lo_s = f"_{{{ast_to_latex(node.lower)}}}" if (node.lower and node.lower.items) else ""
        hi_s = f"^{{{ast_to_latex(node.upper)}}}" if (node.upper and node.upper.items) else ""
        return f"{op_s}{lim_mod}{lo_s}{hi_s}"

    if isinstance(node, ColorSpan):
        r, g, b = node.rgb
        return f"\\textcolor{{#{r:02X}{g:02X}{b:02X}}}{{{ast_to_latex(node.inner)}}}"

    raise UnsupportedMathStructureError(f"Unsupported AST node type in ast_to_latex: {type(node).__name__}")


# ---------------------------------------------------------------------------
# Unified Syntax-Aware Markdown Pipe Table Splitter (Fixes RTF-01 & DOC-06!)
# ---------------------------------------------------------------------------

TABLE_SEPARATOR_RE = re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$")
_MATH_ABS_INNER_START = set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz+-√∛(") | GREEK_CHARS
_MATH_ABS_INNER_END = set("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz)°′″") | SUP_CHARS | SUB_CHARS | GREEK_CHARS


def parse_markdown_table_separator_cols(sep_line: str) -> Optional[int]:
    """If ``sep_line`` is a valid Markdown table delimiter row (e.g. '|---|---|'), return exact column count."""
    s = sep_line.strip()
    if not TABLE_SEPARATOR_RE.match(s):
        return None
    return len(s[1:-1].split("|"))


def unescape_table_cell_pipes(cell_text: str) -> str:
    """Convert Markdown escaped '\\|' inside table cells into literal '|', leaving LaTeX macros untouched."""
    return cell_text.replace(r"\|", "|")


def _split_table_inner(inner: str, *, allow_bare_abs: bool) -> list[str]:
    cells: list[str] = []
    in_code = False
    in_dollar = False
    in_abs = False
    start = 0
    k = 0
    n = len(inner)

    while k < n:
        ch = inner[k]
        if ch == "\\" and k + 1 < n:
            k += 2
            continue
        if ch == "`" and not in_dollar:
            in_code = not in_code
            k += 1
            continue
        if ch == "$" and not in_code:
            # Handle $$ vs $
            if k + 1 < n and inner[k + 1] == "$":
                in_dollar = not in_dollar
                k += 2
                continue
            in_dollar = not in_dollar
            k += 1
            continue

        if ch == "|" and not in_code and not in_dollar:
            if allow_bare_abs:
                prev_c = inner[k - 1] if k > 0 else " "
                next_c = inner[k + 1] if k + 1 < n else " "
                if not in_abs and next_c in _MATH_ABS_INNER_START:
                    # Verify a matching closing tight '|' exists on a math character before treating as |...|!
                    has_close = False
                    m = k + 2
                    while m < n:
                        if inner[m] == "\\" and m + 1 < n:
                            m += 2
                            continue
                        if inner[m] == "|" and inner[m - 1] in _MATH_ABS_INNER_END:
                            has_close = True
                            break
                        m += 1
                    if has_close:
                        in_abs = True
                        k += 1
                        continue
                elif in_abs and prev_c in _MATH_ABS_INNER_END:
                    in_abs = False
                    k += 1
                    continue

            cells.append(unescape_table_cell_pipes(inner[start:k].strip()))
            start = k + 1
        k += 1

    cells.append(unescape_table_cell_pipes(inner[start:].strip()))
    return cells


def split_markdown_table_row(
    line: str,
    expected_cols: Optional[int] = None,
) -> Optional[tuple[str, list[str], str]]:
    """Split a Markdown pipe table row safely respecting escapes, code, math, and expected column count."""
    s = line.strip()
    if not (s.startswith("|") and s.endswith("|") and len(s) >= 3):
        return None
    if TABLE_SEPARATOR_RE.match(s):
        return None
    lead = line[: len(line) - len(line.lstrip())]
    trail = line[len(line.rstrip()) :]
    inner = s[1:-1]

    cells_strict = _split_table_inner(inner, allow_bare_abs=False)
    cells_abs = _split_table_inner(inner, allow_bare_abs=True)

    if expected_cols is not None:
        if len(cells_abs) == expected_cols:
            return lead, cells_abs, trail
        if len(cells_strict) == expected_cols:
            return lead, cells_strict, trail
    return lead, cells_abs, trail


def _split_markdown_table_line(line: str) -> Optional[tuple[str, list[str], str]]:
    res = split_markdown_table_row(line)
    if res is None or len(res[1]) < 2:
        return None
    return res


def upgrade_bare_math_line(line: str) -> str:
    """Convert bare math in a single line to canonical $...$ via Lexer + Pratt AST + ast_to_latex."""
    if not line.strip():
        return line
    tbl = _split_markdown_table_line(line)
    if tbl is not None:
        lead, cells, trail = tbl
        up_cells = []
        for c in cells:
            segs = segment_inline_math(c, auto_bare_math=True)
            up_cells.append(
                " "
                + "".join(
                    s.text if isinstance(s, TextSeg) else (s.raw if isinstance(s, ExplicitLatexSeg) else f"${ast_to_latex(s.ast)}$")
                    for s in segs
                )
                + " "
            )
        return f"{lead}|{'|'.join(up_cells)}|{trail}"

    segs = segment_inline_math(line, auto_bare_math=True)
    return "".join(
        s.text if isinstance(s, TextSeg) else (s.raw if isinstance(s, ExplicitLatexSeg) else f"${ast_to_latex(s.ast)}$")
        for s in segs
    )


def upgrade_bare_math_text(text: str) -> str:
    """Convert bare math across multi-line text while preserving $$...$$ / \\[...\\] and compact tables."""
    norm = text.replace("\r\n", "\n")
    disp_masks: list[str] = []

    def mask_disp(m: re.Match) -> str:
        idx = len(disp_masks)
        disp_masks.append(m.group(0))
        return f"\ue000{chr(0xE100 + idx)}\ue001"

    masked = DISPLAY_BLOCK_RE.sub(mask_disp, norm)
    raw_lines = masked.split("\n")
    out_lines: list[str] = []
    i = 0
    while i < len(raw_lines):
        # Detect Markdown table block using separator line
        if i + 1 < len(raw_lines):
            exp_cols = parse_markdown_table_separator_cols(raw_lines[i + 1])
            if exp_cols is not None and raw_lines[i].strip().startswith("|") and raw_lines[i].strip().endswith("|"):
                hdr_parsed = split_markdown_table_row(raw_lines[i], expected_cols=exp_cols)
                if hdr_parsed is not None:
                    while i < len(raw_lines) and raw_lines[i].strip().startswith("|") and raw_lines[i].strip().endswith("|"):
                        if TABLE_SEPARATOR_RE.match(raw_lines[i].strip()):
                            out_lines.append(raw_lines[i])
                        else:
                            rp = split_markdown_table_row(raw_lines[i], expected_cols=exp_cols)
                            if rp is not None:
                                lead, cells, trail = rp
                                up_cells = []
                                for c in cells:
                                    segs = segment_inline_math(c, auto_bare_math=True)
                                    up_cells.append(
                                        " "
                                        + "".join(
                                            s.text
                                            if isinstance(s, TextSeg)
                                            else (s.raw if isinstance(s, ExplicitLatexSeg) else f"${ast_to_latex(s.ast)}$")
                                            for s in segs
                                        )
                                        + " "
                                    )
                                out_lines.append(f"{lead}|{'|'.join(up_cells)}|{trail}")
                            else:
                                out_lines.append(raw_lines[i])
                        i += 1
                    continue
        out_lines.append(upgrade_bare_math_line(raw_lines[i]))
        i += 1

    upgraded = "\n".join(out_lines)
    for idx, orig in enumerate(disp_masks):
        upgraded = upgraded.replace(f"\ue000{chr(0xE100 + idx)}\ue001", orig)
    return upgraded
