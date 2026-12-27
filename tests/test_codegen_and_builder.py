"""Fast unit tests for codegen, staging, compiler driver, wheel builder, and CLI."""

from __future__ import annotations

import ast
import base64
from dataclasses import replace
import hashlib
from pathlib import Path
import shutil
import subprocess
import zipfile

import pytest

import bloodpy
from bloodpy.builder import (
    BloodVersionError,
    build_compiler_command,
    build_editable_wheel_archive,
    build_wheel_archive,
    resolve_blood_cpu,
    stage_build_workspace,
    verify_blood_version,
)
from bloodpy.cli import main as cli_main
from bloodpy.codegen import CodegenError, generate_artifacts
from bloodpy.config import UNTESTED_BLOOD_ENV, load_config
from bloodpy.parser import extract_exports_from_directory

REPO_ROOT = Path(__file__).resolve().parent.parent
FAST_MATH_DIR = REPO_ROOT / "examples" / "fast_math"
RUNTIME_DIR = REPO_ROOT / "bloodpy" / "_runtime"


def _load_fast_math_bundle():
    cfg = load_config(FAST_MATH_DIR)
    exports = extract_exports_from_directory(cfg.source_dir)
    bundle = generate_artifacts(cfg, exports)
    return cfg, exports, bundle


def _verify_record_digests(wheel_path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(wheel_path, "r") as zf:
        contents = {name: zf.read(name) for name in zf.namelist()}
    record_names = [n for n in contents if n.endswith(".dist-info/RECORD")]
    assert len(record_names) == 1
    record_name = record_names[0]

    lines = contents[record_name].decode("utf-8").strip().splitlines()
    for line in lines:
        entry_path, digest_spec, size_spec = line.split(",")
        if entry_path == record_name:
            assert digest_spec == ""
            assert size_spec == ""
            continue
        payload = contents[entry_path]
        expected_digest = (
            "sha256="
            + base64.urlsafe_b64encode(hashlib.sha256(payload).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        assert digest_spec == expected_digest
        assert int(size_spec) == len(payload)
    return contents


def test_generate_artifacts_shim_and_wrapper() -> None:
    cfg, _exports, bundle = _load_fast_math_bundle()
    assert cfg.effective_rt_prefix == "bloodpy_fast_math"
    assert bundle.shim_filename == "_bloodpy_shim.blood"

    shim = bundle.shim_source
    assert '@export("bloodpy_fn_fast_math_add")' in shim
    assert '@export("bloodpy_fn_fast_math_dot2")' in shim
    assert '@export("bloodpy_fn_fast_math_is_even")' in shim
    assert '@export("bloodpy_fn_fast_math_greet_user")' in shim
    assert '@export("bloodpy_fn_fast_math_safe_div")' in shim
    assert '@export("bloodpy_fn_fast_math_checked_scale")' in shim
    assert "bloodpy_rt.write_str_into" in shim
    assert "bloodpy_rt.decode_utf8" in shim
    assert "provide { fast_math.Scale.Double }" in shim
    assert "mut bloodpy_out: [u8]" in shim
    assert "mut bloodpy_status: [i32]" in shim
    assert "mut bloodpy_out: mut " not in shim
    assert "mut bloodpy_status: mut " not in shim

    ast.parse(bundle.python_init_source, filename="__init__.py")
    ast.parse(bundle.stub_source, filename="__init__.pyi")
    assert "bloodpy_fast_math_last_trap_code" in bundle.python_init_source
    assert "bloodpy_fast_math_last_trap_msg" in bundle.python_init_source


def test_no_rustisms_or_unsafe_in_shim_and_runtime() -> None:
    _cfg, _exports, bundle = _load_fast_math_bundle()
    banned = (
        "@export(abi.C)",
        "@layout(abi.C)",
        "ffi: true",
        "usize",
        "String",
        "*const",
        "*mut",
        "::",
    )

    assert "std.Unsafe" not in bundle.shim_source
    for token in banned:
        assert token not in bundle.shim_source, f"Found {token!r} in generated shim"

    for rt_file in sorted(RUNTIME_DIR.rglob("*")):
        if not rt_file.is_file():
            continue
        text = rt_file.read_text(encoding="utf-8")
        for token in banned:
            assert token not in text, f"Found {token!r} in {rt_file}"


def test_missing_provider_raises_codegen_error() -> None:
    cfg, exports, _bundle = _load_fast_math_bundle()
    cfg_without_providers = replace(cfg, providers=())
    with pytest.raises(CodegenError, match="Scale"):
        generate_artifacts(cfg_without_providers, exports)


def test_build_compiler_command_and_blood_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, _exports, _bundle = _load_fast_math_bundle()
    linux_cfg = replace(
        cfg,
        profile="release",
        target="x86_64-unknown-linux-gnu",
        emit_header=True,
        blood_cpu=None,
    )
    output_path = Path("/tmp/libfast_math.so")
    header_path = Path("/tmp/fast_math.h")
    cmd = build_compiler_command(
        Path("/usr/bin/blood"),
        linux_cfg,
        target_name="_bloodpy_shim",
        output_path=output_path,
        header_path=header_path,
        rt_prefix="bloodpy_fast_math",
    )
    for token in (
        "build",
        "_bloodpy_shim",
        "--emit",
        "cdylib",
        "--release",
        "--rt-prefix",
        "bloodpy_fast_math",
        "--emit-header",
        str(header_path),
        "--target",
        "x86_64-unknown-linux-gnu",
        "-o",
        str(output_path),
    ):
        assert token in cmd

    monkeypatch.delenv("BLOOD_CPU", raising=False)
    assert resolve_blood_cpu(linux_cfg) == "generic"


def test_stage_build_workspace_stays_inside_checkout(tmp_path: Path) -> None:
    proj_copy = tmp_path / "fast_math"
    shutil.copytree(FAST_MATH_DIR, proj_copy)
    (proj_copy / "dist").mkdir()
    (proj_copy / "dist" / "old.whl").write_bytes(b"stale")
    (proj_copy / "build" / "bloodpy" / "user_pkg" / "src").mkdir(parents=True)
    (proj_copy / "build" / "bloodpy" / "user_pkg" / "src" / "stale.blood").write_text(
        "// stale\n",
        encoding="utf-8",
    )

    cfg = load_config(proj_copy)
    exports = extract_exports_from_directory(cfg.source_dir)
    bundle = generate_artifacts(cfg, exports)
    staging_dir = cfg.root_dir / "build" / "bloodpy"

    shim_path, ws_path = stage_build_workspace(
        cfg,
        shim_source=bundle.shim_source,
        exported_symbols=bundle.exported_symbols,
        staging_dir=staging_dir,
        runtime_dir=RUNTIME_DIR,
    )

    ws_text = ws_path.read_text(encoding="utf-8")
    assert ".." not in ws_text
    assert 'members: ["bloodpy_rt", "shim", "user_pkg"]' in ws_text

    shim_manifest = (staging_dir / "shim" / "package.blood").read_text(encoding="utf-8")
    assert 'Dep { name: "bloodpy_rt", source: .Path { path: "../bloodpy_rt" } }' in shim_manifest
    assert 'Dep { name: "fast_math", source: .Path { path: "../user_pkg" } }' in shim_manifest

    assert shim_path.is_file()
    assert (staging_dir / "bloodpy_rt" / "src" / "bloodpy_rt.blood").is_file()
    assert (staging_dir / "user_pkg" / "package.blood").is_file()
    assert (staging_dir / "user_pkg" / "src" / "fast_math.blood").is_file()
    assert not (staging_dir / "user_pkg" / "workspace.blood").exists()
    assert not (staging_dir / "user_pkg" / "build").exists()
    assert not (staging_dir / "user_pkg" / "dist").exists()
    assert not (staging_dir / "user_pkg" / "src" / "stale.blood").exists()


def test_verify_blood_version_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    def _mock_run_ok(*_args, **_kwargs):
        return subprocess.CompletedProcess(
            args=("blood", "--version"),
            returncode=0,
            stdout="blood 0.0.25\n",
            stderr="",
        )

    def _mock_run_old(*_args, **_kwargs):
        return subprocess.CompletedProcess(
            args=("blood", "--version"),
            returncode=0,
            stdout="blood 0.0.24\n",
            stderr="",
        )

    monkeypatch.delenv(UNTESTED_BLOOD_ENV, raising=False)
    monkeypatch.setattr(subprocess, "run", _mock_run_ok)
    assert verify_blood_version(Path("/usr/bin/blood")) == "0.0.25"

    monkeypatch.setattr(subprocess, "run", _mock_run_old)
    with pytest.raises(BloodVersionError, match="0.0.25"):
        verify_blood_version(Path("/usr/bin/blood"))

    monkeypatch.setenv(UNTESTED_BLOOD_ENV, "1")
    assert verify_blood_version(Path("/usr/bin/blood")) == "0.0.24"


def test_build_wheel_and_editable_wheel_archives(tmp_path: Path) -> None:
    cfg, _exports, bundle = _load_fast_math_bundle()
    fake_lib = tmp_path / bundle.lib_filename
    fake_lib.write_bytes(b"\x7fELFfake-binary-payload")
    out_dir = tmp_path / "dist"
    wheel_tag = "py3-none-manylinux_2_17_x86_64"

    wheel_res = build_wheel_archive(
        config=cfg,
        bundle=bundle,
        compiled_lib_path=fake_lib,
        wheel_directory=out_dir,
        wheel_tag=wheel_tag,
        generator_version=bloodpy.__version__,
    )
    contents = _verify_record_digests(wheel_res.wheel_path)
    assert "fast_math/__init__.py" in contents
    assert "fast_math/__init__.pyi" in contents
    assert "fast_math/py.typed" in contents
    assert f"fast_math/{bundle.lib_filename}" in contents

    metadata = contents["fast_math-0.1.0.dist-info/METADATA"].decode("utf-8")
    assert "Name: fast-math" in metadata
    assert "Version: 0.1.0" in metadata

    wheel_meta = contents["fast_math-0.1.0.dist-info/WHEEL"].decode("utf-8")
    assert "Root-Is-Purelib: false" in wheel_meta
    assert f"Generator: bloodpy {bloodpy.__version__}" in wheel_meta
    assert f"Tag: {wheel_tag}" in wheel_meta

    editable_root = tmp_path / "editable-site"
    editable_res = build_editable_wheel_archive(
        config=cfg,
        bundle=bundle,
        compiled_lib_path=fake_lib,
        editable_site_root=editable_root,
        wheel_directory=tmp_path / "dist-editable",
        wheel_tag=wheel_tag,
        generator_version=bloodpy.__version__,
    )
    editable_contents = _verify_record_digests(editable_res.wheel_path)
    assert "fast_math.pth" in editable_contents
    assert str(editable_root.resolve()) in editable_contents["fast_math.pth"].decode("utf-8")
    assert (editable_root / "fast_math" / "__init__.py").is_file()
    assert (editable_root / "fast_math" / "__init__.pyi").is_file()
    assert (editable_root / "fast_math" / "py.typed").is_file()
    assert (editable_root / "fast_math" / bundle.lib_filename).is_file()


def test_cli_new_dry_run(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["new", "demo-ext", "--dry-run"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "demo-ext" in out
    assert "pyproject.toml" in out
    assert "package.blood" in out
    assert "workspace.blood" in out
