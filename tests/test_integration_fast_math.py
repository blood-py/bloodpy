"""End-to-end integration tests requiring a live ``blood`` 0.0.25 compiler and ``clang``."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
FAST_MATH_DIR = REPO_ROOT / "examples" / "fast_math"

pytestmark = pytest.mark.integration


def _require_blood() -> None:
    if shutil.which("blood") is not None:
        return
    if os.environ.get("BLOODPY_REQUIRE_INTEGRATION", "").strip().lower() in ("1", "true", "yes"):
        pytest.fail("BLOODPY_REQUIRE_INTEGRATION=1 is set, but 'blood' was not found on PATH.")
    pytest.skip("Blood compiler is not installed on PATH.")


def _build_and_unpack_wheel(project_dir: Path, out_dir: Path, unpack_dir: Path) -> Path:
    build = subprocess.run(
        [
            sys.executable,
            "-m",
            "bloodpy.cli",
            "build",
            "--project-dir",
            str(project_dir),
            "--release",
            "--out-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, f"stdout:\n{build.stdout}\nstderr:\n{build.stderr}"
    wheels = list(out_dir.glob("*.whl"))
    assert len(wheels) == 1, f"Expected 1 wheel in {out_dir}, found {wheels}"

    unpack_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(wheels[0], "r") as zf:
        zf.extractall(unpack_dir)
    return wheels[0]


def test_fast_math_end_to_end(tmp_path: Path) -> None:
    _require_blood()

    proj_copy = tmp_path / "fast_math"
    shutil.copytree(FAST_MATH_DIR, proj_copy)
    out_dir = tmp_path / "dist"
    unpack_dir = tmp_path / "unpacked"
    _build_and_unpack_wheel(proj_copy, out_dir, unpack_dir)

    script = """
import fast_math

assert fast_math.add(2, 4) == 6
assert fast_math.dot2(1.0, 2.0, 3.0, 4.0) == 11.0
assert fast_math.is_even(4) is True
assert fast_math.is_even(5) is False

assert fast_math.greet_user("") == "Hello, !"
assert fast_math.greet_user("Loamfy") == "Hello, Loamfy!"

# Exact 256-byte boundary: len("Hello, " + "A"*248 + "!") == 7 + 248 + 1 == 256
exact_256 = fast_math.greet_user("A" * 248)
assert len(exact_256.encode("utf-8")) == 256

# Auto-resize above initial 256-byte buffer: len("Hello, " + "A"*500 + "!") == 508
grown = fast_math.greet_user("A" * 500)
assert len(grown) == 508
assert grown == "Hello, " + ("A" * 500) + "!"

assert fast_math.greet_user("Привет 🌍") == "Hello, Привет 🌍!"

assert fast_math.safe_div(10.0, 2.0) == 5.0
try:
    fast_math.safe_div(1.0, 0.0)
except RuntimeError:
    pass
else:
    raise AssertionError("Expected RuntimeError on safe_div(1.0, 0.0)")

assert fast_math.checked_scale(21.0) == 42.0

try:
    fast_math.add(2**62, 2**62)
except RuntimeError as exc:
    msg = str(exc)
    assert "integer_overflow" in msg, f"Unexpected trap message: {msg!r}"
    assert "fast_math.blood" in msg or ":" in msg, f"Missing location in trap message: {msg!r}"
else:
    raise AssertionError("Expected RuntimeError on integer overflow trap")
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(unpack_dir)
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"


def test_two_modules_isolated_rt_prefix(tmp_path: Path) -> None:
    _require_blood()

    unpack_dir = tmp_path / "site"
    for mod_name, offset in (("alpha_ext", 10), ("beta_ext", 100)):
        proj = tmp_path / mod_name
        (proj / "src").mkdir(parents=True)
        (proj / "pyproject.toml").write_text(
            f'[build-system]\nrequires = ["bloodpy>=0.1.0"]\nbuild-backend = "bloodpy"\n\n'
            f'[project]\nname = "{mod_name}"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n\n'
            f'[tool.bloodpy]\nmodule-name = "{mod_name}"\nprofile = "release"\n',
            encoding="utf-8",
        )
        (proj / "package.blood").write_text(
            f'Package {{\n    name: "{mod_name}"\n    version: "0.1.0"\n}}\n',
            encoding="utf-8",
        )
        (proj / "src" / f"{mod_name}.blood").write_text(
            f"namespace {mod_name}\n\n"
            f"// @pyexport\n"
            f"pub fn add_offset(x: i64) -> i64 {{\n"
            f"    x + {offset}\n"
            f"}}\n",
            encoding="utf-8",
        )
        _build_and_unpack_wheel(proj, tmp_path / f"dist-{mod_name}", unpack_dir)

    script = """
import alpha_ext
import beta_ext

assert alpha_ext.add_offset(5) == 15
assert beta_ext.add_offset(5) == 105

# Trigger a trap in alpha_ext and confirm beta_ext remains unaffected.
try:
    alpha_ext.add_offset((1 << 63) - 1)
except RuntimeError as exc:
    assert "integer_overflow" in str(exc)
else:
    raise AssertionError("Expected RuntimeError from alpha_ext overflow")

assert beta_ext.add_offset(7) == 107
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(unpack_dir)
    proc = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
