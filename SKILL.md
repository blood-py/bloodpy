---
name: bloodpy
description: Build, configure, and extend Blood-to-Python native modules using the bloodpy PEP 517 build backend and CLI toolchain (Blood v0.0.25, cdylib, abi = "c" with ctypes in v0.1).
---

# bloodpy Skill

Use this guide when maintaining or extending `bloodpy` or Blood-backed Python packages.

## Verified Blood v0.0.25 Conventions

- **Manifests**: omit trailing commas between fields on separate lines.
  - `package.blood`: `Package { name: "...", version: "0.1.0" }` with `ffi: Ffi { symbols: [...] }` when exporting symbols (plain packages like `bloodpy_rt` need no `ffi` field) and local deps `Dep { name: "...", source: .Path { path: "..." } }`.
  - `workspace.blood`: `Workspace { toolchain: "0.0.25" members: ["bloodpy_rt", "shim", "user_pkg"] }`. Every member and `.Path` dep must remain strictly inside the workspace checkout directory.
- **Namespaces & access**: files declare `namespace <pkg>` and qualify calls with dots (`.`), never Rust `::`.
- **Types**: use `u8..u64`, `i8..i64`, `f32`, `f64`, `bool`, `str`, `()`, and `std.bytes.Bytes`. Blood has no `usize`, `isize`, `String`, `Substring`, or `&str`.
- **String interpolation**: use `"$name"` for bare locals, `"${expr}"` only for field/compound expressions.
- **Exports & C layout**: use `@export("c_symbol")` (string symbol name) and `@repr(C)` for structs (`@derive(abi.C)` is only for generating C headers).
- **Slices & string ABI**: `[u8]` / `mut [u8]` / `mut [i32]` lower to `(ptr, size_t)`; slice returns are unsupported. `bloodpy` uses caller-allocated `mut bloodpy_out: [u8]` (returning `i64` required byte length or negative error code) and `std.text.from_utf8_slice`, requiring zero `std.Unsafe`.
- **Raw pointers (when needed)**: full paths `std.ffi.Ptr<T>` / `std.ffi.MutPtr<T>` (wrap in `Option<...>` if C may pass `NULL`), `std.ffi.CSize.from_u64`/`to_u64`.
- **Effects vs errors**:
  - `needs { S }` declares services; `@export` functions cannot declare non-extern `needs`. Wire concrete layers via `[tool.bloodpy.providers]` (`provide { Layer } { ... }`).
  - `fails { E }` declares typed errors raised with `fail .Variant` (for enum errors) and caught at the `@export` boundary with `try { ... } catch { ... }` into explicit status codes (traps skip `defer` blocks).
- **Traps & `--rt-prefix`**: `bloodpy` passes `--rt-prefix <name>` (default `bloodpy_<module_name>`) and checks `<rt_prefix>_last_trap_code()` (0 = success) and `<rt_prefix>_last_trap_msg()` immediately on the same thread after every exported call.
- **Build CLI**: `blood build _bloodpy_shim --emit cdylib [--emit-header <h>] [--rt-prefix <name>] [--release|--dev] [--target <triple>] -o <out>`, with `BLOOD_CPU=generic` for portable Linux x86-64 release wheels and `BLOOD_CC` for `clang` 16+.
- **Version pin**: `TESTED_BLOOD_VERSION = "0.0.25"`, bypassable via `BLOODPY_UNTESTED_BLOOD=1`.

## Architecture Rules

1. Keep ABI strategies isolated (`bloodpy/codegen/c_abi/` vs `bloodpy/codegen/cpython_abi/`).
2. Keep `CPYTHON_ABI_NOT_IMPLEMENTED_MSG` in `bloodpy/config.py` (no reverse imports from `bloodpy`).
3. Keep external runtime dependencies minimal (`packaging>=23.0` only; wheels built via stdlib `zipfile`, `hashlib`, `base64`).
4. Never modify `docs/` or `skills/`, and keep them excluded from the built wheel via `[tool.setuptools.packages.find] include = ["bloodpy*"]`.
5. Keep generated staging completely inside `build/bloodpy/` (`bloodpy_rt`, `shim`, `user_pkg`).
6. Mark any API not verbatim verified against local `docs/guide/ffi.md` with `TODO(blood-verify)`.
