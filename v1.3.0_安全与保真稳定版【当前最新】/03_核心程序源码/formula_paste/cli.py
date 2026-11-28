"""CLI Entrypoint, Environment Self-Check & Built-in Showcase Demo for QuickMathPaste."""

from __future__ import annotations
import argparse
import ctypes as C
import json
from pathlib import Path
import platform
import sys
import time

from . import __version__
from .compiler import compile_latex
from .docx_builder import convert_docx_to_mathtype, markdown_to_mathtype_docx
from .winapi import EXPECTED_VARIANT_SIZE, VARIANT

DEMO_MARKDOWN = r"""# QuickMathPaste 净室原生公式编译器验收卷

**生成引擎**：`QuickMathPaste v__VER__`（**零 `MathType.exe` 进程启动 · 纯 Python 直出 `Equation.DSMT4` OLE + MTEF v5 + 2304 DPI 纯矢量 WMF**）

## 一、行内图文混排与精确基线对齐测试（五号 10.5pt）

1. 已知一元二次方程 $ax^2 + bx + c = 0$（其中 $a \neq 0$），当判别式 $\Delta = b^2 - 4ac \geq 0$ 时，其求根公式为 $x = \frac{-b \pm \sqrt{b^2 - 4ac}}{2a}$，两根满足韦达定理 $x_1 + x_2 = -\frac{b}{a}$ 与 $x_1 x_2 = \frac{c}{a}$。
2. 设集合 $A = [-1, 2)$，集合 $B = \{x \mid \sqrt{x + 2} > 1\}$，若 $x \in A \cap B$ 且 $A \cap \varnothing = \varnothing$，则实数 $x$ 的取值范围与分式 $\frac{\sqrt{x+1}}{\sqrt{x}+1}$ 均保持原行距对齐，不撑高正文行距。
3. 如图，在 $\text{Rt}\triangle ABC$ 中，$\angle ACB = 90^\circ$，$CD \perp AB$ 于点 $D$，$EF \parallel BC$，$\triangle ADE \sim \triangle ABC$，平行四边形 $\parallelogram DEFC$ 与 $\odot O$ 相切，且向量 $\overrightarrow{AB} = \lambda \overrightarrow{CD}$，圆弧 $\overset{\frown}{AB}$ 所对圆周角 $\widehat{APB} = 30^\circ$，线段 $\overline{AB} = 2\sqrt[3]{a^2 b}$。
4. 三角与不等式综合：对任意 $\alpha, \beta \in \mathbb{R}$，恒有 $\alpha^2 + \beta^2 \geq 2\alpha\beta$，配对加减号 $a \mp b = -(b \pm a)$，且 $\sin^2\theta + \cos^2\theta = 1$。

## 二、初中与高中核心复杂结构独立公式展示

### 1. 连分式、嵌套根式与高分式伸缩括号
$$\frac{1}{1 + \frac{1}{x + \frac{1}{x - 1}}} + \sqrt{1 + \sqrt{1 + \sqrt{x}}} = \left[ 1 + \left( \frac{x + 1}{x - 1} \right)^2 \right] - \left\lvert \frac{x - 2}{x + 3} \right\rvert$$

### 2. 二元/三元方程组与分段函数（自适应大括号）
$$\begin{cases} 2x + 3y = 7 \\ \frac{x - 1}{2} - \frac{y + 2}{3} = 1 \end{cases}, \qquad f(x) = \begin{cases} x^2 - 2x + 1, & x \geq 0 \\ -\sqrt{-x}, & x < 0 \end{cases}$$

### 3. 多行等号对齐推导与含分式矩阵
$$\begin{aligned} (x + 1)^3 &= x^3 + 3x^2 + 3x + 1 \\ &= x(x^2 + 3x + 3) + 1 \end{aligned}, \qquad A = \begin{pmatrix} \frac{1}{2} & x_1^2 \\ 0 & \frac{x+1}{x-1} \end{pmatrix}$$

### 4. 求和、定积分与极限（含 `\limits` 上下限控制）
$$\sum\limits_{k=1}^{n} k^2 = \frac{n(n+1)(2n+1)}{6}, \qquad \int_{0}^{1} x^2 \mathrm{d}x = \frac{1}{3}, \qquad \lim_{x \to 0} \frac{\sin(x)}{x} = 1$$

## 三、教师版红字解析与公式内中文支持验收

**例题**：解分式方程 $\frac{x}{x - 2} - \frac{1}{x^2 - 4} = 1$。

> 【解析】方程两边同乘最简公分母 $(x + 2)(x - 2)$，得 $x(x + 2) - 1 = x^2 - 4$，化简得 $2x - 1 = -4$，解得 $x = -\frac{3}{2}$。经检验，当 $x = -\frac{3}{2}$ 时，$(x + 2)(x - 2) = -\frac{7}{4} \neq 0$，若产生 $x = 2\text{（增根，舍去）}$，故原分式方程的解为 $x = -\frac{3}{2}$。
"""


def run_doctor() -> dict:
    """Inspect runtime environment, ABI sizes, fonts, and MathType/Office availability."""
    eq = compile_latex(r"\frac{-b \mp \sqrt{b^2-4ac}}{2a}", size_pt=10.5, strict=True)
    mt_installed = Path(r"C:\Program Files (x86)\MathType\MathType.exe").exists() or Path(
        r"C:\Program Files\MathType\MathType.exe"
    ).exists()
    fonts_dir = Path(r"C:\Windows\Fonts")
    return {
        "version": __version__,
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "pointerBits": C.sizeof(C.c_void_p) * 8,
        "variantBytes": C.sizeof(VARIANT),
        "expectedVariantBytes": EXPECTED_VARIANT_SIZE,
        "abiOk": C.sizeof(VARIANT) == EXPECTED_VARIANT_SIZE,
        "smokeCompileOk": len(eq.ole_bytes) > 512 and len(eq.wmf_bytes) > 64,
        "mathTypeDesktopInstalled": mt_installed,
        "fonts": {
            "Times New Roman": (fonts_dir / "times.ttf").exists() if fonts_dir.exists() else None,
            "Symbol": (fonts_dir / "symbol.ttf").exists() if fonts_dir.exists() else None,
            "SimSun": ((fonts_dir / "simsun.ttc").exists() or (fonts_dir / "simsun.ttf").exists()) if fonts_dir.exists() else None,
            "MT Extra (optional for WMF, used by MathType editor)": (fonts_dir / "mtextra.ttf").exists() if fonts_dir.exists() else None,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="formula-paste", description="Clean-room zero-process Native MathType compiler")
    parser.add_argument("-V", "--version", action="version", version=f"数学公式秒贴 (QuickMathPaste) v{__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ltx = sub.add_parser("latex", help="Compile a single LaTeX formula into .ole, .mtef, and .wmf")
    p_ltx.add_argument("expr", help="LaTeX math expression")
    p_ltx.add_argument("-o", "--out-dir", type=Path, required=True, help="Output directory")
    p_ltx.add_argument("--name", default="equation", help="Base filename")
    p_ltx.add_argument("--size", type=float, default=10.5, help="Full font size in pt (default: 10.5)")
    p_ltx.add_argument("--color", default=None, help="Optional color name or #RRGGBB")
    p_ltx.add_argument("--lenient", action="store_true", help="Allow lenient LaTeX parsing (default: strict)")

    p_md = sub.add_parser("md2docx", help="Compile Markdown + LaTeX ($...$ / $$...$$) to a Native MathType .docx")
    p_md.add_argument("input", type=Path, help="Input Markdown file")
    p_md.add_argument("-o", "--output", type=Path, required=True, help="Output .docx path")
    p_md.add_argument("--size", type=float, default=10.5, help="Body & equation font size in pt (default: 10.5)")

    p_dx = sub.add_parser("docx2mt", help="Convert OMML and/or $...$ inside an existing .docx to Native MathType")
    p_dx.add_argument("input", type=Path, help="Source .docx path")
    p_dx.add_argument("-o", "--output", type=Path, required=True, help="Output .docx path")
    p_dx.add_argument("--size", type=float, default=10.5, help="Fallback font size in pt (default: 10.5)")

    p_demo = sub.add_parser("demo", help="Generate the comprehensive showcase MathType .docx")
    p_demo.add_argument("-o", "--output", type=Path, required=True, help="Output .docx path")
    p_demo.add_argument("--size", type=float, default=10.5, help="Font size in pt (default: 10.5)")

    sub.add_parser("doctor", help="Run environment, ABI, font, and compiler self-check")

    args = parser.parse_args(argv)
    t0 = time.perf_counter()

    if args.cmd == "doctor":
        info = run_doctor()
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info["abiOk"] and info["smokeCompileOk"] else 1

    if args.cmd == "latex":
        args.out_dir.mkdir(parents=True, exist_ok=True)
        eq = compile_latex(args.expr, size_pt=args.size, color=args.color, strict=not args.lenient)
        (args.out_dir / f"{args.name}.mtef").write_bytes(eq.mtef_bytes)
        (args.out_dir / f"{args.name}.ole").write_bytes(eq.ole_bytes)
        (args.out_dir / f"{args.name}.wmf").write_bytes(eq.wmf_bytes)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        print(json.dumps({
            "name": args.name,
            "status": "converted",
            "sizePt": eq.size_pt,
            "widthPt": round(eq.width_pt, 3),
            "heightPt": round(eq.height_pt, 3),
            "baselineDropPt": round(eq.baseline_drop_pt, 3),
            "wordPositionHalfPt": eq.word_position_half_pt,
            "mtefBytes": len(eq.mtef_bytes),
            "oleBytes": len(eq.ole_bytes),
            "wmfBytes": len(eq.wmf_bytes),
            "elapsedMs": round(elapsed_ms, 2),
        }, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "md2docx":
        md = args.input.read_text(encoding="utf-8")
        res = markdown_to_mathtype_docx(md, args.output, body_size_pt=args.size)
        res["elapsedMs"] = round((time.perf_counter() - t0) * 1000, 2)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "docx2mt":
        res = convert_docx_to_mathtype(args.input, args.output, default_size_pt=args.size)
        res["elapsedMs"] = round((time.perf_counter() - t0) * 1000, 2)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "demo":
        res = markdown_to_mathtype_docx(DEMO_MARKDOWN.replace("__VER__", __version__), args.output, body_size_pt=args.size)
        res["elapsedMs"] = round((time.perf_counter() - t0) * 1000, 2)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    return 1
