"""Presentation MathML and Word OMML (<m:oMath>) Strict Parsers to QuickMathPaste AST.

Fixes:
  - PAR-09: MathML support matrix (<semantics> selects primary presentation & ignores <annotation*>,
            rejects <mphantom>, zero-bar <mfrac linethickness="0">, <mprescripts>, and compound munder/munderover
            bases that cannot be faithfully represented, instead of flattening or fabricating 'lim'/'∑').
  - PAR-10: OMML support matrix (maps <m:acc> single/double dots for recurring decimals 0.\\dot{3}, left/bi-arrows,
            bars/hats/tildes/arcs; rejects unknown accents, <m:f type="noBar">, <m:sPre>, curly <m:groupChr>,
            and compound <m:limLow>/<m:limUpp> so DOCX preserves original <m:oMath> untouched!).
  - PAR-11: Replaces destructive blanket NFKC with targeted character classification (preserving Unicode
            superscripts x² -> Script, subscripts a₁ -> Script, vulgar fractions ½ -> Frac, circled digits ①,
            and Mathematical Alphanumerics U+1D400..U+1D7FF).
"""

from __future__ import annotations
from typing import Optional
from lxml import etree as E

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
from .latex_parser import parse_color_spec
from .symbols import KNOWN_FUNCTIONS, normalize_math_unicode_char

M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

MAX_XML_DEPTH = 64

SUP_CHAR_MAP: dict[str, str] = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
    "⁺": "+", "⁻": "-", "⁼": "=", "⁽": "(", "⁾": ")", "ⁿ": "n", "ⁱ": "i",
}
SUB_CHAR_MAP: dict[str, str] = {
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4",
    "₅": "5", "₆": "6", "₇": "7", "₈": "8", "⁹": "9",
    "₊": "+", "₋": "-", "₌": "=", "₍": "(", "₎": ")",
    "ₐ": "a", "ₑ": "e", "ₒ": "o", "ₓ": "x",
    "ₕ": "h", "ₖ": "k", "ₗ": "l", "ₘ": "m", "ₙ": "n", "ₚ": "p", "ₛ": "s", "ₜ": "t",
    "ᵢ": "i", "ᵣ": "r", "ᵤ": "u", "ᵥ": "v", "ⱼ": "j",
}
VULGAR_FRACTIONS: dict[str, tuple[str, str]] = {
    "½": ("1", "2"), "⅓": ("1", "3"), "⅔": ("2", "3"),
    "¼": ("1", "4"), "¾": ("3", "4"),
    "⅕": ("1", "5"), "⅖": ("2", "5"), "⅗": ("3", "5"), "⅘": ("4", "5"),
    "⅙": ("1", "6"), "⅚": ("5", "6"),
    "⅛": ("1", "8"), "⅜": ("3", "8"), "⅝": ("5", "8"), "⅞": ("7", "8"),
}
FULLWIDTH_ASCII_MAP = {chr(0xFF01 + i): chr(0x21 + i) for i in range(94)}


def _local(tag: str) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _attr(elem: E._Element, name: str, default: str = "") -> str:
    for k, v in elem.attrib.items():
        if _local(k) == name:
            return v
    return default


def _safe_parse_xml(xml_in: str | bytes | E._Element) -> E._Element:
    if isinstance(xml_in, E._Element):
        return xml_in
    parser = E.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    raw = xml_in.encode("utf-8") if isinstance(xml_in, str) else xml_in
    return E.fromstring(raw, parser=parser)


def _tokenize_math_text(txt: str, *, nor: bool = False, default_role: str = "auto") -> list[MathNode]:
    """Tokenize math run text WITHOUT blanket NFKC so x², a₁, ①, ½, and 𝑥 preserve exact semantics!"""
    tokens: list[MathNode] = []
    n = len(txt)
    i = 0

    while i < n:
        ch = txt[i]
        if ch in ("\u2061", "\u2062", "\u2063", "\u200b", "\ufeff"):
            i += 1
            continue

        # Convert fullwidth ASCII digits/letters/operators safely (never touching superscripts or circled digits!)
        if not nor and ch in FULLWIDTH_ASCII_MAP and ch not in ("（", "）", "，", "；", "：", "？", "！"):
            ch = FULLWIDTH_ASCII_MAP[ch]

        # 1. Unicode Superscripts (e.g. x², m², 10⁻³) -> attach Script onto preceding token!
        if ch in SUP_CHAR_MAP:
            sup_chars: list[MathNode] = []
            while i < n and txt[i] in SUP_CHAR_MAP:
                mc = SUP_CHAR_MAP[txt[i]]
                sup_chars.append(Sym(mc, role="num" if mc.isdigit() else ("var" if mc.isalpha() else "auto")))
                i += 1
            sup_r = Row(sup_chars)
            if tokens:
                base_n = tokens.pop()
                if isinstance(base_n, Script) and base_n.sup is None:
                    tokens.append(Script(base=base_n.base, sub=base_n.sub, sup=sup_r))
                else:
                    tokens.append(Script(base=base_n, sup=sup_r))
            else:
                raise UnsupportedMathStructureError("Detached leading Unicode superscript without base")
            continue

        # 2. Unicode Subscripts (e.g. a₁, x₀) -> attach Script onto preceding token!
        if ch in SUB_CHAR_MAP:
            sub_chars: list[MathNode] = []
            while i < n and txt[i] in SUB_CHAR_MAP:
                mc = SUB_CHAR_MAP[txt[i]]
                sub_chars.append(Sym(mc, role="num" if mc.isdigit() else ("var" if mc.isalpha() else "auto")))
                i += 1
            sub_r = Row(sub_chars)
            if tokens:
                base_n = tokens.pop()
                if isinstance(base_n, Script) and base_n.sub is None:
                    tokens.append(Script(base=base_n.base, sub=sub_r, sup=base_n.sup))
                else:
                    tokens.append(Script(base=base_n, sub=sub_r))
            else:
                raise UnsupportedMathStructureError("Detached leading Unicode subscript without base")
            continue

        # 3. Vulgar fractions (½ -> Frac(1, 2))
        if ch in VULGAR_FRACTIONS:
            num_s, den_s = VULGAR_FRACTIONS[ch]
            tokens.append(Frac(Row([Sym(num_s, role="num")]), Row([Sym(den_s, role="num")])))
            i += 1
            continue

        # 4. Mathematical Alphanumeric Symbols (U+1D400..U+1D7FF) & Double-Struck
        norm = normalize_math_unicode_char(ch)
        if norm is not None:
            norm_ch, norm_role = norm
            eff_role = norm_role if default_role == "auto" or norm_role in ("bb", "vec_bold") else default_role
            tokens.append(Sym(norm_ch, role=eff_role))
            i += 1
            continue

        if nor:
            tokens.append(Sym(ch, role="text"))
            i += 1
            continue

        if "0" <= ch <= "9":
            tokens.append(Sym(ch, role="vec_bold" if default_role == "vec_bold" else "num"))
            i += 1
            continue

        # Known multi-letter functions (sin, cos, lim, Rt, etc.)
        if ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
            matched_fn = None
            for fn in ("arcsin", "arccos", "arctan", "sin", "cos", "tan", "cot", "log", "lg", "ln", "lim", "max", "min", "Rt"):
                if txt.startswith(fn, i) and (i + len(fn) == n or not txt[i + len(fn)].isalpha()):
                    matched_fn = fn
                    break
            if matched_fn:
                tokens.append(Sym(matched_fn, role="func", func_start=True))
                i += len(matched_fn)
                continue

        # Normalize degree ring '∘' immediately following digits (e.g. '90∘' -> '90°')
        if ch == "∘" and tokens and isinstance(tokens[-1], Sym) and tokens[-1].role == "num":
            tokens.append(Sym("°"))
            i += 1
            continue

        tokens.append(Sym(ch, role=default_role))
        i += 1

    return tokens


# ── Presentation MathML Parser ─────────────────────────────

def parse_mathml(mathml_xml: str | bytes | E._Element) -> Row:
    """Parse Presentation MathML XML into a QuickMathPaste Row AST."""
    root = _safe_parse_xml(mathml_xml)
    return ensure_row(_mml_elem(root, depth=0))


def _mml_children_row(elem: E._Element, depth: int) -> Row:
    items: list[MathNode] = []
    for ch in elem:
        if not isinstance(ch.tag, str):
            continue
        n = _mml_elem(ch, depth + 1)
        if n is not None:
            if isinstance(n, Row):
                items.extend(n.items)
            else:
                items.append(n)
    return Row(items)


def _is_zero_length_attr(val: str) -> bool:
    s = val.strip().lower()
    if not s:
        return False
    for unit in ("pt", "px", "em", "ex", "mm", "cm", "in", "%"):
        if s.endswith(unit):
            s = s[: -len(unit)].strip()
            break
    try:
        return float(s) == 0.0
    except ValueError:
        return False


def _mml_elem(elem: E._Element, depth: int = 0) -> Optional[MathNode]:
    if depth > MAX_XML_DEPTH:
        raise FormulaTooLargeError(f"MathML nesting depth exceeds limit ({MAX_XML_DEPTH})")

    tag = _local(elem.tag)
    kids = [c for c in elem if isinstance(c.tag, str)]

    if tag in ("annotation", "annotation-xml", "none"):
        return None

    if tag == "semantics":
        # W3C MathML 3 Chapter 5: Render ONLY the first child (primary presentation expression), ignoring annotations!
        for k in kids:
            if _local(k.tag) not in ("annotation", "annotation-xml"):
                return _mml_elem(k, depth + 1)
        return Row([])

    if tag == "mphantom":
        raise UnsupportedMathStructureError("MathML <mphantom> invisible spacing element is not supported in MTEF")

    if tag in ("math", "mrow", "mpadded"):
        return _mml_children_row(elem, depth)

    if tag == "mstyle":
        inner = _mml_children_row(elem, depth)
        mv = _attr(elem, "mathvariant").strip().lower()
        if mv in ("bold", "bold-italic", "bold-sans-serif"):
            for it in inner.items:
                if isinstance(it, Sym):
                    it.role = "vec_bold"
        elif mv == "double-struck":
            for it in inner.items:
                if isinstance(it, Sym):
                    it.role = "bb"
        col = _attr(elem, "mathcolor") or _attr(elem, "color")
        if col:
            return ColorSpan(inner, parse_color_spec(col))
        return inner

    if tag in ("mi", "mn", "mo", "mtext"):
        raw_txt = "".join(elem.itertext())
        txt = raw_txt if tag == "mtext" else raw_txt.strip()
        if not txt or txt in ("\u2061", "\u2062", "\u2063"):
            return None
        if tag == "mtext":
            toks = _tokenize_math_text(txt, nor=True, default_role="text")
            return Row(toks) if len(toks) > 1 else (toks[0] if toks else None)
        mv = _attr(elem, "mathvariant").strip().lower()
        role = "auto"
        if mv == "double-struck":
            role = "bb"
        elif mv in ("bold", "bold-italic", "bold-sans-serif"):
            role = "vec_bold"
        elif mv == "normal":
            role = "func"
        elif tag == "mn":
            role = "num"

        if tag == "mi" and (txt in KNOWN_FUNCTIONS or (len(txt) > 1 and txt.isalpha() and mv == "normal")):
            return Sym(txt, role="func", func_start=True)

        toks = _tokenize_math_text(txt, nor=False, default_role=role)
        if not toks:
            return None
        return Row(toks) if len(toks) > 1 else toks[0]

    if tag == "mspace":
        w_str = _attr(elem, "width").strip().lower()
        em_val = 0.25
        if w_str.endswith("em"):
            try:
                em_val = max(0.0, min(4.0, float(w_str[:-2].strip())))
            except ValueError:
                pass
        return Space(em_val)

    if tag == "mfrac":
        if len(kids) != 2:
            raise UnsupportedMathStructureError(f"Invalid <mfrac> child count ({len(kids)})")
        lt = _attr(elem, "linethickness")
        if lt and _is_zero_length_attr(lt):
            raise UnsupportedMathStructureError("MathML zero-thickness <mfrac> stack is not supported in MTEF")
        bevel = _attr(elem, "bevelled").lower() == "true"
        return Frac(ensure_row(_mml_elem(kids[0], depth + 1)), ensure_row(_mml_elem(kids[1], depth + 1)), slash=bevel)

    if tag == "msqrt":
        return Root(_mml_children_row(elem, depth))

    if tag == "mroot":
        if len(kids) != 2:
            raise UnsupportedMathStructureError(f"Invalid <mroot> child count ({len(kids)})")
        return Root(ensure_row(_mml_elem(kids[0], depth + 1)), index=ensure_row(_mml_elem(kids[1], depth + 1)))

    if tag == "msup":
        if len(kids) != 2:
            raise UnsupportedMathStructureError(f"Invalid <msup> child count ({len(kids)})")
        base_n = _mml_elem(kids[0], depth + 1)
        sup_r = ensure_row(_mml_elem(kids[1], depth + 1))
        if len(sup_r.items) == 1 and isinstance(sup_r.items[0], Sym) and sup_r.items[0].text in ("°", "∘"):
            return Row([*ensure_row(base_n).items, Sym("°")])
        if isinstance(base_n, Sym) and base_n.text in ("∑", "∏", "∫", "∪", "∩"):
            return BigOp(base_n.text, upper=sup_r, limits_mode="subsup")
        return Script(base=base_n, sup=sup_r)

    if tag == "msub":
        if len(kids) != 2:
            raise UnsupportedMathStructureError(f"Invalid <msub> child count ({len(kids)})")
        base_n = _mml_elem(kids[0], depth + 1)
        sub_r = ensure_row(_mml_elem(kids[1], depth + 1))
        if isinstance(base_n, Sym) and base_n.text in ("∑", "∏", "∫", "lim"):
            return BigOp(base_n.text, lower=sub_r, limits_mode="subsup" if base_n.text != "lim" else "underover")
        return Script(base=base_n, sub=sub_r)

    if tag == "msubsup":
        if len(kids) != 3:
            raise UnsupportedMathStructureError(f"Invalid <msubsup> child count ({len(kids)})")
        base_n = _mml_elem(kids[0], depth + 1)
        sub_r = ensure_row(_mml_elem(kids[1], depth + 1))
        sup_r = ensure_row(_mml_elem(kids[2], depth + 1))
        if isinstance(base_n, Sym) and base_n.text in ("∑", "∏", "∫"):
            return BigOp(base_n.text, lower=sub_r, upper=sup_r, limits_mode="subsup")
        return Script(base=base_n, sub=sub_r, sup=sup_r)

    if tag == "mmultiscripts":
        if any(_local(k.tag) == "mprescripts" for k in kids):
            raise UnsupportedMathStructureError("MathML <mprescripts> pre-scripts are not supported in MTEF")
        if len(kids) == 3:
            base_n = _mml_elem(kids[0], depth + 1)
            sub_r = ensure_row(_mml_elem(kids[1], depth + 1)) if _local(kids[1].tag) != "none" else None
            sup_r = ensure_row(_mml_elem(kids[2], depth + 1)) if _local(kids[2].tag) != "none" else None
            return Script(base=base_n, sub=sub_r, sup=sup_r)
        raise UnsupportedMathStructureError("Multi-pair <mmultiscripts> is not supported in MTEF")

    if tag == "munder":
        if len(kids) != 2:
            raise UnsupportedMathStructureError(f"Invalid <munder> child count ({len(kids)})")
        base_n = _mml_elem(kids[0], depth + 1)
        under_r = ensure_row(_mml_elem(kids[1], depth + 1))
        utxt = "".join(kids[1].itertext()).strip()
        if utxt in ("_", "¯", "―", "−", "\u00af", "\u0304", "\u0305", "\u0332"):
            return Accent(ensure_row(base_n), "underline")
        if isinstance(base_n, Sym) and (base_n.text in ("∑", "∏", "∫", "∪", "∩", "lim") or base_n.text.isalpha()):
            return BigOp(base_n.text, lower=under_r, limits_mode="underover")
        raise UnsupportedMathStructureError("MathML <munder> over compound base expression is not supported in MTEF")

    if tag == "mover":
        if len(kids) != 2:
            raise UnsupportedMathStructureError(f"Invalid <mover> child count ({len(kids)})")
        base_n = _mml_elem(kids[0], depth + 1)
        base_r = ensure_row(base_n)
        over_r = ensure_row(_mml_elem(kids[1], depth + 1))
        otxt = "".join(kids[1].itertext()).strip()
        if otxt in ("→", "⇀", "\u20d7", "\u2192"):
            return Accent(base_r, "vec")
        if otxt in ("←", "\u2190", "\u20d6"):
            return Accent(base_r, "lvec")
        if otxt in ("↔", "\u2194", "\u20e1"):
            return Accent(base_r, "lrvec")
        if otxt in ("¯", "―", "−", "\u00af", "\u0304", "\u0305"):
            return Accent(base_r, "overline")
        if otxt in ("^", "ˆ", "\u0302"):
            return Accent(base_r, "hat")
        if otxt in ("︵", "⌢", "\u2322", "\u0311"):
            return Accent(base_r, "arc")
        if otxt in ("~", "˜", "\u0303"):
            return Accent(base_r, "tilde")
        if otxt in ("˙", "\u02d9", "\u0307", "."):
            return Accent(base_r, "dot")
        if otxt in ("¨", "\u0308"):
            return Accent(base_r, "ddot")
        if isinstance(base_n, Sym) and base_n.text in ("∑", "∏", "∫", "∪", "∩"):
            return BigOp(base_n.text, upper=over_r, limits_mode="underover")
        raise UnsupportedMathStructureError(f"Unsupported MathML <mover> accent/overscript {otxt!r}")

    if tag == "munderover":
        if len(kids) != 3:
            raise UnsupportedMathStructureError(f"Invalid <munderover> child count ({len(kids)})")
        base_n = _mml_elem(kids[0], depth + 1)
        lo_r = ensure_row(_mml_elem(kids[1], depth + 1))
        hi_r = ensure_row(_mml_elem(kids[2], depth + 1))
        if isinstance(base_n, Sym) and (base_n.text in ("∑", "∏", "∫", "∪", "∩", "lim") or base_n.text.isalpha()):
            return BigOp(base_n.text, lower=lo_r, upper=hi_r, limits_mode="underover")
        raise UnsupportedMathStructureError("MathML <munderover> over compound base expression is not supported in MTEF")

    if tag == "mfenced":
        open_d = elem.attrib.get("open", "(")
        close_d = elem.attrib.get("close", ")")
        sep = elem.attrib.get("separators", ",")
        inner_parts: list[MathNode] = []
        for idx, ch in enumerate(kids):
            if idx > 0 and sep:
                s_ch = sep[min(idx - 1, len(sep) - 1)]
                if s_ch.strip():
                    inner_parts.append(Sym(s_ch, role="func"))
            n = _mml_elem(ch, depth + 1)
            if n is not None:
                inner_parts.extend(n.items if isinstance(n, Row) else [n])
        return Fence(Row(inner_parts), left=open_d if open_d else ".", right=close_d if close_d else ".")

    if tag == "mtable":
        rows: list[list[Row]] = []
        col_aligns_attr = _attr(elem, "columnalign").strip()
        col_aligns = [a for a in col_aligns_attr.split() if a in ("left", "center", "right")] if col_aligns_attr else None
        for tr in kids:
            if _local(tr.tag) in ("mtr", "mlabeledtr"):
                r_cells = [ensure_row(_mml_elem(td, depth + 1)) for td in tr if _local(td.tag) == "mtd"]
                rows.append(r_cells)
        ncols = max((len(r) for r in rows), default=1)
        halign = col_aligns[0] if (col_aligns and len(set(col_aligns)) == 1) else ("left" if ncols == 1 else "center")
        return Matrix(rows, halign=halign, col_aligns=col_aligns)

    if tag == "mtd":
        return _mml_children_row(elem, depth)

    raise UnsupportedMathStructureError(f"Unsupported MathML element <{tag}>")


# ── Direct Word OMML (<m:oMath>) Parser ────────────────────

def parse_omml(omml_elem: str | bytes | E._Element) -> Row:
    """Directly parse a Word <m:oMath> or <m:oMathPara> element into a QuickMathPaste Row AST."""
    root = _safe_parse_xml(omml_elem)
    if _local(root.tag) == "oMathPara":
        oms = [c for c in root if isinstance(c.tag, str) and _local(c.tag) == "oMath"]
        if len(oms) == 1:
            root = oms[0]
        elif len(oms) > 1:
            items: list[MathNode] = []
            for idx, om in enumerate(oms):
                if idx > 0:
                    items.append(Space(0.5))
                items.extend(_omml_seq(om, depth=0).items)
            return Row(items)
    return _omml_seq(root, depth=0)


def _find_m(elem: Optional[E._Element], child_name: str) -> Optional[E._Element]:
    if elem is None:
        return None
    for c in elem:
        if isinstance(c.tag, str) and _local(c.tag) == child_name:
            return c
    return None


def _omml_val(prop_parent: Optional[E._Element], prop_name: str, default: str = "") -> str:
    p = _find_m(prop_parent, prop_name)
    if p is None:
        return default
    return _attr(p, "val", default)


def _omml_seq(container: Optional[E._Element], depth: int = 0) -> Row:
    if depth > MAX_XML_DEPTH:
        raise FormulaTooLargeError(f"OMML nesting depth exceeds limit ({MAX_XML_DEPTH})")
    if container is None:
        return Row([])
    items: list[MathNode] = []
    for ch in container:
        if not isinstance(ch.tag, str):
            continue
        lname = _local(ch.tag)
        if lname.endswith("Pr") or lname in ("bookmarkStart", "bookmarkEnd", "proofErr", "permStart", "permEnd"):
            continue
        node = _omml_node(ch, depth + 1)
        if node is not None:
            if isinstance(node, Row):
                items.extend(node.items)
            else:
                items.append(node)
    return Row(items)


def _omml_run_color(r_elem: E._Element) -> Optional[tuple[int, int, int]]:
    for wrpr in r_elem.iter(f"{{{W_NS}}}color"):
        val = _attr(wrpr, "val")
        if val and val.lower() != "auto":
            return parse_color_spec("#" + val.lstrip("#"))
    return None


def _omml_node(elem: E._Element, depth: int) -> Optional[MathNode]:
    tag = _local(elem.tag)

    if tag in ("oMath", "e", "num", "den", "sub", "sup", "deg", "lim", "fName", "box"):
        return _omml_seq(elem, depth)

    if tag == "r":
        t_nodes = [c for c in elem if isinstance(c.tag, str) and _local(c.tag) == "t"]
        txt = "".join((t.text or "") for t in t_nodes)
        if not txt:
            return None
        rpr = _find_m(elem, "rPr")
        nor = _find_m(rpr, "nor") is not None
        sty = _omml_val(rpr, "sty", "")
        scr = _omml_val(rpr, "scr", "")
        if scr == "double-struck":
            role = "bb"
        elif sty == "p":
            role = "func"
        elif sty in ("b", "bi"):
            role = "vec_bold"
        else:
            role = "auto"

        tokens = _tokenize_math_text(txt, nor=nor, default_role=role)
        if not tokens:
            return None
        res: MathNode = Row(tokens) if len(tokens) > 1 else tokens[0]
        col = _omml_run_color(elem)
        if col and col != (0, 0, 0):
            return ColorSpan(ensure_row(res), col)
        return res

    if tag == "f":
        fpr = _find_m(elem, "fPr")
        ftype = _omml_val(fpr, "type", "bar")
        if ftype == "noBar":
            raise UnsupportedMathStructureError("OMML <m:f> with m:type='noBar' (borderless stack) is preserved")
        if ftype not in ("bar", "skw", "lin", ""):
            raise UnsupportedMathStructureError(f"Unsupported OMML fraction type={ftype!r}")
        num = _omml_seq(_find_m(elem, "num"), depth)
        den = _omml_seq(_find_m(elem, "den"), depth)
        return Frac(num, den, slash=(ftype in ("skw", "lin")))

    if tag == "rad":
        rpr = _find_m(elem, "radPr")
        deg_hide = _omml_val(rpr, "degHide", "0") in ("1", "on", "true")
        deg = None if deg_hide else _omml_seq(_find_m(elem, "deg"), depth)
        if deg is not None and not deg.items:
            deg = None
        return Root(_omml_seq(_find_m(elem, "e"), depth), index=deg)

    if tag == "sSup":
        base_r = _omml_seq(_find_m(elem, "e"), depth)
        sup_r = _omml_seq(_find_m(elem, "sup"), depth)
        if len(sup_r.items) == 1 and isinstance(sup_r.items[0], Sym) and sup_r.items[0].text in ("°", "∘"):
            return Row([*base_r.items, Sym("°")])
        return Script(base=base_r, sup=sup_r)

    if tag == "sSub":
        return Script(base=_omml_seq(_find_m(elem, "e"), depth), sub=_omml_seq(_find_m(elem, "sub"), depth))

    if tag == "sSubSup":
        return Script(
            base=_omml_seq(_find_m(elem, "e"), depth),
            sub=_omml_seq(_find_m(elem, "sub"), depth),
            sup=_omml_seq(_find_m(elem, "sup"), depth),
        )

    if tag == "sPre":
        raise UnsupportedMathStructureError("OMML <m:sPre> pre-scripts are preserved intact")

    if tag == "d":
        dpr = _find_m(elem, "dPr")
        beg = _omml_val(dpr, "begChr", "(")
        end = _omml_val(dpr, "endChr", ")")
        sep = _omml_val(dpr, "sepChr", "|")
        e_elems = [c for c in elem if isinstance(c.tag, str) and _local(c.tag) == "e"]
        if len(e_elems) <= 1:
            inner = _omml_seq(e_elems[0] if e_elems else None, depth)
        else:
            parts: list[MathNode] = []
            for idx, ee in enumerate(e_elems):
                if idx > 0 and sep:
                    parts.append(Sym(sep, role="func"))
                parts.extend(_omml_seq(ee, depth).items)
            inner = Row(parts)
        return Fence(inner, left=beg if beg else ".", right=end if end else ".")

    if tag == "eqArr":
        rows = [[_omml_seq(c, depth)] for c in elem if isinstance(c.tag, str) and _local(c.tag) == "e"]
        return Matrix(rows, halign="left")

    if tag == "m":
        rows = []
        for mr in elem:
            if isinstance(mr.tag, str) and _local(mr.tag) == "mr":
                rows.append([_omml_seq(e, depth) for e in mr if isinstance(e.tag, str) and _local(e.tag) == "e"])
        return Matrix(rows, halign="center")

    if tag == "nary":
        npr = _find_m(elem, "naryPr")
        chr_val = _omml_val(npr, "chr", "∫") or "∫"
        lim_loc = _omml_val(npr, "limLoc", "")
        sub_hide = _omml_val(npr, "subHide", "0") in ("1", "on", "true")
        sup_hide = _omml_val(npr, "supHide", "0") in ("1", "on", "true")
        lo = None if sub_hide else _omml_seq(_find_m(elem, "sub"), depth)
        hi = None if sup_hide else _omml_seq(_find_m(elem, "sup"), depth)
        body = _omml_seq(_find_m(elem, "e"), depth)
        lmode = "underover" if lim_loc == "undOvr" else ("subsup" if lim_loc == "subSup" else "auto")
        op_node = BigOp(chr_val, lower=lo, upper=hi, limits_mode=lmode)
        return Row([op_node] + body.items)

    if tag == "func":
        fname = _omml_seq(_find_m(elem, "fName"), depth)
        body = _omml_seq(_find_m(elem, "e"), depth)
        return Row(fname.items + body.items)

    if tag == "limLow":
        base_r = _omml_seq(_find_m(elem, "e"), depth)
        lim_r = _omml_seq(_find_m(elem, "lim"), depth)
        if base_r.items and all(isinstance(s, Sym) and s.text.isalpha() for s in base_r.items):
            txt = "".join(s.text for s in base_r.items if isinstance(s, Sym))
            return BigOp(txt, lower=lim_r, limits_mode="underover")
        raise UnsupportedMathStructureError("Compound base in OMML <m:limLow> is preserved intact")

    if tag == "limUpp":
        base_r = _omml_seq(_find_m(elem, "e"), depth)
        lim_r = _omml_seq(_find_m(elem, "lim"), depth)
        if len(lim_r.items) == 1 and isinstance(lim_r.items[0], Sym):
            otxt = lim_r.items[0].text
            if otxt in ("︵", "⌢", "\u2322", "\u0311"):
                return Accent(base_r, "arc")
            if otxt in ("→", "⇀", "\u20d7", "\u2192"):
                return Accent(base_r, "vec")
            if otxt in ("^", "ˆ", "\u0302"):
                return Accent(base_r, "hat")
            if otxt in ("¯", "―", "\u00af", "\u0304", "\u0305"):
                return Accent(base_r, "overline")
        raise UnsupportedMathStructureError("OMML <m:limUpp> overscript is preserved intact")

    if tag == "bar":
        bpr = _find_m(elem, "barPr")
        pos = _omml_val(bpr, "pos", "top")
        return Accent(_omml_seq(_find_m(elem, "e"), depth), "underline" if pos == "bot" else "overline")

    if tag == "acc":
        apr = _find_m(elem, "accPr")
        # ECMA-376 default for <m:acc> when <m:chr> is omitted is U+0302 (circumflex hat)
        ch_v = _omml_val(apr, "chr", "\u0302")
        base_r = _omml_seq(_find_m(elem, "e"), depth)
        if ch_v in ("\u20d7", "→", "⇀", "\u2192", "\u20d1"):
            return Accent(base_r, "vec")
        if ch_v in ("\u20d6", "←", "\u2190", "\u20d0"):
            return Accent(base_r, "lvec")
        if ch_v in ("\u20e1", "↔", "\u2194"):
            return Accent(base_r, "lrvec")
        if ch_v in ("^", "\u0302", "ˆ"):
            return Accent(base_r, "hat")
        if ch_v in ("︵", "⌢", "\u2322", "\u0311"):
            return Accent(base_r, "arc")
        if ch_v in ("~", "\u0303", "˜"):
            return Accent(base_r, "tilde")
        if ch_v in ("\u0305", "\u0304", "¯", "―", "-"):
            return Accent(base_r, "overline")
        if ch_v in ("\u0307", "˙", "\u02d9", "."):
            return Accent(base_r, "dot")
        if ch_v in ("\u0308", "¨"):
            return Accent(base_r, "ddot")
        raise UnsupportedMathStructureError(f"Unsupported OMML <m:acc> character {ch_v!r} is preserved intact")

    if tag == "groupChr":
        gpr = _find_m(elem, "groupChrPr")
        # ECMA-376 default for <m:groupChr> when <m:chr> is omitted is U+23DF (bottom curly brace ⏟)
        chr_v = _omml_val(gpr, "chr", "\u23df")
        pos = _omml_val(gpr, "pos", "bot")
        if chr_v in ("―", "¯", "_", "\u00af", "\u0304", "\u0305", "\u0332", "-"):
            return Accent(_omml_seq(_find_m(elem, "e"), depth), "underline" if pos == "bot" else "overline")
        raise UnsupportedMathStructureError(f"OMML <m:groupChr> character {chr_v!r} is preserved intact")

    if tag in ("phant", "borderBox"):
        raise UnsupportedMathStructureError(f"OMML <m:{tag}> is preserved intact")

    # Word run embedded directly inside <m:oMath> (e.g. w:r)
    if elem.tag == f"{{{W_NS}}}r":
        wt = "".join((t.text or "") for t in elem.findall(f"{{{W_NS}}}t"))
        if not wt:
            return None
        toks = _tokenize_math_text(wt, nor=True, default_role="text")
        return Row(toks) if len(toks) > 1 else toks[0]

    raise UnsupportedMathStructureError(f"Unsupported OMML element <m:{tag}> is preserved intact")
