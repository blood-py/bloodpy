"""Placeholder CPython C-API (``abi3`` / ``PyObject*``) backend planned for v0.2+."""

from __future__ import annotations

from collections.abc import Sequence
from typing import NoReturn

from bloodpy.config import CPYTHON_ABI_NOT_IMPLEMENTED_MSG, BloodPyConfig
from bloodpy.parser.extractor import ExportedFunction


def generate_cpython_abi_bundle(
    config: BloodPyConfig,
    exports: Sequence[ExportedFunction],
    *,
    lib_filename: str | None = None,
) -> NoReturn:
    """Raise :class:`NotImplementedError` because ``abi = 'cpython'`` is v0.2+."""
    del config, exports, lib_filename
    raise NotImplementedError(CPYTHON_ABI_NOT_IMPLEMENTED_MSG)
