"""C ABI (``abi = 'c'``) code generation strategy using Blood shims and ``ctypes``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from bloodpy.codegen.c_abi.blood_shim import (
    CodegenError,
    SHIM_FILENAME,
    SHIM_SYMBOL_PREFIX,
    STATUS_ERROR_FAILURE,
    STATUS_ERROR_MALFORMED_UTF8,
    STATUS_OK,
    STR_ERROR_FAILURE,
    STR_ERROR_MALFORMED_UTF8,
    ShimOutput,
    c_symbol_name,
    generate_blood_shim,
    has_str_input,
    uses_status_slice,
)
from bloodpy.codegen.c_abi.python_wrapper import (
    INITIAL_STR_BUFFER_SIZE,
    PYTHON_INIT_FILENAME,
    default_shared_lib_filename,
    generate_python_wrapper,
)
from bloodpy.codegen.stub_gen import (
    PY_TYPED_FILENAME,
    STUB_FILENAME,
    generate_py_typed_marker,
    generate_pyi_stub,
)
from bloodpy.config import BloodPyConfig
from bloodpy.parser.extractor import ExportedFunction


@dataclass(frozen=True, slots=True)
class GeneratedBundle:
    """In-memory generated artifacts emitted by an ABI codegen strategy."""

    abi: str
    lib_filename: str
    shim_filename: str
    shim_source: str
    exported_symbols: tuple[str, ...]
    rt_prefix: str
    python_init_filename: str
    python_init_source: str
    stub_filename: str
    stub_source: str
    include_py_typed: bool
    py_typed_filename: str = PY_TYPED_FILENAME
    py_typed_source: str = ""


def generate_c_abi_bundle(
    config: BloodPyConfig,
    exports: Sequence[ExportedFunction],
    *,
    lib_filename: str | None = None,
) -> GeneratedBundle:
    """Generate the Blood C-ABI shim, Python ``ctypes`` wrapper, and ``.pyi`` stub."""
    resolved_lib_name = (
        lib_filename
        if lib_filename is not None
        else default_shared_lib_filename(config.module_name, config.shared_lib_extension)
    )
    rt_prefix = config.effective_rt_prefix
    shim_output = generate_blood_shim(
        exports,
        module_name=config.module_name,
        providers=config.provider_map,
    )
    python_init_source = generate_python_wrapper(
        exports,
        module_name=config.module_name,
        lib_filename=resolved_lib_name,
        rt_prefix=rt_prefix,
    )
    stub_source = generate_pyi_stub(exports, module_name=config.module_name)
    py_typed_source = generate_py_typed_marker() if config.include_py_typed else ""

    return GeneratedBundle(
        abi="c",
        lib_filename=resolved_lib_name,
        shim_filename=SHIM_FILENAME,
        shim_source=shim_output.source,
        exported_symbols=shim_output.exported_symbols,
        rt_prefix=rt_prefix,
        python_init_filename=PYTHON_INIT_FILENAME,
        python_init_source=python_init_source,
        stub_filename=STUB_FILENAME,
        stub_source=stub_source,
        include_py_typed=config.include_py_typed,
        py_typed_filename=PY_TYPED_FILENAME,
        py_typed_source=py_typed_source,
    )


__all__ = [
    "CodegenError",
    "GeneratedBundle",
    "INITIAL_STR_BUFFER_SIZE",
    "PYTHON_INIT_FILENAME",
    "PY_TYPED_FILENAME",
    "SHIM_FILENAME",
    "SHIM_SYMBOL_PREFIX",
    "STATUS_ERROR_FAILURE",
    "STATUS_ERROR_MALFORMED_UTF8",
    "STATUS_OK",
    "STR_ERROR_FAILURE",
    "STR_ERROR_MALFORMED_UTF8",
    "STUB_FILENAME",
    "ShimOutput",
    "c_symbol_name",
    "default_shared_lib_filename",
    "generate_blood_shim",
    "generate_c_abi_bundle",
    "generate_py_typed_marker",
    "generate_pyi_stub",
    "generate_python_wrapper",
    "has_str_input",
    "uses_status_slice",
]
