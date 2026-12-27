"""Code generation dispatcher isolating ``abi = 'c'`` and ``abi = 'cpython'``."""

from __future__ import annotations

from collections.abc import Sequence

from bloodpy.codegen.c_abi import CodegenError, GeneratedBundle, generate_c_abi_bundle
from bloodpy.codegen.cpython_abi import generate_cpython_abi_bundle
from bloodpy.codegen.stub_gen import (
    PY_TYPED_FILENAME,
    STUB_FILENAME,
    generate_py_typed_marker,
    generate_pyi_stub,
)
from bloodpy.config import BloodPyConfig, validate_abi
from bloodpy.parser.extractor import ExportedFunction


def generate_artifacts(
    config: BloodPyConfig,
    exports: Sequence[ExportedFunction],
    *,
    lib_filename: str | None = None,
) -> GeneratedBundle:
    """Dispatch code generation according to ``config.abi``."""
    abi = validate_abi(config.abi)
    if abi == "c":
        return generate_c_abi_bundle(config, exports, lib_filename=lib_filename)
    return generate_cpython_abi_bundle(config, exports, lib_filename=lib_filename)


__all__ = [
    "CodegenError",
    "GeneratedBundle",
    "PY_TYPED_FILENAME",
    "STUB_FILENAME",
    "generate_artifacts",
    "generate_py_typed_marker",
    "generate_pyi_stub",
]
