"""Strict Recursive-Descent LaTeX Math Parser to QuickMathPaste AST.

Fixes:
  - PAR-03: Distinguishes single-token TeX macro arguments (\\frac12 -> \\frac{1}{2}, x^23 -> x^{2}3)
            from free-standing multi-digit numbers.
  - PAR-04: Enforces control-word token boundaries on all stop tokens (\\rightarrow never matches \\right!).
  - PAR-05: Unified delimiter table covering \\lvert/\\rvert/\\lVert/\\rVert; rejects unknown delimiters in strict mode.
  - PAR-06: Threads strict grammar validation through recursive descent (rejects missing args, double scripts x^2^3,
            supports \\sum\\limits / \\nolimits on BigOp, recursively parses \\mathrm{\\alpha}, maps \\mathbb{R,Z,C,Q,N}
            or rejects unsupported \\mathbb letters, allows whitespace in \\color {red}x).
  - PAR-07: Fixes \\mp -> '∓', distinguishes \\phi ('ϕ') vs \\varphi ('φ'), \\epsilon ('ϵ') vs \\varepsilon ('ε'),
            and maps \\nsubseteq -> '⊈' (never conflated with '⊄' \\nsubset!).
  - PAR-08: O(N) single-visit bracket auto-upgrade (eliminates O(2^N) exponential re-scan on nested parens) + depth/length caps.
"""

from __future__ import annotations
from typing import Optional

from .ast_nodes import (
    Accent,
    BigOp,
    ColorSpan,
    Fence,
    FormulaTooLargeError,
    Frac,
    LatexSyntaxError,
    MathNode,
    Matrix,
    Root,
    Row,
    Script,
    Space,
    Sym,
    UnsupportedSymbolError,
    ensure_row,
)
from .symbols import DOUBLE_STRUCK_SUPPORTED, KNOWN_FUNCTIONS

MAX_LATEX_CHARS = 8192
MAX_PARSE_DEPTH = 64

LATEX_SYMBOLS: dict[str, str] = {
    # Lowercase Greek (preserving standard TeX straight vs var variants!)
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ",
    "epsilon": "ϵ", "varepsilon": "ε", "zeta": "ζ", "eta": "η",
    "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π",
    "varpi": "ϖ", "rho": "ρ", "varrho": "ρ", "sigma": "σ",
    "varsigma": "ς", "tau": "τ", "upsilon": "υ",
    "phi": "ϕ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω",
    # Uppercase Greek
    "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ",
    "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ", "Upsilon": "Υ",
    "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    # Operators & Relations
    "pm": "±", "mp": "∓", "times": "×", "div": "÷", "cdot": "·", "ast": "∗", "circ": "∘",
    "oplus": "⊕", "otimes": "⊗", "bullet": "•",
    "neq": "≠", "ne": "≠", "leq": "≤", "le": "≤", "leqslant": "≤",
    "geq": "≥", "ge": "≥", "geqslant": "≥", "approx": "≈", "equiv": "≡",
    "sim": "∽", "backsim": "∽", "cong": "≌", "propto": "∝", "ll": "≪", "gg": "≫",
    "in": "∈", "notin": "∉", "subset": "⊂", "supset": "⊃",
    "subseteq": "⊆", "supseteq": "⊇", "nsubset": "⊄", "nsubseteq": "⊈",
    "cup": "∪", "cap": "∩", "emptyset": "∅", "varnothing": "∅",
    "forall": "∀", "exists": "∃", "neg": "¬", "lnot": "¬",
    "partial": "∂", "nabla": "∇", "infty": "∞",
    "angle": "∠", "measuredangle": "∠", "triangle": "△", "bigtriangleup": "△",
    "square": "□", "Box": "□", "odot": "⊙", "parallelogram": "▱",
    "perp": "⊥", "parallel": "∥", "because": "∵", "therefore": "∴",
    "degree": "°", "prime": "′", "ell": "ℓ", "hbar": "ℏ",
    "to": "→", "rightarrow": "→", "leftarrow": "←", "leftrightarrow": "↔",
    "uparrow": "↑", "downarrow": "↓", "mapsto": "↦",
    "Rightarrow": "⇒", "Leftarrow": "⇐", "Leftrightarrow": "⇔", "iff": "⇔", "implies": "⇒",
    "dots": "…", "ldots": "…", "cdots": "⋯", "vdots": "⋮", "ddots": "⋱", "iddots": "⋰",
    "%": "%", "{": "{", "}": "}", "lbrace": "{", "rbrace": "}",
    "|": "‖", "Vert": "‖", "lVert": "‖", "rVert": "‖",
    "vert": "|", "lvert": "|", "rvert": "|",
    "mid": "∣", "divides": "∣",
    "langle": "⟨", "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉",
}

DELIMITER_COMMAND_MAP: dict[str, str] = {
    "{": "{", "lbrace": "{",
    "}": "}", "rbrace": "}",
    "vert": "|", "lvert": "|", "rvert": "|",
    "|": "‖", "Vert": "‖", "lVert": "‖", "rVert": "‖",
    "langle": "⟨", "rangle": "⟩",
    "lfloor": "⌊", "rfloor": "⌋",
    "lceil": "⌈", "rceil": "⌉",
    "backslash": "\\",
}
DELIMITER_CHARS = {"(", ")", "[", "]", "|", "/", "."}

BIG_OP_MACROS: dict[str, str] = {
    "sum": "∑",
    "prod": "∏",
    "int": "∫",
    "lim": "lim",
    "bigcup": "∪",
    "bigcap": "∩",
}

NAMED_COLORS: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "red": (204, 0, 0),
    "crimson": (204, 0, 0),
    "blue": (0, 85, 204),
    "green": (0, 136, 51),
    "darkgreen": (0, 110, 40),
    "orange": (220, 100, 0),
    "purple": (128, 0, 160),
    "magenta": (180, 0, 140),
    "cyan": (0, 130, 160),
    "brown": (130, 70, 20),
    "gray": (110, 110, 110),
    "grey": (110, 110, 110),
}


def parse_color_spec(spec: str, *, strict: bool = False) -> tuple[int, int, int]:
    s = spec.strip().lower()
    if s in NAMED_COLORS:
        return NAMED_COLORS[s]
    if s.startswith("#"):
        h = s[1:]
        try:
            if len(h) == 3:
                return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16))
            if len(h) == 6:
                return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
        except ValueError:
            pass
    if strict:
        raise LatexSyntaxError(f"Unsupported color specification: {spec!r}")
    return (204, 0, 0)


def _has_tall_content(row: Row) -> bool:
    for item in row.items:
        if isinstance(item, (Frac, Matrix, BigOp)):
            return True
        if isinstance(item, Root) and _has_tall_content(item.radicand):
            return True
        if isinstance(item, Script):
            if item.base and isinstance(item.base, (Frac, Matrix, Fence)):
                return True
        if isinstance(item, Fence):
            return True
    return False


def _auto_upgrade_fences(items: list[MathNode]) -> list[MathNode]:
    """O(N) single-pass upgrade of (...), [...], {...}, and mixed intervals around tall content."""
    if len(items) < 3:
        return items

    valid_pairs = {
        ("(", ")"), ("[", "]"), ("{", "}"),
        ("(", "]"), ("[", ")"),
    }
    opens = {"(", "[", "{"}
    closes = {")", "]", "}"}

    # Build AST bottom-up in O(N) using an explicit frame stack (zero recursion, zero re-scanning!)
    # Each frame is (open_sym_node_or_None, collected_items)
    frames: list[tuple[Optional[Sym], list[MathNode]]] = [(None, [])]

    for node in items:
        if isinstance(node, Sym) and node.text in opens:
            frames.append((node, []))
        elif isinstance(node, Sym) and node.text in closes and len(frames) > 1:
            open_sym = frames[-1][0]
            assert open_sym is not None
            if (open_sym.text, node.text) in valid_pairs:
                _, inner_items = frames.pop()
                inner_row = Row(inner_items)
                if _has_tall_content(inner_row):
                    frames[-1][1].append(Fence(inner_row, left=open_sym.text, right=node.text))
                else:
                    frames[-1][1].append(open_sym)
                    frames[-1][1].extend(inner_items)
                    frames[-1][1].append(node)
            else:
                frames[-1][1].append(node)
        else:
            frames[-1][1].append(node)

    # Flush any unmatched open brackets back into the parent list preserving exact token order
    while len(frames) > 1:
        unmatched_open, trailing_items = frames.pop()
        assert unmatched_open is not None
        frames[-1][1].append(unmatched_open)
        frames[-1][1].extend(trailing_items)

    return frames[0][1]


class _LatexStream:
    def __init__(self, src: str):
        self.s = src
        self.n = len(src)
        self.pos = 0

    def eof(self) -> bool:
        return self.pos >= self.n

    def peek(self) -> str:
        return self.s[self.pos] if self.pos < self.n else ""

    def skip_ws(self) -> None:
        while self.pos < self.n and self.s[self.pos] in " \t\r\n":
            self.pos += 1

    def startswith(self, prefix: str) -> bool:
        return self.s.startswith(prefix, self.pos)

    def peek_command(self) -> Optional[str]:
        """Non-destructively read the full control sequence name if positioned at '\\'."""
        if self.pos >= self.n or self.s[self.pos] != "\\":
            return None
        saved = self.pos
        cmd = self.read_command()
        self.pos = saved
        return cmd

    def read_command(self) -> str:
        # Assumes current char is '\'
        self.pos += 1
        if self.pos >= self.n:
            return ""
        ch = self.s[self.pos]
        if ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
            start = self.pos
            while self.pos < self.n and (("a" <= self.s[self.pos] <= "z") or ("A" <= self.s[self.pos] <= "Z")):
                self.pos += 1
            cmd = self.s[start : self.pos]
            if self.pos < self.n and self.s[self.pos] == "*" and cmd in ("align", "matrix"):
                self.pos += 1
                cmd += "*"
            return cmd
        self.pos += 1
        return ch

    def read_braced_raw(self, *, strict: bool = False, context: str = "macro") -> str:
        self.skip_ws()
        if self.peek() != "{":
            if strict:
                raise LatexSyntaxError(f"Expected '{{...}}' argument after {context}")
            if self.eof():
                return ""
            ch = self.s[self.pos]
            self.pos += 1
            return ch
        self.pos += 1
        depth = 1
        start = self.pos
        while self.pos < self.n and depth > 0:
            c = self.s[self.pos]
            if c == "\\" and self.pos + 1 < self.n:
                self.pos += 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    res = self.s[start : self.pos]
                    self.pos += 1
                    return res
            self.pos += 1
        if strict and depth != 0:
            raise LatexSyntaxError(f"Unclosed '{{' in {context}")
        return self.s[start : self.pos]


SUPPORTED_ENVIRONMENTS = {
    "cases", "matrix", "pmatrix", "bmatrix", "Bmatrix", "vmatrix", "Vmatrix",
    "aligned", "align", "align*", "array",
}

ACCENT_MACROS: dict[str, str] = {
    "vec": "vec",
    "overrightarrow": "vec",
    "overleftarrow": "lvec",
    "overleftrightarrow": "lrvec",
    "overline": "overline",
    "bar": "overline",
    "underline": "underline",
    "widehat": "hat",
    "hat": "hat",
    "arc": "arc",
    "wideparen": "arc",
    "overarc": "arc",
    "widetilde": "tilde",
    "tilde": "tilde",
    "dot": "dot",
    "ddot": "ddot",
}

SPACE_MACROS: dict[str, float] = {
    ",": 0.17,
    ":": 0.22,
    ";": 0.28,
    " ": 0.28,
    "quad": 1.0,
    "qquad": 2.0,
    "!": 0.0,
}

SUPPORTED_COMMANDS = (
    set(LATEX_SYMBOLS.keys())
    | set(BIG_OP_MACROS.keys())
    | KNOWN_FUNCTIONS
    | set(SPACE_MACROS.keys())
    | set(ACCENT_MACROS.keys())
    | set(DELIMITER_COMMAND_MAP.keys())
    | {
        "displaystyle", "textstyle", "scriptstyle", "limits", "nolimits", "relax",
        "frac", "dfrac", "tfrac", "cfrac", "over", "sqrt",
        "left", "right", "begin", "end",
        "overset", "frown", "smile",
        "text", "textrm", "textbf", "textit", "mbox", "mathrm", "operatorname",
        "mathbf", "boldsymbol", "bm", "mathbb",
        "color", "textcolor",
    }
)


def _validate_strict_latex(src: str) -> None:
    """Fast structural & macro pre-check for strict mode."""
    depth = 0
    left_count = 0
    begin_stack: list[str] = []

    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        if ch == "\\":
            i += 1
            if i >= n:
                raise LatexSyntaxError("Trailing backslash")
            c2 = src[i]
            if ("a" <= c2 <= "z") or ("A" <= c2 <= "Z"):
                st = i
                while i < n and (("a" <= src[i] <= "z") or ("A" <= src[i] <= "Z")):
                    i += 1
                if i < n and src[i] == "*" and src[st:i] in ("align", "matrix"):
                    i += 1
                cmd = src[st:i]
                if cmd not in SUPPORTED_COMMANDS:
                    raise LatexSyntaxError(f"Unsupported LaTeX command: \\{cmd}")
                if cmd == "left":
                    left_count += 1
                elif cmd == "right":
                    left_count -= 1
                    if left_count < 0:
                        raise LatexSyntaxError("Unmatched \\right")
                elif cmd in ("begin", "end"):
                    while i < n and src[i] in " \t\r\n":
                        i += 1
                    if i >= n or src[i] != "{":
                        raise LatexSyntaxError(f"Missing environment name after \\{cmd}")
                    end_b = src.find("}", i + 1)
                    if end_b == -1:
                        raise LatexSyntaxError(f"Unclosed brace in \\{cmd}")
                    env = src[i + 1 : end_b].strip()
                    i = end_b + 1
                    if cmd == "begin":
                        if env not in SUPPORTED_ENVIRONMENTS:
                            raise LatexSyntaxError(f"Unsupported environment: {env}")
                        begin_stack.append(env)
                    else:
                        if not begin_stack or begin_stack[-1] != env:
                            raise LatexSyntaxError(f"Mismatched \\end{{{env}}}")
                        begin_stack.pop()
                elif cmd in ("text", "textrm", "textbf", "textit", "mbox"):
                    while i < n and src[i] in " \t\r\n":
                        i += 1
                    if i >= n or src[i] != "{":
                        raise LatexSyntaxError(f"Missing '{{...}}' after \\{cmd}")
                    td = 1
                    i += 1
                    while i < n and td > 0:
                        if src[i] == "\\" and i + 1 < n:
                            i += 2
                            continue
                        if src[i] == "{":
                            td += 1
                        elif src[i] == "}":
                            td -= 1
                        i += 1
                    if td != 0:
                        raise LatexSyntaxError(f"Unclosed brace in \\{cmd}{{...}}")
                continue
            else:
                # Single non-letter control symbol like \, \; \{ \} \| \% \\
                if c2 not in ("\\", "{", "}", "|", "%", ",", ";", ":", " ", "!", "$", "&", "#", "_"):
                    raise LatexSyntaxError(f"Unsupported control symbol: \\{c2}")
                i += 1
                continue
        elif ch == "{":
            depth += 1
            if depth > MAX_PARSE_DEPTH:
                raise FormulaTooLargeError(f"Brace nesting exceeds maximum depth ({MAX_PARSE_DEPTH})")
        elif ch == "}":
            depth -= 1
            if depth < 0:
                raise LatexSyntaxError("Extra closing brace '}'")
        i += 1

    if depth != 0:
        raise LatexSyntaxError(f"Unclosed brace '{{' (depth={depth})")
    if left_count != 0:
        raise LatexSyntaxError("Unmatched \\left without \\right")
    if begin_stack:
        raise LatexSyntaxError(f"Unclosed \\begin{{{begin_stack[-1]}}}")


def _apply_role_recursively(node: MathNode, role: str) -> None:
    if isinstance(node, Sym):
        node.role = role
        node.func_start = False
    elif isinstance(node, Row):
        for it in node.items:
            _apply_role_recursively(it, role)
    elif isinstance(node, Script):
        if node.base:
            _apply_role_recursively(node.base, role)
        if node.sub:
            _apply_role_recursively(node.sub, role)
        if node.sup:
            _apply_role_recursively(node.sup, role)
    elif isinstance(node, Frac):
        _apply_role_recursively(node.num, role)
        _apply_role_recursively(node.den, role)
    elif isinstance(node, Root):
        _apply_role_recursively(node.radicand, role)
        if node.index:
            _apply_role_recursively(node.index, role)
    elif isinstance(node, Fence):
        _apply_role_recursively(node.inner, role)
    elif isinstance(node, Accent):
        _apply_role_recursively(node.base, role)
    elif isinstance(node, ColorSpan):
        _apply_role_recursively(node.inner, role)


def parse_latex(latex: str, *, strict: bool = True) -> Row:
    """Parse a LaTeX math expression string into a QuickMathPaste Row AST.

    Defaults to ``strict=True`` so malformed syntax and unsupported commands are consistently
    diagnosed across Clipboard, DOCX, Markdown, and CLI entrypoints.
    """
    if len(latex) > MAX_LATEX_CHARS:
        raise FormulaTooLargeError(f"LaTeX expression length ({len(latex)}) exceeds limit ({MAX_LATEX_CHARS})")

    cleaned = latex.strip()
    if cleaned.startswith("$$") and cleaned.endswith("$$") and len(cleaned) >= 4:
        cleaned = cleaned[2:-2].strip()
    elif cleaned.startswith("$") and cleaned.endswith("$") and len(cleaned) >= 2:
        cleaned = cleaned[1:-1].strip()
    elif cleaned.startswith(r"\[") and cleaned.endswith(r"\]") and len(cleaned) >= 4:
        cleaned = cleaned[2:-2].strip()
    elif cleaned.startswith(r"\(") and cleaned.endswith(r"\)") and len(cleaned) >= 4:
        cleaned = cleaned[2:-2].strip()

    if strict:
        if not cleaned:
            raise LatexSyntaxError("Empty formula")
        _validate_strict_latex(cleaned)

    st = _LatexStream(cleaned)
    row = _parse_row(st, stop_tokens=set(), strict=strict, depth=0)
    st.skip_ws()
    if strict and not st.eof():
        raise LatexSyntaxError(f"Unexpected trailing token at position {st.pos}: {st.s[st.pos:st.pos+16]!r}")
    return row


def _parse_row(st: _LatexStream, stop_tokens: set[str], *, strict: bool, depth: int) -> Row:
    if depth > MAX_PARSE_DEPTH:
        raise FormulaTooLargeError(f"Expression nesting exceeds limit ({MAX_PARSE_DEPTH})")

    items: list[MathNode] = []

    while not st.eof():
        st.skip_ws()
        if st.eof():
            break
        ch = st.peek()

        if ch == "}" and "}" in stop_tokens:
            st.pos += 1
            return Row(_auto_upgrade_fences(items))
        if ch == "}" and strict:
            raise LatexSyntaxError("Unexpected closing brace '}'")

        if ch == "]" and "]" in stop_tokens:
            st.pos += 1
            return Row(_auto_upgrade_fences(items))

        if ch == "&":
            if "&" in stop_tokens:
                break
            if strict:
                raise LatexSyntaxError("Alignment tab '&' used outside matrix/alignment environment")

        # Control-word boundary safe stop-token & infix checks (PAR-04 / PAR-06)
        if ch == "\\":
            cmd_peek = st.peek_command()
            if cmd_peek == "\\" and r"\\" in stop_tokens:
                break
            if cmd_peek == "right":
                if r"\right" in stop_tokens:
                    break
                if strict:
                    raise LatexSyntaxError("Unmatched \\right")
            if cmd_peek == "end":
                if r"\end" in stop_tokens:
                    break
                if strict:
                    raise LatexSyntaxError("Unmatched \\end")

            if cmd_peek == "over":
                st.read_command()
                den = _parse_row(st, stop_tokens, strict=strict, depth=depth + 1)
                num_row = Row(_auto_upgrade_fences(items))
                if strict and (not num_row.items or not den.items):
                    raise LatexSyntaxError("\\over requires non-empty numerator and denominator")
                return Row([Frac(num_row, den)])

            if cmd_peek == "color":
                st.read_command()
                cspec = st.read_braced_raw(strict=strict, context=r"\color")
                rgb = parse_color_spec(cspec, strict=strict)
                st.skip_ws()
                if st.peek() == "{":
                    st.pos += 1
                    colored_inner = _parse_row(st, {"}"}, strict=strict, depth=depth + 1)
                    if strict and not colored_inner.items:
                        raise LatexSyntaxError("Empty \\color group")
                    items.append(ColorSpan(colored_inner, rgb))
                    continue
                else:
                    rest = _parse_row(st, stop_tokens, strict=strict, depth=depth + 1)
                    if strict and not rest.items:
                        raise LatexSyntaxError("Empty \\color target")
                    items.append(ColorSpan(rest, rgb))
                    break

        if ch in ("^", "_") and strict:
            raise LatexSyntaxError(f"Missing base expression before '{ch}'")

        atom = _parse_atom(st, strict=strict, depth=depth)
        if atom is None:
            continue

        atom = _parse_scripts(st, atom, strict=strict, depth=depth)
        items.append(atom)

    if strict and "}" in stop_tokens:
        raise LatexSyntaxError("Unclosed '{' group")
    if strict and "]" in stop_tokens:
        raise LatexSyntaxError("Unclosed '[' optional argument")

    return Row(_auto_upgrade_fences(items))


def _parse_scripts(st: _LatexStream, base: MathNode, *, strict: bool, depth: int) -> MathNode:
    sub_row: Optional[Row] = None
    sup_row: Optional[Row] = None
    primes: list[MathNode] = []

    while True:
        st.skip_ws()
        # Handle \limits and \nolimits directly on BigOp before _ and ^ (PAR-06.3)
        if st.peek() == "\\":
            cmd_p = st.peek_command()
            if cmd_p in ("limits", "nolimits"):
                st.read_command()
                if isinstance(base, BigOp):
                    base.limits_mode = "underover" if cmd_p == "limits" else "subsup"
                    continue
                if strict:
                    raise LatexSyntaxError(f"\\{cmd_p} is only valid immediately after a large operator")
                continue

        ch = st.peek()
        if ch == "'":
            cnt = 0
            while st.peek() == "'":
                st.pos += 1
                cnt += 1
            primes.append(Sym("″" if cnt == 2 else ("′" * cnt)))
            continue
        if ch == "_":
            if sub_row is not None:
                if strict:
                    raise LatexSyntaxError("Double subscript '_' without braces (use x_{a_b})")
            st.pos += 1
            arg = _parse_tex_arg(st, strict=strict, depth=depth + 1, context="subscript '_'")
            sub_row = arg if sub_row is None else Row(sub_row.items + arg.items)
            continue
        if ch == "^":
            if sup_row is not None:
                if strict:
                    raise LatexSyntaxError("Double superscript '^' without braces (use x^{a^b})")
            st.pos += 1
            arg = _parse_tex_arg(st, strict=strict, depth=depth + 1, context="superscript '^'")
            # Convert 60^\circ / 90^\degree to direct degree symbol '°' when no other scripts exist
            if (
                len(arg.items) == 1
                and isinstance(arg.items[0], Sym)
                and arg.items[0].text in ("°", "∘")
                and not primes
                and sub_row is None
                and sup_row is None
            ):
                st.skip_ws()
                if st.peek() not in ("^", "_"):
                    return Row([base, Sym("°")])
            sup_row = arg if sup_row is None else Row(sup_row.items + arg.items)
            continue
        break

    if primes:
        sup_row = Row(primes + (sup_row.items if sup_row else []))

    if sub_row is None and sup_row is None:
        return base

    if isinstance(base, BigOp):
        if sub_row is not None:
            base.lower = sub_row
        if sup_row is not None:
            base.upper = sup_row
        return base

    return Script(base=base, sub=sub_row, sup=sup_row)


def _parse_tex_arg(st: _LatexStream, *, strict: bool, depth: int, context: str) -> Row:
    """Parse a single mandatory TeX argument: either ``{...}``, a control sequence, or ONE single token char (PAR-03)."""
    if depth > MAX_PARSE_DEPTH:
        raise FormulaTooLargeError(f"Argument nesting exceeds limit ({MAX_PARSE_DEPTH})")

    st.skip_ws()
    if st.eof():
        if strict:
            raise LatexSyntaxError(f"Missing argument for {context}")
        return Row([])

    ch = st.peek()
    if ch in ("}", "&"):
        if strict:
            raise LatexSyntaxError(f"Missing argument for {context} before '{ch}'")
        return Row([])

    if ch == "{":
        st.pos += 1
        grp = _parse_row(st, {"}"}, strict=strict, depth=depth + 1)
        if strict and not grp.items:
            raise LatexSyntaxError(f"Empty '{{}}' argument for {context}")
        return grp

    if ch == "\\":
        cmd_p = st.peek_command()
        if cmd_p in ("right", "end", "\\") and strict:
            raise LatexSyntaxError(f"Missing argument for {context} before \\{cmd_p}")
        atom = _parse_atom(st, strict=strict, depth=depth + 1)
        if atom is None:
            if strict:
                raise LatexSyntaxError(f"Invalid empty command as argument for {context}")
            return Row([])
        return ensure_row(atom)

    if ch in ("^", "_") and strict:
        raise LatexSyntaxError(f"Invalid unbraced '{ch}' as argument for {context}")

    # Single unbraced character token ONLY (so \frac12 -> 1 and 2; x^23 -> x^{2} 3!)
    st.pos += 1
    if ch.isdigit():
        return Row([Sym(ch, role="num")])
    if ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
        return Row([Sym(ch, role="var")])
    return Row([Sym(ch)])


def _read_delim_token(st: _LatexStream, *, strict: bool) -> str:
    st.skip_ws()
    if st.eof():
        if strict:
            raise LatexSyntaxError("Missing delimiter after \\left or \\right")
        return "."
    ch = st.peek()
    if ch == "\\":
        cmd = st.read_command()
        if cmd in DELIMITER_COMMAND_MAP:
            return DELIMITER_COMMAND_MAP[cmd]
        if strict:
            raise LatexSyntaxError(f"Unsupported delimiter command: \\{cmd}")
        return "."
    st.pos += 1
    if ch in DELIMITER_CHARS:
        return ch
    if ch in ("⟨", "⟩", "⌊", "⌋", "⌈", "⌉", "‖"):
        return ch
    if strict:
        raise LatexSyntaxError(f"Unsupported delimiter character: {ch!r}")
    return "."


def _parse_environment(st: _LatexStream, env_name: str, *, strict: bool, depth: int) -> MathNode:
    if strict and env_name not in SUPPORTED_ENVIRONMENTS:
        raise LatexSyntaxError(f"Unsupported environment: {env_name}")

    st.skip_ws()
    col_aligns: Optional[list[str]] = None
    if env_name == "array":
        if st.peek() == "{":
            spec = st.read_braced_raw(strict=strict, context=r"\begin{array}")
            amap = {"l": "left", "c": "center", "r": "right"}
            if strict:
                for c in spec:
                    if c not in ("l", "c", "r", "|", " "):
                        raise LatexSyntaxError(f"Unsupported array column specifier: {c!r}")
            col_aligns = [amap[c] for c in spec if c in amap]
        elif strict:
            raise LatexSyntaxError(r"Missing column alignment spec {lcr} in \begin{array}")

    rows: list[list[Row]] = []
    cur_row: list[Row] = []
    closed_env = False

    while not st.eof():
        cell = _parse_row(st, {"&", r"\\", r"\end"}, strict=strict, depth=depth + 1)
        cur_row.append(cell)
        st.skip_ws()
        if st.peek() == "&":
            st.pos += 1
            continue
        if st.peek_command() == "\\":
            st.read_command()
            st.skip_ws()
            if st.peek() == "[":
                st.pos += 1
                while not st.eof() and st.peek() != "]":
                    st.pos += 1
                if st.peek() == "]":
                    st.pos += 1
            rows.append(cur_row)
            cur_row = []
            continue
        if st.peek_command() == "end":
            st.read_command()
            end_name = st.read_braced_raw(strict=strict, context=r"\end").strip()
            if strict and end_name != env_name:
                raise LatexSyntaxError(f"Mismatched \\end{{{end_name}}} for \\begin{{{env_name}}}")
            closed_env = True
            break
        break

    if strict and not closed_env:
        raise LatexSyntaxError(f"Unclosed \\begin{{{env_name}}}")

    if cur_row and (any(c.items for c in cur_row) or not rows):
        rows.append(cur_row)

    if env_name == "cases":
        mat = Matrix(rows, halign="left")
        return Fence(Row([mat]), left="{", right=".")

    if env_name in ("aligned", "align", "align*"):
        ncols = max((len(r) for r in rows), default=1)
        aligns = ["right" if c % 2 == 0 else "left" for c in range(ncols)]
        return Matrix(rows, halign="left", col_aligns=aligns)

    halign_default = "center"
    if col_aligns and len(set(col_aligns)) == 1:
        halign_default = col_aligns[0]
    mat = Matrix(rows, halign=halign_default, col_aligns=col_aligns)
    wrap_map = {
        "pmatrix": ("(", ")"),
        "bmatrix": ("[", "]"),
        "Bmatrix": ("{", "}"),
        "vmatrix": ("|", "|"),
        "Vmatrix": ("‖", "‖"),
    }
    if env_name in wrap_map:
        L, R = wrap_map[env_name]
        return Fence(Row([mat]), left=L, right=R)
    return mat


def _parse_atom(st: _LatexStream, *, strict: bool, depth: int) -> Optional[MathNode]:
    st.skip_ws()
    if st.eof():
        return None
    ch = st.peek()

    if ch == "{":
        st.pos += 1
        return _parse_row(st, {"}"}, strict=strict, depth=depth + 1)

    if ch == "\\":
        cmd = st.read_command()
        if not cmd:
            if strict:
                raise LatexSyntaxError("Trailing backslash")
            return None

        if cmd in SPACE_MACROS:
            return Space(SPACE_MACROS[cmd])

        if cmd in ("displaystyle", "textstyle", "scriptstyle", "relax"):
            return None

        if cmd in ("limits", "nolimits"):
            if strict:
                raise LatexSyntaxError(f"\\{cmd} must immediately follow a large operator")
            return None

        if cmd in ("frac", "dfrac", "tfrac", "cfrac"):
            num = _parse_tex_arg(st, strict=strict, depth=depth + 1, context=f"\\{cmd} numerator")
            den = _parse_tex_arg(st, strict=strict, depth=depth + 1, context=f"\\{cmd} denominator")
            return Frac(num, den, small=(cmd == "tfrac"))

        if cmd == "sqrt":
            st.skip_ws()
            idx_row: Optional[Row] = None
            if st.peek() == "[":
                st.pos += 1
                idx_row = _parse_row(st, {"]"}, strict=strict, depth=depth + 1)
                if strict and not idx_row.items:
                    raise LatexSyntaxError("Empty root index [] in \\sqrt")
            rad = _parse_tex_arg(st, strict=strict, depth=depth + 1, context=r"\sqrt")
            return Root(rad, index=idx_row)

        if cmd == "left":
            l_delim = _read_delim_token(st, strict=strict)
            inner = _parse_row(st, {r"\right"}, strict=strict, depth=depth + 1)
            if st.peek_command() == "right":
                st.read_command()
                r_delim = _read_delim_token(st, strict=strict)
            elif strict:
                raise LatexSyntaxError("Missing \\right for \\left")
            else:
                r_delim = "."
            return Fence(inner, left=l_delim, right=r_delim)

        if cmd == "begin":
            env_name = st.read_braced_raw(strict=strict, context=r"\begin").strip()
            return _parse_environment(st, env_name, strict=strict, depth=depth + 1)

        if cmd in BIG_OP_MACROS:
            return BigOp(BIG_OP_MACROS[cmd])

        if cmd in ACCENT_MACROS:
            base = _parse_tex_arg(st, strict=strict, depth=depth + 1, context=f"\\{cmd}")
            return Accent(base, ACCENT_MACROS[cmd])

        if cmd == "overset":
            top_raw = st.read_braced_raw(strict=strict, context=r"\overset").strip()
            base = _parse_tex_arg(st, strict=strict, depth=depth + 1, context=r"\overset base")
            if top_raw in (r"\frown", r"\smile", "︵"):
                return Accent(base, "arc")
            if top_raw in (r"\rightarrow", r"\to", "→"):
                return Accent(base, "vec")
            if top_raw in (r"\leftarrow", "←"):
                return Accent(base, "lvec")
            if top_raw in (r"\leftrightarrow", "↔"):
                return Accent(base, "lrvec")
            if top_raw in (r"\hat", "^"):
                return Accent(base, "hat")
            return Script(base=base, sup=parse_latex(top_raw, strict=strict))

        if cmd in ("text", "textrm", "textbf", "textit", "mbox"):
            raw = st.read_braced_raw(strict=strict, context=f"\\{cmd}")
            if not raw:
                return Row([])
            role = "vec_bold" if cmd == "textbf" else "text"
            return Row([Sym(c, role=role) for c in raw])

        if cmd in ("mathrm", "operatorname"):
            inner = _parse_tex_arg(st, strict=strict, depth=depth + 1, context=f"\\{cmd}")
            # If inner is pure ASCII letters, group as single upright function name
            if inner.items and all(isinstance(x, Sym) and x.text.isascii() and x.text.isalpha() for x in inner.items):
                joined = "".join(x.text for x in inner.items if isinstance(x, Sym))
                return Sym(joined, role="func", func_start=(cmd == "operatorname" or joined in KNOWN_FUNCTIONS))
            _apply_role_recursively(inner, "func")
            return inner.items[0] if len(inner.items) == 1 else inner

        if cmd in ("mathbf", "boldsymbol", "bm"):
            inner = _parse_tex_arg(st, strict=strict, depth=depth + 1, context=f"\\{cmd}")
            _apply_role_recursively(inner, "vec_bold")
            return inner.items[0] if len(inner.items) == 1 else inner

        if cmd == "mathbb":
            inner = _parse_tex_arg(st, strict=strict, depth=depth + 1, context=r"\mathbb")
            bb_items: list[MathNode] = []
            for it in inner.items:
                if isinstance(it, Sym) and len(it.text) == 1 and it.text in DOUBLE_STRUCK_SUPPORTED:
                    bb_items.append(Sym(DOUBLE_STRUCK_SUPPORTED[it.text], role="bb"))
                else:
                    bad = it.text if isinstance(it, Sym) else repr(it)
                    raise UnsupportedSymbolError(
                        f"\\mathbb{{{bad}}} is not supported in MathType MT Extra (supported: R, Z, C, Q, N)"
                    )
            return bb_items[0] if len(bb_items) == 1 else Row(bb_items)

        if cmd == "textcolor":
            cspec = st.read_braced_raw(strict=strict, context=r"\textcolor")
            rgb = parse_color_spec(cspec, strict=strict)
            inner = _parse_tex_arg(st, strict=strict, depth=depth + 1, context=r"\textcolor body")
            return ColorSpan(inner, rgb)

        if cmd in ("lvert", "rvert"):
            return Sym("|", role="func")
        if cmd in ("lVert", "rVert"):
            return Sym("‖")

        if cmd in KNOWN_FUNCTIONS:
            return Sym(cmd, role="func", func_start=True)

        if cmd in LATEX_SYMBOLS:
            # Special case: \circ alone as binary composition vs ^\circ handled in _parse_scripts
            return Sym(LATEX_SYMBOLS[cmd])

        if strict:
            raise LatexSyntaxError(f"Unsupported LaTeX command: \\{cmd}")
        return Sym(cmd, role="func")

    # Contiguous multi-digit numbers in free-standing row context (e.g. 2026, 10.5)
    if "0" <= ch <= "9":
        start = st.pos
        while not st.eof() and (
            ("0" <= st.peek() <= "9")
            or (st.peek() == "." and st.pos + 1 < st.n and ("0" <= st.s[st.pos + 1] <= "9"))
        ):
            st.pos += 1
        num_str = st.s[start : st.pos]
        if len(num_str) == 1:
            return Sym(num_str, role="num")
        return Row([Sym(c, role="num") for c in num_str])

    # Bare multi-letter known function names like sin, cos, lim, Rt without backslash
    if ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
        for fn_name in ("arcsin", "arccos", "arctan", "sin", "cos", "tan", "cot", "log", "lg", "ln", "lim", "max", "min", "Rt"):
            if st.startswith(fn_name):
                end_p = st.pos + len(fn_name)
                if end_p >= st.n or not st.s[end_p].isalpha():
                    st.pos = end_p
                    return Sym(fn_name, role="func", func_start=True)
        st.pos += 1
        return Sym(ch, role="var")

    if st.startswith("//"):
        st.pos += 2
        return Sym("∥")

    st.pos += 1
    return Sym(ch)
