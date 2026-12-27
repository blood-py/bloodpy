"""Configuration loading and validation for bloodpy projects.

Reads standard ``[project]`` metadata and ``[tool.bloodpy]`` settings from
``pyproject.toml`` using Python's standard library :mod:`tomllib`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import keyword
from pathlib import Path
import re
import sys
import tomllib
from typing import Final, Literal

AbiMode = Literal["c", "cpython"]
BuildProfile = Literal["dev", "release"]

VALID_ABI_MODES: Final[tuple[AbiMode, ...]] = ("c", "cpython")
VALID_BUILD_PROFILES: Final[tuple[BuildProfile, ...]] = ("dev", "release")

DEFAULT_ABI: Final[AbiMode] = "c"
DEFAULT_PROFILE: Final[BuildProfile] = "release"
DEFAULT_SOURCE_DIR: Final[str] = "src"
DEFAULT_BLOOD_BIN: Final[str] = "blood"
DEFAULT_REQUIRES_PYTHON: Final[str] = ">=3.11"
DEFAULT_MANIFEST_NAME: Final[str] = "package.blood"

# Official Blood release target (skills/blood/SKILL.md lags on "v0.0.23 snapshot").
TESTED_BLOOD_VERSION: Final[str] = "0.0.25"
UNTESTED_BLOOD_ENV: Final[str] = "BLOODPY_UNTESTED_BLOOD"

# Centralized here (not in bloodpy.__init__) to avoid reverse imports from codegen.
CPYTHON_ABI_NOT_IMPLEMENTED_MSG: Final[str] = (
    "abi = 'cpython' is planned for v0.2, use abi = 'c'"
)

# Verified build profile flags in anomalyco/blood CLI.
PROFILE_CLI_FLAGS: Final[dict[BuildProfile, tuple[str, ...]]] = {
    "dev": ("--dev",),
    "release": ("--release",),
}

# Portable Linux x86-64 release builds default to `BLOOD_CPU=generic`
# (docs/blood-defaults.md and blood_nif on Hex.pm).
DEFAULT_LINUX_X86_64_CPU: Final[str] = "generic"

_MODULE_NAME_SEPARATOR_RE: Final[re.Pattern[str]] = re.compile(r"[-_.\s]+")
_MODULE_NAME_INVALID_RE: Final[re.Pattern[str]] = re.compile(r"[^a-zA-Z0-9_]")
_C_IDENT_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_ALLOWED_TOOL_KEYS: Final[frozenset[str]] = frozenset(
    {
        "abi",
        "profile",
        "module-name",
        "module_name",
        "manifest",
        "package-manifest",
        "package_manifest",
        "source-dir",
        "source_dir",
        "blood-bin",
        "blood_bin",
        "blood-cpu",
        "blood_cpu",
        "blood-cc",
        "blood_cc",
        "target",
        "platform-tag",
        "platform_tag",
        "rt-prefix",
        "rt_prefix",
        "emit-header",
        "emit_header",
        "extra-flags",
        "extra_flags",
        "py-typed",
        "py_typed",
        "providers",
    }
)


class ConfigError(ValueError):
    """Raised when ``pyproject.toml`` or ``[tool.bloodpy]`` configuration is invalid."""


@dataclass(frozen=True, slots=True)
class ProjectMetadata:
    """Subset of PEP 621 ``[project]`` metadata required by bloodpy."""

    name: str
    version: str
    description: str = ""
    requires_python: str = DEFAULT_REQUIRES_PYTHON


@dataclass(frozen=True, slots=True)
class BloodPyConfig:
    """Resolved, validated configuration for a Blood-backed Python package."""

    root_dir: Path
    project: ProjectMetadata
    module_name: str
    abi: AbiMode = DEFAULT_ABI
    profile: BuildProfile = DEFAULT_PROFILE
    manifest_path: Path = Path(DEFAULT_MANIFEST_NAME)
    source_dir: Path = Path(DEFAULT_SOURCE_DIR)
    blood_bin: str = DEFAULT_BLOOD_BIN
    blood_cpu: str | None = None
    blood_cc: str | None = None
    target: str | None = None
    platform_tag: str | None = None
    rt_prefix: str | None = None
    emit_header: bool = False
    extra_blood_flags: tuple[str, ...] = ()
    include_py_typed: bool = True
    providers: tuple[tuple[str, str], ...] = ()

    @property
    def effective_rt_prefix(self) -> str:
        """Return the ``--rt-prefix`` value used for cdylib runtime hooks.

        Defaults to ``bloodpy_<module_name>`` so multiple extensions can coexist
        in the same Python process without hook symbol collisions.
        """
        return self.rt_prefix if self.rt_prefix else f"bloodpy_{self.module_name}"

    @property
    def provider_map(self) -> dict[str, str]:
        """Return ``[tool.bloodpy.providers]`` as a ``{service: layer}`` mapping."""
        return dict(self.providers)

    @property
    def expected_entry_file(self) -> Path:
        """Return the conventional Blood library root file ``src/<module>.blood``."""
        return self.source_dir / f"{self.module_name}.blood"

    @property
    def shared_lib_extension(self) -> str:
        """Return the host platform shared library suffix (``.dll``/``.so``/``.dylib``)."""
        return shared_lib_suffix()

    @property
    def profile_flags(self) -> tuple[str, ...]:
        """Return the compiler CLI flags corresponding to the selected build profile."""
        return PROFILE_CLI_FLAGS[self.profile]

    def validate_paths(
        self,
        *,
        require_manifest: bool = True,
        require_source_dir: bool = True,
    ) -> None:
        """Ensure required Blood project files and directories exist on disk."""
        if require_manifest and not self.manifest_path.is_file():
            raise ConfigError(
                f"Blood package manifest not found: '{self.manifest_path}'. "
                f"Create '{DEFAULT_MANIFEST_NAME}' or set [tool.bloodpy].manifest "
                "in pyproject.toml."
            )
        if require_source_dir and not self.source_dir.is_dir():
            raise ConfigError(
                f"Blood source directory not found: '{self.source_dir}'. "
                f"Create '{DEFAULT_SOURCE_DIR}/' or set [tool.bloodpy].source-dir "
                "in pyproject.toml."
            )

    def with_overrides(
        self,
        *,
        abi: str | None = None,
        profile: str | None = None,
        target: str | None = None,
        blood_cpu: str | None = None,
        platform_tag: str | None = None,
        rt_prefix: str | None = None,
    ) -> BloodPyConfig:
        """Return a new configuration with validated CLI or PEP 517 overrides applied."""
        new_abi = validate_abi(abi) if abi is not None else self.abi
        new_profile = validate_profile(profile) if profile is not None else self.profile
        new_rt_prefix = (
            validate_rt_prefix(rt_prefix) if rt_prefix is not None else self.rt_prefix
        )
        return replace(
            self,
            abi=new_abi,
            profile=new_profile,
            target=target.strip() if target is not None else self.target,
            blood_cpu=blood_cpu.strip() if blood_cpu is not None else self.blood_cpu,
            platform_tag=(
                platform_tag.strip() if platform_tag is not None else self.platform_tag
            ),
            rt_prefix=new_rt_prefix,
        )


def shared_lib_suffix(platform: str | None = None) -> str:
    """Return the native dynamic library extension for the target platform."""
    target = (platform if platform is not None else sys.platform).lower()
    if target.startswith(("win", "cygwin", "msys")):
        return ".dll"
    if target.startswith("darwin"):
        return ".dylib"
    return ".so"


def normalize_module_name(raw_name: str) -> str:
    """Convert a distribution or custom name into a valid Python module identifier."""
    stripped = raw_name.strip()
    if not stripped:
        raise ConfigError("Module name must not be empty.")

    normalized = _MODULE_NAME_SEPARATOR_RE.sub("_", stripped)
    normalized = _MODULE_NAME_INVALID_RE.sub("_", normalized).strip("_").lower()
    if not normalized:
        raise ConfigError(
            f"Cannot derive a valid Python module name from {raw_name!r}."
        )
    if normalized[0].isdigit():
        normalized = f"_{normalized}"
    if not normalized.isidentifier() or keyword.iskeyword(normalized):
        raise ConfigError(
            f"Normalized module name {normalized!r} (from {raw_name!r}) is not a "
            "valid non-keyword Python identifier."
        )
    return normalized


def validate_rt_prefix(raw_prefix: object) -> str:
    """Validate that ``--rt-prefix`` / ``rt-prefix`` is a valid C identifier."""
    if not isinstance(raw_prefix, str):
        raise ConfigError(
            f"[tool.bloodpy].rt-prefix must be a string, got {type(raw_prefix).__name__}."
        )
    candidate = raw_prefix.strip()
    if not _C_IDENT_RE.match(candidate):
        raise ConfigError(
            f"Invalid [tool.bloodpy].rt-prefix {raw_prefix!r}: must be a valid C "
            "identifier matching [A-Za-z_][A-Za-z0-9_]*."
        )
    return candidate


def validate_abi(raw_abi: object) -> AbiMode:
    """Validate and narrow the ``abi`` setting to :data:`AbiMode`."""
    if not isinstance(raw_abi, str):
        raise ConfigError(
            f"[tool.bloodpy].abi must be a string, got {type(raw_abi).__name__}."
        )
    candidate = raw_abi.strip().lower()
    if candidate not in VALID_ABI_MODES:
        allowed = ", ".join(repr(mode) for mode in VALID_ABI_MODES)
        raise ConfigError(
            f"Unsupported [tool.bloodpy].abi value {raw_abi!r}. Expected one of: {allowed}."
        )
    return candidate  # type: ignore[return-value]


def validate_profile(raw_profile: object) -> BuildProfile:
    """Validate and narrow the ``profile`` setting to :data:`BuildProfile`."""
    if not isinstance(raw_profile, str):
        raise ConfigError(
            f"[tool.bloodpy].profile must be a string, got {type(raw_profile).__name__}."
        )
    candidate = raw_profile.strip().lower()
    if candidate not in VALID_BUILD_PROFILES:
        allowed = ", ".join(repr(mode) for mode in VALID_BUILD_PROFILES)
        raise ConfigError(
            f"Unsupported [tool.bloodpy].profile value {raw_profile!r}. "
            f"Expected one of: {allowed}."
        )
    return candidate  # type: ignore[return-value]


def _get_optional_table(
    data: dict[str, object],
    key: str,
    *,
    context: str,
) -> dict[str, object]:
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"[{context}] must be a TOML table.")
    return value


def _get_required_str(
    table: dict[str, object],
    key: str,
    *,
    context: str,
) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"[{context}].{key} must be a non-empty string.")
    return value.strip()


def _get_optional_str(
    table: dict[str, object],
    *keys: str,
    context: str,
    default: str | None = None,
) -> str | None:
    present = [key for key in keys if key in table]
    if len(present) > 1:
        joined = ", ".join(repr(k) for k in present)
        raise ConfigError(f"[{context}] defines conflicting alias keys: {joined}.")
    if not present:
        return default
    key = present[0]
    value = table[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"[{context}].{key} must be a non-empty string.")
    return value.strip()


def _get_optional_bool(
    table: dict[str, object],
    *keys: str,
    context: str,
    default: bool,
) -> bool:
    present = [key for key in keys if key in table]
    if len(present) > 1:
        joined = ", ".join(repr(k) for k in present)
        raise ConfigError(f"[{context}] defines conflicting alias keys: {joined}.")
    if not present:
        return default
    key = present[0]
    value = table[key]
    if not isinstance(value, bool):
        raise ConfigError(f"[{context}].{key} must be a boolean.")
    return value


def _get_optional_str_tuple(
    table: dict[str, object],
    *keys: str,
    context: str,
) -> tuple[str, ...]:
    present = [key for key in keys if key in table]
    if len(present) > 1:
        joined = ", ".join(repr(k) for k in present)
        raise ConfigError(f"[{context}] defines conflicting alias keys: {joined}.")
    if not present:
        return ()
    key = present[0]
    value = table[key]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"[{context}].{key} must be a list of strings.")
    return tuple(value)


def _parse_providers_table(table: dict[str, object]) -> tuple[tuple[str, str], ...]:
    raw = table.get("providers")
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise ConfigError("[tool.bloodpy.providers] must be a TOML table.")
    entries: list[tuple[str, str]] = []
    for service_name, layer_name in sorted(raw.items()):
        if not isinstance(service_name, str) or not service_name.strip():
            raise ConfigError("[tool.bloodpy.providers] keys must be non-empty strings.")
        if not isinstance(layer_name, str) or not layer_name.strip():
            raise ConfigError(
                f"[tool.bloodpy.providers].{service_name} must be a non-empty layer path string."
            )
        entries.append((service_name.strip(), layer_name.strip()))
    return tuple(entries)


def _resolve_project_path(root_dir: Path, raw_path: str) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path.resolve()
    return (root_dir / path).resolve()


def _parse_project_metadata(data: dict[str, object]) -> ProjectMetadata:
    project_table = _get_optional_table(data, "project", context="project")
    if not project_table:
        raise ConfigError("pyproject.toml must contain a [project] table.")

    name = _get_required_str(project_table, "name", context="project")
    version = _get_required_str(project_table, "version", context="project")
    description = (
        _get_optional_str(
            project_table,
            "description",
            context="project",
            default="",
        )
        or ""
    )
    requires_python = (
        _get_optional_str(
            project_table,
            "requires-python",
            context="project",
            default=DEFAULT_REQUIRES_PYTHON,
        )
        or DEFAULT_REQUIRES_PYTHON
    )
    return ProjectMetadata(
        name=name,
        version=version,
        description=description,
        requires_python=requires_python,
    )


def _parse_tool_table(data: dict[str, object]) -> dict[str, object]:
    tool_root = _get_optional_table(data, "tool", context="tool")
    bloodpy_table = _get_optional_table(tool_root, "bloodpy", context="tool.bloodpy")
    unknown_keys = sorted(set(bloodpy_table.keys()) - _ALLOWED_TOOL_KEYS)
    if unknown_keys:
        formatted = ", ".join(unknown_keys)
        raise ConfigError(f"Unknown key(s) in [tool.bloodpy]: {formatted}.")
    return bloodpy_table


def load_config(
    project_dir: Path | str | None = None,
    *,
    abi_override: str | None = None,
    profile_override: str | None = None,
    target_override: str | None = None,
    blood_cpu_override: str | None = None,
    platform_tag_override: str | None = None,
    rt_prefix_override: str | None = None,
) -> BloodPyConfig:
    """Load and validate a :class:`BloodPyConfig` from ``pyproject.toml``."""
    root_dir = Path(project_dir).resolve() if project_dir is not None else Path.cwd().resolve()
    pyproject_path = root_dir / "pyproject.toml"
    if not pyproject_path.is_file():
        raise ConfigError(f"pyproject.toml not found in '{root_dir}'.")

    try:
        with pyproject_path.open("rb") as fh:
            raw_data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Failed to parse '{pyproject_path}': {exc}") from exc

    project = _parse_project_metadata(raw_data)
    tool_cfg = _parse_tool_table(raw_data)

    raw_abi = abi_override if abi_override is not None else tool_cfg.get("abi", DEFAULT_ABI)
    abi = validate_abi(raw_abi)

    raw_profile = (
        profile_override
        if profile_override is not None
        else tool_cfg.get("profile", DEFAULT_PROFILE)
    )
    profile = validate_profile(raw_profile)

    raw_module_name = _get_optional_str(
        tool_cfg,
        "module-name",
        "module_name",
        context="tool.bloodpy",
        default=None,
    )
    module_name = (
        normalize_module_name(raw_module_name)
        if raw_module_name is not None
        else normalize_module_name(project.name)
    )

    manifest_raw = (
        _get_optional_str(
            tool_cfg,
            "manifest",
            "package-manifest",
            "package_manifest",
            context="tool.bloodpy",
            default=DEFAULT_MANIFEST_NAME,
        )
        or DEFAULT_MANIFEST_NAME
    )
    source_raw = (
        _get_optional_str(
            tool_cfg,
            "source-dir",
            "source_dir",
            context="tool.bloodpy",
            default=DEFAULT_SOURCE_DIR,
        )
        or DEFAULT_SOURCE_DIR
    )
    blood_bin = (
        _get_optional_str(
            tool_cfg,
            "blood-bin",
            "blood_bin",
            context="tool.bloodpy",
            default=DEFAULT_BLOOD_BIN,
        )
        or DEFAULT_BLOOD_BIN
    )
    blood_cpu = (
        blood_cpu_override.strip()
        if blood_cpu_override is not None
        else _get_optional_str(
            tool_cfg,
            "blood-cpu",
            "blood_cpu",
            context="tool.bloodpy",
            default=None,
        )
    )
    blood_cc = _get_optional_str(
        tool_cfg,
        "blood-cc",
        "blood_cc",
        context="tool.bloodpy",
        default=None,
    )
    target = (
        target_override.strip()
        if target_override is not None
        else _get_optional_str(
            tool_cfg,
            "target",
            context="tool.bloodpy",
            default=None,
        )
    )
    platform_tag = (
        platform_tag_override.strip()
        if platform_tag_override is not None
        else _get_optional_str(
            tool_cfg,
            "platform-tag",
            "platform_tag",
            context="tool.bloodpy",
            default=None,
        )
    )
    raw_rt_prefix = (
        rt_prefix_override
        if rt_prefix_override is not None
        else _get_optional_str(
            tool_cfg,
            "rt-prefix",
            "rt_prefix",
            context="tool.bloodpy",
            default=None,
        )
    )
    rt_prefix = validate_rt_prefix(raw_rt_prefix) if raw_rt_prefix is not None else None
    emit_header = _get_optional_bool(
        tool_cfg,
        "emit-header",
        "emit_header",
        context="tool.bloodpy",
        default=False,
    )
    extra_blood_flags = _get_optional_str_tuple(
        tool_cfg,
        "extra-flags",
        "extra_flags",
        context="tool.bloodpy",
    )
    include_py_typed = _get_optional_bool(
        tool_cfg,
        "py-typed",
        "py_typed",
        context="tool.bloodpy",
        default=True,
    )
    providers = _parse_providers_table(tool_cfg)

    return BloodPyConfig(
        root_dir=root_dir,
        project=project,
        module_name=module_name,
        abi=abi,
        profile=profile,
        manifest_path=_resolve_project_path(root_dir, manifest_raw),
        source_dir=_resolve_project_path(root_dir, source_raw),
        blood_bin=blood_bin,
        blood_cpu=blood_cpu,
        blood_cc=blood_cc,
        target=target,
        platform_tag=platform_tag,
        rt_prefix=rt_prefix,
        emit_header=emit_header,
        extra_blood_flags=extra_blood_flags,
        include_py_typed=include_py_typed,
        providers=providers,
    )
