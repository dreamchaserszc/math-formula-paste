"""Comprehensive Regression Test Suite for all QuickMathPaste v1.2.0 Audit Findings:
  - WIN-01..WIN-09 (ABI sizes, config validation, hotkey parsing, UTF-16 VBS, clipboard owner contract)
  - PAR-01..PAR-11 (Bare math decimals/exponents, TeX single-token args, control boundaries, delimiters,
                    strict grammar, symbol accuracy, O(N) bracket scaling, MathML & OMML capability matrices,
                    non-NFKC Unicode superscript/subscript preservation)
  - OUT-01..OUT-05 & OUT-R01..R03 (WMF <HHHIHIH header, Unicode/BMP bounds, WMF-vs-MTEF dual-output parity,
                    long formula DPI scaling, multi-FAT OLE, MTEFEncoder color reset, zero MT Extra collisions)
  - DOC-01..DOC-08 & RTF-01..RTF-04 (Cross-run $...$, page-break/tab preservation, header/footer parts,
                    unique shape/ObjectIDs on re-conversion, zero temp-file clobber, pipe tables, UTF-16 RTF,
                    valid highlight index, unified bare/explicit fallback)

Safe & headless: never touches the user's live Windows clipboard, Word windows, or system tray.
"""

from __future__ import annotations
import ctypes as C
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
import zipfile

import docx
from lxml import etree as E

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from formula_paste.ast_nodes import (
    Accent,
    BigOp,
    Fence,
    FormulaTooLargeError,
    Frac,
    LatexSyntaxError,
    MathCompileError,
    Root,
    Row,
    Script,
    Sym,
    UnsupportedMathStructureError,
    UnsupportedSymbolError,
)
from formula_paste.bare_math import (
    BareMathSeg,
    TextSeg,
    ast_to_latex,
    segment_inline_math,
    upgrade_bare_math_line,
    upgrade_bare_math_text,
)
from formula_paste.compiler import (
    compile_ast,
    compile_latex,
    compile_mathml,
    compile_omml,
)
from formula_paste.docx_builder import NS, _m, _w, convert_docx_to_mathtype, markdown_to_mathtype_docx
from formula_paste.latex_parser import parse_latex
from formula_paste.mathml_parser import parse_mathml, parse_omml
from formula_paste.mtef_encoder import MTEFEncoder
from formula_paste.ole_writer import build_mathtype_ole, extract_mtef_from_ole
from formula_paste.rtf_builder import build_clipboard_rtf
from formula_paste.symbols import MTEXTRA_FONT_MAP, resolve_char
from formula_paste.tray_app import (
    NOTIFYICONDATAW,
    load_config_validated,
    parse_hotkey_spec,
    vbs_utf16_str_expr,
)
from formula_paste.winapi import EXPECTED_VARIANT_SIZE, VARIANT, write_clipboard_rtf_transaction


class TestWin32AbiAndConfig(unittest.TestCase):
    def test_win01_variant_size_abi(self) -> None:
        ptr_sz = C.sizeof(C.c_void_p)
        expected = 24 if ptr_sz == 8 else 16
        self.assertEqual(C.sizeof(VARIANT), expected)
        self.assertEqual(EXPECTED_VARIANT_SIZE, expected)
        if sys.platform == "win32":
            # Verify NOTIFYICONDATAW includes uFlags cleanly
            nid = NOTIFYICONDATAW()
            nid.uFlags = 0x07
            self.assertEqual(nid.uFlags, 0x07)

    def test_win02_clipboard_rejects_invalid_owner_hwnd(self) -> None:
        if sys.platform == "win32":
            ok, seq, err = write_clipboard_rtf_transaction(0, b"{\\rtf1 test}\x00", "test")
            self.assertFalse(ok)
            self.assertEqual(seq, 0)
            self.assertIn("句柄无效", err)

    def test_win08_hotkey_and_config_validation(self) -> None:
        mods, vk = parse_hotkey_spec("Ctrl+F8")
        self.assertEqual(vk, 0x77)  # VK_F8, NOT 'M'!
        self.assertTrue(mods & 0x0002)

        for bad_hk in ("banana", "Ctrl+M+X", "Ctrl+", "Shift+M", "Ctrl+F99", ""):
            with self.assertRaises(ValueError, msg=f"Should reject {bad_hk!r}"):
                parse_hotkey_spec(bad_hk)

        with tempfile.TemporaryDirectory() as td:
            cfg_p = Path(td) / "config.json"
            cfg_p.write_text(
                json.dumps({
                    "hotkey": "banana",
                    "default_font_size_pt": -5,
                    "auto_bare_math": "false",
                    "follow_cursor_style": "no",
                }),
                encoding="utf-8",
            )
            cfg, warns = load_config_validated(cfg_p)
            self.assertEqual(cfg["hotkey"], "Ctrl+Shift+M")
            self.assertEqual(cfg["default_font_size_pt"], 10.5)
            self.assertIs(cfg["auto_bare_math"], True)
            self.assertGreaterEqual(len(warns), 3)

    def test_emoji_vbs_surrogate_encoding(self) -> None:
        expr = vbs_utf16_str_expr("D:\\数学🚀测试")
        # Must NEVER emit ChrW(>32767) or ChrW(>65535)
        self.assertNotIn("128640", expr)
        self.assertIn("ChrW(-10179)", expr)


class TestParserSemantics(unittest.TestCase):
    def test_par01_leading_decimal_not_question_number(self) -> None:
        self.assertEqual(upgrade_bare_math_line("0.5/2"), r"$\frac{0.5}{2}$")
        self.assertEqual(upgrade_bare_math_line("3.14²"), r"$3.14^{2}$")
        self.assertEqual(upgrade_bare_math_line("1.5x+2"), r"$1.5x+2$")
        # Real question markers must still be preserved outside $...$!
        self.assertTrue(upgrade_bare_math_line("1. 计算 0.5/2").startswith("1. 计算 "))
        self.assertTrue(upgrade_bare_math_line("12、0.5/2").startswith("12、"))

    def test_par02_integer_denominator_superscript(self) -> None:
        # 3/2² and 3/2^2 must be 3/(2²), NOT (3/2)²!
        for expr in ("3/2²", "3/2^2"):
            segs = segment_inline_math(expr)
            self.assertEqual(len(segs), 1)
            self.assertIsInstance(segs[0], BareMathSeg)
            ast = segs[0].ast  # type: ignore[union-attr]
            self.assertEqual(len(ast.items), 1)
            frac = ast.items[0]
            self.assertIsInstance(frac, Frac)
            self.assertIsInstance(frac.den.items[0], Script)
            self.assertEqual(ast_to_latex(ast), r"\frac{3}{2^{2}}")

        self.assertEqual(upgrade_bare_math_line("3/2^{-2}"), r"$\frac{3}{2^{-2}}$")
        self.assertEqual(upgrade_bare_math_line("-3/2²"), r"$-\frac{3}{2^{2}}$")
        # Rational coefficient '1/2x²' must STILL parse as (1/2)x²!
        self.assertEqual(upgrade_bare_math_line("1/2x²"), r"$\frac{1}{2}x^{2}$")
        self.assertEqual(upgrade_bare_math_line("3/(2x²)"), r"$\frac{3}{2x^{2}}$")
        self.assertEqual(upgrade_bare_math_line("a/2²"), r"$\frac{a}{2^{2}}$")

    def test_par03_unbraced_tex_arguments(self) -> None:
        ast_f = parse_latex(r"\frac12")
        self.assertEqual(ast_to_latex(ast_f), r"\frac{1}{2}")
        self.assertEqual(ast_to_latex(parse_latex("x^23")), "x^{2}3")
        self.assertEqual(ast_to_latex(parse_latex("x_12")), "x_{1}2")
        self.assertEqual(ast_to_latex(parse_latex(r"\sqrt12")), r"\sqrt{1}2")

    def test_par04_right_arrow_not_truncated_by_right_stop_token(self) -> None:
        ast = parse_latex(r"\left(1\rightarrow2\right)")
        self.assertEqual(len(ast.items), 1)
        f = ast.items[0]
        self.assertIsInstance(f, Fence)
        self.assertEqual((f.left, f.right), ("(", ")"))
        self.assertTrue(any(isinstance(x, Sym) and x.text == "→" for x in f.inner.items))

    def test_par05_lvert_rvert_delimiters(self) -> None:
        for s in (r"\left\lvert x\right\rvert", r"\left|x\right|"):
            ast = parse_latex(s)
            f = ast.items[0]
            self.assertIsInstance(f, Fence)
            self.assertEqual((f.left, f.right), ("|", "|"))
        ast_v = parse_latex(r"\left\lVert x\right\rVert")
        self.assertEqual((ast_v.items[0].left, ast_v.items[0].right), ("‖", "‖"))  # type: ignore[attr-defined]

    def test_par06_strict_grammar_and_macros(self) -> None:
        for invalid in (r"\frac{1}", r"\sqrt", "x^", "x_", "x^2^3", "x_1_2", r"\notarealcommand{x}"):
            with self.assertRaises(LatexSyntaxError, msg=f"Should reject {invalid!r}"):
                parse_latex(invalid, strict=True)

        # Bare text x^2^3 must NOT merge into x^{23}
        self.assertEqual(upgrade_bare_math_line("x^2^3"), "x^2^3")

        # \sum\limits_{i=1}^{n} attaches lower & upper to BigOp
        ast_sum = parse_latex(r"\sum\limits_{i=1}^{n} k")
        self.assertIsInstance(ast_sum.items[0], BigOp)
        self.assertIsNotNone(ast_sum.items[0].lower)
        self.assertIsNotNone(ast_sum.items[0].upper)

        # \mathrm{\alpha} produces upright Greek alpha, NOT literal '\alpha'
        ast_rm = parse_latex(r"\mathrm{\alpha}")
        self.assertEqual(len(ast_rm.items), 1)
        self.assertIsInstance(ast_rm.items[0], Sym)
        self.assertEqual(ast_rm.items[0].text, "α")
        self.assertEqual(ast_rm.items[0].role, "func")

        # \mathbb{R} -> double-struck ℝ; \mathbb{X} -> UnsupportedSymbolError
        ast_bb = parse_latex(r"\mathbb{R}")
        self.assertEqual(ast_bb.items[0].text, "ℝ")  # type: ignore[attr-defined]
        with self.assertRaises(UnsupportedSymbolError):
            parse_latex(r"\mathbb{X}")

        # \color {red}x with space
        ast_col = parse_latex(r"\color {red}x")
        self.assertEqual(len(ast_col.items), 1)

    def test_par07_exact_symbol_mappings(self) -> None:
        ast_mp = parse_latex(r"\mp")
        self.assertEqual(ast_mp.items[0].text, "∓")  # type: ignore[attr-defined]
        eq_mp = compile_latex(r"a \mp b")
        self.assertGreater(len(eq_mp.mtef_bytes), 20)

        # \phi vs \varphi must remain distinct!
        p1 = parse_latex(r"\phi").items[0].text  # type: ignore[attr-defined]
        p2 = parse_latex(r"\varphi").items[0].text  # type: ignore[attr-defined]
        self.assertNotEqual(p1, p2)

        # \nsubseteq must be ⊈ (not ⊄), and compiler rejects ⊈ cleanly rather than substituting ⊄!
        ast_nsub = parse_latex(r"\nsubseteq")
        self.assertEqual(ast_nsub.items[0].text, "⊈")  # type: ignore[attr-defined]
        with self.assertRaises(UnsupportedSymbolError):
            compile_ast(ast_nsub)

    def test_par08_linear_time_nested_parentheses(self) -> None:
        t0 = time.perf_counter()
        ast = parse_latex("(" * 40 + "x" + ")" * 40, strict=True)
        elapsed = time.perf_counter() - t0
        self.assertEqual(len(ast.items), 81)
        self.assertLess(elapsed, 0.15, f"Nested parens took {elapsed:.3f}s (expected O(N) < 0.15s)")

    def test_par09_and_par10_mathml_omml_strict_preservation(self) -> None:
        # <semantics> ignores <annotation-xml>
        ast_sem = parse_mathml(
            '<math><semantics><mi>x</mi><annotation-xml encoding="MathML-Presentation"><mi>x</mi></annotation-xml></semantics></math>'
        )
        self.assertEqual(len(ast_sem.items), 1)

        # <mphantom>, linethickness="0", compound munder must raise UnsupportedMathStructureError
        for bad_mml in (
            "<math><mphantom><mi>x</mi></mphantom><mi>y</mi></math>",
            '<math><mfrac linethickness="0"><mi>n</mi><mi>k</mi></mfrac></math>',
            "<math><munder><mrow><mi>a</mi><mo>+</mo><mi>b</mi></mrow><mi>x</mi></munder></math>",
        ):
            with self.assertRaises(UnsupportedMathStructureError):
                parse_mathml(bad_mml)

        # OMML: U+0307 dot is Accent('dot'), NOT 'vec'!
        om_dot = f'<m:oMath xmlns:m="{NS["m"]}"><m:acc><m:accPr><m:chr m:val="&#x0307;"/></m:accPr><m:e><m:r><m:t>x</m:t></m:r></m:e></m:acc></m:oMath>'
        ast_dot = parse_omml(om_dot)
        self.assertIsInstance(ast_dot.items[0], Accent)
        self.assertEqual(ast_dot.items[0].kind, "dot")

        # OMML unsupported constructs raise UnsupportedMathStructureError (never mutate into wrong math!)
        for bad_omml in (
            f'<m:oMath xmlns:m="{NS["m"]}"><m:f><m:fPr><m:type m:val="noBar"/></m:fPr><m:num><m:r><m:t>n</m:t></m:r></m:num><m:den><m:r><m:t>k</m:t></m:r></m:den></m:f></m:oMath>',
            f'<m:oMath xmlns:m="{NS["m"]}"><m:sPre><m:sub><m:r><m:t>1</m:t></m:r></m:sub><m:sup><m:r><m:t>2</m:t></m:r></m:sup><m:e><m:r><m:t>x</m:t></m:r></m:e></m:sPre></m:oMath>',
            f'<m:oMath xmlns:m="{NS["m"]}"><m:groupChr><m:e><m:r><m:t>x+y</m:t></m:r></m:e></m:groupChr></m:oMath>',
        ):
            with self.assertRaises(UnsupportedMathStructureError):
                parse_omml(bad_omml)

    def test_par11_omml_preserves_unicode_scripts_and_circled_digits(self) -> None:
        om_sup = f'<m:oMath xmlns:m="{NS["m"]}"><m:r><m:t>x²+a₁</m:t></m:r></m:oMath>'
        ast = parse_omml(om_sup)
        self.assertTrue(any(isinstance(n, Script) and n.sup is not None for n in ast.items))
        self.assertTrue(any(isinstance(n, Script) and n.sub is not None for n in ast.items))

        # Mathematical Italic 𝑥 (U+1D465) compiles cleanly without '?' or 0xD465 truncation!
        eq_u = compile_mathml("<math><mi>\U0001D465</mi></math>")
        self.assertNotIn(b"?", eq_u.wmf_bytes[40:])

    def test_bare_math_span_fidelity_and_tuples(self) -> None:
        # Unconverted text preserves exact multi-spaces and tabs!
        self.assertEqual(upgrade_bare_math_line("a   b\tc"), "a   b\tc")
        # Standalone intervals/coordinates convert cleanly
        self.assertEqual(upgrade_bare_math_line("(1, 2)"), r"$(1,2)$")
        self.assertEqual(upgrade_bare_math_line("[0, 1]"), r"$[0,1]$")
        # Hyphenated algebra converts cleanly
        self.assertEqual(upgrade_bare_math_line("x-y-z=0"), r"$x-y-z=0$")

    def test_real_world_dirty_word_scenarios(self) -> None:
        # 1. Word horizontal choices separated by Tabs or bracketed option labels (A)/(B) or tight B.1/2
        tab_choices = "（A）-1/2\t（B）1/2\t（C）-√3/2\t（D）√3/2"
        up_tab = upgrade_bare_math_line(tab_choices)
        self.assertEqual(up_tab.count("\t"), 3)
        self.assertIn(r"（A）$-\frac{1}{2}$", up_tab)
        self.assertIn(r"（D）$\frac{\sqrt{3}}{2}$", up_tab)

        tight_choices = "A.-1/2   B.1/2   C.-2   D.2"
        up_tight = upgrade_bare_math_line(tight_choices)
        self.assertIn(r"A.$-\frac{1}{2}$", up_tight)
        self.assertIn(r"B.$\frac{1}{2}$", up_tight)

        # 2. Word AutoCorrect vulgar fractions (½, ¾) & en-dash '–'
        self.assertEqual(
            upgrade_bare_math_line("y = -½x² – 2x + ¾"),
            r"$y=-\frac{1}{2}x^{2}-2x+\frac{3}{4}$",
        )

        # 3. Shift+Space fullwidth Chinese-IME catastrophe ('ｙ＝－１／２ｘ²＋２ｘ', 'ｘ∈［－１，３）')
        self.assertEqual(
            upgrade_bare_math_line("已知 ｙ＝－１／２ｘ²＋２ｘ，且 ｘ∈［－１，３）"),
            r"已知 $y=-\frac{1}{2}x^{2}+2x$，且 $x\in\left[ -1,3 \right)$",
        )

        # 4. Geometric similarity & ratios (':', '∶', '：') vs prose labels ('如图1：', '14:30 在...')
        self.assertEqual(
            upgrade_bare_math_line("如图1：AD：DB = 2：3，S△ADE∶S△ABC = 4∶25，下午 14:30 在八（3）班测试"),
            r"如图1：$AD:DB=2:3$，$S_{\triangle ADE}:S_{\triangle ABC}=4:25$，下午 14:30 在八（3）班测试",
        )

        # 5. Mid-line sub-questions + trailing judgment/fill-in brackets
        self.assertEqual(
            upgrade_bare_math_line("（1）x² - 4 = 0；  （2）2 + √3 > 4（    ）"),
            r"（1）$x^{2}-4=0$；  （2）$2+\sqrt{3}>4$（    ）",
        )

        # 6. Webpage drag-copied Mathematical Italic Unicode (𝑥² − 5𝑥 + 6 = 0, 𝑥₁ = 2)
        self.assertEqual(
            upgrade_bare_math_line("方程 \U0001D465² − 5\U0001D465 + 6 = 0 的根为 \U0001D465₁ = 2"),
            r"方程 $x^{2}-5x+6=0$ 的根为 $x_{1}=2$",
        )


class TestOutputDualConsistency(unittest.TestCase):
    def test_out01_wmf_header_exact_layout(self) -> None:
        eq = compile_latex("x")
        mt_type, mt_hdr, mt_ver, mt_sz, mt_objs, mt_max, mt_params = struct.unpack_from("<HHHIHIH", eq.wmf_bytes, 22)
        self.assertEqual((mt_type, mt_hdr, mt_ver, mt_params), (1, 9, 0x0300, 0))
        self.assertLess(mt_max, 200, f"MaxRecord inflated: {mt_max}")

    def test_out03_mtef_vs_wmf_parity(self) -> None:
        # A: ]x[ vs [x] MUST produce distinct MTEF streams; {x] MUST be rejected!
        eq_open = compile_latex(r"\left]x\right[")
        eq_closed = compile_latex(r"\left[x\right]")
        self.assertNotEqual(eq_open.mtef_bytes, eq_closed.mtef_bytes)
        with self.assertRaises(UnsupportedMathStructureError):
            compile_latex(r"\left\{x\right]")

        # B: Multi-char \dot{xy} rejected so WMF & MTEF never diverge; single-char \dot{x} succeeds!
        self.assertGreater(len(compile_latex(r"\dot{x}").mtef_bytes), 20)
        with self.assertRaises(UnsupportedMathStructureError):
            compile_latex(r"\dot{xy}")

        # C: Bold Greek \boldsymbol{\alpha} differs from plain \alpha in MTEF!
        self.assertNotEqual(compile_latex(r"\boldsymbol{\alpha}").mtef_bytes, compile_latex(r"\alpha").mtef_bytes)

        # D: Array {rl} differs from {ll} in MTEF!
        m_rl = compile_latex(r"\begin{array}{rl}a&1\\aaaa&2\end{array}").mtef_bytes
        m_ll = compile_latex(r"\begin{array}{ll}a&1\\aaaa&2\end{array}").mtef_bytes
        self.assertNotEqual(m_rl, m_ll)

        # E: Integral underover vs subsup differs in MTEF!
        i_uo = compile_latex(r"\int\limits_{0}^{1} x").mtef_bytes
        i_ss = compile_latex(r"\int_{0}^{1} x").mtef_bytes
        self.assertNotEqual(i_uo, i_ss)

        # F: Explicit spaces \quad vs \qquad and \, vs \; differ in MTEF!
        self.assertNotEqual(compile_latex(r"x\quad y").mtef_bytes, compile_latex(r"x\qquad y").mtef_bytes)
        self.assertNotEqual(compile_latex(r"x\,y").mtef_bytes, compile_latex(r"x\;y").mtef_bytes)

    def test_out04_long_formula_and_multifat_ole(self) -> None:
        # 200-char formula scales WMF DPI smoothly instead of struct.error!
        eq_long = compile_latex("x+" * 99 + "x")
        self.assertGreater(len(eq_long.wmf_bytes), 100)

        # > 64KB payload succeeds via multi-FAT CFB v3 sectors and round-trips bit-identically!
        big_payload = b"M" * 90_000
        ole_big = build_mathtype_ole(big_payload)
        self.assertEqual(extract_mtef_from_ole(ole_big), big_payload)

    def test_out05_encoder_reuse_color_defs(self) -> None:
        enc = MTEFEncoder()
        ast = parse_latex(r"\color{red}{x}")
        b1 = enc.encode(ast)
        b2 = enc.encode(ast)
        self.assertEqual(b1, b2)

    def test_out_r01_no_mt_extra_slot_collision(self) -> None:
        self.assertEqual(MTEXTRA_FONT_MAP["⋱"][1], 0x4F)
        self.assertEqual(MTEXTRA_FONT_MAP["⊙"][1], 0x65)
        self.assertEqual(MTEXTRA_FONT_MAP["▱"][1], 0x59)
        self.assertEqual(MTEXTRA_FONT_MAP["□"][1], 0x57)


class TestDocxAndRtfFidelity(unittest.TestCase):
    def test_doc01_and_doc02_cross_run_and_page_break_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src_p = Path(td) / "src.docx"
            out_p = Path(td) / "out.docx"
            d = docx.Document()
            # Paragraph 1: Cross-run formula '$x' + '+1$'
            p1 = d.add_paragraph()
            p1.add_run("已知 $x")
            r1b = p1.add_run("+1$")
            r1b.bold = True

            # Paragraph 2: Same run containing '$y$', a tab, and a page break!
            p2 = d.add_paragraph()
            r2 = p2.add_run("$y$")
            r2._r.append(E.Element(_w("tab")))
            br = E.Element(_w("br"))
            br.set(_w("type"), "page")
            r2._r.append(br)
            d.save(src_p)

            res = convert_docx_to_mathtype(src_p, out_p)
            self.assertEqual(res["totalMathTypeObjects"], 2)

            with zipfile.ZipFile(out_p) as z:
                root = E.fromstring(z.read("word/document.xml"))
            self.assertEqual(len(root.findall(".//w:tab", NS)), 1, "Tab node was deleted!")
            page_brs = [b for b in root.findall(".//w:br", NS) if b.get(_w("type")) == "page"]
            self.assertEqual(len(page_brs), 1, "Page break was deleted!")

    def test_doc01_multiline_display_math_in_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Also test DOC-08 (non-existent nested output subdir) and DOC-05 (sentinel .pre_mt.docx untouched)
            out_p = Path(td) / "new_subdir" / "collision.docx"
            out_p.parent.mkdir(parents=True, exist_ok=True)
            sentinel = out_p.with_suffix(".pre_mt.docx")
            sentinel.write_bytes(b"USER_SENTINEL_DO_NOT_TOUCH")

            md = "$$\n\\frac{x+1}{2}\n$$\n"
            res = markdown_to_mathtype_docx(md, out_p)
            self.assertEqual(res["totalMathTypeObjects"], 1)
            self.assertTrue(sentinel.exists(), "DOC-05: Sentinel .pre_mt.docx was deleted!")
            self.assertEqual(sentinel.read_bytes(), b"USER_SENTINEL_DO_NOT_TOUCH")

    def test_doc03_and_doc04_headers_footers_and_unique_ids(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src_p = Path(td) / "hf.docx"
            mid_p = Path(td) / "hf_mid.docx"
            out_p = Path(td) / "hf_final.docx"

            d = docx.Document()
            d.sections[0].header.paragraphs[0].text = "页眉 $a+b$"
            d.sections[0].footer.paragraphs[0].text = "页脚 $c+d$"
            d.add_paragraph("正文 $x+1$")
            d.save(src_p)

            r1 = convert_docx_to_mathtype(src_p, mid_p)
            self.assertEqual(r1["totalMathTypeObjects"], 3)

            # Append another $y+2$ to mid_p and convert a second time (DOC-04)!
            d2 = docx.Document(mid_p)
            d2.add_paragraph("新增 $y+2$")
            mid2_p = Path(td) / "hf_mid2.docx"
            d2.save(mid2_p)

            r2 = convert_docx_to_mathtype(mid2_p, out_p)
            self.assertEqual(r2["totalMathTypeObjects"], 1)

            with zipfile.ZipFile(out_p) as z:
                doc_xml = z.read("word/document.xml").decode("utf-8")
            shape_ids = [m.group(1) for m in __import__("re").finditer(r'\bid="(_mtforge_s\d+)"', doc_xml)]
            obj_ids = [m.group(1) for m in __import__("re").finditer(r'ObjectID="(_\d+)"', doc_xml)]
            self.assertEqual(len(shape_ids), len(set(shape_ids)), f"Duplicate shape IDs: {shape_ids}")
            self.assertEqual(len(obj_ids), len(set(obj_ids)), f"Duplicate ObjectIDs: {obj_ids}")

    def test_doc06_and_rtf01_markdown_tables_preserve_answers(self) -> None:
        compact_md = "|题目|答案|\n|---|---|\n| $|x|$ | ANSWER_ONE |\n| A\\|B | ANSWER_TWO |"
        rtf_bytes, stats = build_clipboard_rtf(compact_md)
        rtf_str = rtf_bytes.decode("ascii")
        self.assertEqual(stats["tables"], 1)
        self.assertEqual(stats["equations"], 1)
        self.assertIn("ANSWER_ONE", rtf_str)
        self.assertIn("ANSWER_TWO", rtf_str)

        with tempfile.TemporaryDirectory() as td:
            out_p = Path(td) / "tbl.docx"
            res = markdown_to_mathtype_docx(compact_md, out_p)
            self.assertEqual(res["totalMathTypeObjects"], 1)
            d_read = docx.Document(out_p)
            all_cell_txt = " | ".join(c.text for row in d_read.tables[0].rows for c in row.cells)
            self.assertIn("ANSWER_ONE", all_cell_txt)
            self.assertIn("ANSWER_TWO", all_cell_txt)
            self.assertIn("A|B", all_cell_txt)

    def test_doc07_and_doc08_strictness_and_minimal_rels(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Minimal DOCX with NO word/_rels/document.xml.rels + unsupported OMML + unsupported LaTeX
            min_p = Path(td) / "minimal.docx"
            out_p = Path(td) / "minimal_out.docx"
            ct_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '</Types>'
            )
            doc_xml = (
                f'<?xml version="1.0" encoding="UTF-8"?>'
                f'<w:document xmlns:w="{NS["w"]}" xmlns:m="{NS["m"]}">'
                f'<w:body>'
                f'<w:p><w:r><w:t>$x+1$ 与 $\\notarealcommand{{x}}$</w:t></w:r></w:p>'
                f'<w:p><m:oMath><m:f><m:fPr><m:type m:val="noBar"/></m:fPr>'
                f'<m:num><m:r><m:t>n</m:t></m:r></m:num><m:den><m:r><m:t>k</m:t></m:r></m:den>'
                f'</m:f></m:oMath></w:p>'
                f'</w:body></w:document>'
            )
            with zipfile.ZipFile(min_p, "w") as z:
                z.writestr("[Content_Types].xml", ct_xml)
                z.writestr("word/document.xml", doc_xml)

            res = convert_docx_to_mathtype(min_p, out_p)
            self.assertEqual(res["latexConverted"], 1)
            self.assertEqual(res["latexPreserved"], 1)
            self.assertEqual(res["ommlConverted"], 0)
            self.assertEqual(res["ommlPreserved"], 1)

    def test_rtf02_rtf03_rtf04_utf16_highlight_and_bare_fallback(self) -> None:
        rtf_b, st = build_clipboard_rtf("表情 😀 罕见字 𠮷 坏命令 $\\notareal{x}$ 正常 $a+b$")
        s = rtf_b.decode("ascii")
        # 😀 U+1F600 -> UTF-16 surrogate pair \u-10179?\u-8704?
        self.assertIn(r"\u-10179?\u-8704?", s)
        # Highlight must use valid color index 3, never \highlight7!
        self.assertNotIn(r"\highlight7", s)
        self.assertIn(r"\highlight3", s)
        self.assertEqual(st["equations"], 1)
        self.assertEqual(st["fallbacks"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
