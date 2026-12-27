"""Python ``ctypes`` wrapper generator (``__init__.py``) for ``abi = 'c'``.

Matches Blood v0.0.25 ``cdylib`` conventions (``docs/guide/ffi.md``):
  - Calls ``<rt_prefix>_last_trap_code()`` immediately after every exported
    function call on the same thread (reading ``<rt_prefix>_last_trap_msg()``
    when available and raising ``RuntimeError`` on non-zero trap code).
  - Passes ``str`` inputs as ``(c_char_p, c_size_t)`` matching ``[u8]``.
  - Reads ``str`` outputs from a caller-allocated ``ctypes.create_string_buffer``
    matching ``mut out: [u8]``, resizing and retrying when required length exceeds
    the initial buffer.
  - Passes a 1-element ``(ctypes.c_int32 * 1)(0)`` slice for ``mut status: [i32]``
    on non-string functions with ``fails`` or ``str`` inputs.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from bloodpy.codegen.c_abi.blood_shim import (
    STATUS_ERROR_FAILURE,
    STATUS_ERROR_MALFORMED_UTF8,
    STR_ERROR_FAILURE,
    STR_ERROR_MALFORMED_UTF8,
    c_symbol_name,
    uses_status_slice,
)
from bloodpy.codegen.stub_gen import format_python_docstring
from bloodpy.parser.extractor import ExportedFunction
from bloodpy.parser.types import (
    CTYPES_MUT_BYTES_PTR_TYPE,
    CTYPES_STATUS_SLICE_PTR_TYPE,
    CTYPES_STR_LEN_TYPE,
)

PYTHON_INIT_FILENAME: Final[str] = "__init__.py"
INITIAL_STR_BUFFER_SIZE: Final[int] = 256
MAX_STR_BUFFER_RETRIES: Final[int] = 3


def default_shared_lib_filename(module_name: str, lib_ext: str) -> str:
    """Compute the platform-conventional native shared library filename."""
    suffix = lib_ext if lib_ext.startswith(".") else f".{lib_ext}"
    if suffix == ".dll":
        return f"{module_name}{suffix}"
    return f"lib{module_name}{suffix}"


def _build_binding_setup_lines(
    exports: Sequence[ExportedFunction],
    *,
    module_name: str,
) -> list[str]:
    lines: list[str] = []

    for fn in exports:
        symbol = c_symbol_name(module_name, fn)
        binding_var = f"_FN_{fn.python_name}"
        argtypes: list[str] = []
        for param in fn.params:
            argtypes.extend(param.type_spec.ctypes_param_types)
        if fn.return_type.is_string:
            argtypes.extend([CTYPES_MUT_BYTES_PTR_TYPE, CTYPES_STR_LEN_TYPE])
        elif uses_status_slice(fn):
            argtypes.extend([CTYPES_STATUS_SLICE_PTR_TYPE, CTYPES_STR_LEN_TYPE])

        lines.append(f"{binding_var} = _LIB.{symbol}")
        lines.append(f"{binding_var}.argtypes = [{', '.join(argtypes)}]")
        lines.append(f"{binding_var}.restype = {fn.return_type.ctypes_restype}")
        lines.append("")

    return lines


def _build_trap_check_lines(fn_name: str, *, indent: str = "    ") -> list[str]:
    return [
        f"{indent}_check_trap({fn_name!r})",
    ]


def _build_wrapper_function(fn: ExportedFunction) -> list[str]:
    sig_params = ", ".join(
        f"{param.name}: {param.type_spec.python_type}" for param in fn.params
    )
    ret_type = fn.return_type.python_type
    binding_var = f"_FN_{fn.python_name}"

    lines: list[str] = [f"def {fn.python_name}({sig_params}) -> {ret_type}:"]
    lines.extend(format_python_docstring(fn.doc, indent="    "))

    call_args: list[str] = []
    for param in fn.params:
        if param.type_spec.is_string:
            enc_var = f"__bloodpy_enc_{param.name}"
            lines.append(f"    {enc_var} = {param.name}.encode('utf-8')")
            call_args.append(enc_var)
            call_args.append(f"len({enc_var})")
        else:
            call_args.append(param.name)

    if fn.return_type.is_string:
        base_args = ", ".join(call_args)
        comma = ", " if base_args else ""
        lines.append(f"    __bloodpy_buf_size = {INITIAL_STR_BUFFER_SIZE}")
        lines.append(f"    for _ in range({MAX_STR_BUFFER_RETRIES}):")
        lines.append(
            "        __bloodpy_buf = ctypes.create_string_buffer(__bloodpy_buf_size)"
        )
        lines.append(
            f"        __bloodpy_needed = {binding_var}({base_args}{comma}__bloodpy_buf, __bloodpy_buf_size)"
        )
        lines.extend(_build_trap_check_lines(fn.python_name, indent="        "))
        lines.append(f"        if __bloodpy_needed == {STR_ERROR_MALFORMED_UTF8}:")
        lines.append(
            f"            raise ValueError(\"Invalid UTF-8 input passed to '{fn.python_name}'.\")"
        )
        lines.append(f"        if __bloodpy_needed == {STR_ERROR_FAILURE}:")
        lines.append(
            f"            raise RuntimeError(\"Blood function '{fn.python_name}' failed.\")"
        )
        lines.append("        if __bloodpy_needed < 0:")
        lines.append(
            f"            raise RuntimeError(f\"Blood function '{fn.python_name}' failed with code {{__bloodpy_needed}}.\")"
        )
        lines.append("        if __bloodpy_needed == 0:")
        lines.append('            return ""')
        lines.append("        if __bloodpy_needed <= __bloodpy_buf_size:")
        lines.append(
            "            return __bloodpy_buf.raw[:__bloodpy_needed].decode('utf-8')"
        )
        lines.append("        __bloodpy_buf_size = __bloodpy_needed")
        lines.append(
            f"    raise RuntimeError(\"Blood function '{fn.python_name}' kept growing its output buffer.\")"
        )
    else:
        with_status = uses_status_slice(fn)
        if with_status:
            lines.append("    __bloodpy_status = (ctypes.c_int32 * 1)(0)")
            call_args.append("__bloodpy_status")
            call_args.append("1")

        call_expr = f"{binding_var}({', '.join(call_args)})"

        if fn.return_type.is_unit:
            lines.append(f"    {call_expr}")
            lines.extend(_build_trap_check_lines(fn.python_name))
            if with_status:
                lines.append(
                    f"    if __bloodpy_status[0] == {STATUS_ERROR_MALFORMED_UTF8}:"
                )
                lines.append(
                    f"        raise ValueError(\"Invalid UTF-8 input passed to '{fn.python_name}'.\")"
                )
                lines.append(f"    if __bloodpy_status[0] == {STATUS_ERROR_FAILURE}:")
                lines.append(
                    f"        raise RuntimeError(\"Blood function '{fn.python_name}' failed.\")"
                )
                lines.append("    if __bloodpy_status[0] != 0:")
                lines.append(
                    f"        raise RuntimeError(f\"Blood function '{fn.python_name}' failed with status {{__bloodpy_status[0]}}.\")"
                )
            lines.append("    return None")
        else:
            lines.append(f"    __bloodpy_res = {call_expr}")
            lines.extend(_build_trap_check_lines(fn.python_name))
            if with_status:
                lines.append(
                    f"    if __bloodpy_status[0] == {STATUS_ERROR_MALFORMED_UTF8}:"
                )
                lines.append(
                    f"        raise ValueError(\"Invalid UTF-8 input passed to '{fn.python_name}'.\")"
                )
                lines.append(f"    if __bloodpy_status[0] == {STATUS_ERROR_FAILURE}:")
                lines.append(
                    f"        raise RuntimeError(\"Blood function '{fn.python_name}' failed.\")"
                )
                lines.append("    if __bloodpy_status[0] != 0:")
                lines.append(
                    f"        raise RuntimeError(f\"Blood function '{fn.python_name}' failed with status {{__bloodpy_status[0]}}.\")"
                )
            if fn.return_type.blood_type == "bool":
                lines.append("    return bool(__bloodpy_res)")
            else:
                lines.append("    return __bloodpy_res")

    lines.append("")
    return lines


def generate_python_wrapper(
    exports: Sequence[ExportedFunction],
    *,
    module_name: str,
    lib_filename: str,
    rt_prefix: str = "blood",
) -> str:
    """Generate the ``ctypes``-based ``__init__.py`` wrapper module."""
    export_names = [repr(fn.python_name) for fn in exports]
    trap_code_sym = f"{rt_prefix}_last_trap_code"
    trap_msg_sym = f"{rt_prefix}_last_trap_msg"

    lines: list[str] = [
        f'"""Python bindings for the Blood-backed module ``{module_name}``.',
        "",
        "Generated automatically by bloodpy (abi = 'c', Blood v0.0.25).",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "import ctypes",
        "from pathlib import Path",
        "",
        f"__all__ = [{', '.join(export_names)}]",
        "",
        f"_LIB_FILENAME = {lib_filename!r}",
        "_LIB_PATH = Path(__file__).resolve().parent / _LIB_FILENAME",
        "if not _LIB_PATH.is_file():",
        "    raise FileNotFoundError(",
        "        f'Native Blood library not found next to wrapper: {_LIB_PATH}'",
        "    )",
        "",
        "_LIB = ctypes.CDLL(str(_LIB_PATH))",
        "",
        "# TODO(blood-verify): Confirm exact C prototypes of `<rt_prefix>_last_trap_code`",
        "# and `<rt_prefix>_last_trap_msg` from `blood build --emit cdylib --emit-header`.",
        f"_LAST_TRAP_CODE = getattr(_LIB, {trap_code_sym!r}, None)",
        "if _LAST_TRAP_CODE is not None:",
        "    _LAST_TRAP_CODE.argtypes = []",
        "    _LAST_TRAP_CODE.restype = ctypes.c_int32",
        "",
        f"_LAST_TRAP_MSG = getattr(_LIB, {trap_msg_sym!r}, None)",
        "if _LAST_TRAP_MSG is not None:",
        "    _LAST_TRAP_MSG.argtypes = []",
        "    _LAST_TRAP_MSG.restype = ctypes.c_char_p",
        "",
        "",
        "def _check_trap(fn_name: str) -> None:",
        "    if _LAST_TRAP_CODE is None:",
        "        return",
        "    code = int(_LAST_TRAP_CODE())",
        "    if code == 0:",
        "        return",
        '    message = ""',
        "    if _LAST_TRAP_MSG is not None:",
        "        raw = _LAST_TRAP_MSG()",
        "        if raw:",
        "            message = raw.decode('utf-8', errors='replace')",
        "    if message:",
        "        raise RuntimeError(f\"Blood trap in '{fn_name}' (code {code}): {message}\")",
        "    raise RuntimeError(f\"Blood trap in '{fn_name}' (code {code}).\")",
        "",
        "",
    ]

    lines.extend(_build_binding_setup_lines(exports, module_name=module_name))
    for fn in exports:
        lines.extend(_build_wrapper_function(fn))

    return "\n".join(lines).rstrip() + "\n"
