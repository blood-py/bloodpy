"""Compilation and PEP 427 wheel packaging modules for bloodpy."""

from __future__ import annotations

from bloodpy.builder.compiler import (
    BLOOD_BUILD_SUBCOMMAND,
    BLOOD_EMIT_CDYLIB,
    BLOOD_EMIT_FLAG,
    BLOOD_EMIT_HEADER_FLAG,
    BLOOD_OUTPUT_FLAG,
    BLOOD_RT_PREFIX_FLAG,
    BLOOD_TARGET_FLAG,
    BloodNotFoundError,
    BloodVersionError,
    CompiledLibrary,
    CompilerError,
    build_compiler_command,
    build_compiler_env,
    compile_shared_library,
    find_blood_compiler,
    resolve_blood_cpu,
    stage_build_workspace,
    verify_blood_version,
)
from bloodpy.builder.wheel import (
    WheelBuildResult,
    build_editable_wheel_archive,
    build_wheel_archive,
    format_wheel_filename,
    normalize_dist_name,
)

__all__ = [
    "BLOOD_BUILD_SUBCOMMAND",
    "BLOOD_EMIT_CDYLIB",
    "BLOOD_EMIT_FLAG",
    "BLOOD_EMIT_HEADER_FLAG",
    "BLOOD_OUTPUT_FLAG",
    "BLOOD_RT_PREFIX_FLAG",
    "BLOOD_TARGET_FLAG",
    "BloodNotFoundError",
    "BloodVersionError",
    "CompiledLibrary",
    "CompilerError",
    "WheelBuildResult",
    "build_compiler_command",
    "build_compiler_env",
    "build_editable_wheel_archive",
    "build_wheel_archive",
    "compile_shared_library",
    "find_blood_compiler",
    "format_wheel_filename",
    "normalize_dist_name",
    "resolve_blood_cpu",
    "stage_build_workspace",
    "verify_blood_version",
]
