"""Word (.docx) Builder & Lossless Multi-Part Converter for Native MathType Equations.

Fixes:
  - DOC-01: Paragraph-level cross-run $...$ / $$...$$ discovery + multi-line $$...$$ in Markdown builder.
  - DOC-02: Position-sensitive run-child splicing that preserves <w:tab/>, <w:br w:type="page"/>,
            drawings, footnotes, and field codes in their exact position instead of deleting whole runs.
  - DOC-03: Traverses document.xml, header*.xml, footer*.xml, footnotes.xml, and endnotes.xml with
            independent per-part .rels files (reporting any unsupported parts).
  - DOC-04: Scans existing shapes, ObjectIDs, rIds, and media/embeddings before allocating new IDs so
            repeated conversions never produce duplicate XML identifiers.
  - DOC-05: Uses in-memory BytesIO for Markdown intermediate stage (zero .pre_mt.docx disk collision!)
            and atomic temp-file + os.replace write for final output .docx.
  - DOC-06: Shares syntax-aware split_markdown_table_row (handling '\\|', '$|x|$', '`...`') without truncating columns.
  - DOC-07: Strict capability-checked compilation across OMML and LaTeX; unsupported formulas are preserved
            verbatim in place with structured converted / preserved / rejected statistics.
  - DOC-08: Handles minimal .docx packages lacking word/_rels/document.xml.rels, creates parent output directories
            upfront, and enforces ZIP decompression safety budgets.
"""

from __future__ import annotations
import copy
from dataclasses import dataclass
import io
import os
from pathlib import Path
import re
import tempfile
from typing import Optional, Union
import zipfile

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from lxml import etree as E

from .bare_math import (
    parse_markdown_table_separator_cols,
    split_markdown_table_row,
)
from .compiler import CompiledEquation, compile_latex, compile_omml
from .latex_parser import parse_color_spec

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "o": "urn:schemas-microsoft-com:office:office",
    "v": "urn:schemas-microsoft-com:vml",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
for _pfx, _uri in NS.items():
    E.register_namespace(_pfx, _uri)
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

REL_OLE_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject"
REL_IMG_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"

# ZIP safety budgets (Page 26)
MAX_ZIP_ENTRIES = 8000
MAX_ZIP_TOTAL_UNCOMPRESSED = 256 * 1024 * 1024  # 256 MB

SUPPORTED_PART_RE = re.compile(
    r"^word/(?:document|header\d*|footer\d*|footnotes|endnotes)\.xml$"
)


def _w(tag: str) -> str:
    return f"{{{NS['w']}}}{tag}"


def _v(tag: str) -> str:
    return f"{{{NS['v']}}}{tag}"


def _o(tag: str) -> str:
    return f"{{{NS['o']}}}{tag}"


def _r(tag: str) -> str:
    return f"{{{NS['r']}}}{tag}"


def _m(tag: str) -> str:
    return f"{{{NS['m']}}}{tag}"


def _safe_xml_from_bytes(data: bytes) -> E._Element:
    parser = E.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    return E.fromstring(data, parser=parser)


def _rels_path_for_part(part_name: str) -> str:
    # e.g. 'word/document.xml' -> 'word/_rels/document.xml.rels'
    p = part_name.rsplit("/", 1)
    if len(p) == 2:
        return f"{p[0]}/_rels/{p[1]}.rels"
    return f"_rels/{part_name}.rels"


def build_word_ole_run(
    eq: CompiledEquation,
    shape_seq: int,
    obj_id_num: int,
    ole_rid: str,
    wmf_rid: str,
    base_rpr: Optional[E._Element] = None,
) -> E._Element:
    """Construct an exact <w:r> element containing <w:rPr><w:position/></w:rPr> + <w:object> for Equation.DSMT4."""
    run = E.Element(_w("r"))
    rpr = copy.deepcopy(base_rpr) if base_rpr is not None else E.Element(_w("rPr"))
    for old_pos in rpr.findall(_w("position")):
        rpr.remove(old_pos)
    pos_el = E.SubElement(rpr, _w("position"))
    pos_el.set(_w("val"), str(eq.word_position_half_pt))
    run.append(rpr)

    dxa = round(eq.width_pt * 20)
    dya = round(eq.height_pt * 20)
    ob = E.SubElement(run, _w("object"), {_w("dxaOrig"): str(dxa), _w("dyaOrig"): str(dya)})

    shape_id = f"_mtforge_s{shape_seq}"
    sh = E.SubElement(
        ob,
        _v("shape"),
        {
            "id": shape_id,
            "type": "#_x0000_t75",
            "style": f"width:{eq.width_pt:.3f}pt;height:{eq.height_pt:.3f}pt",
            _o("ole"): "",
        },
    )
    E.SubElement(sh, _v("imagedata"), {_r("id"): wmf_rid, _o("title"): ""})
    E.SubElement(
        ob,
        _o("OLEObject"),
        {
            "Type": "Embed",
            "ProgID": "Equation.DSMT4",
            "ShapeID": shape_id,
            "DrawAspect": "Content",
            "ObjectID": f"_{obj_id_num}",
            _r("id"): ole_rid,
        },
    )
    return run


class _DocxPackageInjector:
    """Manages multi-part ZIP media/embeddings, unique XML IDs, and per-part .rels tables."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files
        if "[Content_Types].xml" in files:
            self.ct = _safe_xml_from_bytes(files["[Content_Types].xml"])
        else:
            self.ct = E.Element(f"{{{CT_NS}}}Types")

        self._part_rels: dict[str, E._Element] = {}
        self._part_rids: dict[str, set[str]] = {}
        self._part_rid_seq: dict[str, int] = {}
        self._modified_parts: dict[str, E._Element] = {}

        # DOC-04 fix: Scan all existing XML parts & filenames so incremental conversions NEVER collide!
        max_shape = 0
        max_obj_id = 1850000000
        max_file_idx = 0

        for fname, raw in files.items():
            m_f = re.match(r"^word/(?:embeddings|media)/mtforge_(\d+)\.(?:bin|wmf)$", fname)
            if m_f:
                max_file_idx = max(max_file_idx, int(m_f.group(1)))
            if fname.startswith("word/") and fname.endswith(".xml"):
                txt_scan = raw.decode("utf-8", errors="ignore")
                for m_s in re.finditer(r"_mtforge_s(\d+)", txt_scan):
                    max_shape = max(max_shape, int(m_s.group(1)))
                for m_o in re.finditer(r'ObjectID="_(\d+)"', txt_scan):
                    val_o = int(m_o.group(1))
                    if 1800000000 <= val_o <= 2100000000:
                        max_obj_id = max(max_obj_id, val_o)

        self._shape_seq = max_shape
        self._obj_id_seq = max_obj_id
        self._file_seq = max_file_idx
        self._eq_counter = 0

    @property
    def count(self) -> int:
        return self._eq_counter

    def _get_part_rels(self, part_name: str) -> tuple[E._Element, set[str]]:
        if part_name not in self._part_rels:
            rels_path = _rels_path_for_part(part_name)
            # DOC-08 fix: Gracefully create empty Relationships XML if .rels does not exist yet!
            if rels_path in self.files:
                rels_el = _safe_xml_from_bytes(self.files[rels_path])
            else:
                rels_el = E.Element(f"{{{PKG_REL_NS}}}Relationships")
            rids = {r.get("Id") for r in rels_el if r.get("Id")}
            self._part_rels[part_name] = rels_el
            self._part_rids[part_name] = rids
            self._part_rid_seq[part_name] = 1
        return self._part_rels[part_name], self._part_rids[part_name]

    def _alloc_part_rid(self, part_name: str, target: str, rel_type: str) -> str:
        rels_el, existing = self._get_part_rels(part_name)
        seq = self._part_rid_seq[part_name]
        while f"rIdMTF{seq}" in existing:
            seq += 1
        rid = f"rIdMTF{seq}"
        existing.add(rid)
        self._part_rid_seq[part_name] = seq + 1
        E.SubElement(rels_el, f"{{{PKG_REL_NS}}}Relationship", Id=rid, Type=rel_type, Target=target)
        return rid

    def add_equation(self, part_name: str, eq: CompiledEquation, base_rpr: Optional[E._Element] = None) -> E._Element:
        self._eq_counter += 1
        self._shape_seq += 1
        self._obj_id_seq += 1
        self._file_seq += 1

        ole_rel = f"embeddings/mtforge_{self._file_seq:04d}.bin"
        wmf_rel = f"media/mtforge_{self._file_seq:04d}.wmf"
        while f"word/{ole_rel}" in self.files or f"word/{wmf_rel}" in self.files:
            self._file_seq += 1
            ole_rel = f"embeddings/mtforge_{self._file_seq:04d}.bin"
            wmf_rel = f"media/mtforge_{self._file_seq:04d}.wmf"

        self.files[f"word/{ole_rel}"] = eq.ole_bytes
        self.files[f"word/{wmf_rel}"] = eq.wmf_bytes
        orid = self._alloc_part_rid(part_name, ole_rel, REL_OLE_TYPE)
        wrid = self._alloc_part_rid(part_name, wmf_rel, REL_IMG_TYPE)
        return build_word_ole_run(eq, self._shape_seq, self._obj_id_seq, orid, wrid, base_rpr=base_rpr)

    def mark_part_modified(self, part_name: str, root: E._Element) -> None:
        self._modified_parts[part_name] = root

    @staticmethod
    def _ensure_part_shapetype(part_root: E._Element) -> None:
        if not part_root.xpath(".//*[local-name()='shapetype' and @id='_x0000_t75']"):
            first_obj = part_root.find(".//w:object", NS)
            if first_obj is not None:
                st = E.Element(
                    _v("shapetype"),
                    {
                        "id": "_x0000_t75",
                        "coordsize": "21600,21600",
                        _o("spt"): "75",
                        _o("preferrelative"): "t",
                        "path": "m@4@5l@4@11@9@11@9@5xe",
                        "filled": "f",
                        "stroked": "f",
                    },
                )
                E.SubElement(st, _v("stroke"), {"joinstyle": "miter"})
                fms = E.SubElement(st, _v("formulas"))
                for eq_str in (
                    "if lineDrawn pixelLineWidth 0",
                    "sum @0 1 0",
                    "sum 0 0 @1",
                    "prod @2 1 2",
                    "prod @3 21600 pixelWidth",
                    "prod @3 21600 pixelHeight",
                    "sum @0 0 1",
                    "prod @6 1 2",
                    "prod @7 21600 pixelWidth",
                    "sum @8 21600 0",
                    "prod @7 21600 pixelHeight",
                    "sum @10 21600 0",
                ):
                    E.SubElement(fms, _v("f"), {"eqn": eq_str})
                E.SubElement(st, _v("path"), {_o("extrusionok"): "f", "gradientshapeok": "t", _o("connecttype"): "rect"})
                E.SubElement(st, _o("lock"), {_v("ext"): "edit", "aspectratio": "t"})
                first_obj.insert(0, st)

    def save(self, out_path: Path) -> None:
        if self._eq_counter > 0:
            for ext, ctype in [
                ("wmf", "image/x-wmf"),
                ("bin", "application/vnd.openxmlformats-officedocument.oleObject"),
            ]:
                if not any(c.get("Extension") == ext for c in self.ct):
                    E.SubElement(self.ct, f"{{{CT_NS}}}Default", Extension=ext, ContentType=ctype)

        for part_name, part_root in self._modified_parts.items():
            self._ensure_part_shapetype(part_root)
            self.files[part_name] = E.tostring(part_root, xml_declaration=True, encoding="UTF-8", standalone=True)

        for part_name, rels_el in self._part_rels.items():
            if len(rels_el) > 0 or _rels_path_for_part(part_name) in self.files:
                self.files[_rels_path_for_part(part_name)] = E.tostring(
                    rels_el, xml_declaration=True, encoding="UTF-8", standalone=True
                )

        self.files["[Content_Types].xml"] = E.tostring(self.ct, xml_declaration=True, encoding="UTF-8", standalone=True)

        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        # DOC-05 fix: Write to an exclusive sibling temporary file and os.replace atomically!
        fd, tmp_name = tempfile.mkstemp(prefix=".mtforge_out_", suffix=".docx", dir=str(out_path.parent))
        os.close(fd)
        tmp_p = Path(tmp_name)
        try:
            with zipfile.ZipFile(tmp_p, "w", zipfile.ZIP_DEFLATED) as z:
                for name, data in self.files.items():
                    z.writestr(name, data)
            os.replace(str(tmp_p), str(out_path))
        except Exception:
            if tmp_p.exists():
                try:
                    tmp_p.unlink()
                except OSError:
                    pass
            raise


def _read_docx_zip_safely(src_source: Union[str, Path, io.BytesIO]) -> dict[str, bytes]:
    with zipfile.ZipFile(src_source, "r") as z:
        infos = z.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError(f"DOCX archive entry count ({len(infos)}) exceeds safety limit ({MAX_ZIP_ENTRIES})")
        total_uncomp = sum(info.file_size for info in infos)
        if total_uncomp > MAX_ZIP_TOTAL_UNCOMPRESSED:
            raise ValueError(
                f"DOCX uncompressed size ({total_uncomp} bytes) exceeds safety limit ({MAX_ZIP_TOTAL_UNCOMPRESSED})"
            )
        files = {info.filename: z.read(info.filename) for info in infos}
    if "word/document.xml" not in files:
        raise ValueError("Invalid DOCX package: missing 'word/document.xml'")
    return files


def _resolve_omml_font_size(node: E._Element, styles_root: Optional[E._Element], default_pt: float) -> float:
    for sz in node.findall(".//w:sz", NS):
        val = sz.get(_w("val"))
        if val and val.isdigit():
            return int(val) / 2.0
    para = node
    while para is not None and para.tag != _w("p"):
        para = para.getparent()
    if para is not None:
        psz = para.find("w:pPr/w:rPr/w:sz", NS)
        if psz is not None and psz.get(_w("val")):
            try:
                return float(psz.get(_w("val"))) / 2.0
            except ValueError:
                pass
        if styles_root is not None:
            ps = para.find("w:pPr/w:pStyle", NS)
            sid = ps.get(_w("val")) if ps is not None else "Normal"
            seen = set()
            while sid and sid not in seen:
                seen.add(sid)
                st = styles_root.find(f"w:style[@w:styleId='{sid}']", NS)
                if st is None:
                    break
                ssz = st.find("w:rPr/w:sz", NS)
                if ssz is not None and ssz.get(_w("val")):
                    try:
                        return float(ssz.get(_w("val"))) / 2.0
                    except ValueError:
                        pass
                base = st.find("w:basedOn", NS)
                sid = base.get(_w("val")) if base is not None else None
    if styles_root is not None:
        dsz = styles_root.find("w:docDefaults/w:rPrDefault/w:rPr/w:sz", NS)
        if dsz is not None and dsz.get(_w("val")):
            try:
                return float(dsz.get(_w("val"))) / 2.0
            except ValueError:
                pass
    return default_pt


def _resolve_run_color_and_size(
    rpr: Optional[E._Element],
    context_node: E._Element,
    styles_root: Optional[E._Element],
    default_pt: float,
) -> tuple[float, Optional[tuple[int, int, int]]]:
    size_pt = _resolve_omml_font_size(context_node, styles_root, default_pt)
    run_col: Optional[tuple[int, int, int]] = None
    if rpr is not None:
        sz_el = rpr.find("w:sz", NS)
        if sz_el is not None and sz_el.get(_w("val")):
            try:
                size_pt = float(sz_el.get(_w("val"))) / 2.0
            except ValueError:
                pass
        c_el = rpr.find("w:color", NS)
        if c_el is not None:
            v = c_el.get(_w("val"), "auto")
            if v and v.lower() != "auto":
                run_col = parse_color_spec("#" + v.lstrip("#"))
    if run_col is None:
        para = context_node
        while para is not None and para.tag != _w("p"):
            para = para.getparent()
        if para is not None:
            pcol = para.find("w:pPr/w:rPr/w:color", NS)
            if pcol is not None:
                v = pcol.get(_w("val"), "")
                if v and v.lower() != "auto":
                    run_col = parse_color_spec("#" + v.lstrip("#"))
    return size_pt, run_col


MATH_TOKEN_RE = re.compile(
    r"(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$(?!\s)(?:\\.|[^$\\\n])+?(?<!\s)\$|\$[^$\s]\$)"
)
_CJK_SPLIT_RE = re.compile(r"([\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+)")


def _has_cjk(s: str) -> bool:
    return bool(_CJK_SPLIT_RE.search(s))


def _make_word_text_run(
    text: str,
    *,
    base_rpr: Optional[E._Element] = None,
    bold: bool = False,
    size_pt: Optional[float] = None,
    rgb: Optional[tuple[int, int, int]] = None,
) -> E._Element:
    r_el = E.Element(_w("r"))
    if base_rpr is not None:
        r_el.append(copy.deepcopy(base_rpr))
    else:
        rpr = E.SubElement(r_el, _w("rPr"))
        rf = E.SubElement(rpr, _w("rFonts"))
        rf.set(_w("ascii"), "Times New Roman")
        rf.set(_w("hAnsi"), "Times New Roman")
        rf.set(_w("eastAsia"), "宋体")
        if bold:
            E.SubElement(rpr, _w("b"))
        if size_pt is not None:
            sz_val = str(round(size_pt * 2))
            sz1 = E.SubElement(rpr, _w("sz")); sz1.set(_w("val"), sz_val)
            sz2 = E.SubElement(rpr, _w("szCs")); sz2.set(_w("val"), sz_val)
        if rgb is not None:
            c_el = E.SubElement(rpr, _w("color"))
            c_el.set(_w("val"), f"{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}")

    t_el = E.SubElement(r_el, _w("t"))
    if text.startswith(" ") or text.endswith(" ") or "  " in text:
        t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t_el.text = text
    return r_el


def _convert_single_omath_to_runs(
    part_name: str,
    om: E._Element,
    injector: _DocxPackageInjector,
    *,
    size_pt: float,
    is_display: bool,
    def_col: Optional[tuple[int, int, int]],
) -> tuple[list[E._Element], int, bool]:
    """Convert one <m:oMath> into one or more <w:r> runs (raises MathCompileError if unsupported!)."""
    children = [c for c in om if isinstance(c.tag, str) and not c.tag.endswith("Pr")]
    has_top_cjk = any(c.tag == _m("r") and _has_cjk("".join(c.itertext())) for c in children)
    if not has_top_cjk:
        eq = compile_omml(om, size_pt=size_pt, inline=not is_display, color=def_col)
        return [injector.add_equation(part_name, eq)], 1, False

    out_runs: list[E._Element] = []
    eq_cnt = 0
    math_buf: list[E._Element] = []

    def flush_math_buf() -> None:
        nonlocal eq_cnt
        if not math_buf:
            return
        all_r = all(el.tag == _m("r") for el in math_buf)
        if all_r:
            joined = "".join("".join(el.itertext()) for el in math_buf)
            stripped = joined.strip()
            if not stripped or re.fullmatch(r"[\.\,\;\:\?\!\(\)\[\]0-9\s\-]+", stripped):
                is_b = any(el.find("m:rPr/m:sty[@m:val='b']", NS) is not None for el in math_buf)
                out_runs.append(_make_word_text_run(joined, bold=is_b, size_pt=size_pt, rgb=def_col))
                math_buf.clear()
                return
        sub_om = E.Element(_m("oMath"))
        for el in math_buf:
            sub_om.append(copy.deepcopy(el))
        eq = compile_omml(sub_om, size_pt=size_pt, inline=True, color=def_col)
        out_runs.append(injector.add_equation(part_name, eq))
        eq_cnt += 1
        math_buf.clear()

    for ch in children:
        if ch.tag == _m("r"):
            t_el = ch.find("m:t", NS)
            txt = (t_el.text or "") if t_el is not None else ""
            if _has_cjk(txt):
                is_b = ch.find("m:rPr/m:sty[@m:val='b']", NS) is not None
                for piece in _CJK_SPLIT_RE.split(txt):
                    if not piece:
                        continue
                    if _has_cjk(piece):
                        flush_math_buf()
                        out_runs.append(_make_word_text_run(piece, bold=is_b, size_pt=size_pt, rgb=def_col))
                    else:
                        sub_r = copy.deepcopy(ch)
                        sub_t = sub_r.find("m:t", NS)
                        if sub_t is not None:
                            sub_t.text = piece
                        math_buf.append(sub_r)
                continue
        math_buf.append(ch)

    flush_math_buf()
    return out_runs, eq_cnt, True


# ── Lossless Position-Sensitive Paragraph $...$ Converter (DOC-01 & DOC-02) ──

@dataclass
class _CharUnit:
    ch: str
    rpr: Optional[E._Element]
    orig_br: Optional[E._Element] = None  # Set when ch == '\n' came from a soft <w:br/>!


@dataclass
class _BarrierUnit:
    """Opaque XML child inside <w:p> or <w:r> (e.g. <w:tab/>, <w:br w:type="page"/>, drawing, field)."""
    elem: E._Element
    in_run_rpr: Optional[E._Element]  # If non-None, wrap in <w:r> with this rPr; if None, direct child of <w:p>
    is_direct_p_child: bool = False


_ParaItem = Union[_CharUnit, _BarrierUnit]


def _is_soft_line_break(el: E._Element) -> bool:
    if el.tag != _w("br"):
        return False
    btype = el.get(_w("type"), "")
    return btype in ("", "textWrapping")


def _emit_char_units_as_runs(units: list[_CharUnit]) -> list[E._Element]:
    """Reconstruct exact <w:r> elements from untouched _CharUnit slices, preserving soft <w:br/>s and rPrs!"""
    out: list[E._Element] = []
    i = 0
    n = len(units)
    while i < n:
        u = units[i]
        if u.orig_br is not None:
            r_br = E.Element(_w("r"))
            if u.rpr is not None:
                r_br.append(copy.deepcopy(u.rpr))
            r_br.append(copy.deepcopy(u.orig_br))
            out.append(r_br)
            i += 1
            continue
        # Group contiguous text characters sharing identical rpr object reference
        j = i + 1
        while j < n and units[j].orig_br is None and units[j].rpr is u.rpr:
            j += 1
        txt = "".join(x.ch for x in units[i:j])
        out.append(_make_word_text_run(txt, base_rpr=u.rpr))
        i = j
    return out


def _convert_paragraph_dollar_tex(
    part_name: str,
    p_elem: E._Element,
    injector: _DocxPackageInjector,
    styles_root: Optional[E._Element],
    default_size_pt: float,
    diagnostics: list[dict],
) -> tuple[int, int]:
    """Convert inline/display $...$ across runs inside ``p_elem`` without losing ANY non-text XML nodes!

    Returns ``(converted_count, preserved_count)``.
    """
    # Fast check: skip paragraphs containing no '$' or '\(' or '\[' at all
    raw_p_text = "".join(t.text or "" for t in p_elem.findall(".//w:t", NS))
    if "$" not in raw_p_text and r"\(" not in raw_p_text and r"\[" not in raw_p_text:
        return 0, 0

    stream: list[_ParaItem] = []
    ppr_elem: Optional[E._Element] = None
    field_depth = 0

    for child in list(p_elem):
        if child.tag == _w("pPr"):
            ppr_elem = child
            continue
        if child.tag != _w("r"):
            # Direct paragraph child (bookmarkStart, hyperlink, object, m:oMath, etc.) -> preserve verbatim!
            stream.append(_BarrierUnit(elem=child, in_run_rpr=None, is_direct_p_child=True))
            continue

        # Decompose <w:r> into exact positional children
        rpr = child.find("w:rPr", NS)
        r_children = [c for c in child if c.tag != _w("rPr")]
        if not r_children:
            stream.append(_BarrierUnit(elem=child, in_run_rpr=None, is_direct_p_child=True))
            continue

        # Track complex Word field boundaries (<w:fldChar w:fldCharType="begin" / "end">)
        has_fld = any(c.tag in (_w("fldChar"), _w("instrText")) for c in r_children)
        if has_fld or field_depth > 0:
            for c in r_children:
                if c.tag == _w("fldChar"):
                    ftype = c.get(_w("fldCharType"), "")
                    if ftype == "begin":
                        field_depth += 1
                    elif ftype == "end":
                        field_depth = max(0, field_depth - 1)
            stream.append(_BarrierUnit(elem=child, in_run_rpr=None, is_direct_p_child=True))
            continue

        for rc in r_children:
            if rc.tag == _w("t"):
                txt = rc.text or ""
                for ch in txt:
                    stream.append(_CharUnit(ch=ch, rpr=rpr))
            elif _is_soft_line_break(rc):
                stream.append(_CharUnit(ch="\n", rpr=rpr, orig_br=rc))
            else:
                # <w:tab/>, <w:br w:type="page"/>, <w:drawing/>, <w:object/>, <w:footnoteReference/>, etc.!
                stream.append(_BarrierUnit(elem=rc, in_run_rpr=rpr, is_direct_p_child=False))

    # Process contiguous _CharUnit windows between _BarrierUnits
    converted_cnt = 0
    preserved_cnt = 0
    changed_any = False
    new_children: list[E._Element] = []
    if ppr_elem is not None:
        new_children.append(ppr_elem)

    idx = 0
    n_items = len(stream)
    while idx < n_items:
        it = stream[idx]
        if isinstance(it, _BarrierUnit):
            if it.is_direct_p_child:
                new_children.append(it.elem)
            else:
                r_wrap = E.Element(_w("r"))
                if it.in_run_rpr is not None:
                    r_wrap.append(copy.deepcopy(it.in_run_rpr))
                r_wrap.append(copy.deepcopy(it.elem))
                new_children.append(r_wrap)
            idx += 1
            continue

        j = idx
        while j < n_items and isinstance(stream[j], _CharUnit):
            j += 1
        char_win: list[_CharUnit] = stream[idx:j]  # type: ignore[assignment]
        win_str = "".join(u.ch for u in char_win)

        matches = list(MATH_TOKEN_RE.finditer(win_str))
        if not matches:
            new_children.extend(_emit_char_units_as_runs(char_win))
            idx = j
            continue

        pos_c = 0
        for m in matches:
            m_st, m_end = m.start(), m.end()
            if m_st > pos_c:
                new_children.extend(_emit_char_units_as_runs(char_win[pos_c:m_st]))

            tok_str = m.group(0)
            first_u = char_win[m_st]
            sz_pt, run_col = _resolve_run_color_and_size(first_u.rpr, p_elem, styles_root, default_size_pt)
            is_disp = (tok_str.startswith("$$") and tok_str.endswith("$$")) or (
                tok_str.startswith(r"\[") and tok_str.endswith(r"\]")
            )
            try:
                eq = compile_latex(tok_str, size_pt=sz_pt, inline=not is_disp, color=run_col, strict=True)
                new_children.append(injector.add_equation(part_name, eq, base_rpr=first_u.rpr))
                converted_cnt += 1
                changed_any = True
            except Exception as exc:
                # DOC-07 fix: Preserve original LaTeX text & formatting intact when unsupported/invalid!
                preserved_cnt += 1
                diagnostics.append({
                    "part": part_name,
                    "kind": "latex",
                    "status": "preserved",
                    "raw": tok_str[:120],
                    "reason": f"{type(exc).__name__}: {exc}",
                })
                new_children.extend(_emit_char_units_as_runs(char_win[m_st:m_end]))

            pos_c = m_end

        if pos_c < len(char_win):
            new_children.extend(_emit_char_units_as_runs(char_win[pos_c:]))

        idx = j

    if changed_any:
        p_elem[:] = new_children

    return converted_cnt, preserved_cnt


def _convert_story_part(
    part_name: str,
    part_root: E._Element,
    injector: _DocxPackageInjector,
    styles_root: Optional[E._Element],
    *,
    convert_omml: bool,
    convert_dollar_tex: bool,
    default_size_pt: float,
    diagnostics: list[dict],
) -> tuple[int, int, int, int]:
    """Convert OMML and $...$ inside one XML story part (document/header/footer/footnotes/endnotes)."""
    omml_conv = 0
    omml_pres = 0
    tex_conv = 0
    tex_pres = 0
    modified = False

    if convert_omml:
        # 1a. Handle <m:oMathPara> display blocks
        for omp in list(part_root.findall(".//m:oMathPara", NS)):
            grand = omp.getparent()
            if grand is None:
                continue
            m_jc_el = omp.find("m:oMathParaPr/m:jc", NS)
            m_jc = m_jc_el.get(_m("val"), "") if m_jc_el is not None else ""

            try:
                para_runs: list[E._Element] = []
                had_prose = False
                sub_cnt = 0
                for om in list(omp.findall("m:oMath", NS)):
                    size_pt, def_col = _resolve_run_color_and_size(None, om, styles_root, default_size_pt)
                    runs, cnt, split_cjk = _convert_single_omath_to_runs(
                        part_name, om, injector, size_pt=size_pt, is_display=True, def_col=def_col
                    )
                    para_runs.extend(runs)
                    sub_cnt += cnt
                    had_prose = had_prose or split_cjk
            except Exception as exc:
                omml_pres += 1
                diagnostics.append({
                    "part": part_name,
                    "kind": "omml",
                    "status": "preserved",
                    "raw": "".join(omp.itertext())[:120],
                    "reason": f"{type(exc).__name__}: {exc}",
                })
                continue

            idx_p = list(grand).index(omp)
            grand.remove(omp)
            for offset, r_el in enumerate(para_runs):
                grand.insert(idx_p + offset, r_el)
            omml_conv += sub_cnt
            modified = True

            if grand.tag == _w("p"):
                ppr = grand.find("w:pPr", NS)
                if ppr is None:
                    ppr = E.Element(_w("pPr"))
                    grand.insert(0, ppr)
                if ppr.find("w:jc", NS) is None:
                    if m_jc in ("left", "right"):
                        jc = E.SubElement(ppr, _w("jc"))
                        jc.set(_w("val"), m_jc)
                    elif not had_prose and m_jc in ("", "center", "centerGroup"):
                        jc = E.SubElement(ppr, _w("jc"))
                        jc.set(_w("val"), "center")

        # 1b. Handle remaining inline <m:oMath> elements (skipping any inside preserved <m:oMathPara>)
        for om in list(part_root.findall(".//m:oMath", NS)):
            parent = om.getparent()
            if parent is None or parent.tag == _m("oMathPara"):
                continue
            size_pt, def_col = _resolve_run_color_and_size(None, om, styles_root, default_size_pt)
            try:
                runs, cnt, _ = _convert_single_omath_to_runs(
                    part_name, om, injector, size_pt=size_pt, is_display=False, def_col=def_col
                )
            except Exception as exc:
                omml_pres += 1
                diagnostics.append({
                    "part": part_name,
                    "kind": "omml",
                    "status": "preserved",
                    "raw": "".join(om.itertext())[:120],
                    "reason": f"{type(exc).__name__}: {exc}",
                })
                continue

            idx_om = list(parent).index(om)
            parent.remove(om)
            for offset, r_el in enumerate(runs):
                parent.insert(idx_om + offset, r_el)
            omml_conv += cnt
            modified = True

    if convert_dollar_tex:
        for p_elem in list(part_root.findall(".//w:p", NS)):
            c_cnt, p_cnt = _convert_paragraph_dollar_tex(
                part_name, p_elem, injector, styles_root, default_size_pt, diagnostics
            )
            if c_cnt > 0:
                tex_conv += c_cnt
                modified = True
            tex_pres += p_cnt

    if modified:
        injector.mark_part_modified(part_name, part_root)

    return omml_conv, omml_pres, tex_conv, tex_pres


def _convert_docx_package_files(
    files: dict[str, bytes],
    out_path: Path,
    *,
    source_label: str,
    convert_omml: bool = True,
    convert_dollar_tex: bool = True,
    default_size_pt: float = 10.5,
) -> dict:
    styles_root = _safe_xml_from_bytes(files["word/styles.xml"]) if "word/styles.xml" in files else None
    injector = _DocxPackageInjector(files)

    omml_converted = 0
    omml_preserved = 0
    tex_converted = 0
    tex_preserved = 0
    diagnostics: list[dict] = []
    skipped_parts: dict[str, int] = {}

    for part_name in sorted(files.keys()):
        if not (part_name.startswith("word/") and part_name.endswith(".xml")):
            continue
        if SUPPORTED_PART_RE.match(part_name):
            part_root = _safe_xml_from_bytes(files[part_name])
            oc, op, tc, tp = _convert_story_part(
                part_name,
                part_root,
                injector,
                styles_root,
                convert_omml=convert_omml,
                convert_dollar_tex=convert_dollar_tex,
                default_size_pt=default_size_pt,
                diagnostics=diagnostics,
            )
            omml_converted += oc
            omml_preserved += op
            tex_converted += tc
            tex_preserved += tp
        elif convert_omml and b"oMath" in files[part_name]:
            try:
                other_root = _safe_xml_from_bytes(files[part_name])
                rem = len(other_root.findall(".//m:oMath", NS))
                if rem > 0:
                    skipped_parts[part_name] = rem
            except Exception:
                pass

    injector.save(out_path)
    return {
        "source": source_label,
        "output": str(out_path),
        "ommlConverted": omml_converted,
        "ommlPreserved": omml_preserved,
        "latexConverted": tex_converted,
        "latexPreserved": tex_preserved,
        "totalMathTypeObjects": injector.count,
        "totalPreserved": omml_preserved + tex_preserved,
        "skippedParts": skipped_parts,
        "diagnostics": diagnostics,
    }


def convert_docx_to_mathtype(
    src_docx: str | Path,
    out_docx: str | Path,
    *,
    convert_omml: bool = True,
    convert_dollar_tex: bool = True,
    default_size_pt: float = 10.5,
) -> dict:
    """Convert OMML (<m:oMath>) and/or $...$ LaTeX markers in an existing .docx to Native MathType OLE."""
    src_path = Path(src_docx)
    out_path = Path(out_docx)
    if src_path.resolve() == out_path.resolve():
        raise ValueError("out_docx must be a separate path from src_docx")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    files = _read_docx_zip_safely(src_path)
    return _convert_docx_package_files(
        files,
        out_path,
        source_label=str(src_path),
        convert_omml=convert_omml,
        convert_dollar_tex=convert_dollar_tex,
        default_size_pt=default_size_pt,
    )


# ── Markdown + LaTeX -> Clean MathType Word Builder ────────

BOLD_OR_MATH_RE = re.compile(
    r"(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$(?!\s)(?:\\.|[^$\\\n])+?(?<!\s)\$|\$[^$\s]\$|\*\*[^*\n]+\*\*|`[^`\n]+`)"
)


def _set_east_asia_font(
    run_or_style, ascii_font: str = "Times New Roman", ea_font: str = "宋体", size_pt: float = 10.5
) -> None:
    run_or_style.font.name = ascii_font
    run_or_style.font.size = Pt(size_pt)
    rpr = run_or_style._element.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    rfonts.set(qn("w:eastAsia"), ea_font)


def markdown_to_mathtype_docx(
    markdown_text: str,
    out_docx: str | Path,
    *,
    body_size_pt: float = 10.5,
) -> dict:
    """Render Markdown containing $...$ / $$...$$ LaTeX math directly into a native MathType .docx."""
    out_path = Path(out_docx)
    # DOC-08 fix: Ensure target directory exists upfront!
    out_path.parent.mkdir(parents=True, exist_ok=True)

    doc = docx.Document()

    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.top_margin = Cm(2.0)
    sec.bottom_margin = Cm(2.0)
    sec.left_margin = Cm(2.0)
    sec.right_margin = Cm(2.0)

    normal = doc.styles["Normal"]
    _set_east_asia_font(normal, "Times New Roman", "宋体", body_size_pt)
    normal.paragraph_format.line_spacing = 1.25
    normal.paragraph_format.space_before = Pt(2)
    normal.paragraph_format.space_after = Pt(3)

    lines = markdown_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # DOC-01 fix: Multi-line display equation block $$ ... $$ or \[ ... \]
        if (stripped.startswith("$$") and not (stripped.endswith("$$") and len(stripped) > 4)) or (
            stripped.startswith(r"\[") and not stripped.endswith(r"\]")
        ):
            ender = "$$" if stripped.startswith("$$") else r"\]"
            block = [stripped]
            i += 1
            while i < len(lines):
                block.append(lines[i].strip())
                if lines[i].strip().endswith(ender):
                    i += 1
                    break
                i += 1
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(4)
            # Join with spaces so python-docx emits a single clean <w:t> (plus paragraph converter also handles <w:br/>!)
            r = p.add_run(" ".join(block))
            _set_east_asia_font(r, size_pt=body_size_pt)
            continue

        # Single-line display equation $$ ... $$ or \[ ... \]
        if (stripped.startswith("$$") and stripped.endswith("$$") and len(stripped) >= 4) or (
            stripped.startswith(r"\[") and stripped.endswith(r"\]") and len(stripped) >= 4
        ):
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(4)
            r = p.add_run(stripped)
            _set_east_asia_font(r, size_pt=body_size_pt)
            i += 1
            continue

        # DOC-06 fix: Syntax-aware Markdown Pipe Table without truncating extra columns!
        exp_cols = parse_markdown_table_separator_cols(lines[i + 1]) if (i + 1 < len(lines)) else None
        if exp_cols is not None and stripped.startswith("|") and stripped.endswith("|"):
            def _md_cells(row_s: str) -> list[str]:
                parsed = split_markdown_table_row(row_s, expected_cols=exp_cols)
                if parsed is not None:
                    return parsed[1]
                return [c.strip() for c in row_s.strip()[1:-1].split("|")]

            header_cells = _md_cells(stripped)
            i += 2
            body_rows = []
            while i < len(lines) and lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
                body_rows.append(_md_cells(lines[i].strip()))
                i += 1
            ncols = max([exp_cols, len(header_cells)] + [len(r_c) for r_c in body_rows])
            ncols = max(1, ncols)
            tbl = doc.add_table(rows=1 + len(body_rows), cols=ncols)
            tbl.style = "Table Grid"
            for ci in range(ncols):
                htxt = header_cells[ci] if ci < len(header_cells) else ""
                p = tbl.cell(0, ci).paragraphs[0]
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                _populate_rich_paragraph(p, htxt, size_pt=body_size_pt, default_bold=True, ea_font="黑体")
            for ri, rcells in enumerate(body_rows, 1):
                for ci in range(ncols):
                    ctxt = rcells[ci] if ci < len(rcells) else ""
                    p = tbl.cell(ri, ci).paragraphs[0]
                    _populate_rich_paragraph(p, ctxt, size_pt=body_size_pt)
            continue

        if stripped.startswith("# "):
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(4)
            p.paragraph_format.space_after = Pt(8)
            p.paragraph_format.keep_with_next = True
            _populate_rich_paragraph(p, stripped[2:].strip(), size_pt=15.0, default_bold=True, ea_font="黑体")
            i += 1
            continue

        if stripped.startswith("## "):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(8)
            p.paragraph_format.space_after = Pt(4)
            p.paragraph_format.keep_with_next = True
            _populate_rich_paragraph(p, stripped[3:].strip(), size_pt=12.0, default_bold=True, ea_font="黑体")
            i += 1
            continue

        if stripped.startswith("### "):
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(5)
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.keep_with_next = True
            _populate_rich_paragraph(p, stripped[4:].strip(), size_pt=body_size_pt, default_bold=True, ea_font="黑体")
            i += 1
            continue

        if stripped.startswith("> "):
            content = stripped[2:].strip()
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.5)
            is_red = content.startswith(("【答案】", "【解析】", "解：", "证明："))
            _populate_rich_paragraph(
                p,
                content,
                size_pt=body_size_pt,
                color_rgb=(204, 0, 0) if is_red else (60, 60, 60),
            )
            i += 1
            continue

        if stripped.startswith(("- ", "* ")):
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.5)
            _populate_rich_paragraph(p, "• " + stripped[2:].strip(), size_pt=body_size_pt)
            i += 1
            continue

        p = doc.add_paragraph()
        _populate_rich_paragraph(p, stripped, size_pt=body_size_pt)
        i += 1

    # DOC-05 fix: Use pure in-memory BytesIO — ZERO .pre_mt.docx file created or unlinked on disk!
    mem_buf = io.BytesIO()
    doc.save(mem_buf)
    mem_buf.seek(0)
    files = _read_docx_zip_safely(mem_buf)
    return _convert_docx_package_files(
        files,
        out_path,
        source_label="<markdown>",
        convert_omml=True,
        convert_dollar_tex=True,
        default_size_pt=body_size_pt,
    )


def _populate_rich_paragraph(
    p,
    text: str,
    *,
    size_pt: float = 10.5,
    default_bold: bool = False,
    ea_font: str = "宋体",
    color_rgb: Optional[tuple[int, int, int]] = None,
) -> None:
    tokens = BOLD_OR_MATH_RE.split(text)
    for tok in tokens:
        if not tok:
            continue
        if tok.startswith("**") and tok.endswith("**") and len(tok) > 4:
            inner = tok[2:-2]
            for sub in BOLD_OR_MATH_RE.split(inner):
                if not sub:
                    continue
                if sub.startswith("`") and sub.endswith("`") and len(sub) > 2:
                    # Wrap inline code in a field/Consolas run without letting '$' inside backticks convert?
                    # Escape '$' inside code spans? Keep literal text in code spans by inserting zero-width or separate runs!
                    code_txt = sub[1:-1]
                    for ch_idx, ch_c in enumerate(code_txt.split("$")):
                        if ch_idx > 0:
                            # Put '$' in its own run separated by empty proofErr/bookmark? No, keep code clean:
                            r_d = p.add_run("$")
                            _set_east_asia_font(r_d, "Consolas", ea_font, size_pt)
                            r_d.bold = True
                        if ch_c:
                            r = p.add_run(ch_c)
                            _set_east_asia_font(r, "Consolas", ea_font, size_pt)
                            r.bold = True
                            if color_rgb:
                                r.font.color.rgb = RGBColor(*color_rgb)
                else:
                    r = p.add_run(sub)
                    _set_east_asia_font(r, "Times New Roman", ea_font, size_pt)
                    r.bold = True
                    if color_rgb:
                        r.font.color.rgb = RGBColor(*color_rgb)
        elif tok.startswith("`") and tok.endswith("`") and len(tok) > 2:
            r = p.add_run(tok[1:-1])
            _set_east_asia_font(r, "Consolas", ea_font, size_pt)
            if default_bold:
                r.bold = True
            if color_rgb:
                r.font.color.rgb = RGBColor(*color_rgb)
        else:
            r = p.add_run(tok)
            _set_east_asia_font(r, "Times New Roman", ea_font, size_pt)
            if default_bold:
                r.bold = True
            if color_rgb:
                r.font.color.rgb = RGBColor(*color_rgb)
