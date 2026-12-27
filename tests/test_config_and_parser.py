"""Fast unit tests for ``bloodpy.config`` and ``bloodpy.parser`` (no ``blood`` required)."""

from __future__ import annotations

from pathlib import Path

import pytest

from bloodpy.config import (
    BloodPyConfig,
    ConfigError,
    TESTED_BLOOD_VERSION,
    load_config,
)
from bloodpy.parser import (
    ExportParseError,
    UnsupportedTypeError,
    extract_exports_from_directory,
    extract_exports_from_source,
    resolve_type,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FAST_MATH_DIR = REPO_ROOT / "examples" / "fast_math"


def test_load_fast_math_config() -> None:
    cfg = load_config(FAST_MATH_DIR)
    assert isinstance(cfg, BloodPyConfig)
    assert cfg.module_name == "fast_math"
    assert cfg.abi == "c"
    assert cfg.profile == "release"
    assert cfg.effective_rt_prefix == "bloodpy_fast_math"
    assert cfg.provider_map == {"Scale": "fast_math.Scale.Double"}
    assert TESTED_BLOOD_VERSION == "0.0.25"


@pytest.mark.parametrize(
    "tool_section, match",
    [
        ('abi = "invalid"', r"Unsupported \[tool\.bloodpy\]\.abi"),
        ('profile = "turbo"', r"Unsupported \[tool\.bloodpy\]\.profile"),
        ('rt-prefix = "123-bad"', r"Invalid \[tool\.bloodpy\]\.rt-prefix"),
        ('unknown-key = true', r"Unknown key\(s\) in \[tool\.bloodpy\]"),
    ],
)
def test_load_config_validation_errors(
    tmp_path: Path,
    tool_section: str,
    match: str,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        f"[tool.bloodpy]\n{tool_section}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=match):
        load_config(tmp_path)


def test_extract_fast_math_exports() -> None:
    exports = extract_exports_from_directory(FAST_MATH_DIR / "src")
    assert len(exports) == 6

    by_name = {fn.python_name: fn for fn in exports}
    assert set(by_name) == {
        "add",
        "dot2",
        "is_even",
        "greet_user",
        "safe_div",
        "checked_scale",
    }
    assert all(fn.namespace == "fast_math" for fn in exports)

    greet = by_name["greet_user"]
    assert greet.name == "greet"
    assert greet.python_name == "greet_user"
    assert greet.uses_output_buffer is True

    safe_div = by_name["safe_div"]
    assert safe_div.errors == ("MathError",)
    assert safe_div.effects == ()

    checked_scale = by_name["checked_scale"]
    assert checked_scale.effects == ("Scale",)
    assert checked_scale.errors == ("MathError",)


@pytest.mark.parametrize(
    "bad_type, expected_hint",
    [
        ("usize", "u64"),
        ("isize", "i64"),
        ("String", "str"),
        ("Substring", "view str"),
        ("&str", "str"),
    ],
)
def test_reject_nonexistent_blood_types(bad_type: str, expected_hint: str) -> None:
    with pytest.raises(UnsupportedTypeError, match=expected_hint):
        resolve_type(bad_type)


@pytest.mark.parametrize("bad_type, expected_hint", [("usize", "u64"), ("String", "str")])
def test_parser_propagates_hint_for_forbidden_type(
    bad_type: str,
    expected_hint: str,
) -> None:
    source = (
        "namespace demo\n"
        "// @pyexport\n"
        f"pub fn bad(x: {bad_type}) -> i64 {{ 0 }}\n"
    )
    with pytest.raises(ExportParseError, match=expected_hint) as exc_info:
        extract_exports_from_source(source)
    assert isinstance(exc_info.value.__cause__, UnsupportedTypeError)


def test_reject_async_function() -> None:
    source = (
        "namespace demo\n"
        "// @pyexport\n"
        "pub async fn fetch() -> i64 { 1 }\n"
    )
    with pytest.raises(ExportParseError, match="Async function"):
        extract_exports_from_source(source)


def test_reject_generic_function() -> None:
    source = (
        "namespace demo\n"
        "// @pyexport\n"
        "pub fn identity<T>(x: i64) -> i64 { x }\n"
    )
    with pytest.raises(ExportParseError, match="Generic function"):
        extract_exports_from_source(source)


def test_reject_duplicate_export_names(tmp_path: Path) -> None:
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "a.blood").write_text(
        "namespace demo\n// @pyexport\npub fn collide() -> i64 { 1 }\n",
        encoding="utf-8",
    )
    (src_dir / "b.blood").write_text(
        'namespace demo\n// @pyexport(name = "collide")\npub fn other() -> i64 { 2 }\n',
        encoding="utf-8",
    )
    with pytest.raises(ExportParseError, match="Duplicate exported Python name"):
        extract_exports_from_directory(src_dir)
