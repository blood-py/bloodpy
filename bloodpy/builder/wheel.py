"""PEP 427 wheel archive builder using Python's standard library ``zipfile``."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
import stat
from typing import Final
import zipfile

from bloodpy.codegen.c_abi import GeneratedBundle
from bloodpy.config import BloodPyConfig

_DIST_NAME_NORMALIZE_RE: Final[re.Pattern[str]] = re.compile(r"[-_.]+")
_DEFAULT_FILE_MODE: Final[int] = 0o644
_SHARED_LIB_MODE: Final[int] = 0o755


@dataclass(frozen=True, slots=True)
class WheelBuildResult:
    """Summary of a freshly packaged ``.whl`` archive."""

    wheel_path: Path
    wheel_filename: str
    record_entries: tuple[str, ...]


def normalize_dist_name(name: str) -> str:
    """Normalize a distribution name for PEP 427 wheel filenames and dist-info."""
    return _DIST_NAME_NORMALIZE_RE.sub("_", name.strip()).lower()


def format_wheel_filename(
    dist_name: str,
    version: str,
    wheel_tag: str,
) -> str:
    """Build a PEP 427 wheel filename ``{dist}-{ver}-{tag}.whl``."""
    safe_dist = normalize_dist_name(dist_name)
    safe_version = version.strip().replace("-", "_")
    return f"{safe_dist}-{safe_version}-{wheel_tag}.whl"


def _compute_record_digest(payload: bytes) -> str:
    digest = hashlib.sha256(payload).digest()
    encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return f"sha256={encoded}"


def _build_metadata_content(config: BloodPyConfig) -> str:
    lines = [
        "Metadata-Version: 2.1",
        f"Name: {config.project.name}",
        f"Version: {config.project.version}",
    ]
    if config.project.description:
        lines.append(f"Summary: {config.project.description}")
    lines.append(f"Requires-Python: {config.project.requires_python}")
    return "\n".join(lines) + "\n"


def _build_wheel_metadata_content(
    *,
    wheel_tag: str,
    generator_version: str,
) -> str:
    return "\n".join(
        [
            "Wheel-Version: 1.0",
            f"Generator: bloodpy {generator_version}",
            "Root-Is-Purelib: false",
            f"Tag: {wheel_tag}",
            "",
        ]
    )


def _write_archive_entry(
    zf: zipfile.ZipFile,
    archive_path: str,
    payload: bytes,
    *,
    executable: bool = False,
) -> str:
    info = zipfile.ZipInfo(archive_path)
    info.compress_type = zipfile.ZIP_DEFLATED
    mode = _SHARED_LIB_MODE if executable else _DEFAULT_FILE_MODE
    info.external_attr = (stat.S_IFREG | mode) << 16
    zf.writestr(info, payload)
    digest = _compute_record_digest(payload)
    return f"{archive_path},{digest},{len(payload)}"


def _package_files_to_wheel(
    *,
    wheel_path: Path,
    dist_info_dir: str,
    wheel_tag: str,
    config: BloodPyConfig,
    generator_version: str,
    entries: list[tuple[str, bytes, bool]],
) -> WheelBuildResult:
    wheel_path.parent.mkdir(parents=True, exist_ok=True)
    record_path = f"{dist_info_dir}/RECORD"
    record_lines: list[str] = []

    metadata_bytes = _build_metadata_content(config).encode("utf-8")
    wheel_meta_bytes = _build_wheel_metadata_content(
        wheel_tag=wheel_tag,
        generator_version=generator_version,
    ).encode("utf-8")

    all_entries: list[tuple[str, bytes, bool]] = [
        *entries,
        (f"{dist_info_dir}/METADATA", metadata_bytes, False),
        (f"{dist_info_dir}/WHEEL", wheel_meta_bytes, False),
    ]

    with zipfile.ZipFile(wheel_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for archive_path, payload, is_executable in all_entries:
            record_lines.append(
                _write_archive_entry(
                    zf,
                    archive_path,
                    payload,
                    executable=is_executable,
                )
            )
        # Per PEP 427, RECORD lists itself with empty hash and size fields.
        record_lines.append(f"{record_path},,")
        record_payload = ("\n".join(record_lines) + "\n").encode("utf-8")
        info = zipfile.ZipInfo(record_path)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = (stat.S_IFREG | _DEFAULT_FILE_MODE) << 16
        zf.writestr(info, record_payload)

    return WheelBuildResult(
        wheel_path=wheel_path,
        wheel_filename=wheel_path.name,
        record_entries=tuple(record_lines),
    )


def build_wheel_archive(
    *,
    config: BloodPyConfig,
    bundle: GeneratedBundle,
    compiled_lib_path: Path,
    wheel_directory: Path,
    wheel_tag: str,
    generator_version: str = "0.1.0",
) -> WheelBuildResult:
    """Package generated Python wrappers, type stubs, and native binary into a ``.whl``."""
    if not compiled_lib_path.is_file():
        raise FileNotFoundError(
            f"Compiled shared library not found: '{compiled_lib_path}'."
        )

    dist_name = normalize_dist_name(config.project.name)
    safe_version = config.project.version.strip().replace("-", "_")
    dist_info_dir = f"{dist_name}-{safe_version}.dist-info"
    wheel_filename = format_wheel_filename(
        config.project.name,
        config.project.version,
        wheel_tag,
    )
    wheel_path = wheel_directory.resolve() / wheel_filename

    pkg_prefix = config.module_name
    entries: list[tuple[str, bytes, bool]] = [
        (
            f"{pkg_prefix}/{bundle.python_init_filename}",
            bundle.python_init_source.encode("utf-8"),
            False,
        ),
        (
            f"{pkg_prefix}/{bundle.stub_filename}",
            bundle.stub_source.encode("utf-8"),
            False,
        ),
        (
            f"{pkg_prefix}/{bundle.lib_filename}",
            compiled_lib_path.read_bytes(),
            True,
        ),
    ]
    if bundle.include_py_typed:
        entries.append(
            (
                f"{pkg_prefix}/{bundle.py_typed_filename}",
                bundle.py_typed_source.encode("utf-8"),
                False,
            )
        )

    return _package_files_to_wheel(
        wheel_path=wheel_path,
        dist_info_dir=dist_info_dir,
        wheel_tag=wheel_tag,
        config=config,
        generator_version=generator_version,
        entries=entries,
    )


def build_editable_wheel_archive(
    *,
    config: BloodPyConfig,
    bundle: GeneratedBundle,
    compiled_lib_path: Path,
    editable_site_root: Path,
    wheel_directory: Path,
    wheel_tag: str,
    generator_version: str = "0.1.0",
) -> WheelBuildResult:
    """Write generated package files into ``editable_site_root`` and emit a ``.pth`` wheel."""
    if not compiled_lib_path.is_file():
        raise FileNotFoundError(
            f"Compiled shared library not found: '{compiled_lib_path}'."
        )

    resolved_root = editable_site_root.resolve()
    package_dir = resolved_root / config.module_name
    package_dir.mkdir(parents=True, exist_ok=True)

    (package_dir / bundle.python_init_filename).write_text(
        bundle.python_init_source,
        encoding="utf-8",
    )
    (package_dir / bundle.stub_filename).write_text(
        bundle.stub_source,
        encoding="utf-8",
    )
    if bundle.include_py_typed:
        (package_dir / bundle.py_typed_filename).write_text(
            bundle.py_typed_source,
            encoding="utf-8",
        )

    target_lib = package_dir / bundle.lib_filename
    if target_lib.resolve() != compiled_lib_path.resolve():
        target_lib.write_bytes(compiled_lib_path.read_bytes())

    dist_name = normalize_dist_name(config.project.name)
    safe_version = config.project.version.strip().replace("-", "_")
    dist_info_dir = f"{dist_name}-{safe_version}.dist-info"
    wheel_filename = format_wheel_filename(
        config.project.name,
        config.project.version,
        wheel_tag,
    )
    wheel_path = wheel_directory.resolve() / wheel_filename

    pth_filename = f"{config.module_name}.pth"
    pth_payload = f"{resolved_root}\n".encode("utf-8")

    return _package_files_to_wheel(
        wheel_path=wheel_path,
        dist_info_dir=dist_info_dir,
        wheel_tag=wheel_tag,
        config=config,
        generator_version=generator_version,
        entries=[(pth_filename, pth_payload, False)],
    )
