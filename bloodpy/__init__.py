"""bloodpy: PEP 517 build backend and CLI toolchain for Blood extensions.

Exposes standard PEP 517 / PEP 660 hooks so Python packaging frontends
(such as ``pip`` and ``build``) can compile Blood libraries into platform-tagged
wheels via ``blood build --emit cdylib``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final
import warnings

from bloodpy.config import (
    AbiMode,
    BuildProfile,
    CPYTHON_ABI_NOT_IMPLEMENTED_MSG,
    ConfigError,
    DEFAULT_ABI,
    DEFAULT_BLOOD_BIN,
    DEFAULT_MANIFEST_NAME,
    DEFAULT_PROFILE,
    DEFAULT_SOURCE_DIR,
    ProjectMetadata,
    BloodPyConfig,
    TESTED_BLOOD_VERSION,
    UNTESTED_BLOOD_ENV,
    load_config,
    normalize_module_name,
    shared_lib_suffix,
    validate_abi,
    validate_profile,
)

__version__: Final[str] = "0.1.0"

_BUILD_REQUIRES: Final[tuple[str, ...]] = ("packaging>=23.0",)

__all__ = [
    "__version__",
    "AbiMode",
    "BuildPlan",
    "BuildProfile",
    "CPYTHON_ABI_NOT_IMPLEMENTED_MSG",
    "ConfigError",
    "DEFAULT_ABI",
    "DEFAULT_BLOOD_BIN",
    "DEFAULT_MANIFEST_NAME",
    "DEFAULT_PROFILE",
    "DEFAULT_SOURCE_DIR",
    "ProjectMetadata",
    "BloodPyConfig",
    "TESTED_BLOOD_VERSION",
    "UNTESTED_BLOOD_ENV",
    "build_editable",
    "build_project_wheel",
    "build_wheel",
    "detect_platform_tag",
    "get_requires_for_build_editable",
    "get_requires_for_build_wheel",
    "get_wheel_tag",
    "load_config",
    "normalize_module_name",
    "prepare_build_plan",
    "shared_lib_suffix",
    "validate_abi",
    "validate_profile",
]


@dataclass(frozen=True, slots=True)
class BuildPlan:
    """Resolved build inputs passed from PEP 517 / CLI into the build pipeline."""

    config: BloodPyConfig
    wheel_directory: Path
    wheel_tag: str
    shared_lib_ext: str
    editable: bool = False
    metadata_directory: Path | None = None


def detect_platform_tag() -> str:
    """Determine the host platform tag using :func:`packaging.tags.sys_tags`.

    Prefer ``--platform-tag`` / ``[tool.bloodpy].platform-tag`` for release
    distribution wheels (e.g. ``manylinux_2_17_x86_64``). Emits a warning when
    a ``musllinux`` tag is detected because Blood/LLVM binaries built on Alpine
    may require ``gcompat`` or musl-specific validation.
    """
    try:
        from packaging.tags import sys_tags
    except ImportError as exc:
        raise RuntimeError(
            "Missing required dependency 'packaging'. "
            "Install it with: pip install packaging>=23.0"
        ) from exc

    for tag in sys_tags():
        if tag.platform and tag.platform != "any":
            if tag.platform.startswith("musllinux"):
                warnings.warn(
                    f"Detected musllinux platform tag {tag.platform!r}. "
                    "Verify Blood runtime compatibility (gcompat/musl) or pass "
                    "--platform-tag explicitly when distributing wheels.",
                    RuntimeWarning,
                    stacklevel=2,
                )
            return tag.platform

    raise RuntimeError(
        "Unable to determine a platform-specific wheel tag from packaging.tags.sys_tags()."
    )


def get_wheel_tag(
    abi: AbiMode = DEFAULT_ABI,
    *,
    platform_override: str | None = None,
) -> str:
    """Compute the wheel compatibility tag for the requested ABI strategy.

    For ``abi = "c"`` this returns ``py3-none-<platform>``, compatible with any
    Python 3 interpreter on the target OS/architecture.
    """
    validated_abi = validate_abi(abi)
    if validated_abi == "cpython":
        raise NotImplementedError(CPYTHON_ABI_NOT_IMPLEMENTED_MSG)

    platform_tag = platform_override.strip() if platform_override else detect_platform_tag()
    if not platform_tag:
        raise ConfigError("Platform tag must not be empty.")
    if platform_tag.startswith("musllinux") and platform_override:
        warnings.warn(
            f"Building wheel with musllinux tag {platform_tag!r}; ensure the "
            "target runtime supports Blood's linked C library.",
            RuntimeWarning,
            stacklevel=2,
        )
    return f"py3-none-{platform_tag}"


def _extract_str_setting(
    config_settings: Mapping[str, object] | None,
    key: str,
) -> str | None:
    if not config_settings or key not in config_settings:
        return None
    raw = config_settings[key]
    if raw is None:
        return None
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], str):
        return raw[0]
    if not isinstance(raw, str):
        raise ConfigError(
            f"PEP 517 config_settings[{key!r}] must be a string, "
            f"got {type(raw).__name__}."
        )
    return raw


def _resolve_config_settings(
    config_settings: Mapping[str, object] | None,
) -> dict[str, str | None]:
    return {
        "abi": _extract_str_setting(config_settings, "abi"),
        "profile": _extract_str_setting(config_settings, "profile"),
        "target": _extract_str_setting(config_settings, "target"),
        "blood_cpu": _extract_str_setting(config_settings, "blood-cpu")
        or _extract_str_setting(config_settings, "blood_cpu"),
        "platform_tag": _extract_str_setting(config_settings, "platform-tag")
        or _extract_str_setting(config_settings, "platform_tag"),
        "rt_prefix": _extract_str_setting(config_settings, "rt-prefix")
        or _extract_str_setting(config_settings, "rt_prefix"),
    }


def prepare_build_plan(
    wheel_directory: str | Path,
    *,
    project_dir: str | Path | None = None,
    abi: str | None = None,
    profile: str | None = None,
    target: str | None = None,
    blood_cpu: str | None = None,
    rt_prefix: str | None = None,
    editable: bool = False,
    metadata_directory: str | Path | None = None,
    platform_override: str | None = None,
) -> BuildPlan:
    """Load configuration, validate ABI/paths, and construct a :class:`BuildPlan`."""
    config = load_config(
        project_dir,
        abi_override=abi,
        profile_override=profile,
        target_override=target,
        blood_cpu_override=blood_cpu,
        platform_tag_override=platform_override,
        rt_prefix_override=rt_prefix,
    )
    if config.abi == "cpython":
        raise NotImplementedError(CPYTHON_ABI_NOT_IMPLEMENTED_MSG)

    config.validate_paths(require_manifest=True, require_source_dir=True)
    wheel_tag = get_wheel_tag(config.abi, platform_override=config.platform_tag)
    out_dir = Path(wheel_directory).resolve()
    meta_dir = Path(metadata_directory).resolve() if metadata_directory else None

    return BuildPlan(
        config=config,
        wheel_directory=out_dir,
        wheel_tag=wheel_tag,
        shared_lib_ext=config.shared_lib_extension,
        editable=editable,
        metadata_directory=meta_dir,
    )


def _bundled_runtime_dir() -> Path | None:
    """Return the bundled ``bloodpy/_runtime`` directory installed inside the package."""
    candidate = Path(__file__).resolve().parent / "_runtime"
    return candidate if candidate.is_dir() else None


def build_project_wheel(
    wheel_directory: str | Path,
    *,
    project_dir: str | Path | None = None,
    abi: str | None = None,
    profile: str | None = None,
    target: str | None = None,
    blood_cpu: str | None = None,
    rt_prefix: str | None = None,
    editable: bool = False,
    metadata_directory: str | Path | None = None,
    platform_override: str | None = None,
) -> str:
    """Run the full build pipeline and return the created ``.whl`` filename."""
    from bloodpy.builder import (
        build_editable_wheel_archive,
        build_wheel_archive,
        compile_shared_library,
        stage_build_workspace,
    )
    from bloodpy.codegen import generate_artifacts
    from bloodpy.parser import ExportParseError, extract_exports_from_directory

    plan = prepare_build_plan(
        wheel_directory,
        project_dir=project_dir,
        abi=abi,
        profile=profile,
        target=target,
        blood_cpu=blood_cpu,
        rt_prefix=rt_prefix,
        editable=editable,
        metadata_directory=metadata_directory,
        platform_override=platform_override,
    )

    exports = extract_exports_from_directory(plan.config.source_dir)
    if not exports:
        raise ExportParseError(
            f"No '// @pyexport' functions found in '{plan.config.source_dir}'."
        )

    bundle = generate_artifacts(plan.config, exports)
    staging_dir = plan.config.root_dir / "build" / "bloodpy"
    shim_path, _workspace_path = stage_build_workspace(
        plan.config,
        shim_source=bundle.shim_source,
        exported_symbols=bundle.exported_symbols,
        staging_dir=staging_dir,
        runtime_dir=_bundled_runtime_dir(),
    )

    compiled = compile_shared_library(
        plan.config,
        shim_path=shim_path,
        output_dir=staging_dir,
        lib_filename=bundle.lib_filename,
        workspace_dir=staging_dir,
        rt_prefix=bundle.rt_prefix,
    )

    if plan.editable:
        editable_root = plan.config.root_dir / "build" / "bloodpy-editable"
        wheel_result = build_editable_wheel_archive(
            config=plan.config,
            bundle=bundle,
            compiled_lib_path=compiled.path,
            editable_site_root=editable_root,
            wheel_directory=plan.wheel_directory,
            wheel_tag=plan.wheel_tag,
            generator_version=__version__,
        )
    else:
        wheel_result = build_wheel_archive(
            config=plan.config,
            bundle=bundle,
            compiled_lib_path=compiled.path,
            wheel_directory=plan.wheel_directory,
            wheel_tag=plan.wheel_tag,
            generator_version=__version__,
        )

    return wheel_result.wheel_filename


def get_requires_for_build_wheel(
    config_settings: Mapping[str, object] | None = None,
) -> list[str]:
    """PEP 517 hook returning dynamic build requirements for wheel builds."""
    del config_settings
    return list(_BUILD_REQUIRES)


def get_requires_for_build_editable(
    config_settings: Mapping[str, object] | None = None,
) -> list[str]:
    """PEP 660 hook returning dynamic build requirements for editable installs."""
    del config_settings
    return list(_BUILD_REQUIRES)


def build_wheel(
    wheel_directory: str,
    config_settings: Mapping[str, object] | None = None,
    metadata_directory: str | None = None,
) -> str:
    """PEP 517 hook that builds a platform wheel into ``wheel_directory``."""
    overrides = _resolve_config_settings(config_settings)
    return build_project_wheel(
        wheel_directory,
        project_dir=Path.cwd(),
        abi=overrides["abi"],
        profile=overrides["profile"],
        target=overrides["target"],
        blood_cpu=overrides["blood_cpu"],
        rt_prefix=overrides["rt_prefix"],
        platform_override=overrides["platform_tag"],
        editable=False,
        metadata_directory=metadata_directory,
    )


def build_editable(
    wheel_directory: str,
    config_settings: Mapping[str, object] | None = None,
    metadata_directory: str | None = None,
) -> str:
    """PEP 660 hook that builds an editable wheel into ``wheel_directory``."""
    overrides = _resolve_config_settings(config_settings)
    return build_project_wheel(
        wheel_directory,
        project_dir=Path.cwd(),
        abi=overrides["abi"],
        profile=overrides["profile"],
        target=overrides["target"],
        blood_cpu=overrides["blood_cpu"],
        rt_prefix=overrides["rt_prefix"],
        platform_override=overrides["platform_tag"],
        editable=True,
        metadata_directory=metadata_directory,
    )
