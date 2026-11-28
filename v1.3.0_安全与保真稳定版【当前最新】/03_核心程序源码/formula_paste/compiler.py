"""High-level Zero-Process MathType Compiler Facade with Unified Pre-Compile Capability Validation."""

from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Optional

from .ast_nodes import (
    Accent,
    BigOp,
    ColorSpan,
    Fence,
    FormulaTooLargeError,
    Frac,
    MathCompileError,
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
from .latex_parser import parse_color_spec, parse_latex
from .layout import MathLayoutEngine, PositionedScene
from .mtef_encoder import MTEFEncoder, is_supported_fence_pair
from .ole_writer import build_mathtype_ole
from .symbols import resolve_char
from .wmf_writer import render_wmf

MAX_AST_DEPTH = 40
MAX_AST_NODES = 1500
MAX_MATRIX_DIM = 128  # Safe well within MTEF v5 uint8/int8 matrix row/col bounds


@dataclass
class CompiledEquation:
    """Complete bundle of native MathType artifacts ready for file export or DOCX embedding."""
    ast: Row
    mtef_bytes: bytes
    ole_bytes: bytes
    wmf_bytes: bytes
    scene: PositionedScene
    size_pt: float
    inline: bool

    @property
    def width_pt(self) -> float:
        return self.scene.width_pt

    @property
    def height_pt(self) -> float:
        return self.scene.height_pt

    @property
    def baseline_drop_pt(self) -> float:
        return self.scene.baseline_drop_pt

    @property
    def word_position_half_pt(self) -> int:
        """Exact OOXML <w:position w:val="..."/> value in half-points (negative = lower onto baseline)."""
        return -round(self.scene.baseline_drop_pt * 2.0)


def validate_ast_capabilities(root: MathNode) -> None:
    """Verify every node, symbol, delimiter pair, accent, and dimension is 100% faithfully
    representable by BOTH MTEFEncoder and MathLayoutEngine/WMF BEFORE emitting bytes!
    """
    node_count = 0

    def _walk(node: MathNode, depth: int) -> None:
        nonlocal node_count
        node_count += 1
        if node_count > MAX_AST_NODES:
            raise FormulaTooLargeError(f"Formula AST exceeds {MAX_AST_NODES} nodes")
        if depth > MAX_AST_DEPTH:
            raise FormulaTooLargeError(f"Formula nesting depth exceeds {MAX_AST_DEPTH}")

        if isinstance(node, Row):
            for ch in node.items:
                _walk(ch, depth + 1)
            return

        if isinstance(node, Sym):
            if not node.text:
                raise UnsupportedMathStructureError("Empty symbol node")
            for ch in node.text:
                resolve_char(ch, role="func" if (len(node.text) > 1 and node.role == "func") else node.role)
            return

        if isinstance(node, Space):
            return

        if isinstance(node, Frac):
            if not node.num.items or not node.den.items:
                raise UnsupportedMathStructureError("Fraction numerator and denominator must both be non-empty")
            _walk(node.num, depth + 1)
            _walk(node.den, depth + 1)
            return

        if isinstance(node, Root):
            if not node.radicand.items:
                raise UnsupportedMathStructureError("Radical radicand must be non-empty")
            _walk(node.radicand, depth + 1)
            if node.index is not None:
                _walk(node.index, depth + 1)
            return

        if isinstance(node, Script):
            if node.base is None or (isinstance(node.base, Row) and not node.base.items):
                raise UnsupportedMathStructureError("Script node requires a non-empty base expression")
            has_sub = node.sub is not None and len(node.sub.items) > 0
            has_sup = node.sup is not None and len(node.sup.items) > 0
            if not has_sub and not has_sup:
                raise UnsupportedMathStructureError("Script node requires non-empty sub or sup")
            _walk(node.base, depth + 1)
            if has_sub and node.sub is not None:
                _walk(node.sub, depth + 1)
            if has_sup and node.sup is not None:
                _walk(node.sup, depth + 1)
            return

        if isinstance(node, Fence):
            L = node.left or "."
            R = node.right or "."
            if not is_supported_fence_pair(L, R):
                raise UnsupportedMathStructureError(
                    f"Delimiter pair ({L!r}, {R!r}) cannot be faithfully represented in MTEF v5"
                )
            _walk(node.inner, depth + 1)
            return

        if isinstance(node, Matrix):
            nrows = len(node.rows)
            ncols = max((len(r) for r in node.rows), default=0)
            if nrows == 0 or ncols == 0:
                raise UnsupportedMathStructureError("Empty matrix")
            if nrows > MAX_MATRIX_DIM or ncols > MAX_MATRIX_DIM:
                raise FormulaTooLargeError(
                    f"Matrix dimensions ({nrows}x{ncols}) exceed MTEF limit ({MAX_MATRIX_DIM})"
                )
            for r in node.rows:
                for c in r:
                    _walk(c, depth + 1)
            return

        if isinstance(node, BigOp):
            if not node.op:
                raise UnsupportedMathStructureError("Empty large operator")
            if not (node.op == "lim" or node.op.isalpha()):
                for ch in node.op:
                    resolve_char(ch)
            if node.lower is not None and node.lower.items:
                _walk(node.lower, depth + 1)
            if node.upper is not None and node.upper.items:
                _walk(node.upper, depth + 1)
            return

        if isinstance(node, Accent):
            if not node.base.items:
                raise UnsupportedMathStructureError(f"Empty base inside Accent({node.kind!r})")
            # OUT-03B: Single-character embellishments (dot, ddot, prime, dprime) have no wide MTEF template!
            if node.kind in ("dot", "ddot", "prime", "dprime"):
                if not (
                    len(node.base.items) == 1
                    and isinstance(node.base.items[0], Sym)
                    and len(node.base.items[0].text) == 1
                ):
                    raise UnsupportedMathStructureError(
                        f"Multi-character \\{node.kind} over compound expression cannot be represented in MTEF"
                    )
            elif node.kind not in ("vec", "lvec", "lrvec", "overline", "underline", "hat", "arc", "tilde"):
                raise UnsupportedMathStructureError(f"Unsupported Accent kind={node.kind!r}")
            _walk(node.base, depth + 1)
            return

        if isinstance(node, ColorSpan):
            _walk(node.inner, depth + 1)
            return

        raise UnsupportedMathStructureError(f"Unsupported AST node: {type(node).__name__}")

    row = ensure_row(root)
    if not row.items:
        raise UnsupportedMathStructureError("Empty equation AST")
    _walk(row, 0)


def compile_ast(
    ast: MathNode,
    size_pt: float = 10.5,
    inline: bool = True,
    color: Optional[str | tuple[int, int, int]] = None,
) -> CompiledEquation:
    """Validate and compile a MathNode AST into MTEF v5 + OLE (Equation.DSMT4) + Vector WMF."""
    if not (2.0 <= size_pt <= 144.0):
        raise ValueError(f"Font size {size_pt} pt out of supported range [2, 144]")

    rgb = (0, 0, 0)
    if isinstance(color, str) and color:
        rgb = parse_color_spec(color, strict=True)
    elif isinstance(color, tuple):
        rgb = color

    row = ast if isinstance(ast, Row) else Row([ast])
    validate_ast_capabilities(row)

    sub_pct = 65.0 if size_pt <= 11.0 else 58.0
    sub2_pct = 50.0 if size_pt <= 11.0 else 42.0

    mtef = MTEFEncoder(full_pt=size_pt, sub_pct=sub_pct, sub2_pct=sub2_pct, inline=inline, default_rgb=rgb).encode(row)
    ole = build_mathtype_ole(mtef)
    scene = MathLayoutEngine(full_pt=size_pt, sub_pct=sub_pct, sub2_pct=sub2_pct, default_rgb=rgb).layout_scene(row)
    wmf = render_wmf(scene)
    return CompiledEquation(
        ast=row, mtef_bytes=mtef, ole_bytes=ole, wmf_bytes=wmf, scene=scene, size_pt=size_pt, inline=inline
    )


def compile_latex(
    latex: str,
    size_pt: float = 10.5,
    inline: bool = True,
    color: Optional[str | tuple[int, int, int]] = None,
    *,
    strict: bool = True,
) -> CompiledEquation:
    return compile_ast(parse_latex(latex, strict=strict), size_pt=size_pt, inline=inline, color=color)


def compile_mathml(
    mathml: Any,
    size_pt: float = 10.5,
    inline: bool = True,
    color: Optional[str | tuple[int, int, int]] = None,
) -> CompiledEquation:
    from .mathml_parser import parse_mathml

    return compile_ast(parse_mathml(mathml), size_pt=size_pt, inline=inline, color=color)


def compile_omml(
    omml: Any,
    size_pt: float = 10.5,
    inline: bool = True,
    color: Optional[str | tuple[int, int, int]] = None,
) -> CompiledEquation:
    from .mathml_parser import parse_omml

    return compile_ast(parse_omml(omml), size_pt=size_pt, inline=inline, color=color)


__all__ = [
    "CompiledEquation",
    "MathCompileError",
    "validate_ast_capabilities",
    "compile_ast",
    "compile_latex",
    "compile_mathml",
    "compile_omml",
]
