"""RTF (Rich Text Format) Clipboard Payload Builder with Embedded Equation.DSMT4 OLE Objects.

Fixes:
  - RTF-01: Uses unified syntax-aware table splitter with separator-row column count verification so
            compact headers ('|题目|答案|') and escaped pipes ('\\|') NEVER lose answer columns!
  - RTF-02: Encodes all non-ASCII characters (including supplementary plane U+10000..U+10FFFF emojis,
            rare CJK, and math symbols) as signed 16-bit UTF-16LE code units ('\\uN?') per RTF 1.9.1.
  - RTF-03: Uses valid yellow color-table index 3 ('\\highlight3\\chcbpat3\\cf2') for fallback highlights.
  - RTF-04: Protects BOTH BareMathSeg and ExplicitLatexSeg under unified per-formula exception recovery,
            preserving exact original substring and recording structured diagnostics.
"""

from __future__ import annotations
import datetime
import json
from pathlib import Path
import re
import struct
from typing import Optional

from .bare_math import (
    BareMathSeg,
    ExplicitLatexSeg,
    TextSeg,
    parse_markdown_table_separator_cols,
    segment_inline_math,
    split_markdown_table_row,
)
from .compiler import CompiledEquation, compile_ast
from .latex_parser import parse_latex

BOLD_SPLIT_RE = re.compile(r"(\*\*[^*\n]+\*\*)")

# Color table indices matching header \colortbl (;1=default_rgb; 2=black; 3=yellow)
RTF_CF_DEFAULT = 1
RTF_CF_FALLBACK_FG = 2
RTF_CF_FALLBACK_YELLOW = 3


def _rtf_escape_text(text: str) -> str:
    r"""Encode Unicode string into ANSI/UTF-16LE RTF (\uN?) escapes per Microsoft RTF 1.9.1."""
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch in ("\\", "{", "}"):
            out.append("\\" + ch)
        elif ch == "\t":
            out.append(r"\tab ")
        elif 32 <= code <= 126:
            out.append(ch)
        else:
            # RTF 1.9.1: \uN takes a signed 16-bit UTF-16 code unit (surrogate pairs for U+10000+)!
            u16 = ch.encode("utf-16-le")
            for off in range(0, len(u16), 2):
                (s16,) = struct.unpack_from("<h", u16, off)
                out.append(f"\\u{s16}?")
    return "".join(out)


def _equation_to_rtf_object(eq: CompiledEquation) -> str:
    """Wrap CompiledEquation (.ole + .wmf) into an RTF \\object\\objemb Equation.DSMT4 block."""
    cls_bytes = b"Equation.DSMT4\x00"
    ole1_stream = (
        struct.pack("<III", 0x00000501, 2, len(cls_bytes))
        + cls_bytes
        + struct.pack("<III", 0, 0, len(eq.ole_bytes))
        + eq.ole_bytes
        + struct.pack("<II", 0x00000501, 0)
    )
    wmf_std = eq.wmf_bytes[22:]  # Strip 22-byte Aldus Placeable header for \wmetafile8
    twips_w = max(20, round(eq.width_pt * 20))
    twips_h = max(20, round(eq.height_pt * 20))
    hm_w = max(20, round(eq.width_pt * 2540 / 72))
    hm_h = max(20, round(eq.height_pt * 2540 / 72))
    dn_half_pt = max(0, abs(eq.word_position_half_pt))

    return (
        f"{{\\dn{dn_half_pt}"
        r"{\object\objemb{\*\objclass Equation.DSMT4}"
        f"\\objw{twips_w}\\objh{twips_h}"
        r"{\*\objdata " + ole1_stream.hex() + "}"
        r"{\result{\pict\wmetafile8"
        f"\\picw{hm_w}\\pich{hm_h}\\picwgoal{twips_w}\\pichgoal{twips_h} "
        + wmf_std.hex()
        + r"}}}}"
    )


def _log_fallback(
    log_path: Optional[Path],
    raw_token: str,
    reason: str,
    full_snippet: str,
    *,
    kind: str = "explicit_latex",
    index: int = 0,
) -> None:
    if log_path is None:
        return
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "time": datetime.datetime.now().isoformat(timespec="seconds"),
            "index": index,
            "kind": kind,
            "token": raw_token,
            "reason": reason,
            "context": full_snippet[:240],
        }
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def build_clipboard_rtf(
    text: str,
    *,
    size_pt: float = 10.5,
    rgb: tuple[int, int, int] = (0, 0, 0),
    fallback_log_path: Optional[Path] = None,
    auto_bare_math: bool = True,
) -> tuple[bytes, dict]:
    """Compile clipboard text/Markdown with math into CF_RTF bytes ready for Word/WPS paste.

    Returns ``(rtf_ascii_bytes, stats_dict)`` with NUL terminator included.
    """
    fs_half_pt = max(10, round(size_pt * 2))
    r, g, b = rgb

    header = (
        r"{\rtf1\ansi\ansicpg936\uc1\deff0"
        r"{\fonttbl{\f0\fnil\fcharset134 \'cb\'ce\'cc\'e5;}{\f1\froman\fcharset0 Times New Roman;}}"
        f"{{\\colortbl;\\red{r}\\green{g}\\blue{b};\\red0\\green0\\blue0;\\red255\\green255\\blue0;}}"
        f"\\f1\\hich\\f1\\dbch\\f0\\fs{fs_half_pt}\\cf{RTF_CF_DEFAULT} "
    )

    diagnostics: list[dict] = []
    stats = {
        "equations": 0,
        "fallbacks": 0,
        "tables": 0,
        "converted": 0,
        "preserved": 0,
        "rejected": 0,
        "diagnostics": diagnostics,
    }

    def _compile_segment_protected(item: BareMathSeg | ExplicitLatexSeg) -> str:
        """RTF-04 fix: Unified protected compiler for BOTH bare math and explicit LaTeX!"""
        is_explicit = isinstance(item, ExplicitLatexSeg)
        raw_src = item.raw
        try:
            if is_explicit:
                ast = parse_latex(item.raw, strict=True)
                eq = compile_ast(ast, size_pt=size_pt, inline=not item.is_display, color=rgb)
            else:
                eq = compile_ast(item.ast, size_pt=size_pt, inline=True, color=rgb)
            stats["equations"] += 1
            stats["converted"] += 1
            return _equation_to_rtf_object(eq)
        except Exception as exc:
            stats["fallbacks"] += 1
            if is_explicit:
                stats["rejected"] += 1
            else:
                stats["preserved"] += 1
            fb_idx = stats["fallbacks"]
            reason_str = f"{type(exc).__name__}: {exc}"
            diagnostics.append({
                "index": fb_idx,
                "kind": "explicit_latex" if is_explicit else "bare_math",
                "raw": raw_src,
                "reason": reason_str,
            })
            _log_fallback(
                fallback_log_path,
                raw_src,
                reason_str,
                text,
                kind="explicit_latex" if is_explicit else "bare_math",
                index=fb_idx,
            )
            escaped = _rtf_escape_text(raw_src)
            # RTF-03 fix: Use valid color index 3 (\highlight3 & \chcbpat3) within \colortbl!
            return (
                f"{{\\chshdng0\\chcbpat{RTF_CF_FALLBACK_YELLOW}"
                f"\\highlight{RTF_CF_FALLBACK_YELLOW}\\cf{RTF_CF_FALLBACK_FG} {escaped}}}"
            )

    def render_inline_segment(seg: str, bold_default: bool = False) -> str:
        parts: list[str] = []
        for b_tok in BOLD_SPLIT_RE.split(seg):
            if not b_tok:
                continue
            is_bold = b_tok.startswith("**") and b_tok.endswith("**") and len(b_tok) > 4
            inner_str = b_tok[2:-2] if is_bold else b_tok
            b_open = r"{\b " if (is_bold or bold_default) else ""
            b_close = "}" if (is_bold or bold_default) else ""

            sub_parts: list[str] = []
            for item in segment_inline_math(inner_str, auto_bare_math=auto_bare_math):
                if isinstance(item, TextSeg):
                    sub_parts.append(_rtf_escape_text(item.text))
                elif isinstance(item, (BareMathSeg, ExplicitLatexSeg)):
                    sub_parts.append(_compile_segment_protected(item))

            if sub_parts:
                parts.append(f"{b_open}{''.join(sub_parts)}{b_close}")
        return "".join(parts)

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")

    lines: list[str] = []
    idx = 0
    while idx < len(raw_lines):
        ln = raw_lines[idx]
        s = ln.strip()
        if (s.startswith("$$") and not (s.endswith("$$") and len(s) >= 4)) or (
            s.startswith(r"\[") and not s.endswith(r"\]")
        ):
            ender = "$$" if s.startswith("$$") else r"\]"
            buf = [ln]
            idx += 1
            while idx < len(raw_lines):
                buf.append(raw_lines[idx])
                if raw_lines[idx].strip().endswith(ender):
                    idx += 1
                    break
                idx += 1
            lines.append("\n".join(buf))
            continue
        lines.append(ln)
        idx += 1

    body_chunks: list[str] = []
    i = 0
    n_lines = len(lines)
    is_single_line = n_lines == 1

    while i < n_lines:
        ln = lines[i]
        s = ln.strip()

        # RTF-01 fix: Check Markdown pipe table using authoritative separator-row column count!
        exp_cols = parse_markdown_table_separator_cols(lines[i + 1]) if (i + 1 < n_lines) else None
        if exp_cols is not None and s.startswith("|") and s.endswith("|"):
            def _row_cells(row_line: str) -> list[str]:
                parsed = split_markdown_table_row(row_line, expected_cols=exp_cols)
                if parsed is not None:
                    return parsed[1]
                return [c.strip() for c in row_line.strip()[1:-1].split("|")]

            hdr_cells = _row_cells(s)
            i += 2
            tbl_rows = [hdr_cells]
            while i < n_lines and lines[i].strip().startswith("|") and lines[i].strip().endswith("|"):
                tbl_rows.append(_row_cells(lines[i]))
                i += 1

            # NEVER truncate extra columns on data rows!
            ncols = max([exp_cols] + [len(r_c) for r_c in tbl_rows])
            ncols = max(1, ncols)
            col_twips = max(1000, 8800 // ncols)
            for r_idx, row_cells in enumerate(tbl_rows):
                row_def = r"\trowd\trgaph108\trleft0"
                for c_i in range(1, ncols + 1):
                    right_x = c_i * col_twips
                    row_def += (
                        r"\clbrdrt\brdrs\brdrw10\clbrdrl\brdrs\brdrw10"
                        r"\clbrdrb\brdrs\brdrw10\clbrdrr\brdrs\brdrw10"
                        f"\\cellx{right_x}"
                    )
                cells_rtf = []
                for c_i in range(ncols):
                    ctxt = row_cells[c_i] if c_i < len(row_cells) else ""
                    cells_rtf.append(
                        f"\\pard\\intbl\\f1\\dbch\\f0\\fs{fs_half_pt}\\cf{RTF_CF_DEFAULT} "
                        + render_inline_segment(ctxt, bold_default=(r_idx == 0))
                        + r"\cell"
                    )
                body_chunks.append(row_def + "".join(cells_rtf) + r"\row ")
            body_chunks.append(f"\\pard\\f1\\dbch\\f0\\fs{fs_half_pt}\\cf{RTF_CF_DEFAULT} ")
            stats["tables"] += 1
            continue

        if not is_single_line and (
            (s.startswith("$$") and s.endswith("$$") and len(s) >= 4)
            or (s.startswith(r"\[") and s.endswith(r"\]"))
        ):
            body_chunks.append(
                r"{\pard\qc " + f"\\f1\\dbch\\f0\\fs{fs_half_pt}\\cf{RTF_CF_DEFAULT} " + render_inline_segment(s) + r"\par}"
            )
            i += 1
            continue

        rendered = render_inline_segment(ln)
        if is_single_line:
            body_chunks.append(rendered)
        else:
            if i + 1 < n_lines:
                body_chunks.append(rendered + r"\par ")
            elif rendered:
                body_chunks.append(rendered)
        i += 1

    full_rtf = header + "".join(body_chunks) + "}\x00"
    return full_rtf.encode("ascii", errors="replace"), stats
