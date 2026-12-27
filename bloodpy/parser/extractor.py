"""Extractor for ``// @pyexport`` function signatures in Blood source files.

Scans ``.blood`` sources for file-level ``namespace <pkg>`` declarations and
functions annotated with ``// @pyexport``, collecting preceding ``///`` doc
comments, parameter lists, return types, ``needs { ... }`` service effects,
and ``fails { ... }`` typed errors separately.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
import keyword
from pathlib import Path
import re
from typing import Final

from bloodpy.parser.types import ParseError, TypeSpec, resolve_type

NAMESPACE_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*namespace\s+([A-Za-z_][A-Za-z0-9_.]*)\s*;?\s*$"
)
PYEXPORT_MARKER_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*//\s*@pyexport(?:\(\s*name\s*=\s*\"([A-Za-z_][A-Za-z0-9_]*)\"\s*\))?\s*$"
)
DOC_COMMENT_RE: Final[re.Pattern[str]] = re.compile(r"^\s*///(?: ?(.*))?$")
LINE_COMMENT_RE: Final[re.Pattern[str]] = re.compile(r"^\s*//")
BLOOD_ATTRIBUTE_RE: Final[re.Pattern[str]] = re.compile(r"^\s*@[A-Za-z_]")

FN_HEADER_START_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*(?:(pub(?:\s*\([^)]*\))?)\s+)?"
    r"(?:(async)\s+)?"
    r"(?:(unsafe)\s+)?"
    r"fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*(.*)$"
)
PARAM_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:(mut)\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.+)$",
    re.DOTALL,
)

DEFAULT_EXCLUDED_FILES: Final[frozenset[str]] = frozenset({"_bloodpy_shim.blood"})


class ExportParseError(ParseError):
    """Raised when an exported Blood function declaration cannot be parsed."""


@dataclass(frozen=True, slots=True)
class FunctionParam:
    """Single parameter of an exported Blood function."""

    name: str
    blood_type: str
    type_spec: TypeSpec
    is_mut: bool = False


@dataclass(frozen=True, slots=True)
class ExportedFunction:
    """Parsed signature and metadata for one ``// @pyexport`` function."""

    name: str
    python_name: str
    params: tuple[FunctionParam, ...]
    return_blood_type: str
    return_type: TypeSpec
    effects: tuple[str, ...]
    errors: tuple[str, ...]
    doc: str
    source_file: Path
    line_number: int
    namespace: str = ""
    is_public: bool = True
    is_unsafe: bool = False

    @property
    def qualified_name(self) -> str:
        """Return dot-qualified Blood call name (``namespace.func`` or ``func``)."""
        if self.namespace:
            return f"{self.namespace}.{self.name}"
        return self.name

    @property
    def has_effects(self) -> bool:
        """Return ``True`` if the function declares one or more ``needs`` services."""
        return bool(self.effects)

    @property
    def has_errors(self) -> bool:
        """Return ``True`` if the function declares one or more ``fails`` error types."""
        return bool(self.errors)

    @property
    def can_fail_or_effect(self) -> bool:
        """Return ``True`` when the shim must guard ``needs`` or ``fails``."""
        return bool(self.effects or self.errors)

    @property
    def uses_output_buffer(self) -> bool:
        """Return ``True`` if the C-ABI wrapper writes return UTF-8 into ``mut out: [u8]``."""
        return self.return_type.is_string

    @property
    def signature_summary(self) -> str:
        """Return a concise human-readable Python signature string."""
        args = ", ".join(f"{p.name}: {p.type_spec.python_type}" for p in self.params)
        return f"{self.python_name}({args}) -> {self.return_type.python_type}"


def _strip_inline_comment(line: str) -> str:
    """Strip a trailing ``//`` comment outside double-quoted string literals."""
    in_string = False
    escaped = False
    idx = 0
    length = len(line)
    while idx < length:
        ch = line[idx]
        if escaped:
            escaped = False
            idx += 1
            continue
        if ch == "\\" and in_string:
            escaped = True
            idx += 1
            continue
        if ch == '"':
            in_string = not in_string
            idx += 1
            continue
        if ch == "/" and not in_string and idx + 1 < length and line[idx + 1] == "/":
            return line[:idx]
        idx += 1
    return line


def _find_matching_paren(text: str, open_index: int) -> int:
    """Return the index of the ``)`` matching ``text[open_index] == '('``."""
    depth = 0
    for idx in range(open_index, len(text)):
        ch = text[idx]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _split_top_level_commas(text: str) -> list[str]:
    """Split ``text`` by commas outside ``()``, ``<>``, ``[]``, and ``{}``."""
    parts: list[str] = []
    current: list[str] = []
    paren_depth = 0
    angle_depth = 0
    bracket_depth = 0
    brace_depth = 0

    for ch in text:
        if ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif ch == "<":
            angle_depth += 1
        elif ch == ">" and angle_depth > 0:
            angle_depth -= 1
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif ch == "{":
            brace_depth += 1
        elif ch == "}" and brace_depth > 0:
            brace_depth -= 1

        if (
            ch == ","
            and paren_depth == 0
            and angle_depth == 0
            and bracket_depth == 0
            and brace_depth == 0
        ):
            segment = "".join(current).strip()
            if segment:
                parts.append(segment)
            current.clear()
            continue
        current.append(ch)

    trailing = "".join(current).strip()
    if trailing:
        parts.append(trailing)
    return parts


def _validate_python_identifier(name: str, *, context: str, location: str) -> None:
    if not name.isidentifier() or keyword.iskeyword(name):
        raise ExportParseError(
            f"{location}: {context} {name!r} is not a valid non-keyword Python identifier."
        )


def _parse_params(
    params_text: str,
    *,
    location: str,
) -> tuple[FunctionParam, ...]:
    cleaned = params_text.strip()
    if not cleaned:
        return ()

    params: list[FunctionParam] = []
    seen_names: set[str] = set()
    for raw_param in _split_top_level_commas(cleaned):
        if raw_param in ("self", "&self", "&mut self", "mut self"):
            raise ExportParseError(
                f"{location}: Method receiver {raw_param!r} is not supported; "
                "export top-level functions in v0.1."
            )

        match = PARAM_RE.match(raw_param)
        if not match:
            raise ExportParseError(
                f"{location}: Could not parse parameter declaration {raw_param!r}."
            )

        is_mut = match.group(1) is not None
        param_name = match.group(2)
        raw_type = " ".join(match.group(3).split())

        _validate_python_identifier(
            param_name,
            context="parameter name",
            location=location,
        )
        if param_name in seen_names:
            raise ExportParseError(
                f"{location}: Duplicate parameter name {param_name!r}."
            )
        seen_names.add(param_name)

        try:
            type_spec = resolve_type(raw_type, allow_unit=False)
        except ParseError as exc:
            raise ExportParseError(
                f"{location}: Parameter {param_name!r} has invalid type: {exc}"
            ) from exc

        params.append(
            FunctionParam(
                name=param_name,
                blood_type=type_spec.blood_type,
                type_spec=type_spec,
                is_mut=is_mut,
            )
        )

    return tuple(params)


def _parse_effect_or_error_clause(
    clause_text: str,
    *,
    clause_name: str,
    location: str,
) -> tuple[str, ...]:
    """Parse the items inside a ``needs`` or ``fails`` clause."""
    cleaned = clause_text.strip()
    if not cleaned:
        raise ExportParseError(
            f"{location}: Empty '{clause_name}' clause in function signature."
        )

    if cleaned.startswith("{"):
        if not cleaned.endswith("}"):
            raise ExportParseError(
                f"{location}: Unclosed '{{' in '{clause_name}' clause {cleaned!r}."
            )
        inner = cleaned[1:-1].strip()
        if not inner:
            return ()
        return tuple(" ".join(item.split()) for item in _split_top_level_commas(inner))

    return tuple(" ".join(item.split()) for item in _split_top_level_commas(cleaned))


def _find_top_level_keyword(text: str, word: str) -> int:
    """Locate ``word`` as a standalone token outside ``()``, ``<>``, ``[]``, ``{}``."""
    pattern = re.compile(rf"\b{re.escape(word)}\b")
    paren_depth = 0
    angle_depth = 0
    bracket_depth = 0
    brace_depth = 0

    idx = 0
    length = len(text)
    while idx < length:
        ch = text[idx]
        if ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif ch == "<":
            angle_depth += 1
        elif ch == ">" and angle_depth > 0:
            angle_depth -= 1
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif ch == "{":
            brace_depth += 1
        elif ch == "}" and brace_depth > 0:
            brace_depth -= 1
        elif (
            paren_depth == 0
            and angle_depth == 0
            and bracket_depth == 0
            and brace_depth == 0
        ):
            match = pattern.match(text, idx)
            if match:
                return match.start()
        idx += 1
    return -1


def _parse_return_needs_and_fails(
    suffix: str,
    *,
    location: str,
) -> tuple[str, TypeSpec, tuple[str, ...], tuple[str, ...]]:
    """Parse optional ``-> ReturnType``, ``needs { ... }``, and ``fails { ... }``."""
    cleaned = suffix.strip()
    if not cleaned:
        unit_spec = resolve_type("()", allow_unit=True)
        return unit_spec.blood_type, unit_spec, (), ()

    where_pos = _find_top_level_keyword(cleaned, "where")
    if where_pos != -1:
        raise ExportParseError(
            f"{location}: Generic 'where' clauses are not supported on @pyexport functions."
        )

    positions: list[tuple[int, str]] = []
    for kw in ("needs", "fails"):
        pos = _find_top_level_keyword(cleaned, kw)
        if pos != -1:
            positions.append((pos, kw))
    positions.sort(key=lambda item: item[0])

    if positions:
        ret_section = cleaned[: positions[0][0]].strip()
    else:
        ret_section = cleaned

    if not ret_section:
        return_spec = resolve_type("()", allow_unit=True)
    elif ret_section.startswith("->"):
        raw_ret = " ".join(ret_section[2:].split())
        try:
            return_spec = resolve_type(raw_ret, allow_unit=True)
        except ParseError as exc:
            raise ExportParseError(
                f"{location}: Invalid return type: {exc}"
            ) from exc
    else:
        raise ExportParseError(
            f"{location}: Unexpected syntax {ret_section!r} after function parameter list."
        )

    effects: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    for idx, (pos, kw) in enumerate(positions):
        start = pos + len(kw)
        end = positions[idx + 1][0] if idx + 1 < len(positions) else len(cleaned)
        body = cleaned[start:end].strip()
        parsed = _parse_effect_or_error_clause(body, clause_name=kw, location=location)
        if kw == "needs":
            effects = parsed
        else:
            errors = parsed

    return return_spec.blood_type, return_spec, effects, errors


def _has_signature_terminator(header_text: str) -> tuple[int, str] | None:
    """Find the body-opening ``{`` or declaration ``;`` outside ``needs``/``fails``."""
    paren_depth = 0
    angle_depth = 0
    bracket_depth = 0
    brace_depth = 0
    in_clause_block = False

    first_paren = header_text.find("(")
    if first_paren == -1:
        return None
    close_paren = _find_matching_paren(header_text, first_paren)
    if close_paren == -1:
        return None

    idx = close_paren + 1
    length = len(header_text)
    while idx < length:
        ch = header_text[idx]
        if ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif ch == "<":
            angle_depth += 1
        elif ch == ">" and angle_depth > 0:
            angle_depth -= 1
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif (
            paren_depth == 0
            and angle_depth == 0
            and bracket_depth == 0
            and brace_depth == 0
        ):
            if ch == ";":
                return idx, ";"
            if ch == "{":
                preceding = header_text[close_paren + 1 : idx].rstrip()
                if re.search(r"\b(?:needs|fails)\s*$", preceding):
                    in_clause_block = True
                    brace_depth += 1
                    idx += 1
                    continue
                return idx, "{"
        elif ch == "{" and in_clause_block:
            brace_depth += 1
        elif ch == "}" and in_clause_block:
            brace_depth -= 1
            if brace_depth == 0:
                in_clause_block = False
        idx += 1
    return None


def _collect_signature_header(
    lines: list[str],
    start_index: int,
    *,
    location: str,
) -> tuple[str, int]:
    """Accumulate lines starting at ``fn`` until the body ``{`` (or ``;``)."""
    chunks: list[str] = []
    idx = start_index
    while idx < len(lines):
        stripped = _strip_inline_comment(lines[idx]).strip()
        if stripped:
            chunks.append(stripped)
        combined = " ".join(chunks)
        terminator = _has_signature_terminator(combined)
        if terminator is not None:
            term_pos, term_char = terminator
            if term_char == ";":
                raise ExportParseError(
                    f"{location}: @pyexport function must have a body (found ';')."
                )
            return combined[:term_pos].strip(), idx
        idx += 1

    raise ExportParseError(
        f"{location}: Unterminated function signature; expected '{{' before end of file."
    )


def _format_doc_comment(doc_lines: list[str]) -> str:
    """Join captured ``///`` comment lines while trimming outer blank lines."""
    start = 0
    end = len(doc_lines)
    while start < end and not doc_lines[start].strip():
        start += 1
    while end > start and not doc_lines[end - 1].strip():
        end -= 1
    return "\n".join(line.rstrip() for line in doc_lines[start:end])


def extract_exports_from_source(
    source: str,
    *,
    source_file: Path | str = "<memory>",
) -> list[ExportedFunction]:
    """Extract all ``// @pyexport`` function signatures from Blood source text."""
    file_path = Path(source_file)
    lines = source.splitlines()
    exports: list[ExportedFunction] = []

    current_namespace = ""
    pending_doc: list[str] = []
    pending_export = False
    pending_alias: str | None = None

    idx = 0
    while idx < len(lines):
        line = lines[idx]
        line_number = idx + 1
        location = f"{file_path}:{line_number}"

        ns_match = NAMESPACE_RE.match(line)
        if ns_match and not pending_export:
            current_namespace = ns_match.group(1)
            pending_doc.clear()
            idx += 1
            continue

        marker_match = PYEXPORT_MARKER_RE.match(line)
        if marker_match:
            if pending_export:
                raise ExportParseError(
                    f"{location}: Consecutive '// @pyexport' markers without a function."
                )
            pending_export = True
            pending_alias = marker_match.group(1)
            idx += 1
            continue

        doc_match = DOC_COMMENT_RE.match(line)
        if doc_match:
            pending_doc.append(doc_match.group(1) or "")
            idx += 1
            continue

        if not line.strip() or LINE_COMMENT_RE.match(line):
            idx += 1
            continue

        if BLOOD_ATTRIBUTE_RE.match(line):
            idx += 1
            continue

        if not pending_export:
            pending_doc.clear()
            idx += 1
            continue

        fn_match = FN_HEADER_START_RE.match(line)
        if not fn_match:
            raise ExportParseError(
                f"{location}: Expected a function declaration after '// @pyexport', "
                f"found {line.strip()!r}."
            )

        header, end_index = _collect_signature_header(lines, idx, location=location)
        header_match = FN_HEADER_START_RE.match(header)
        if not header_match:
            raise ExportParseError(
                f"{location}: Could not parse function header {header!r}."
            )

        is_public = header_match.group(1) is not None
        is_async = header_match.group(2) is not None
        is_unsafe = header_match.group(3) is not None
        fn_name = header_match.group(4)
        remainder = header_match.group(5).lstrip()

        if is_async:
            raise ExportParseError(
                f"{location}: Async function {fn_name!r} is not supported in v0.1 C ABI mode."
            )
        if remainder.startswith("<"):
            raise ExportParseError(
                f"{location}: Generic function {fn_name!r} cannot be exported directly "
                "over C ABI; export a concrete monomorphized wrapper instead."
            )
        if not remainder.startswith("("):
            raise ExportParseError(
                f"{location}: Expected '(' after function name {fn_name!r}."
            )

        close_paren = _find_matching_paren(remainder, 0)
        if close_paren == -1:
            raise ExportParseError(
                f"{location}: Unclosed parameter list in function {fn_name!r}."
            )

        params_text = remainder[1:close_paren]
        suffix = remainder[close_paren + 1 :]
        params = _parse_params(params_text, location=location)
        return_blood_type, return_type, effects, errors = _parse_return_needs_and_fails(
            suffix,
            location=location,
        )

        python_name = pending_alias if pending_alias is not None else fn_name
        _validate_python_identifier(
            python_name,
            context="exported function name",
            location=location,
        )

        exports.append(
            ExportedFunction(
                name=fn_name,
                python_name=python_name,
                params=params,
                return_blood_type=return_blood_type,
                return_type=return_type,
                effects=effects,
                errors=errors,
                doc=_format_doc_comment(pending_doc),
                source_file=file_path,
                line_number=line_number,
                namespace=current_namespace,
                is_public=is_public,
                is_unsafe=is_unsafe,
            )
        )

        pending_doc.clear()
        pending_export = False
        pending_alias = None
        idx = end_index + 1

    if pending_export:
        raise ExportParseError(
            f"{file_path}: Dangling '// @pyexport' marker at end of file."
        )

    return exports


def extract_exports_from_file(file_path: Path | str) -> list[ExportedFunction]:
    """Read a ``.blood`` file as UTF-8 and extract all ``// @pyexport`` functions."""
    path = Path(file_path).resolve()
    source = path.read_text(encoding="utf-8")
    return extract_exports_from_source(source, source_file=path)


def extract_exports_from_directory(
    source_dir: Path | str,
    *,
    recursive: bool = True,
    exclude_files: Collection[str] = DEFAULT_EXCLUDED_FILES,
) -> list[ExportedFunction]:
    """Scan ``source_dir`` for ``.blood`` files and collect unique exported functions."""
    root = Path(source_dir).resolve()
    if not root.is_dir():
        raise ExportParseError(f"Blood source directory does not exist: '{root}'.")

    pattern = "**/*.blood" if recursive else "*.blood"
    blood_files = sorted(
        path for path in root.glob(pattern) if path.is_file() and path.name not in exclude_files
    )

    all_exports: list[ExportedFunction] = []
    seen_python_names: dict[str, ExportedFunction] = {}

    for blood_file in blood_files:
        for fn in extract_exports_from_file(blood_file):
            previous = seen_python_names.get(fn.python_name)
            if previous is not None:
                raise ExportParseError(
                    f"Duplicate exported Python name {fn.python_name!r}: "
                    f"defined at {previous.source_file}:{previous.line_number} "
                    f"and {fn.source_file}:{fn.line_number}."
                )
            seen_python_names[fn.python_name] = fn
            all_exports.append(fn)

    return all_exports
