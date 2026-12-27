"""Command-line interface for bloodpy (``new``, ``build``, ``develop``)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
import subprocess
import sys
from typing import Final

from bloodpy import __version__, build_project_wheel
from bloodpy.config import (
    AbiMode,
    BuildProfile,
    CPYTHON_ABI_NOT_IMPLEMENTED_MSG,
    ConfigError,
    DEFAULT_ABI,
    DEFAULT_MANIFEST_NAME,
    DEFAULT_SOURCE_DIR,
    TESTED_BLOOD_VERSION,
    VALID_ABI_MODES,
    normalize_module_name,
    validate_abi,
)
from bloodpy.codegen import CodegenError
from bloodpy.parser.types import ParseError

# Canonical Package manifest format from docs/guide/packages.md.
_PACKAGE_BLOOD_TEMPLATE: Final[str] = """\
Package {{
    name: "{module_name}"
    version: "0.1.0"
}}
"""

# Canonical Workspace manifest format from docs/guide/packages.md.
_WORKSPACE_BLOOD_TEMPLATE: Final[str] = """\
Workspace {{
    toolchain: "{toolchain_version}"
    members: ["."]
}}
"""

_MODULE_BLOOD_TEMPLATE: Final[str] = """\
namespace {module_name}

// NOTE: Trap unwinding (`_longjmp`) in Blood native/library mode skips `defer`
// blocks. bloodpy wraps `fails` / `needs` functions at the `@export` boundary
// and reports errors via explicit status codes and trap-code checks.

/// Add two 64-bit signed integers.
// @pyexport
pub fn add(a: i64, b: i64) -> i64 {{
    a + b
}}

/// Greet a user by name.
// @pyexport
pub fn greet(name: str) -> str {{
    "Hello, $name!"
}}
"""

_PYPROJECT_TEMPLATE: Final[str] = """\
[build-system]
requires = ["bloodpy>=0.1.0"]
build-backend = "bloodpy"

[project]
name = "{project_name}"
version = "0.1.0"
description = "Blood-powered Python extension module built with bloodpy."
requires-python = ">=3.11"

[tool.bloodpy]
abi = "{abi}"           # "c" (default in v0.1) | "cpython" (planned for v0.2+)
profile = "release"     # "release" | "dev"
module-name = "{module_name}"
manifest = "{manifest_name}"
source-dir = "{source_dir}"
py-typed = true
"""

_GITIGNORE_TEMPLATE: Final[str] = """\
dist/
build/
*.egg-info/
*.whl
__pycache__/
_bloodpy_shim.blood
"""


def _render_scaffold_files(
    *,
    project_name: str,
    module_name: str,
    abi: AbiMode,
) -> dict[Path, str]:
    """Return relative file paths mapped to their generated template contents."""
    return {
        Path("pyproject.toml"): _PYPROJECT_TEMPLATE.format(
            project_name=project_name,
            module_name=module_name,
            abi=abi,
            manifest_name=DEFAULT_MANIFEST_NAME,
            source_dir=DEFAULT_SOURCE_DIR,
        ),
        Path(DEFAULT_MANIFEST_NAME): _PACKAGE_BLOOD_TEMPLATE.format(
            module_name=module_name,
        ),
        Path("workspace.blood"): _WORKSPACE_BLOOD_TEMPLATE.format(
            toolchain_version=TESTED_BLOOD_VERSION,
        ),
        Path(DEFAULT_SOURCE_DIR) / f"{module_name}.blood": _MODULE_BLOOD_TEMPLATE.format(
            module_name=module_name,
        ),
        Path(".gitignore"): _GITIGNORE_TEMPLATE,
    }


def _cmd_new(args: argparse.Namespace) -> int:
    project_name: str = args.name.strip()
    if not project_name:
        print("bloodpy error: project name must not be empty.", file=sys.stderr)
        return 2

    abi = validate_abi(args.abi)
    module_name = (
        normalize_module_name(args.module_name)
        if args.module_name
        else normalize_module_name(project_name)
    )

    parent_dir = Path(args.dir).resolve() if args.dir else Path.cwd().resolve()
    target_dir = parent_dir / project_name
    files = _render_scaffold_files(
        project_name=project_name,
        module_name=module_name,
        abi=abi,
    )

    if abi == "cpython":
        print(
            f"bloodpy warning: {CPYTHON_ABI_NOT_IMPLEMENTED_MSG}. "
            "Scaffolding project with abi = 'cpython' anyway.",
            file=sys.stderr,
        )

    if args.dry_run:
        print(f"[dry-run] Would create bloodpy project '{project_name}' at '{target_dir}':")
        for rel_path in files:
            print(f"  - {rel_path.as_posix()}")
        return 0

    if target_dir.exists():
        if not target_dir.is_dir():
            print(
                f"bloodpy error: target path '{target_dir}' exists and is not a directory.",
                file=sys.stderr,
            )
            return 2
        if any(target_dir.iterdir()) and not args.force:
            print(
                f"bloodpy error: target directory '{target_dir}' is not empty. "
                "Pass --force to overwrite scaffold files.",
                file=sys.stderr,
            )
            return 2

    for rel_path, content in files.items():
        destination = target_dir / rel_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")

    print(
        f"Created bloodpy project '{project_name}' (module='{module_name}', abi='{abi}') "
        f"in '{target_dir}'."
    )
    print("Next steps:")
    print(f"  cd {project_name}")
    print("  bloodpy build --release")
    return 0


def _resolve_profile_flag(args: argparse.Namespace) -> BuildProfile | None:
    if args.release:
        return "release"
    if args.dev:
        return "dev"
    return None


def _cmd_build(args: argparse.Namespace) -> int:
    project_dir = Path(args.project_dir).resolve()
    out_dir = Path(args.out_dir).resolve() if args.out_dir else project_dir / "dist"
    profile = _resolve_profile_flag(args)

    wheel_name = build_project_wheel(
        out_dir,
        project_dir=project_dir,
        abi=args.abi,
        profile=profile,
        target=args.target,
        blood_cpu=args.blood_cpu,
        rt_prefix=args.rt_prefix,
        platform_override=args.platform_tag,
        editable=False,
    )
    print(f"Built wheel: {out_dir / wheel_name}")
    return 0


def _cmd_develop(args: argparse.Namespace) -> int:
    project_dir = Path(args.project_dir).resolve()
    out_dir = Path(args.out_dir).resolve() if args.out_dir else project_dir / "dist"
    profile = _resolve_profile_flag(args)

    wheel_name = build_project_wheel(
        out_dir,
        project_dir=project_dir,
        abi=args.abi,
        profile=profile,
        target=args.target,
        blood_cpu=args.blood_cpu,
        rt_prefix=args.rt_prefix,
        platform_override=args.platform_tag,
        editable=True,
    )
    wheel_path = out_dir / wheel_name
    install_cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-deps",
        "--force-reinstall",
        str(wheel_path),
    ]
    result = subprocess.run(install_cmd, check=False)
    if result.returncode != 0:
        print(
            f"bloodpy error: failed to install editable wheel '{wheel_path}' "
            f"(pip exited with code {result.returncode}).",
            file=sys.stderr,
        )
        return result.returncode
    print(f"Installed editable wheel: {wheel_path}")
    return 0


def _add_build_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--project-dir",
        default=".",
        help="Path to the project root containing pyproject.toml (default: current directory).",
    )
    profile_group = parser.add_mutually_exclusive_group()
    profile_group.add_argument(
        "--release",
        action="store_true",
        help="Compile with the release profile (LLVM backend).",
    )
    profile_group.add_argument(
        "--dev",
        action="store_true",
        help="Compile with the dev profile (fast native backend).",
    )
    parser.add_argument(
        "--abi",
        choices=VALID_ABI_MODES,
        default=None,
        help="Override [tool.bloodpy].abi ('c' in v0.1; 'cpython' planned for v0.2+).",
    )
    parser.add_argument(
        "--target",
        default=None,
        help="Optional Blood --target triple (see docs/targets.md in anomalyco/blood).",
    )
    parser.add_argument(
        "--blood-cpu",
        default=None,
        help="Override BLOOD_CPU (defaults to 'generic' on Linux x86-64 release builds).",
    )
    parser.add_argument(
        "--rt-prefix",
        default=None,
        help=(
            "Override Blood --rt-prefix symbol prefix for cdylib runtime hooks "
            "(defaults to bloodpy_<module_name>)."
        ),
    )
    parser.add_argument(
        "--platform-tag",
        default=None,
        help="Explicit Python wheel platform tag (e.g. manylinux_2_17_x86_64).",
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help="Directory where the resulting .whl archive will be written (default: <project>/dist).",
    )


def build_parser() -> argparse.ArgumentParser:
    """Construct the top-level :class:`argparse.ArgumentParser` for bloodpy."""
    parser = argparse.ArgumentParser(
        prog="bloodpy",
        description="Build and package Blood native modules as Python wheels.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    new_parser = subparsers.add_parser(
        "new",
        help="Scaffold a new Blood-backed Python extension project.",
    )
    new_parser.add_argument(
        "name",
        help="Name of the new project directory and Python distribution.",
    )
    new_parser.add_argument(
        "--dir",
        default=None,
        help="Parent directory in which to create the project (default: current directory).",
    )
    new_parser.add_argument(
        "--abi",
        choices=VALID_ABI_MODES,
        default=DEFAULT_ABI,
        help=f"ABI strategy to write into pyproject.toml (default: {DEFAULT_ABI}).",
    )
    new_parser.add_argument(
        "--module-name",
        default=None,
        help="Explicit Python import module name (defaults to normalized project name).",
    )
    new_parser.add_argument(
        "--force",
        action="store_true",
        help="Allow writing scaffold files into a non-empty target directory.",
    )
    new_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned files without writing anything to disk.",
    )
    new_parser.set_defaults(handler=_cmd_new)

    build_subparser = subparsers.add_parser(
        "build",
        help="Build a Python wheel (.whl) from a Blood extension project.",
    )
    _add_build_options(build_subparser)
    build_subparser.set_defaults(handler=_cmd_build)

    develop_subparser = subparsers.add_parser(
        "develop",
        help="Build and install an editable wheel for local development.",
    )
    _add_build_options(develop_subparser)
    develop_subparser.set_defaults(handler=_cmd_develop)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint registered as ``bloodpy = bloodpy.cli:main``."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except (ConfigError, ParseError, CodegenError) as exc:
        print(f"bloodpy error: {exc}", file=sys.stderr)
        return 2
    except NotImplementedError as exc:
        print(f"bloodpy not implemented: {exc}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError) as exc:
        print(f"bloodpy error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
