# bloodpy

PEP 517 build backend and CLI toolchain for packaging native extensions written in the **[Blood](https://blood-lang.org/)** programming language (`anomalyco/blood`) as Python wheels (`.whl`).

> **Note:** `bloodpy` is **not** the existing `pyblood` package on PyPI. It targets idiomatic Blood without manual `@export` declarations or `ffi: Ffi { symbols }` boilerplate—generating the C-ABI shim, caller-allocated `mut [u8]` UTF-8 buffer protocol for `str`, `fails`/`needs` handling, `.pyi` type stubs, and `py.typed` automatically out of the box.

> **Status: Pre-alpha (v0.1.0, tested target: Blood `0.0.25`)**
> `examples/fast_math` has been built and verified end-to-end on **Blood `0.0.25` + Python `3.12.3` (WSL)**, including `add`, `dot2`, `is_even`, `greet_user`, automatic output-buffer resizing above 256 bytes, UTF-8/emoji round-tripping, `safe_div` (`fails`), `checked_scale` (`needs`), and `integer_overflow` trap capture with file and line details. Because Blood is pre-alpha with no backward-compatibility guarantees prior to `1.0`, `bloodpy` checks `blood --version` before compiling; set `BLOODPY_UNTESTED_BLOOD=1` to bypass the version guard while testing another `0.0.x` release.

## Requirements

- **Python `>=3.11`** (single runtime dependency: `packaging>=23.0`; wheels are built with stdlib `zipfile`, `hashlib`, `base64`).
- **Blood `0.0.25`** on `PATH` (or `[tool.bloodpy].blood-bin`).
- **`clang` 16+** on `PATH` (override with `[tool.bloodpy].blood-cc` / `BLOOD_CC`).

## Portability & `BLOOD_CPU=generic`

Blood compiles for host-native CPU features by default. For distributable Linux x86-64 release wheels, `bloodpy` automatically sets `BLOOD_CPU=generic` unless overridden via `--blood-cpu`, `[tool.bloodpy].blood-cpu`, or an existing `BLOOD_CPU` environment variable.

Use `--platform-tag` (or `[tool.bloodpy].platform-tag`) to declare the target wheel tag explicitly (e.g. `manylinux_2_17_x86_64`). Builds detecting `musllinux` emit a warning advising explicit validation (e.g. `gcompat`/musl compatibility).

Use `--rt-prefix` (or `[tool.bloodpy].rt-prefix`) to customize the C symbol prefix for Blood's cdylib runtime hooks (defaults to `bloodpy_<module_name>` so multiple extensions can coexist in one Python process).

## Quick Start

```bash
pip install -e .
bloodpy new fast-math
cd fast-math
bloodpy build --release
```

Build options:

```bash
bloodpy build --release --blood-cpu generic --platform-tag manylinux_2_17_x86_64
bloodpy build --release --rt-prefix bloodpy_fast_math
bloodpy build --dev
bloodpy build --target x86_64-unknown-linux-gnu
bloodpy develop --dev
BLOODPY_UNTESTED_BLOOD=1 bloodpy build --release
```

## Blood Project Format

`package.blood`:

```blood
Package {
    name: "fast_math"
    version: "0.1.0"
}
```

`workspace.blood`:

```blood
Workspace {
    toolchain: "0.0.25"
    members: ["."]
}
```

`src/fast_math.blood`:

```blood
namespace fast_math

pub enum MathError {
    DivisionByZero
}

pub service Scale {
    fn factor() -> f64
}

pub layer Scale.Double: Scale {
    fn factor() -> f64 {
        2.0
    }
}

/// Add two 64-bit signed integers.
// @pyexport
pub fn add(a: i64, b: i64) -> i64 {
    a + b
}

/// Greet a user using Blood string interpolation.
// @pyexport(name = "greet_user")
pub fn greet(name: str) -> str {
    "Hello, $name!"
}

/// Typed recoverable failure (`fails` / `fail`).
// @pyexport
pub fn safe_div(a: f64, b: f64) -> f64 fails { MathError } {
    if b == 0.0 {
        fail .DivisionByZero
    }
    a / b
}

/// Service effect (`needs`) + typed failure (`fails`), wired via `[tool.bloodpy.providers]`.
// @pyexport
pub fn checked_scale(value: f64) -> f64 needs { Scale } fails { MathError } {
    let factor = Scale.factor()
    if factor == 0.0 {
        fail .DivisionByZero
    }
    value * factor
}
```

`pyproject.toml` provider mapping:

```toml
[tool.bloodpy.providers]
Scale = "fast_math.Scale.Double"
```

## Type & C-ABI Rules (Blood `0.0.25`)

- Supported scalar types: `i8`..`i64`, `u8`..`u64`, `f32`, `f64`, `bool`, `()`.
- Blood has **no** `usize`, `isize`, `String`, `Substring`, or `&str`; use `u64` (or `std.ffi.CSize` in FFI), `i64`, and `str` / `std.bytes.Bytes`. The parser rejects unsupported Rust-style names with actionable hints.
- `str` inputs cross the boundary as `[u8]` (`(ptr, size_t)`) and are decoded with `std.text.from_utf8_slice`.
- `str` returns write UTF-8 bytes into a caller-allocated `mut bloodpy_out: [u8]` buffer (zero `std.Unsafe`, zero custom `alloc`/`free`), returning the required byte length (`i64 >= 0`) or a negative error code (`-1` failure, `-2` malformed UTF-8). Python automatically resizes and retries when needed.
- Non-string exports with `fails` or `str` inputs receive a 1-element `mut bloodpy_status: [i32]` slice (`0` OK, `1` failure, `2` malformed UTF-8).
- Exported shims use `@export("c_symbol")`; structs for C headers use `@repr(C)` (and `@derive(abi.C)` only when generating C headers).
- Every `needs { Service }` on an exported function must be mapped to a concrete layer under `[tool.bloodpy.providers]` (missing mappings fail fast with `CodegenError`).

## How `bloodpy` Builds Under the Hood

1. Parses `namespace`, `// @pyexport`, `///` docs, `needs { ... }`, and `fails { ... }` separately (`bloodpy/parser/`).
2. Generates a pure Blood C-ABI shim (`_bloodpy_shim.blood`), a `ctypes.CDLL` wrapper (`__init__.py`) that checks `<rt_prefix>_last_trap_code()` / `<rt_prefix>_last_trap_msg()` after every call, PEP 484 stubs (`__init__.pyi`), and `py.typed` (`bloodpy/codegen/`).
3. Stages `shim/`, `user_pkg/` (copying the user package inside the workspace checkout without `build`/`dist`/caches/root `workspace.blood`), the bundled safe runtime helper package `bloodpy/_runtime/` (`bloodpy_rt`, zero `std.Unsafe`), and `workspace.blood` inside `build/bloodpy/`. The shim manifest declares `ffi: Ffi { symbols: [...] }` and local path deps via `Dep { name: "...", source: .Path { path: "..." } }`.
4. Runs `blood build _bloodpy_shim --emit cdylib [--release|--dev] [--target <triple>] [--rt-prefix <name>] [--emit-header <h>] -o <lib>`.
5. Packages a PEP 427 `.whl` (`py3-none-<platform>`) or an editable `.pth` wheel with SHA-256 `RECORD` digests.

## Sources & Verified Reference

Aligned with the local `anomalyco/blood` `v0.0.25` documentation snapshot (`docs/guide/ffi.md`, `docs/guide/packages.md`, `docs/guide/effects.md`, `docs/guide/bytes.md`, `docs/guide/language.md`, `docs/guide/traps.md`, `docs/targets.md`, `docs/blood-defaults.md`, `skills/blood/SKILL.md`).

Remaining `TODO(blood-verify)` items:
- Exact C function prototypes of `<rt_prefix>_last_trap_code` and `<rt_prefix>_last_trap_msg` emitted by `blood build --emit cdylib --emit-header` (marked `TODO(blood-verify)` in generated `__init__.py` via `python_wrapper.py`).
- Cross-platform end-to-end verification on macOS (`.dylib`) and Windows (`.dll`) in addition to the verified Linux/WSL build (`Blood 0.0.25` + `Python 3.12.3`).

## Testing

```bash
pip install -e ".[dev]"
pytest -m "not integration" -v            # fast unit tests (no blood required)
BLOODPY_REQUIRE_INTEGRATION=1 pytest -m integration -v  # live Blood 0.0.25 tests
```

## Release & Publishing

Releases are published via `.github/workflows/publish.yml` using **PyPI Trusted Publishing** (OIDC, no API tokens). Configure a trusted publisher on PyPI/TestPyPI for `publish.yml` (`pypi` / `testpypi` environments), update `[project.urls]` in `pyproject.toml`, bump `version`, and push a matching `vX.Y.Z` tag.

