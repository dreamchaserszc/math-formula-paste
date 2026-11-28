"""Typed Mathematical AST & Diagnostic Exceptions for QuickMathPaste."""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional, Sequence


# ── Unified Diagnostic & Capability Exception Hierarchy ──────────────────────

class MathCompileError(ValueError):
    """Base error raised when an input expression cannot be faithfully compiled to MathType."""


class LatexSyntaxError(MathCompileError):
    """Raised when LaTeX syntax is malformed, missing arguments, or uses unknown macros."""


class UnsupportedMathStructureError(MathCompileError):
    """Raised when an AST/OMML/MathML construct cannot be faithfully represented in MTEF + WMF."""


class UnsupportedSymbolError(MathCompileError):
    """Raised when a character has no verified native glyph mapping in MTEF + WMF."""


class FormulaTooLargeError(MathCompileError):
    """Raised when formula size, nesting depth, matrix dimensions, or coordinate bounds exceed limits."""


# ── AST Nodes ────────────────────────────────────────────────────────────────

@dataclass
class MathNode:
    """Base class for all mathematical AST nodes."""


@dataclass
class Row(MathNode):
    """Horizontal sequence of math nodes (corresponds to MTEF LINE)."""
    items: list[MathNode] = field(default_factory=list)


@dataclass
class Sym(MathNode):
    """Single mathematical or text symbol/character."""
    text: str
    role: str = "auto"  # 'var', 'num', 'func', 'op', 'rel', 'open', 'close', 'punct', 'text', 'vec_bold', 'bb', 'auto'
    func_start: bool = False


@dataclass
class Space(MathNode):
    """Explicit horizontal space in em fractions (e.g. \\, \\; \\quad \\qquad)."""
    em: float = 0.167


@dataclass
class Frac(MathNode):
    """Fraction: normal bar, small bar, or diagonal slash."""
    num: Row
    den: Row
    slash: bool = False
    small: bool = False


@dataclass
class Root(MathNode):
    """Square root or nth root."""
    radicand: Row
    index: Optional[Row] = None


@dataclass
class Script(MathNode):
    """Attached subscript, superscript, or both on a base expression."""
    base: Optional[MathNode] = None
    sub: Optional[Row] = None
    sup: Optional[Row] = None


@dataclass
class Fence(MathNode):
    """Stretchy left/right delimiters around inner expression: (), [], {}, ||, intervals, etc."""
    inner: Row
    left: str = "("
    right: str = ")"


@dataclass
class Matrix(MathNode):
    """2D grid of Row cells (used for matrices, cases/systems, and aligned equations)."""
    rows: list[list[Row]]
    halign: str = "center"  # 'left', 'center', 'right'
    col_aligns: Optional[list[str]] = None


@dataclass
class BigOp(MathNode):
    """Large operator (sum, prod, int, lim, union, inter) with lower/upper limits."""
    op: str  # '∑', '∏', '∫', 'lim', '∪', '∩'
    lower: Optional[Row] = None
    upper: Optional[Row] = None
    limits_mode: str = "auto"  # 'auto', 'underover', or 'subsup'


@dataclass
class Accent(MathNode):
    """Wide accent or bar over/under an expression (vec, hat, arc, overline, underline, tilde, dot, ddot)."""
    base: Row
    kind: str  # 'vec', 'lvec', 'lrvec', 'overline', 'underline', 'hat', 'arc', 'tilde', 'dot', 'ddot', 'prime', 'dprime'


@dataclass
class ColorSpan(MathNode):
    """RGB color override for inner nodes (e.g. teacher-edition red answers)."""
    inner: Row
    rgb: tuple[int, int, int]  # (0..255, 0..255, 0..255)


def ensure_row(node: Optional[MathNode | Sequence[MathNode]]) -> Row:
    if node is None:
        return Row([])
    if isinstance(node, Row):
        return node
    if isinstance(node, list):
        return Row(node)
    if isinstance(node, tuple):
        return Row(list(node))
    return Row([node])
