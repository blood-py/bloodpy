"""Blood C-ABI shim generator (``_bloodpy_shim.blood``) for ``abi = 'c'``.

Conforms strictly to official ``anomalyco/blood`` v0.0.25 documentation:
  - ``@export("c_symbol")`` exports concrete non-generic functions without ``fails``
  - ``[u8]`` / ``mut [u8]`` / ``mut [i32]`` lower to ``(ptr, size_t)``; no slice returns
  - Caller-allocated ``mut out: [u8]`` for ``str`` returns (returns required length
    ``i64 >= 0``, or negative error code: ``-1`` failure, ``-2`` malformed UTF-8)
  - ``@export`` functions never declare ``fails`` and never rely on ``defer``
    across ``_longjmp`` traps; ``fails { ... }`` are caught with explicit
    ``try { ... } catch { ErrType { .. } => ... }``
  - ``needs { S }`` services are wired via ``provide { Layer } { ... }`` using
    explicit ``[tool.bloodpy.providers]`` mappings (``provide`` takes concrete
    layers, never bare service names)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from bloodpy.parser.extractor import ExportedFunction
from bloodpy.parser.types import (
    STR_ABI_INPUT_SLICE_TYPE,
    STR_ABI_RETURN_LEN_TYPE,
)

SHIM_FILENAME: Final[str] = "_bloodpy_shim.blood"
SHIM_SYMBOL_PREFIX: Final[str] = "bloodpy_fn"

# Error codes for caller-allocated `str` return functions (`i64 < 0`).
STR_ERROR_FAILURE: Final[int] = -1
STR_ERROR_MALFORMED_UTF8: Final[int] = -2

# Error codes for `mut status: [i32]` on non-string functions with `fails` / `str` input.
STATUS_OK: Final[int] = 0
STATUS_ERROR_FAILURE: Final[int] = 1
STATUS_ERROR_MALFORMED_UTF8: Final[int] = 2


class CodegenError(ValueError):
    """Raised when a valid Blood signature cannot be lowered to a C-ABI shim."""


@dataclass(frozen=True, slots=True)
class ShimOutput:
    """Generated Blood shim text and exact list of ``@export`` symbol names."""

    source: str
    exported_symbols: tuple[str, ...]


def c_symbol_name(module_name: str, export: ExportedFunction) -> str:
    """Return the deterministic C-ABI symbol name for an exported function."""
    return f"{SHIM_SYMBOL_PREFIX}_{module_name}_{export.python_name}"


def has_str_input(export: ExportedFunction) -> bool:
    """Return ``True`` if any parameter is a UTF-8 ``str`` decoded from ``[u8]``."""
    return any(param.type_spec.is_string for param in export.params)


def uses_status_slice(export: ExportedFunction) -> bool:
    """Return ``True`` when a non-string export takes ``mut status: [i32]``."""
    return (not export.return_type.is_string) and (
        export.has_errors or has_str_input(export)
    )


def _default_return_expr(export: ExportedFunction) -> str:
    spec = export.return_type
    if spec.is_string:
        return str(STR_ERROR_FAILURE)
    if spec.is_unit:
        return "()"
    if spec.blood_type == "bool":
        return "false"
    if spec.blood_type in ("f32", "f64"):
        return "0.0"
    return "0"


def _build_c_params(export: ExportedFunction) -> list[str]:
    params: list[str] = []
    for param in export.params:
        if param.type_spec.is_string:
            params.append(f"{param.name}_bytes: {STR_ABI_INPUT_SLICE_TYPE}")
        else:
            params.append(f"{param.name}: {param.type_spec.c_abi_type}")

    if export.return_type.is_string:
        params.append(f"mut bloodpy_out: {STR_ABI_INPUT_SLICE_TYPE}")
    elif uses_status_slice(export):
        params.append("mut bloodpy_status: [i32]")
    return params


def _build_error_return_lines(
    export: ExportedFunction,
    *,
    str_error_code: int,
    status_code: int,
    indent: str,
) -> list[str]:
    if export.return_type.is_string:
        return [f"{indent}{str_error_code}"]
    lines: list[str] = []
    if uses_status_slice(export):
        lines.append(
            f"{indent}bloodpy_rt.set_status(mut bloodpy_status, {status_code})"
        )
    lines.append(f"{indent}{_default_return_expr(export)}")
    return lines


def _resolve_provider_layers(
    export: ExportedFunction,
    providers: Mapping[str, str],
) -> tuple[str, ...]:
    layers: list[str] = []
    missing: list[str] = []
    for service_name in export.effects:
        layer = providers.get(service_name)
        if not layer:
            # Also allow matching the short unqualified name after the last dot.
            short = service_name.rsplit(".", 1)[-1]
            layer = providers.get(short)
        if not layer:
            missing.append(service_name)
        else:
            layers.append(layer)
    if missing:
        joined = ", ".join(missing)
        raise CodegenError(
            f"Exported function '{export.qualified_name}' declares `needs {{ {joined} }}`. "
            "Per docs/guide/ffi.md, `@export` functions cannot declare non-extern `needs`; "
            "map each service to a concrete layer under [tool.bloodpy.providers] in "
            "pyproject.toml (e.g. `Scale = \"fast_math.Scale.Double\"`)."
        )
    return tuple(layers)


def _build_function_body(
    export: ExportedFunction,
    *,
    providers: Mapping[str, str],
) -> str:
    lines: list[str] = []
    call_args: list[str] = []

    if uses_status_slice(export):
        lines.append(f"    bloodpy_rt.set_status(mut bloodpy_status, {STATUS_OK})")

    # Decode UTF-8 `[u8]` slice inputs safely via std.text.from_utf8_slice.
    for param in export.params:
        if param.type_spec.is_string:
            lines.append(
                f"    let {param.name}_val = try {{ bloodpy_rt.decode_utf8({param.name}_bytes)? }} catch {{"
            )
            lines.append("        std.Malformed { .. } => {")
            err_return = _build_error_return_lines(
                export,
                str_error_code=STR_ERROR_MALFORMED_UTF8,
                status_code=STATUS_ERROR_MALFORMED_UTF8,
                indent="            ",
            )
            if export.return_type.is_unit:
                lines.append(
                    f"            bloodpy_rt.set_status(mut bloodpy_status, {STATUS_ERROR_MALFORMED_UTF8})"
                )
                lines.append("            return")
            else:
                lines.extend(
                    f"            return {line.strip()}"
                    if line == err_return[-1]
                    else line
                    for line in err_return
                )
            lines.append("        }")
            lines.append("    }")
            call_args.append(f"{param.name}_val")
        else:
            call_args.append(param.name)

    call_expr = f"{export.qualified_name}({', '.join(call_args)})"

    if export.has_effects:
        layers = _resolve_provider_layers(export, providers)
        layer_list = ", ".join(layers)
        if export.has_errors:
            call_block = [
                f"        provide {{ {layer_list} }} {{ {call_expr}? }}",
            ]
        else:
            call_block = [
                f"    provide {{ {layer_list} }} {{ {call_expr} }}",
            ]
    else:
        if export.has_errors:
            call_block = [f"        {call_expr}?"]
        else:
            call_block = [f"    {call_expr}"]

    if export.has_errors:
        declared = ", ".join(export.errors)
        if export.return_type.is_string:
            lines.append(f"    // Handles declared fails: {declared}")
            lines.append("    let bloodpy_str = try {")
            lines.extend(call_block)
            lines.append("    } catch {")
            lines.append(f"        _bloodpy_err => {{ return {STR_ERROR_FAILURE} }}")
            lines.append("    }")
            lines.append("    bloodpy_rt.write_str_into(bloodpy_str, mut bloodpy_out)")
        elif export.return_type.is_unit:
            lines.append(f"    // Handles declared fails: {declared}")
            lines.append("    try {")
            lines.extend(call_block)
            lines.append("    } catch {")
            lines.append("        _bloodpy_err => {")
            lines.append(
                f"            bloodpy_rt.set_status(mut bloodpy_status, {STATUS_ERROR_FAILURE})"
            )
            lines.append("        }")
            lines.append("    }")
        else:
            lines.append(f"    // Handles declared fails: {declared}")
            lines.append("    try {")
            lines.extend(call_block)
            lines.append("    } catch {")
            lines.append("        _bloodpy_err => {")
            lines.append(
                f"            bloodpy_rt.set_status(mut bloodpy_status, {STATUS_ERROR_FAILURE})"
            )
            lines.append(f"            {_default_return_expr(export)}")
            lines.append("        }")
            lines.append("    }")
    elif export.return_type.is_string:
        if export.has_effects:
            layers = _resolve_provider_layers(export, providers)
            layer_list = ", ".join(layers)
            lines.append(
                f"    let bloodpy_str = provide {{ {layer_list} }} {{ {call_expr} }}"
            )
            lines.append("    bloodpy_rt.write_str_into(bloodpy_str, mut bloodpy_out)")
        else:
            lines.append(f"    let bloodpy_str = {call_expr}")
            lines.append("    bloodpy_rt.write_str_into(bloodpy_str, mut bloodpy_out)")
    else:
        lines.extend(call_block)

    return "\n".join(lines)


def generate_blood_shim(
    exports: Sequence[ExportedFunction],
    *,
    module_name: str,
    providers: Mapping[str, str] | None = None,
) -> ShimOutput:
    """Generate ``_bloodpy_shim.blood`` and return its exact exported symbol list."""
    provider_map = providers or {}
    header = "\n".join(
        [
            "namespace _bloodpy_shim",
            "",
            "// Auto-generated by bloodpy (abi = \"c\", Blood v0.0.25). Do not edit manually.",
            f"// Target module: {module_name}",
            "//",
            "// Protocol:",
            "//   - `@export(\"c_symbol\")` exports concrete non-generic functions without `fails`.",
            "//   - `str` inputs use `[u8]` -> `(ptr, size_t)` decoded via `std.text.from_utf8_slice`.",
            "//   - `str` outputs write into caller-allocated `mut bloodpy_out: [u8]` returning `i64`",
            "//     (required byte length >= 0, -1 failure, -2 malformed UTF-8).",
            "//   - Non-string exports with `fails` or `str` inputs report errors via `mut [i32]`.",
            "//   - Traps are checked on the Python side via `<rt_prefix>_last_trap_code()`.",
        ]
    )

    sections: list[str] = [header]
    exported_symbols: list[str] = []

    for export in exports:
        c_symbol = c_symbol_name(module_name, export)
        exported_symbols.append(c_symbol)
        c_params = ", ".join(_build_c_params(export))
        c_return = (
            STR_ABI_RETURN_LEN_TYPE
            if export.return_type.is_string
            else export.return_type.c_abi_type
        )
        body = _build_function_body(export, providers=provider_map)
        sections.append(
            f'@export("{c_symbol}")\n'
            f"pub fn {export.python_name}({c_params}) -> {c_return} {{\n"
            f"{body}\n"
            "}"
        )

    return ShimOutput(
        source="\n\n".join(sections) + "\n",
        exported_symbols=tuple(exported_symbols),
    )
