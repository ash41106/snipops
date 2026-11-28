"""Comment-aware HCL lexer for the intent guardrail.

``python-hcl2`` discards comments, but developer comments are exactly the human context the
intent guardrail needs (SPEC §7.2). This small, defensive single-pass lexer understands the
parts of HCL native syntax that matter for finding comments correctly:

* quoted strings with ``\\`` escapes and ``${ … }`` / ``%{ … }`` template sequences (which may
  contain nested strings), so ``"http://x"`` or ``"#tag"`` are never mistaken for comments;
* heredocs (``<<EOF`` / ``<<-EOF``) whose bodies (e.g. shell ``user_data`` with ``#`` lines) are
  skipped entirely;
* ``#`` and ``//`` line comments and ``/* … */`` block comments;
* brace depth per line, so callers can locate block ends and tell top-level comments apart from
  comments that live inside a neighbouring block.

Malformed input never raises: an unterminated quoted string is closed at the end of its line and
an unterminated block comment or heredoc runs to the end of the file.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

CommentKind = Literal["hash", "slash", "block"]

_HEREDOC_RE = re.compile(r"<<(-?)([A-Za-z_][A-Za-z0-9_-]*)[ \t]*\r?\n")
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_HEADER_RE = re.compile(
    r'^\s*(resource|data|module|output|variable)\s+"([^"]*)"(?:\s+"([^"]*)")?\s*\{'
)
_DIFF_HEADER_PREFIXES = ("+++", "---", "diff ", "index ", "new file mode", "deleted file mode")


@dataclass(frozen=True, slots=True)
class CommentLine:
    line: int  # 1-based line number in the source text (0 when unknown)
    text: str  # comment text without markers, stripped


@dataclass(frozen=True, slots=True)
class HclComment:
    kind: CommentKind
    lines: tuple[CommentLine, ...]
    full_line: bool  # the comment is the first token on its line (not a trailing comment)
    depth: int  # brace depth at the comment's position

    @property
    def start_line(self) -> int:
        return self.lines[0].line if self.lines else 0

    @property
    def end_line(self) -> int:
        return self.lines[-1].line if self.lines else 0

    @property
    def text(self) -> str:
        return "\n".join(item.text for item in self.lines)


@dataclass(frozen=True, slots=True)
class HclLexResult:
    comments: tuple[HclComment, ...]
    line_depths: tuple[int, ...]  # brace depth at the start of each line (index 0 == line 1)
    opens: tuple[tuple[int, int], ...]  # (line, depth before the "{")
    closes: tuple[tuple[int, int], ...]  # (line, depth after the "}")

    @property
    def line_count(self) -> int:
        return len(self.line_depths)

    def depth_at_line(self, line: int) -> int:
        if not self.line_depths:
            return 0
        index = min(max(line, 1), len(self.line_depths)) - 1
        return self.line_depths[index]


class _Frame:
    """A lexer context frame: a quoted string or a template interpolation inside one."""

    __slots__ = ("braces", "kind")

    def __init__(self, kind: Literal["string", "interp"]) -> None:
        self.kind = kind
        self.braces = 0


class _Lexer:
    def __init__(self, text: str) -> None:
        self.text = text
        self.n = len(text)
        self.i = 0
        self.line = 1
        self.depth = 0
        self.line_has_code = False
        self.frames: list[_Frame] = []
        self.line_depths: list[int] = [0]
        self.comments: list[HclComment] = []
        self.opens: list[tuple[int, int]] = []
        self.closes: list[tuple[int, int]] = []

    def run(self) -> HclLexResult:
        while self.i < self.n:
            ch = self.text[self.i]
            if ch == "\n":
                self._newline()
                self.i += 1
            elif self.frames and self.frames[-1].kind == "string":
                self._string_char(ch)
            else:
                self._code_char(ch)
        return HclLexResult(
            comments=tuple(self.comments),
            line_depths=tuple(self.line_depths),
            opens=tuple(self.opens),
            closes=tuple(self.closes),
        )

    # -- helpers -------------------------------------------------------------------------

    def _newline(self) -> None:
        self.line += 1
        self.line_depths.append(self.depth)
        self.line_has_code = False
        if self.frames and self.frames[-1].kind == "string":
            # Quoted templates cannot span lines: recover from malformed input.
            self.frames.clear()

    def _string_char(self, ch: str) -> None:
        text, i = self.text, self.i
        if ch == "\\":
            # Skip the escaped character, but never swallow a newline (line accounting).
            self.i += 1 if i + 1 < self.n and text[i + 1] == "\n" else 2
        elif ch == '"':
            self.frames.pop()
            self.i += 1
        elif ch in "$%" and text.startswith(ch + ch + "{", i):
            self.i += 3  # escaped literal "${" / "%{"
        elif ch in "$%" and text.startswith(ch + "{", i):
            self.frames.append(_Frame("interp"))
            self.i += 2
        else:
            self.i += 1

    def _code_char(self, ch: str) -> None:
        text, i = self.text, self.i
        if ch == "#":
            self._line_comment("hash", i + 1)
            return
        if ch == "/" and text.startswith("//", i):
            self._line_comment("slash", i + 2)
            return
        if ch == "/" and text.startswith("/*", i):
            self._block_comment()
            return
        if ch == '"':
            self.frames.append(_Frame("string"))
            self.line_has_code = True
            self.i += 1
            return
        if ch == "<" and text.startswith("<<", i):
            match = _HEREDOC_RE.match(text, i)
            if match is not None:
                self._heredoc(match)
                return
        if ch == "{":
            top = self.frames[-1] if self.frames else None
            if top is not None:
                top.braces += 1
            else:
                self.opens.append((self.line, self.depth))
                self.depth += 1
            self.line_has_code = True
            self.i += 1
            return
        if ch == "}":
            top = self.frames[-1] if self.frames else None
            if top is not None:
                if top.braces == 0:
                    self.frames.pop()  # end of a template interpolation
                else:
                    top.braces -= 1
            else:
                self.depth = max(0, self.depth - 1)
                self.closes.append((self.line, self.depth))
            self.line_has_code = True
            self.i += 1
            return
        if not ch.isspace():
            self.line_has_code = True
        self.i += 1

    def _line_comment(self, kind: CommentKind, body_start: int) -> None:
        end = self.text.find("\n", body_start)
        if end == -1:
            end = self.n
        # Empty comment lines are kept so that a paragraph break ("#") does not split a block;
        # blank-only blocks are dropped by ``group_comment_blocks``.
        self.comments.append(
            HclComment(
                kind=kind,
                lines=(CommentLine(self.line, self.text[body_start:end].strip()),),
                full_line=not self.line_has_code,
                depth=self.depth,
            )
        )
        self.i = end  # the newline itself is handled by the main loop

    def _block_comment(self) -> None:
        start_line = self.line
        full_line = not self.line_has_code
        close = self.text.find("*/", self.i + 2)
        body_end = self.n if close == -1 else close
        resume = self.n if close == -1 else close + 2
        body = self.text[self.i + 2 : body_end]
        lines: list[CommentLine] = []
        for offset, raw in enumerate(body.split("\n")):
            cleaned = raw.strip()
            while cleaned.startswith("*"):
                cleaned = cleaned[1:].lstrip()
            if cleaned:
                lines.append(CommentLine(start_line + offset, cleaned))
        newlines = body.count("\n")
        for _ in range(newlines):
            self.line += 1
            self.line_depths.append(self.depth)
        if newlines:
            self.line_has_code = False
        if lines:
            self.comments.append(
                HclComment(kind="block", lines=tuple(lines), full_line=full_line, depth=self.depth)
            )
        self.i = resume

    def _heredoc(self, match: re.Match[str]) -> None:
        marker = match.group(2)
        self.line_has_code = True
        # The opener's trailing newline was consumed by the regex.
        self.line += 1
        self.line_depths.append(self.depth)
        pos = match.end()
        while pos < self.n:
            newline = self.text.find("\n", pos)
            line_end = self.n if newline == -1 else newline
            if self.text[pos:line_end].strip() == marker:
                self.i = line_end
                self.line_has_code = True
                return
            if newline == -1:
                break
            self.line += 1
            self.line_depths.append(self.depth)
            pos = newline + 1
        self.i = self.n


def lex_hcl(text: str) -> HclLexResult:
    """Lex ``text`` and return its comments, per-line brace depths and brace events."""
    return _Lexer(text).run()


def group_comment_blocks(comments: Iterable[HclComment]) -> list[HclComment]:
    """Merge runs of adjacent full-line ``#``/``//`` comments at the same depth into one block.

    Multi-line explanations ("# Cold standby for Diwali /\\n# Black-Friday failover") are then
    scanned as one text while every line keeps its own line number for precise citations.
    """
    grouped: list[HclComment] = []
    for comment in comments:
        previous = grouped[-1] if grouped else None
        if (
            previous is not None
            and previous.kind in ("hash", "slash")
            and comment.kind in ("hash", "slash")
            and previous.full_line
            and comment.full_line
            and previous.depth == comment.depth
            and comment.start_line == previous.end_line + 1
        ):
            grouped[-1] = replace(previous, lines=previous.lines + comment.lines)
        else:
            grouped.append(comment)
    return [
        replace(comment, lines=tuple(item for item in comment.lines if item.text))
        for comment in grouped
        if any(item.text for item in comment.lines)
    ]


def find_block_end(lex: HclLexResult, line_start: int) -> int | None:
    """Return the line that closes the block whose header is on ``line_start``."""
    base_depth = lex.depth_at_line(line_start)
    open_line: int | None = None
    for line, depth_before in lex.opens:
        if line >= line_start and depth_before == base_depth:
            open_line = line
            break
    if open_line is None:
        return None
    for line, depth_after in lex.closes:
        if line >= open_line and depth_after == base_depth:
            return line
    return None


def comments_in_window(
    lex: HclLexResult, *, line_start: int, line_end: int, lines_above: int = 15
) -> list[HclComment]:
    """Comments within ``lines_above`` lines above and inside the block ``line_start..line_end``.

    Comments above the block are kept only when they sit at the block's own nesting level or an
    outer one: a comment buried inside the *previous* resource's body describes that resource,
    not the target, and would otherwise cause false intent hits.
    """
    window_start = max(1, line_start - lines_above)
    base_depth = lex.depth_at_line(line_start)
    selected: list[HclComment] = []
    for comment in group_comment_blocks(lex.comments):
        kept = tuple(
            item
            for item in comment.lines
            if line_start <= item.line <= line_end
            or (window_start <= item.line < line_start and comment.depth <= base_depth)
        )
        if kept:
            selected.append(replace(comment, lines=kept))
    return selected


def split_address(address: str) -> list[str]:
    """Split a Terraform address on dots outside ``[...]`` index brackets and quotes."""
    parts: list[str] = []
    current: list[str] = []
    bracket = 0
    quoted = False
    for ch in address.strip():
        if ch == '"' and bracket:
            quoted = not quoted
        elif not quoted and ch == "[":
            bracket += 1
        elif not quoted and ch == "]":
            bracket = max(0, bracket - 1)
        if ch == "." and not bracket and not quoted:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return [part for part in parts if part]


def _strip_index(part: str) -> str:
    bracket = part.find("[")
    return part if bracket == -1 else part[:bracket]


def block_header_for_address(address: str) -> tuple[str, tuple[str, ...]] | None:
    """Map an address (``module.a.aws_instance.web[0]``) to its HCL block header labels."""
    parts = [_strip_index(part) for part in split_address(address)]
    index = 0
    while index + 2 < len(parts) and parts[index] == "module":
        index += 2
    rest = parts[index:]
    if not rest:
        return None
    if rest[0] == "module" and len(rest) == 2:
        return "module", (rest[1],)
    if rest[0] == "data" and len(rest) >= 3:
        return "data", (rest[1], rest[2])
    if rest[0] in ("output", "variable") and len(rest) >= 2:
        return rest[0], (rest[1],)
    if len(rest) >= 2:
        return "resource", (rest[0], rest[1])
    return None


def locate_block(text: str, lex: HclLexResult, address: str) -> tuple[int, int] | None:
    """Find ``(line_start, line_end)`` of the block declaring ``address`` in ``text``."""
    header = block_header_for_address(address)
    if header is None:
        return None
    block_type, labels = header
    for number, raw_line in enumerate(text.splitlines(), start=1):
        match = _HEADER_RE.match(raw_line)
        if match is None or match.group(1) != block_type:
            continue
        found = tuple(label for label in (match.group(2), match.group(3)) if label is not None)
        if found[: len(labels)] == labels and len(found) == len(labels):
            end = find_block_end(lex, number)
            return number, end if end is not None else number
    return None


def added_lines_from_patch(patch: str) -> list[tuple[int | None, str]]:
    """Return ``(new_file_line, content)`` for every added line of a unified diff.

    Text that is not a unified diff (no ``@@`` hunk header) is treated as fully added content
    with unknown line numbers.
    """
    added: list[tuple[int | None, str]] = []
    new_line: int | None = None
    saw_hunk = False
    raw_lines = patch.splitlines()
    for raw in raw_lines:
        hunk = _HUNK_RE.match(raw)
        if hunk is not None:
            new_line = int(hunk.group(1))
            saw_hunk = True
            continue
        if not saw_hunk:
            continue
        if raw.startswith("\\"):
            continue  # "\ No newline at end of file"
        if raw.startswith("+"):
            added.append((new_line, raw[1:]))
            if new_line is not None:
                new_line += 1
        elif raw.startswith("-"):
            continue
        elif new_line is not None:
            new_line += 1
    if not saw_hunk:
        return [
            (None, raw)
            for raw in raw_lines
            if raw.strip() and not raw.startswith(_DIFF_HEADER_PREFIXES)
        ]
    return added


def comments_from_patch(patch: str) -> list[HclComment]:
    """Comments introduced by the added lines of a commit patch (line numbers of the new file)."""
    added = added_lines_from_patch(patch)
    if not added:
        return []
    lex = lex_hcl("\n".join(content for _, content in added))
    results: list[HclComment] = []
    for comment in group_comment_blocks(lex.comments):
        remapped = tuple(
            CommentLine(_mapped_line(added, item.line), item.text) for item in comment.lines
        )
        results.append(replace(comment, lines=remapped))
    return results


def _mapped_line(added: Sequence[tuple[int | None, str]], lexed_line: int) -> int:
    if 1 <= lexed_line <= len(added):
        return added[lexed_line - 1][0] or 0
    return 0
