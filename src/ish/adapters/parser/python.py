"""Implement the Python AST parser adapter.

Satisfy the ``Parser`` port defined in ``ish.application.ports.parser``.
"""

import ast
import re
import warnings
from collections.abc import Sequence
from itertools import islice
from pathlib import Path

from ish.adapters.parser._limits import Names
from ish.adapters.parser._lines import Lines
from ish.application.ports.parser import ParseError, PastBound
from ish.domain.chunk import Chunk

# How many words, signs, and line ends of one source ``ast`` reads. Its
# tree takes up to about 1 KB for each. Of 5,889 files of public trees and
# installed packages, the most is 199,156.
MAX_TOKENS = 1_000_000

_TOKEN = re.compile(r"\w+|[^\w\s]|\n")


def _has_more_tokens(source: str, most: int) -> bool:
    """Return True when *source* has more than *most* tokens."""
    if len(source) <= most:
        return False
    return next(islice(_TOKEN.finditer(source), most, None), None) is not None


class PythonParser:
    """Extract semantic chunks from Python source using the ``ast`` module."""

    language = "python"
    suffixes = frozenset({".py", ".pyi"})

    def parse(self, path: Path, source: str) -> Sequence[Chunk]:
        """Parse *source* and return chunks for every recognized definition.

        Raise ``ParseError`` when *source* cannot be parsed, and
        ``PastBound`` when it nests too deep or has more than
        ``MAX_TOKENS``. The caller decides how to report the failure.
        """
        if _has_more_tokens(source, MAX_TOKENS):
            raise PastBound(
                f"The source has more than {MAX_TOKENS:,} words, signs, and lines"
            )
        try:
            # A SyntaxWarning in the parsed file is for its author, not
            # for the person who indexes it.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                tree = ast.parse(source, filename=str(path))
        except SyntaxError as exc:
            raise ParseError(str(exc)) from exc
        except (RecursionError, MemoryError) as exc:
            # ``ast`` raises either for source that nests past its stack, and
            # says so. A MemoryError with no words is a shortage of memory.
            if isinstance(exc, MemoryError) and not exc.args:
                raise
            raise PastBound(f"Python cannot parse the source: {exc}") from exc
        lines = Lines(source)
        chunks: list[Chunk] = []
        self._visit_body(
            tree.body, path, lines, Names(), parent_name=None, chunks=chunks
        )
        return chunks

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _visit_body(
        self,
        body: list[ast.stmt],
        path: Path,
        lines: Lines,
        names: Names,
        *,
        parent_name: str | None,
        chunks: list[Chunk],
    ) -> None:
        """Walk a list of statements and collect chunks from definitions."""
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._handle_function(node, path, lines, names, parent_name, chunks)
            elif isinstance(node, ast.ClassDef):
                self._handle_class(node, path, lines, names, parent_name, chunks)

    def _handle_function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        path: Path,
        lines: Lines,
        names: Names,
        parent_name: str | None,
        chunks: list[Chunk],
    ) -> None:
        """Emit a chunk for a function or method definition."""
        is_async = isinstance(node, ast.AsyncFunctionDef)

        if parent_name is not None:
            kind = "async_method" if is_async else "method"
            symbol = names.join([parent_name, node.name], ".")
        else:
            kind = "async_function" if is_async else "function"
            symbol = node.name

        start = _start_line(node)
        chunks.append(
            Chunk(
                path=path,
                text=lines.text(start, node.end_lineno or node.lineno),
                kind=kind,
                language=self.language,
                symbol=symbol,
                start_line=start,
                end_line=node.end_lineno or node.lineno,
            )
        )

    def _handle_class(
        self,
        node: ast.ClassDef,
        path: Path,
        lines: Lines,
        names: Names,
        parent_name: str | None,
        chunks: list[Chunk],
    ) -> None:
        """Emit a chunk for a class, then recurse into its body for methods."""
        symbol = names.join([parent_name, node.name], ".") if parent_name else node.name

        start = _start_line(node)
        chunks.append(
            Chunk(
                path=path,
                text=lines.text(start, node.end_lineno or node.lineno),
                kind="class",
                language=self.language,
                symbol=symbol,
                start_line=start,
                end_line=node.end_lineno or node.lineno,
            )
        )

        # Recurse to pick up methods and nested classes.
        self._visit_body(
            node.body, path, lines, names, parent_name=symbol, chunks=chunks
        )


def _start_line(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> int:
    """Return the first source line of *node*, decorators included.

    ``node.lineno`` points at the ``def`` or ``class`` keyword, so a
    decorated definition starts at its first decorator instead.
    """
    if node.decorator_list:
        return min(node.lineno, node.decorator_list[0].lineno)
    return node.lineno
