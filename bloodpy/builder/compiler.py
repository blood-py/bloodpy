"""Blood compiler driver for building native C-ABI shared libraries (``cdylib``).

Aligned with official ``anomalyco/blood`` v0.0.25 docs (``docs/guide/ffi.md``,
``docs/guide/packages.md``, ``docs/targets.md``, ``docs/blood-defaults.md``):
  - ``blood build <target> --emit cdylib [--emit-header <h>] [--rt-prefix <name>] [--release|--dev] [--target <triple>] -o <out>``
  - ``BLOOD_CPU=generic`` default for portable Linux x86-64 release wheels
  - ``BLOOD_CC`` override for Clang 16+
  - ``blood --version`` guard with ``BLOODPY_UNTESTED_BLOOD=1`` escape hatch
  - Canonical ``Package`` / ``Workspace`` manifests with ``ffi: Ffi { symbols: [...] }``
    and ``Dep { name: "...", source: .Path { path: "..." } }``
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from typing import Final

from bloodpy.config import (
    BuildProfile,
    DEFAULT_LINUX_X86_64_CPU,
    BloodPyConfig,
    TESTED_BLOOD_VERSION,
    UNTESTED_BLOOD_ENV,
)

# Verified CLI flags from docs/guide/ffi.md and docs/targets.md.
BLOOD_BUILD_SUBCOMMAND: Final[str] = "build"
BLOOD_EMIT_FLAG: Final[str] = "--emit"
BLOOD_EMIT_CDYLIB: Final[str] = "cdylib"
BLOOD_EMIT_HEADER_FLAG: Final[str] = "--emit-header"
BLOOD_RT_PREFIX_FLAG: Final[str] = "--rt-prefix"
BLOOD_TARGET_FLAG: Final[str] = "--target"
BLOOD_OUTPUT_FLAG: Final[str] = "-o"

_VERSION_RE: Final[re.Pattern[str]] = re.compile(r"\b(\d+\.\d+\.\d+)\b")


class CompilerError(RuntimeError):
    """Raised when invoking the Blood compiler fails or emits no library."""


class BloodNotFoundError(CompilerError):
    """Raised when the ``blood`` compiler executable cannot be located."""


class BloodVersionError(CompilerError):
    """Raised when the installed ``blood`` version does not match the tested version."""


@dataclass(frozen=True, slots=True)
class CompiledLibrary:
    """Metadata describing a compiled Blood native shared library."""

    path: Path
    filename: str
    profile: BuildProfile
    command: tuple[str, ...]
    blood_version: str | None = None
    header_path: Path | None = None


def find_blood_compiler(blood_bin: str = "blood") -> Path:
    """Resolve the path to the ``blood`` compiler binary."""
    candidate_path = Path(blood_bin)
    if candidate_path.is_absolute() or len(candidate_path.parts) > 1:
        resolved = candidate_path.resolve()
        if resolved.is_file():
            return resolved
        raise BloodNotFoundError(
            f"Configured Blood compiler not found at '{resolved}'. "
            "Check [tool.bloodpy].blood-bin in pyproject.toml."
        )

    located = shutil.which(blood_bin)
    if located is None:
        raise BloodNotFoundError(
            f"Blood compiler executable {blood_bin!r} was not found on PATH. "
            "Install Blood (https://blood-lang.org/) and Clang 16+, or set "
            "[tool.bloodpy].blood-bin in pyproject.toml."
        )
    return Path(located).resolve()


def _is_truthy_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def verify_blood_version(
    compiler_path: Path,
    *,
    expected_version: str = TESTED_BLOOD_VERSION,
) -> str | None:
    """Check ``blood --version`` against ``expected_version``.

    Set ``BLOODPY_UNTESTED_BLOOD=1`` to bypass version enforcement.
    """
    try:
        result = subprocess.run(
            (str(compiler_path), "--version"),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise CompilerError(
            f"Failed to execute '{compiler_path} --version': {exc}"
        ) from exc

    output = f"{result.stdout}\n{result.stderr}".strip()
    match = _VERSION_RE.search(output)
    detected = match.group(1) if match else None

    if _is_truthy_env(UNTESTED_BLOOD_ENV):
        return detected

    if result.returncode != 0 or detected is None:
        raise BloodVersionError(
            f"Unable to determine Blood compiler version from '{compiler_path} --version' "
            f"(output: {output!r}). Set {UNTESTED_BLOOD_ENV}=1 to proceed anyway."
        )

    if detected != expected_version:
        raise BloodVersionError(
            f"bloodpy is tested against Blood {expected_version}, found {detected}. "
            f"Because Blood 0.0.x makes frequent breaking changes, set "
            f"{UNTESTED_BLOOD_ENV}=1 to build with an untested compiler version."
        )
    return detected


def _is_linux_x86_64(target: str | None) -> bool:
    if target:
        lowered = target.lower()
        return "linux" in lowered and ("x86_64" in lowered or "amd64" in lowered)
    machine = platform.machine().lower()
    return sys.platform.startswith("linux") and machine in ("x86_64", "amd64")


def resolve_blood_cpu(config: BloodPyConfig) -> str | None:
    """Determine ``BLOOD_CPU`` value for portable builds."""
    if config.blood_cpu:
        return config.blood_cpu
    env_cpu = os.environ.get("BLOOD_CPU", "").strip()
    if env_cpu:
        return env_cpu
    if config.profile == "release" and _is_linux_x86_64(config.target):
        return DEFAULT_LINUX_X86_64_CPU
    return None


def build_compiler_env(config: BloodPyConfig) -> dict[str, str]:
    """Build subprocess environment variables including ``BLOOD_CPU`` and ``BLOOD_CC``."""
    env = os.environ.copy()
    blood_cpu = resolve_blood_cpu(config)
    if blood_cpu is not None:
        env["BLOOD_CPU"] = blood_cpu
    if config.blood_cc:
        env["BLOOD_CC"] = config.blood_cc
    return env


STAGED_RUNTIME_DIRNAME: Final[str] = "bloodpy_rt"
STAGED_SHIM_DIRNAME: Final[str] = "shim"
STAGED_USER_PKG_DIRNAME: Final[str] = "user_pkg"

_SKIP_DIR_NAMES: Final[frozenset[str]] = frozenset(
    {
        "build",
        "dist",
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
    }
)
_SKIP_DIR_SUFFIXES: Final[tuple[str, ...]] = (".egg-info",)
_SKIP_FILE_NAMES: Final[frozenset[str]] = frozenset({"workspace.blood"})
_SKIP_FILE_SUFFIXES: Final[tuple[str, ...]] = (".whl", ".pyc", ".pyo")


def _should_skip_dir(name: str, resolved_path: Path, staging_dir: Path) -> bool:
    if name in _SKIP_DIR_NAMES or name.endswith(_SKIP_DIR_SUFFIXES):
        return True
    return resolved_path == staging_dir


def _copy_tree_filtered(
    src_root: Path,
    dst_root: Path,
    *,
    staging_dir: Path,
    skip_root_workspace_manifest: bool,
) -> None:
    resolved_src = src_root.resolve()
    resolved_staging = staging_dir.resolve()
    dst_root.mkdir(parents=True, exist_ok=True)

    for current, dirnames, filenames in os.walk(resolved_src, followlinks=False):
        current_path = Path(current)
        rel_dir = current_path.relative_to(resolved_src)
        target_dir = dst_root / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)

        dirnames[:] = [
            name
            for name in sorted(dirnames)
            if not _should_skip_dir(name, (current_path / name).resolve(), resolved_staging)
        ]

        for filename in sorted(filenames):
            if skip_root_workspace_manifest and rel_dir == Path(".") and filename in _SKIP_FILE_NAMES:
                continue
            if filename.endswith(_SKIP_FILE_SUFFIXES):
                continue
            src_file = current_path / filename
            if src_file.is_symlink():
                continue
            shutil.copy2(src_file, target_dir / filename)


def _copy_user_package(
    config: BloodPyConfig,
    *,
    target_dir: Path,
    staging_dir: Path,
) -> None:
    """Copy the user's Blood package into ``staging_dir/user_pkg``.

    Blood v0.0.25 requires every ``Workspace`` member (and ``.Path`` dep) to
    reside inside the workspace root directory ("the checkout"), rejecting
    parent escapes such as ``../..``.
    """
    if target_dir.exists():
        shutil.rmtree(target_dir)

    _copy_tree_filtered(
        config.root_dir,
        target_dir,
        staging_dir=staging_dir,
        skip_root_workspace_manifest=True,
    )

    manifest_dest = target_dir / "package.blood"
    if not manifest_dest.is_file() and config.manifest_path.is_file():
        shutil.copy2(config.manifest_path, manifest_dest)

    resolved_root = config.root_dir.resolve()
    resolved_source = config.source_dir.resolve()
    try:
        resolved_source.relative_to(resolved_root)
    except ValueError:
        if resolved_source.is_dir():
            _copy_tree_filtered(
                resolved_source,
                target_dir / resolved_source.name,
                staging_dir=staging_dir,
                skip_root_workspace_manifest=False,
            )


def _render_shim_manifest(
    *,
    module_name: str,
    user_pkg_rel_from_shim: str,
    exported_symbols: Sequence[str],
) -> str:
    symbol_items = ", ".join(f'"{sym}"' for sym in exported_symbols)
    ffi_line = f"ffi: Ffi {{ symbols: [{symbol_items}] }}"
    return (
        "Package {\n"
        '    name: "_bloodpy_shim"\n'
        '    version: "0.1.0"\n'
        f"    {ffi_line}\n"
        "    deps: [\n"
        f'        Dep {{ name: "bloodpy_rt", source: .Path {{ path: "../{STAGED_RUNTIME_DIRNAME}" }} }}\n'
        f'        Dep {{ name: "{module_name}", source: .Path {{ path: "{user_pkg_rel_from_shim}" }} }}\n'
        "    ]\n"
        "}\n"
    )


def _render_workspace_manifest(
    *,
    toolchain_version: str,
    user_pkg_rel_from_ws: str,
) -> str:
    return (
        "Workspace {\n"
        f'    toolchain: "{toolchain_version}"\n'
        f'    members: ["{STAGED_RUNTIME_DIRNAME}", "{STAGED_SHIM_DIRNAME}", "{user_pkg_rel_from_ws}"]\n'
        "}\n"
    )


def stage_build_workspace(
    config: BloodPyConfig,
    *,
    shim_source: str,
    exported_symbols: Sequence[str],
    staging_dir: Path,
    runtime_dir: Path | None,
) -> tuple[Path, Path]:
    """Stage ``_bloodpy_shim``, ``bloodpy_rt``, and ``user_pkg`` inside ``staging_dir``."""
    resolved_staging = staging_dir.resolve()
    resolved_staging.mkdir(parents=True, exist_ok=True)

    shim_pkg_dir = resolved_staging / STAGED_SHIM_DIRNAME
    if shim_pkg_dir.exists():
        shutil.rmtree(shim_pkg_dir)
    shim_src_dir = shim_pkg_dir / "src"
    shim_src_dir.mkdir(parents=True, exist_ok=True)

    shim_path = shim_src_dir / "_bloodpy_shim.blood"
    shim_path.write_text(shim_source, encoding="utf-8")

    target_user_pkg = resolved_staging / STAGED_USER_PKG_DIRNAME
    _copy_user_package(config, target_dir=target_user_pkg, staging_dir=resolved_staging)

    user_pkg_rel_from_shim = f"../{STAGED_USER_PKG_DIRNAME}"
    user_pkg_rel_from_ws = STAGED_USER_PKG_DIRNAME

    shim_manifest = _render_shim_manifest(
        module_name=config.module_name,
        user_pkg_rel_from_shim=user_pkg_rel_from_shim,
        exported_symbols=exported_symbols,
    )
    (shim_pkg_dir / "package.blood").write_text(shim_manifest, encoding="utf-8")

    if runtime_dir is not None and runtime_dir.is_dir():
        target_rt = resolved_staging / STAGED_RUNTIME_DIRNAME
        if target_rt.exists():
            shutil.rmtree(target_rt)
        shutil.copytree(runtime_dir, target_rt)

    workspace_path = resolved_staging / "workspace.blood"
    workspace_content = _render_workspace_manifest(
        toolchain_version=TESTED_BLOOD_VERSION,
        user_pkg_rel_from_ws=user_pkg_rel_from_ws,
    )
    workspace_path.write_text(workspace_content, encoding="utf-8")
    return shim_path, workspace_path


def build_compiler_command(
    compiler_path: Path,
    config: BloodPyConfig,
    *,
    target_name: str,
    output_path: Path,
    header_path: Path | None = None,
    rt_prefix: str | None = None,
) -> tuple[str, ...]:
    """Assemble ``blood build <target> --emit cdylib ... -o <output>`` command."""
    resolved_rt_prefix = rt_prefix if rt_prefix is not None else config.effective_rt_prefix
    cmd: list[str] = [
        str(compiler_path),
        BLOOD_BUILD_SUBCOMMAND,
        target_name,
        BLOOD_EMIT_FLAG,
        BLOOD_EMIT_CDYLIB,
        *config.profile_flags,
    ]
    if config.target:
        cmd.extend([BLOOD_TARGET_FLAG, config.target])
    if resolved_rt_prefix:
        cmd.extend([BLOOD_RT_PREFIX_FLAG, resolved_rt_prefix])
    if header_path is not None:
        cmd.extend([BLOOD_EMIT_HEADER_FLAG, str(header_path)])
    cmd.extend([BLOOD_OUTPUT_FLAG, str(output_path)])
    if config.extra_blood_flags:
        cmd.extend(config.extra_blood_flags)
    return tuple(cmd)


def _format_subprocess_failure(
    command: tuple[str, ...],
    result: subprocess.CompletedProcess[str],
) -> str:
    rendered_cmd = " ".join(command)
    parts = [
        f"Blood compilation failed with exit code {result.returncode}.",
        f"Command: {rendered_cmd}",
    ]
    stderr = result.stderr.strip()
    stdout = result.stdout.strip()
    if stderr:
        parts.append(f"stderr:\n{stderr}")
    if stdout:
        parts.append(f"stdout:\n{stdout}")
    return "\n".join(parts)


def compile_shared_library(
    config: BloodPyConfig,
    *,
    shim_path: Path,
    output_dir: Path,
    lib_filename: str,
    workspace_dir: Path | None = None,
    rt_prefix: str | None = None,
) -> CompiledLibrary:
    """Invoke ``blood build --emit cdylib`` to produce the native shared library."""
    compiler_path = find_blood_compiler(config.blood_bin)
    detected_version = verify_blood_version(compiler_path)

    resolved_output_dir = output_dir.resolve()
    resolved_output_dir.mkdir(parents=True, exist_ok=True)
    output_path = resolved_output_dir / lib_filename

    header_path: Path | None = None
    if config.emit_header:
        header_path = resolved_output_dir / f"{config.module_name}.h"

    build_cwd = workspace_dir.resolve() if workspace_dir is not None else config.root_dir
    target_name = "_bloodpy_shim" if workspace_dir is not None else shim_path.stem

    command = build_compiler_command(
        compiler_path,
        config,
        target_name=target_name,
        output_path=output_path,
        header_path=header_path,
        rt_prefix=rt_prefix,
    )
    env = build_compiler_env(config)

    try:
        result = subprocess.run(
            command,
            cwd=build_cwd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise CompilerError(
            f"Failed to execute Blood compiler '{compiler_path}': {exc}"
        ) from exc

    if result.returncode != 0:
        raise CompilerError(_format_subprocess_failure(command, result))

    if not output_path.is_file():
        raise CompilerError(
            f"Blood compiler exited successfully but did not create expected "
            f"shared library '{output_path}'. Check `--emit cdylib` output flags "
            "against docs/guide/ffi.md."
        )

    return CompiledLibrary(
        path=output_path,
        filename=lib_filename,
        profile=config.profile,
        command=command,
        blood_version=detected_version,
        header_path=header_path if header_path and header_path.is_file() else None,
    )
