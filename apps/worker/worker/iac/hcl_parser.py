"""Position-preserving parser for the HCL2 native syntax (Terraform ``.tf`` and ``.tfvars`` files).

The IaC mapper needs information that generic HCL-to-dict converters throw away:

* exact block line ranges (``resource "aws_instance" "api_worker" {`` .. ``}``) for the UI, the
  intent guardrail and the patcher;
* the *raw source text* of every expression, so LLM snippets and patch previews quote the code
  exactly as written;
* line/column positions of every reference (``aws_nat_gateway.legacy_batch.id``) for the
  blast-radius graph;
* comments, with their positions.

``python-hcl2`` 8.x normalizes expressions and no longer emits ``__start_line__`` metadata, and the
Go ``hcl-patcher`` is an optional binary, so this module is the dependency-free implementation of
the same information. It implements the HCL native syntax specification: bodies, attributes,
blocks, quoted and heredoc templates (interpolations, directives, escapes, strip markers), tuple
and object constructors, ``for`` expressions, function calls (including ``provider::ns::fn``),
index / attribute / splat traversals (including legacy ``.0`` indexes), unary, binary and
conditional operators, and ``#``, ``//`` and ``/* */`` comments.
"""

from __future__ import annotations

import bisect
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

__all__ = [
    "BinaryOpExpr",
    "ConditionalExpr",
    "DirectivePart",
    "Expr",
    "ForExpr",
    "FunctionCallExpr",
    "GetAttrExpr",
    "HclAttribute",
    "HclBlock",
    "HclComment",
    "HclDocument",
    "HclSyntaxError",
    "IndexExpr",
    "InterpolationPart",
    "LiteralExpr",
    "ObjectExpr",
    "ObjectItem",
    "ParenExpr",
    "SplatExpr",
    "SplatStep",
    "TemplateExpr",
    "Traversal",
    "TupleExpr",
    "UnaryOpExpr",
    "VariableExpr",
    "find_traversals",
    "iter_block_attributes",
    "parse_hcl",
    "static_string",
    "static_value",
    "traversal_of",
    "walk_expr",
]

_MAX_DEPTH = 256  # nesting guard (expressions inside interpolations inside templates ...)


class HclSyntaxError(ValueError):
    """Raised for input that is not valid HCL native syntax."""

    def __init__(self, message: str, *, path: str, line: int, column: int) -> None:
        super().__init__(f"{path}:{line}:{column}: {message}")
        self.reason = message
        self.path = path
        self.line = line
        self.column = column


# --------------------------------------------------------------------------------------
# Expression AST
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class Expr:
    """Base class. ``start``/``end`` are character offsets into the document text."""

    start: int
    end: int


@dataclass(frozen=True, slots=True, eq=False)
class LiteralExpr(Expr):
    value: str | int | float | bool | None


@dataclass(frozen=True, slots=True, eq=False)
class InterpolationPart:
    expr: Expr
    source: str  # raw text of the interpolated expression, e.g. "each.key"


@dataclass(frozen=True, slots=True, eq=False)
class DirectivePart:
    keyword: str  # if | else | endif | for | endfor
    expr: Expr | None
    source: str


TemplatePart = str | InterpolationPart | DirectivePart


@dataclass(frozen=True, slots=True, eq=False)
class TemplateExpr(Expr):
    parts: tuple[TemplatePart, ...]
    heredoc: bool = False


@dataclass(frozen=True, slots=True, eq=False)
class TupleExpr(Expr):
    items: tuple[Expr, ...]


@dataclass(frozen=True, slots=True, eq=False)
class ObjectItem:
    key: Expr
    value: Expr
    key_name: str | None  # static key (bare identifier / literal string), None when computed
    line: int


@dataclass(frozen=True, slots=True, eq=False)
class ObjectExpr(Expr):
    items: tuple[ObjectItem, ...]

    def get(self, key: str) -> ObjectItem | None:
        """Last item with the given static key (HCL keeps the last duplicate)."""
        found: ObjectItem | None = None
        for item in self.items:
            if item.key_name == key:
                found = item
        return found


@dataclass(frozen=True, slots=True, eq=False)
class VariableExpr(Expr):
    name: str


@dataclass(frozen=True, slots=True, eq=False)
class GetAttrExpr(Expr):
    source: Expr
    name: str


@dataclass(frozen=True, slots=True, eq=False)
class IndexExpr(Expr):
    source: Expr
    key: Expr
    legacy: bool = False  # ``foo.0`` form


@dataclass(frozen=True, slots=True, eq=False)
class SplatStep:
    kind: str  # "attr" | "index"
    name: str | None = None
    key: Expr | None = None


@dataclass(frozen=True, slots=True, eq=False)
class SplatExpr(Expr):
    source: Expr
    steps: tuple[SplatStep, ...]
    full: bool  # ``[*]`` (full) vs ``.*`` (attribute-only)


@dataclass(frozen=True, slots=True, eq=False)
class FunctionCallExpr(Expr):
    name: str  # "merge" or "provider::aws::arn_parse"
    args: tuple[Expr, ...]
    expand_final: bool = False


@dataclass(frozen=True, slots=True, eq=False)
class ConditionalExpr(Expr):
    condition: Expr
    true_expr: Expr
    false_expr: Expr


@dataclass(frozen=True, slots=True, eq=False)
class BinaryOpExpr(Expr):
    op: str
    left: Expr
    right: Expr


@dataclass(frozen=True, slots=True, eq=False)
class UnaryOpExpr(Expr):
    op: str
    operand: Expr


@dataclass(frozen=True, slots=True, eq=False)
class ParenExpr(Expr):
    inner: Expr


@dataclass(frozen=True, slots=True, eq=False)
class ForExpr(Expr):
    key_var: str | None
    value_var: str
    collection: Expr
    key_expr: Expr | None  # object ``for`` only
    value_expr: Expr
    condition: Expr | None
    is_object: bool
    grouping: bool = False


# --------------------------------------------------------------------------------------
# Document model
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HclComment:
    text: str  # comment body without the markers, stripped
    line_start: int
    line_end: int
    start: int
    end: int
    style: str  # "#", "//" or "/*"


@dataclass(eq=False)
class HclAttribute:
    name: str
    expr: Expr
    raw: str  # raw source text of the expression
    line_start: int
    line_end: int
    column: int
    start: int  # offset of the attribute name
    end: int  # offset just after the expression
    path: str  # document path (repo-relative)
    parent: HclBlock | None = None


@dataclass(eq=False)
class HclBlock:
    type: str
    labels: tuple[str, ...]
    attributes: dict[str, HclAttribute]
    blocks: list[HclBlock]
    line_start: int
    line_end: int
    start: int
    end: int
    path: str
    parent: HclBlock | None = None

    def nested(self, block_type: str) -> list[HclBlock]:
        return [b for b in self.blocks if b.type == block_type]

    @property
    def nested_path(self) -> str:
        """Dotted path of nested block types from the top-level block (``root_block_device``)."""
        names: list[str] = []
        node: HclBlock | None = self
        while node is not None and node.parent is not None:
            names.append(node.type)
            node = node.parent
        return ".".join(reversed(names))

    @property
    def top(self) -> HclBlock:
        node = self
        while node.parent is not None:
            node = node.parent
        return node


@dataclass(eq=False)
class HclDocument:
    path: str  # repo-relative, forward slashes
    text: str
    attributes: dict[str, HclAttribute]  # top-level attributes (``.tfvars`` files)
    blocks: list[HclBlock]
    comments: list[HclComment]
    line_starts: list[int] = field(repr=False, default_factory=list)

    def line_col(self, offset: int) -> tuple[int, int]:
        return _line_col(self.line_starts, offset)

    def source(self, expr: Expr) -> str:
        return self.text[expr.start : expr.end]

    @property
    def lines(self) -> list[str]:
        return self.text.splitlines()

    def comments_between(self, line_start: int, line_end: int) -> list[HclComment]:
        return [c for c in self.comments if c.line_start >= line_start and c.line_end <= line_end]

    def leading_comments(self, block: HclBlock) -> list[HclComment]:
        """Contiguous comment lines directly above ``block`` (its doc comment)."""
        by_end = {c.line_end: c for c in self.comments if c.style != "/*" or c.line_start == c.line_end}
        result: list[HclComment] = []
        line = block.line_start - 1
        while line in by_end:
            comment = by_end[line]
            # only whole-line comments count (not trailing comments of the previous statement)
            line_text = self.text[self.line_starts[comment.line_start - 1] : comment.start]
            if line_text.strip():
                break
            result.append(comment)
            line = comment.line_start - 1
        return list(reversed(result))


def _line_col(line_starts: list[int], offset: int) -> tuple[int, int]:
    line = bisect.bisect_right(line_starts, offset)
    return line, offset - line_starts[line - 1] + 1


# --------------------------------------------------------------------------------------
# Lexer + recursive-descent parser
# --------------------------------------------------------------------------------------

_NL = "NL"
_IDENT = "IDENT"
_NUMBER = "NUMBER"
_TEMPLATE = "TEMPLATE"
_PUNCT = "PUNCT"
_EOF = "EOF"

_PUNCTS: tuple[str, ...] = (
    "...",
    "==",
    "!=",
    "<=",
    ">=",
    "&&",
    "||",
    "=>",
    "::",
    "{",
    "}",
    "[",
    "]",
    "(",
    ")",
    ",",
    ".",
    "=",
    ":",
    "?",
    "!",
    "+",
    "-",
    "*",
    "/",
    "%",
    "<",
    ">",
    "~",
)
_IDENT_RE = re.compile(r"[^\W\d][\w-]*")
_NUMBER_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_HEREDOC_OPEN_RE = re.compile(r"<<(-?)([^\W\d][\w-]*)[ \t]*\r?\n")
_BINARY_LEVELS: tuple[frozenset[str], ...] = (
    frozenset({"||"}),
    frozenset({"&&"}),
    frozenset({"==", "!="}),
    frozenset({"<", ">", "<=", ">="}),
    frozenset({"+", "-"}),
    frozenset({"*", "/", "%"}),
)
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    value: object
    start: int
    end: int


class _Parser:
    def __init__(
        self,
        text: str,
        path: str,
        line_starts: list[int],
        comments: list[HclComment],
        *,
        pos: int = 0,
        depth: int = 0,
    ) -> None:
        if depth > _MAX_DEPTH:
            line, col = _line_col(line_starts, pos)
            raise HclSyntaxError("expression nesting too deep", path=path, line=line, column=col)
        self.text = text
        self.path = path
        self.line_starts = line_starts
        self.comments = comments
        self.pos = pos
        self.depth = depth
        self._buf: list[_Token] = []

    # ---------------------------------------------------------------- errors / positions

    def error(self, message: str, offset: int) -> HclSyntaxError:
        line, col = _line_col(self.line_starts, min(offset, max(len(self.text) - 1, 0)))
        return HclSyntaxError(message, path=self.path, line=line, column=col)

    def line(self, offset: int) -> int:
        return _line_col(self.line_starts, offset)[0]

    # ---------------------------------------------------------------- lexing

    def _lex(self) -> _Token:
        text = self.text
        n = len(text)
        i = self.pos
        while i < n:
            c = text[i]
            if c in " \t\r﻿":
                i += 1
                continue
            if c == "#" or text.startswith("//", i):
                j = text.find("\n", i)
                j = n if j == -1 else j
                marker = "#" if c == "#" else "//"
                body = text[i + len(marker) : j].strip()
                line = self.line(i)
                self.comments.append(HclComment(body, line, line, i, j, marker))
                i = j
                continue
            if text.startswith("/*", i):
                j = text.find("*/", i + 2)
                if j == -1:
                    raise self.error("unterminated block comment", i)
                body = text[i + 2 : j].strip()
                self.comments.append(HclComment(body, self.line(i), self.line(j), i, j + 2, "/*"))
                i = j + 2
                continue
            break
        if i >= n:
            self.pos = n
            return _Token(_EOF, None, n, n)
        c = text[i]
        if c == "\n":
            self.pos = i + 1
            return _Token(_NL, "\n", i, i + 1)
        if c == '"':
            parts, end = self._scan_template(i + 1, quoted=True, limit=n)
            self.pos = end
            return _Token(_TEMPLATE, TemplateExpr(i, end, tuple(parts), False), i, end)
        if c == "<" and text.startswith("<<", i):
            match = _HEREDOC_OPEN_RE.match(text, i)
            if match is not None:
                token = self._lex_heredoc(i, match)
                self.pos = token.end
                return token
        number_match = _NUMBER_RE.match(text, i) if "0" <= c <= "9" else None
        if number_match is not None:
            raw = number_match.group(0)
            number: int | float = float(raw) if any(ch in raw for ch in ".eE") else int(raw)
            self.pos = number_match.end()
            return _Token(_NUMBER, number, i, number_match.end())
        match = _IDENT_RE.match(text, i)
        if match is not None:
            self.pos = match.end()
            return _Token(_IDENT, match.group(0), i, match.end())
        for punct in _PUNCTS:
            if text.startswith(punct, i):
                self.pos = i + len(punct)
                return _Token(_PUNCT, punct, i, i + len(punct))
        raise self.error(f"unexpected character {c!r}", i)

    def _lex_heredoc(self, start: int, match: re.Match[str]) -> _Token:
        text = self.text
        strip = match.group(1) == "-"
        delimiter = match.group(2)
        body_start = match.end()
        scan = body_start
        while True:
            newline = text.find("\n", scan)
            line_end = len(text) if newline == -1 else newline
            line = text[scan:line_end].rstrip("\r")
            if line.strip() == delimiter:
                close_start = scan
                close_end = scan + len(line.rstrip())
                break
            if newline == -1:
                raise self.error(f"unterminated heredoc (missing {delimiter!r})", start)
            scan = newline + 1
        parts = self._scan_template(body_start, quoted=False, limit=close_start)[0]
        if strip:
            parts = _dedent_parts(parts, text[body_start:close_start])
        expr = TemplateExpr(start, close_end, tuple(parts), True)
        return _Token(_TEMPLATE, expr, start, close_end)

    def _scan_template(self, pos: int, *, quoted: bool, limit: int) -> tuple[list[TemplatePart], int]:
        text = self.text
        parts: list[TemplatePart] = []
        buf: list[str] = []
        opening = pos - 1
        while True:
            if pos >= limit:
                if quoted:
                    raise self.error("unterminated string", opening)
                break
            c = text[pos]
            if quoted and c == '"':
                pos += 1
                break
            if quoted and c == "\n":
                raise self.error("unterminated string (quoted strings cannot span lines)", opening)
            if quoted and c == "\\":
                escape = text[pos + 1 : pos + 2]
                if escape in _ESCAPES:
                    buf.append(_ESCAPES[escape])
                    pos += 2
                    continue
                if escape in ("u", "U"):
                    width = 4 if escape == "u" else 8
                    digits = text[pos + 2 : pos + 2 + width]
                    if len(digits) == width and all(ch in "0123456789abcdefABCDEF" for ch in digits):
                        buf.append(chr(int(digits, 16)))
                        pos += 2 + width
                        continue
                raise self.error(f"invalid escape sequence \\{escape}", pos)
            if text.startswith("$${", pos):
                buf.append("${")
                pos += 3
                continue
            if text.startswith("%%{", pos):
                buf.append("%{")
                pos += 3
                continue
            if text.startswith("${", pos):
                if buf:
                    parts.append("".join(buf))
                    buf = []
                interpolation, pos = self._parse_interpolation(pos + 2)
                parts.append(interpolation)
                continue
            if text.startswith("%{", pos):
                if buf:
                    parts.append("".join(buf))
                    buf = []
                directive, pos = self._parse_directive(pos + 2)
                parts.append(directive)
                continue
            buf.append(c)
            pos += 1
        if buf:
            parts.append("".join(buf))
        return parts, pos

    def _sub(self, pos: int) -> _Parser:
        return _Parser(self.text, self.path, self.line_starts, self.comments, pos=pos, depth=self.depth + 1)

    def _parse_interpolation(self, pos: int) -> tuple[InterpolationPart, int]:
        sub = self._sub(pos)
        if sub.peek_punct("~"):
            sub.next()
        sub.skip_newlines()
        expr = sub.parse_expression()
        sub.skip_newlines()
        if sub.peek_punct("~"):
            sub.next()
        closing = sub.expect_punct("}")
        return InterpolationPart(expr, self.text[expr.start : expr.end]), closing.end

    def _parse_directive(self, pos: int) -> tuple[DirectivePart, int]:
        sub = self._sub(pos)
        if sub.peek_punct("~"):
            sub.next()
        keyword_token = sub.next()
        keyword = keyword_token.value if keyword_token.kind == _IDENT else None
        if keyword not in ("if", "else", "endif", "for", "endfor"):
            raise self.error("invalid template directive", keyword_token.start)
        expr: Expr | None = None
        if keyword == "if":
            expr = sub.parse_expression()
        elif keyword == "for":
            sub.expect_ident()
            if sub.peek_punct(","):
                sub.next()
                sub.expect_ident()
            in_token = sub.expect_ident()
            if in_token.value != "in":
                raise self.error("expected 'in' in template for directive", in_token.start)
            expr = sub.parse_expression()
        if sub.peek_punct("~"):
            sub.next()
        closing = sub.expect_punct("}")
        return DirectivePart(str(keyword), expr, self.text[pos - 2 : closing.end]), closing.end

    # ---------------------------------------------------------------- token helpers

    def peek(self, offset: int = 0) -> _Token:
        while len(self._buf) <= offset:
            self._buf.append(self._lex())
        return self._buf[offset]

    def next(self) -> _Token:
        if self._buf:
            return self._buf.pop(0)
        return self._lex()

    def peek_punct(self, value: str, offset: int = 0) -> bool:
        token = self.peek(offset)
        return token.kind == _PUNCT and token.value == value

    def peek_ident(self, value: str | None = None, offset: int = 0) -> bool:
        token = self.peek(offset)
        return token.kind == _IDENT and (value is None or token.value == value)

    def skip_newlines(self) -> None:
        while self.peek().kind == _NL:
            self.next()

    def expect_punct(self, value: str) -> _Token:
        token = self.next()
        if token.kind != _PUNCT or token.value != value:
            raise self.error(f"expected {value!r}, found {_describe(token)}", token.start)
        return token

    def expect_ident(self) -> _Token:
        token = self.next()
        if token.kind != _IDENT:
            raise self.error(f"expected identifier, found {_describe(token)}", token.start)
        return token

    # ---------------------------------------------------------------- bodies

    def parse_body(self, *, nested: bool, parent: HclBlock | None) -> tuple[dict[str, HclAttribute], list[HclBlock]]:
        attributes: dict[str, HclAttribute] = {}
        blocks: list[HclBlock] = []
        while True:
            token = self.peek()
            if token.kind == _NL:
                self.next()
                continue
            if token.kind == _EOF:
                if nested:
                    raise self.error("unclosed block (missing '}')", token.start)
                return attributes, blocks
            if nested and token.kind == _PUNCT and token.value == "}":
                return attributes, blocks
            if token.kind != _IDENT:
                raise self.error(f"expected attribute or block, found {_describe(token)}", token.start)
            name_token = self.next()
            if self.peek_punct("="):
                self.next()
                self.skip_newlines()
                expr = self.parse_expression()
                self._expect_statement_end(nested=nested)
                line_start = self.line(name_token.start)
                attribute = HclAttribute(
                    name=str(name_token.value),
                    expr=expr,
                    raw=self.text[expr.start : expr.end],
                    line_start=line_start,
                    line_end=self.line(max(expr.end - 1, expr.start)),
                    column=_line_col(self.line_starts, name_token.start)[1],
                    start=name_token.start,
                    end=expr.end,
                    path=self.path,
                    parent=parent,
                )
                if attribute.name in attributes:
                    raise self.error(f"attribute {attribute.name!r} redefined", name_token.start)
                attributes[attribute.name] = attribute
                continue
            blocks.append(self._parse_block(name_token, parent=parent, nested=nested))

    def _parse_block(self, type_token: _Token, *, parent: HclBlock | None, nested: bool) -> HclBlock:
        labels: list[str] = []
        while True:
            token = self.peek()
            if token.kind == _IDENT:
                labels.append(str(self.next().value))
                continue
            if token.kind == _TEMPLATE:
                self.next()
                label = static_string(token.value)  # type: ignore[arg-type]
                if label is None:
                    raise self.error("block labels must be literal strings", token.start)
                labels.append(label)
                continue
            break
        open_brace = self.expect_punct("{")
        block = HclBlock(
            type=str(type_token.value),
            labels=tuple(labels),
            attributes={},
            blocks=[],
            line_start=self.line(type_token.start),
            line_end=self.line(open_brace.start),
            start=type_token.start,
            end=open_brace.end,
            path=self.path,
            parent=parent,
        )
        attributes, blocks = self.parse_body(nested=True, parent=block)
        closing = self.expect_punct("}")
        block.attributes = attributes
        block.blocks = blocks
        block.line_end = self.line(closing.start)
        block.end = closing.end
        self._expect_statement_end(nested=nested)
        return block

    def _expect_statement_end(self, *, nested: bool) -> None:
        token = self.peek()
        if token.kind in (_NL, _EOF):
            return
        if nested and token.kind == _PUNCT and token.value == "}":
            return
        raise self.error(f"expected newline, found {_describe(token)}", token.start)

    # ---------------------------------------------------------------- expressions

    def parse_expression(self) -> Expr:
        condition = self._parse_binary(0)
        if self.peek_punct("?"):
            self.next()
            self.skip_newlines()
            true_expr = self.parse_expression()
            self.skip_newlines()
            self.expect_punct(":")
            self.skip_newlines()
            false_expr = self.parse_expression()
            return ConditionalExpr(condition.start, false_expr.end, condition, true_expr, false_expr)
        return condition

    def _parse_binary(self, level: int) -> Expr:
        if level == len(_BINARY_LEVELS):
            return self._parse_unary()
        left = self._parse_binary(level + 1)
        operators = _BINARY_LEVELS[level]
        while True:
            token = self.peek()
            if token.kind != _PUNCT or token.value not in operators:
                return left
            self.next()
            self.skip_newlines()
            right = self._parse_binary(level + 1)
            left = BinaryOpExpr(left.start, right.end, str(token.value), left, right)

    def _parse_unary(self) -> Expr:
        token = self.peek()
        if token.kind == _PUNCT and token.value in ("!", "-"):
            self.next()
            operand = self._parse_unary()
            return UnaryOpExpr(token.start, operand.end, str(token.value), operand)
        return self._parse_postfix(self._parse_primary())

    def _parse_primary(self) -> Expr:
        token = self.peek()
        if token.kind == _NUMBER:
            self.next()
            return LiteralExpr(token.start, token.end, token.value)  # type: ignore[arg-type]
        if token.kind == _TEMPLATE:
            self.next()
            return token.value  # type: ignore[return-value]
        if token.kind == _IDENT:
            name = str(token.value)
            if self.peek_punct("(", 1):
                return self._parse_call(name, token.start, consumed=1)
            if self.peek_punct("::", 1) and self.peek_ident(offset=2) and self.peek_punct("::", 3):
                namespace = self.peek(2)
                function = self.peek(4)
                if function.kind == _IDENT and self.peek_punct("(", 5):
                    full = f"{name}::{namespace.value}::{function.value}"
                    return self._parse_call(full, token.start, consumed=5)
            self.next()
            if name == "true":
                return LiteralExpr(token.start, token.end, True)
            if name == "false":
                return LiteralExpr(token.start, token.end, False)
            if name == "null":
                return LiteralExpr(token.start, token.end, None)
            return VariableExpr(token.start, token.end, name)
        if token.kind == _PUNCT and token.value == "(":
            self.next()
            self.skip_newlines()
            inner = self.parse_expression()
            self.skip_newlines()
            closing = self.expect_punct(")")
            return ParenExpr(token.start, closing.end, inner)
        if token.kind == _PUNCT and token.value == "[":
            return self._parse_tuple()
        if token.kind == _PUNCT and token.value == "{":
            return self._parse_object()
        raise self.error(f"expected expression, found {_describe(token)}", token.start)

    def _parse_call(self, name: str, start: int, *, consumed: int) -> Expr:
        for _ in range(consumed):
            self.next()
        self.expect_punct("(")
        args: list[Expr] = []
        expand_final = False
        self.skip_newlines()
        while not self.peek_punct(")"):
            args.append(self.parse_expression())
            self.skip_newlines()
            if self.peek_punct("..."):
                self.next()
                expand_final = True
                self.skip_newlines()
            if self.peek_punct(","):
                self.next()
                self.skip_newlines()
                continue
            if not self.peek_punct(")"):
                token = self.peek()
                raise self.error(f"expected ',' or ')' in call to {name}, found {_describe(token)}", token.start)
        closing = self.expect_punct(")")
        return FunctionCallExpr(start, closing.end, name, tuple(args), expand_final)

    def _is_for_intro(self) -> bool:
        return self.peek_ident("for") and self.peek(1).kind == _IDENT

    def _parse_tuple(self) -> Expr:
        opening = self.expect_punct("[")
        self.skip_newlines()
        if self._is_for_intro():
            return self._parse_for(opening.start, is_object=False)
        items: list[Expr] = []
        while not self.peek_punct("]"):
            items.append(self.parse_expression())
            self.skip_newlines()
            if self.peek_punct(","):
                self.next()
                self.skip_newlines()
                continue
            if not self.peek_punct("]"):
                token = self.peek()
                raise self.error(f"expected ',' or ']' in tuple, found {_describe(token)}", token.start)
        closing = self.expect_punct("]")
        return TupleExpr(opening.start, closing.end, tuple(items))

    def _parse_object(self) -> Expr:
        opening = self.expect_punct("{")
        self.skip_newlines()
        if self._is_for_intro():
            return self._parse_for(opening.start, is_object=True)
        items: list[ObjectItem] = []
        while True:
            self.skip_newlines()
            if self.peek_punct("}"):
                break
            key_token = self.peek()
            if key_token.kind == _IDENT and (self.peek_punct("=", 1) or self.peek_punct(":", 1)):
                self.next()
                key: Expr = LiteralExpr(key_token.start, key_token.end, str(key_token.value))
                key_name: str | None = str(key_token.value)
            else:
                key = self.parse_expression()
                key_name = _static_key(key)
            separator = self.next()
            if separator.kind != _PUNCT or separator.value not in ("=", ":"):
                raise self.error(f"expected '=' after object key, found {_describe(separator)}", separator.start)
            self.skip_newlines()
            value = self.parse_expression()
            items.append(ObjectItem(key, value, key_name, self.line(key_token.start)))
            token = self.peek()
            if token.kind == _PUNCT and token.value == ",":
                self.next()
                continue
            if token.kind == _NL:
                continue
            if token.kind == _PUNCT and token.value == "}":
                continue
            raise self.error(f"expected ',' or newline between object items, found {_describe(token)}", token.start)
        closing = self.expect_punct("}")
        return ObjectExpr(opening.start, closing.end, tuple(items))

    def _parse_for(self, start: int, *, is_object: bool) -> Expr:
        self.next()  # 'for'
        self.skip_newlines()
        first = str(self.expect_ident().value)
        key_var: str | None = None
        value_var = first
        if self.peek_punct(","):
            self.next()
            self.skip_newlines()
            key_var = first
            value_var = str(self.expect_ident().value)
        self.skip_newlines()
        in_token = self.expect_ident()
        if in_token.value != "in":
            raise self.error("expected 'in' in for expression", in_token.start)
        self.skip_newlines()
        collection = self.parse_expression()
        self.skip_newlines()
        self.expect_punct(":")
        self.skip_newlines()
        key_expr: Expr | None = None
        grouping = False
        if is_object:
            key_expr = self.parse_expression()
            self.skip_newlines()
            self.expect_punct("=>")
            self.skip_newlines()
        value_expr = self.parse_expression()
        self.skip_newlines()
        if is_object and self.peek_punct("..."):
            self.next()
            grouping = True
            self.skip_newlines()
        condition: Expr | None = None
        if self.peek_ident("if"):
            self.next()
            self.skip_newlines()
            condition = self.parse_expression()
            self.skip_newlines()
        closing = self.expect_punct("}" if is_object else "]")
        return ForExpr(
            start,
            closing.end,
            key_var,
            value_var,
            collection,
            key_expr,
            value_expr,
            condition,
            is_object,
            grouping,
        )

    def _parse_postfix(self, expr: Expr) -> Expr:
        while True:
            token = self.peek()
            if token.kind != _PUNCT:
                return expr
            if token.value == ".":
                following = self.peek(1)
                if following.kind == _IDENT:
                    self.next()
                    self.next()
                    expr = GetAttrExpr(expr.start, following.end, expr, str(following.value))
                    continue
                if following.kind == _NUMBER and isinstance(following.value, int):
                    self.next()
                    self.next()
                    key = LiteralExpr(following.start, following.end, following.value)
                    expr = IndexExpr(expr.start, following.end, expr, key, legacy=True)
                    continue
                if following.kind == _PUNCT and following.value == "*":
                    self.next()
                    star = self.next()
                    steps, end = self._parse_splat_steps(star.end, attr_only=True)
                    expr = SplatExpr(expr.start, end, expr, steps, full=False)
                    continue
                raise self.error(f"expected attribute name after '.', found {_describe(following)}", following.start)
            if token.value == "[":
                if self.peek_punct("*", 1) and self.peek_punct("]", 2):
                    self.next()
                    self.next()
                    closing = self.next()
                    steps, end = self._parse_splat_steps(closing.end, attr_only=False)
                    expr = SplatExpr(expr.start, end, expr, steps, full=True)
                    continue
                self.next()
                self.skip_newlines()
                key_expr = self.parse_expression()
                self.skip_newlines()
                closing = self.expect_punct("]")
                expr = IndexExpr(expr.start, closing.end, expr, key_expr)
                continue
            return expr

    def _parse_splat_steps(self, end: int, *, attr_only: bool) -> tuple[tuple[SplatStep, ...], int]:
        steps: list[SplatStep] = []
        while True:
            if self.peek_punct(".") and self.peek(1).kind == _IDENT:
                self.next()
                name = self.next()
                steps.append(SplatStep("attr", name=str(name.value)))
                end = name.end
                continue
            if not attr_only and self.peek_punct("[") and not (self.peek_punct("*", 1) and self.peek_punct("]", 2)):
                self.next()
                key = self.parse_expression()
                closing = self.expect_punct("]")
                steps.append(SplatStep("index", key=key))
                end = closing.end
                continue
            return tuple(steps), end


def _describe(token: _Token) -> str:
    if token.kind == _EOF:
        return "end of file"
    if token.kind == _NL:
        return "newline"
    if token.kind == _TEMPLATE:
        return "string"
    return repr(token.value)


def _static_key(expr: Expr) -> str | None:
    if isinstance(expr, LiteralExpr) and isinstance(expr.value, str | int | float) and not isinstance(
        expr.value, bool
    ):
        return str(expr.value)
    return static_string(expr)


def _dedent_parts(parts: list[TemplatePart], raw_body: str) -> list[TemplatePart]:
    """Apply ``<<-`` heredoc indentation stripping to the literal parts of a template."""
    indents = [len(line) - len(line.lstrip(" \t")) for line in raw_body.split("\n") if line.strip()]
    indent = min(indents) if indents else 0
    if indent == 0:
        return parts
    result: list[TemplatePart] = []
    at_line_start = True
    for part in parts:
        if not isinstance(part, str):
            result.append(part)
            at_line_start = False
            continue
        lines = part.split("\n")
        out: list[str] = []
        for index, line in enumerate(lines):
            if index > 0 or at_line_start:
                strip = 0
                while strip < indent and strip < len(line) and line[strip] in " \t":
                    strip += 1
                line = line[strip:]
            out.append(line)
        text = "\n".join(out)
        result.append(text)
        at_line_start = part.endswith("\n")
    return result


def parse_hcl(text: str, path: str = "<memory>") -> HclDocument:
    """Parse an HCL native-syntax document (``.tf`` or ``.tfvars``)."""
    line_starts = [0]
    for index, char in enumerate(text):
        if char == "\n":
            line_starts.append(index + 1)
    comments: list[HclComment] = []
    parser = _Parser(text, path, line_starts, comments)
    attributes, blocks = parser.parse_body(nested=False, parent=None)
    comments.sort(key=lambda c: c.start)
    return HclDocument(path, text, attributes, blocks, comments, line_starts)


# --------------------------------------------------------------------------------------
# Expression utilities
# --------------------------------------------------------------------------------------


def walk_expr(expr: Expr) -> Iterator[Expr]:
    """Pre-order walk over every sub-expression (template interpolations included)."""
    stack: list[Expr] = [expr]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(_children(node)))


def _children(node: Expr) -> list[Expr]:
    if isinstance(node, TemplateExpr):
        out: list[Expr] = []
        for part in node.parts:
            if isinstance(part, InterpolationPart):
                out.append(part.expr)
            elif isinstance(part, DirectivePart) and part.expr is not None:
                out.append(part.expr)
        return out
    if isinstance(node, TupleExpr):
        return list(node.items)
    if isinstance(node, ObjectExpr):
        children: list[Expr] = []
        for item in node.items:
            children.extend((item.key, item.value))
        return children
    if isinstance(node, GetAttrExpr):
        return [node.source]
    if isinstance(node, IndexExpr):
        return [node.source, node.key]
    if isinstance(node, SplatExpr):
        return [node.source, *[step.key for step in node.steps if step.key is not None]]
    if isinstance(node, FunctionCallExpr):
        return list(node.args)
    if isinstance(node, ConditionalExpr):
        return [node.condition, node.true_expr, node.false_expr]
    if isinstance(node, BinaryOpExpr):
        return [node.left, node.right]
    if isinstance(node, UnaryOpExpr):
        return [node.operand]
    if isinstance(node, ParenExpr):
        return [node.inner]
    if isinstance(node, ForExpr):
        return [
            node.collection,
            *([node.key_expr] if node.key_expr is not None else []),
            node.value_expr,
            *([node.condition] if node.condition is not None else []),
        ]
    return []


@dataclass(frozen=True, slots=True, eq=False)
class Traversal:
    """A scope traversal rooted at a variable: ``root.step1[step2]...``."""

    root: str
    steps: tuple[tuple[str, object], ...]  # ("attr", name) | ("index", Expr)
    expr: Expr

    def attr_names(self, limit: int | None = None) -> list[str | None]:
        names: list[str | None] = []
        for kind, value in self.steps[:limit]:
            names.append(str(value) if kind == "attr" else None)
        return names


def traversal_of(expr: Expr) -> Traversal | None:
    """Unwind a ``GetAttr``/``Index`` chain down to its root variable."""
    steps: list[tuple[str, object]] = []
    node: Expr = expr
    while True:
        if isinstance(node, GetAttrExpr):
            steps.append(("attr", node.name))
            node = node.source
        elif isinstance(node, IndexExpr):
            steps.append(("index", node.key))
            node = node.source
        elif isinstance(node, ParenExpr):
            node = node.inner
        elif isinstance(node, VariableExpr):
            return Traversal(node.name, tuple(reversed(steps)), expr)
        else:
            return None


def find_traversals(expr: Expr, *, bound: frozenset[str] = frozenset()) -> list[Traversal]:
    """Maximal scope traversals in ``expr`` (references), excluding ``for``-bound symbols."""
    found: list[Traversal] = []
    _collect_traversals(expr, bound, found)
    return found


def _collect_traversals(node: Expr, bound: frozenset[str], found: list[Traversal]) -> None:
    if isinstance(node, GetAttrExpr | IndexExpr | VariableExpr):
        traversal = traversal_of(node)
        if traversal is not None:
            if traversal.root not in bound:
                found.append(traversal)
            for kind, value in traversal.steps:
                if kind == "index" and isinstance(value, Expr):
                    _collect_traversals(value, bound, found)
            return
    if isinstance(node, SplatExpr):
        _collect_traversals(node.source, bound, found)
        for step in node.steps:
            if step.key is not None:
                _collect_traversals(step.key, bound, found)
        return
    if isinstance(node, ForExpr):
        _collect_traversals(node.collection, bound, found)
        inner = bound | {node.value_var} | ({node.key_var} if node.key_var else set())
        for child in (node.key_expr, node.value_expr, node.condition):
            if child is not None:
                _collect_traversals(child, frozenset(inner), found)
        return
    for child in _children(node):
        _collect_traversals(child, bound, found)


def static_string(expr: Expr) -> str | None:
    """The value of a template / literal string without interpolations, else ``None``."""
    if isinstance(expr, TemplateExpr) and all(isinstance(part, str) for part in expr.parts):
        return "".join(part for part in expr.parts if isinstance(part, str))
    if isinstance(expr, LiteralExpr) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ParenExpr):
        return static_string(expr.inner)
    return None


_NOT_STATIC = object()


def static_value(expr: Expr) -> tuple[bool, object]:
    """``(True, value)`` when ``expr`` is constant data (literals, strings, tuples, objects)."""
    value = _static(expr)
    if value is _NOT_STATIC:
        return False, None
    return True, value


def _static(expr: Expr) -> object:
    if isinstance(expr, LiteralExpr):
        return expr.value
    if isinstance(expr, ParenExpr):
        return _static(expr.inner)
    if isinstance(expr, UnaryOpExpr) and expr.op == "-":
        inner = _static(expr.operand)
        if isinstance(inner, int | float) and not isinstance(inner, bool):
            return -inner
        return _NOT_STATIC
    string = static_string(expr)
    if string is not None:
        return string
    if isinstance(expr, TupleExpr):
        items = [_static(item) for item in expr.items]
        return _NOT_STATIC if any(item is _NOT_STATIC for item in items) else items
    if isinstance(expr, ObjectExpr):
        result: dict[str, object] = {}
        for item in expr.items:
            if item.key_name is None:
                return _NOT_STATIC
            value = _static(item.value)
            if value is _NOT_STATIC:
                return _NOT_STATIC
            result[item.key_name] = value
        return result
    return _NOT_STATIC


def iter_block_attributes(block: HclBlock) -> Iterator[tuple[str, HclAttribute]]:
    """Every attribute of ``block`` and its nested blocks as ``(dotted_path, attribute)``."""
    for name, attribute in block.attributes.items():
        yield name, attribute
    for child in block.blocks:
        for path, attribute in iter_block_attributes(child):
            yield f"{child.type}.{path}", attribute
