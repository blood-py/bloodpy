"""PEP 484 type stub (``__init__.pyi``) and PEP 561 ``py.typed`` generator."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from bloodpy.parser.extractor import ExportedFunction

PY_TYPED_FILENAME: Final[str] = "py.typed"
STUB_FILENAME: Final[str] = "__init__.pyi"


def format_python_docstring(doc: str, *, indent: str = "    ") -> list[str]:
    """Render a doc comment safely as an indented Python docstring block."""
    cleaned = doc.strip()
    if not cleaned:
        return []

    escaped = cleaned.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    lines = escaped.splitlines()
    if len(lines) == 1:
        return [f'{indent}"""{lines[0]}"""']

    block = [f'{indent}"""{lines[0]}']
    for line in lines[1:]:
        block.append(f"{indent}{line}" if line else "")
    block.append(f'{indent}"""')
    return block


def generate_pyi_stub(
    exports: Sequence[ExportedFunction],
    *,
    module_name: str,
) -> str:
    """Generate the contents of ``__init__.pyi`` for exported functions."""
    lines: list[str] = [
        f'"""Type stubs for the Blood-backed module ``{module_name}``.',
        "",
        "Generated automatically by bloodpy. Do not edit manually.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
    ]

    export_names = [repr(fn.python_name) for fn in exports]
    if export_names:
        lines.append(f"__all__: list[str] = [{', '.join(export_names)}]")
    else:
        lines.append("__all__: list[str] = []")
    lines.append("")

    for fn in exports:
        params = ", ".join(
            f"{param.name}: {param.type_spec.python_type}" for param in fn.params
        )
        ret = fn.return_type.python_type
        doc_lines = format_python_docstring(fn.doc, indent="    ")
        if doc_lines:
            lines.append(f"def {fn.python_name}({params}) -> {ret}:")
            lines.extend(doc_lines)
            lines.append("    ...")
        else:
            lines.append(f"def {fn.python_name}({params}) -> {ret}: ...")
        lines.append("")

    return "\n".join(lines)


def generate_py_typed_marker() -> str:
    """Return the contents of an empty PEP 561 ``py.typed`` marker file."""
    return ""
