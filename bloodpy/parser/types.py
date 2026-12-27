"""Blood-to-Python/C-ABI type mapping table aligned with Blood v0.0.25 docs.

Official references (local ``docs/``):
  - ``docs/guide/language.md``: scalar types are ``u8..u64``, ``i8..i64``,
    ``f32``, ``f64``, ``bool``, ``str``, ``()``. Blood has no ``usize``,
    ``isize``, or ``String``.
  - ``docs/guide/ffi.md``: ``[u8]`` and ``mut [u8]`` lower to ``(ptr, size_t)``
    on ``@export`` functions; slice returns are not supported. Raw pointers use
    full paths ``std.ffi.Ptr<T>`` / ``std.ffi.MutPtr<T>`` (wrapped in
    ``Option<...>`` when C may pass ``NULL``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

TypeKind = Literal["scalar", "string", "unit"]

# Verified C-ABI slice and pointer spellings from docs/guide/ffi.md.
STR_ABI_INPUT_SLICE_TYPE: Final[str] = "[u8]"
STR_ABI_OUTPUT_SLICE_TYPE: Final[str] = "mut [u8]"
STR_ABI_RETURN_LEN_TYPE: Final[str] = "i64"
STATUS_SLICE_PARAM_TYPE: Final[str] = "mut [i32]"

# Full std.ffi pointer paths for explicit raw-pointer interop.
FFI_PTR_U8_TYPE: Final[str] = "std.ffi.Ptr<u8>"
FFI_MUT_PTR_U8_TYPE: Final[str] = "std.ffi.MutPtr<u8>"
FFI_OPTION_PTR_U8_TYPE: Final[str] = "Option<std.ffi.Ptr<u8>>"
FFI_OPTION_MUT_PTR_U8_TYPE: Final[str] = "Option<std.ffi.MutPtr<u8>>"

CTYPES_STR_PTR_TYPE: Final[str] = "ctypes.c_char_p"
CTYPES_STR_LEN_TYPE: Final[str] = "ctypes.c_size_t"
CTYPES_MUT_BYTES_PTR_TYPE: Final[str] = "ctypes.c_void_p"
CTYPES_STATUS_SLICE_PTR_TYPE: Final[str] = "ctypes.POINTER(ctypes.c_int32)"

# Non-existent types from Rust/other languages rejected with actionable hints.
FORBIDDEN_TYPE_HINTS: Final[dict[str, str]] = {
    "usize": "Blood has no 'usize' (docs/guide/language.md, docs/guide/ffi.md). Use 'u64' (or std.ffi.CSize for FFI).",
    "isize": "Blood has no 'isize' (docs/guide/language.md). Use 'i64'.",
    "String": "Blood has no 'String' (docs/guide/traps.md). Use 'str' or 'std.bytes.Bytes'.",
    "Substring": "Blood has no 'Substring' (docs/guide/traps.md). Use 'view str' or 'str'.",
    "&str": "Blood does not use Rust '&str' syntax (docs/guide/language.md). Use 'str'.",
}

TYPE_ALIASES: Final[dict[str, str]] = {
    "unit": "()",
}


class ParseError(ValueError):
    """Base exception for Blood source parsing and signature extraction errors."""


class UnsupportedTypeError(ParseError):
    """Raised when an exported Blood function uses an unsupported or non-existent type."""


@dataclass(frozen=True, slots=True)
class TypeSpec:
    """Cross-layer descriptor for a single supported Blood FFI type."""

    blood_type: str
    c_abi_type: str
    ctypes_type: str
    python_type: str
    kind: TypeKind
    signed_int_bounds: tuple[int, int] | None = None

    @property
    def is_string(self) -> bool:
        """Return ``True`` when the type crosses the ABI as UTF-8 byte slices."""
        return self.kind == "string"

    @property
    def is_unit(self) -> bool:
        """Return ``True`` when the type represents ``()`` / Python ``None``."""
        return self.kind == "unit"

    @property
    def is_scalar(self) -> bool:
        """Return ``True`` when the type passes directly by value over C ABI."""
        return self.kind == "scalar"

    @property
    def needs_len_param(self) -> bool:
        """Return ``True`` if passing a value lowers to ``(ptr, size_t)``."""
        return self.kind == "string"

    @property
    def ctypes_param_types(self) -> tuple[str, ...]:
        """Return ``ctypes`` ``argtypes`` entries expanded for this argument."""
        if self.kind == "string":
            return (CTYPES_STR_PTR_TYPE, CTYPES_STR_LEN_TYPE)
        if self.kind == "unit":
            raise UnsupportedTypeError(
                "Unit type '()' cannot be used as an exported function parameter."
            )
        return (self.ctypes_type,)

    @property
    def ctypes_restype(self) -> str:
        """Return the ``ctypes`` ``restype`` expression for this return type."""
        return self.ctypes_type


def _int_spec(blood_type: str, ctypes_type: str, bits: int, *, signed: bool) -> TypeSpec:
    if signed:
        low = -(1 << (bits - 1))
        high = (1 << (bits - 1)) - 1
    else:
        low = 0
        high = (1 << bits) - 1
    return TypeSpec(
        blood_type=blood_type,
        c_abi_type=blood_type,
        ctypes_type=ctypes_type,
        python_type="int",
        kind="scalar",
        signed_int_bounds=(low, high),
    )


TYPE_TABLE: Final[dict[str, TypeSpec]] = {
    # Signed integers (docs/guide/language.md)
    "i8": _int_spec("i8", "ctypes.c_int8", 8, signed=True),
    "i16": _int_spec("i16", "ctypes.c_int16", 16, signed=True),
    "i32": _int_spec("i32", "ctypes.c_int32", 32, signed=True),
    "i64": _int_spec("i64", "ctypes.c_int64", 64, signed=True),
    # Unsigned integers (docs/guide/language.md)
    "u8": _int_spec("u8", "ctypes.c_uint8", 8, signed=False),
    "u16": _int_spec("u16", "ctypes.c_uint16", 16, signed=False),
    "u32": _int_spec("u32", "ctypes.c_uint32", 32, signed=False),
    "u64": _int_spec("u64", "ctypes.c_uint64", 64, signed=False),
    # Floating-point numbers
    "f32": TypeSpec(
        blood_type="f32",
        c_abi_type="f32",
        ctypes_type="ctypes.c_float",
        python_type="float",
        kind="scalar",
    ),
    "f64": TypeSpec(
        blood_type="f64",
        c_abi_type="f64",
        ctypes_type="ctypes.c_double",
        python_type="float",
        kind="scalar",
    ),
    # Boolean
    "bool": TypeSpec(
        blood_type="bool",
        c_abi_type="bool",
        ctypes_type="ctypes.c_bool",
        python_type="bool",
        kind="scalar",
    ),
    # UTF-8 strings: inputs lower as `[u8]` -> `(ptr, size_t)`;
    # returns write into caller-allocated `mut out: [u8]` returning `i64`.
    "str": TypeSpec(
        blood_type="str",
        c_abi_type=STR_ABI_RETURN_LEN_TYPE,
        ctypes_type="ctypes.c_int64",
        python_type="str",
        kind="string",
    ),
    # Unit / void
    "()": TypeSpec(
        blood_type="()",
        c_abi_type="()",
        ctypes_type="None",
        python_type="None",
        kind="unit",
    ),
}


def normalize_blood_type(raw_type: str) -> str:
    """Collapse surrounding/internal whitespace around a Blood type expression."""
    cleaned = " ".join(raw_type.strip().split())
    if cleaned in ("( )", "()"):
        return "()"
    if cleaned.startswith("& "):
        cleaned = "&" + cleaned[2:].strip()
    return TYPE_ALIASES.get(cleaned, cleaned)


def list_supported_types() -> tuple[str, ...]:
    """Return canonical Blood type names supported in v0.1 C ABI mode."""
    return tuple(TYPE_TABLE.keys())


def is_supported_type(raw_type: str) -> bool:
    """Return ``True`` if ``raw_type`` can be mapped across the C ABI boundary."""
    return normalize_blood_type(raw_type) in TYPE_TABLE


def resolve_type(raw_type: str, *, allow_unit: bool = True) -> TypeSpec:
    """Look up the :class:`TypeSpec` for a Blood type annotation."""
    if not raw_type or not raw_type.strip():
        raise UnsupportedTypeError("Blood type annotation must not be empty.")

    normalized = normalize_blood_type(raw_type)
    hint = FORBIDDEN_TYPE_HINTS.get(normalized)
    if hint is not None:
        raise UnsupportedTypeError(f"Unsupported type {normalized!r}: {hint}")

    spec = TYPE_TABLE.get(normalized)
    if spec is None:
        supported = ", ".join(list_supported_types())
        raise UnsupportedTypeError(
            f"Unsupported Blood FFI type {raw_type.strip()!r}. "
            f"Supported types in v0.1 (abi='c'): {supported}."
        )
    if spec.is_unit and not allow_unit:
        raise UnsupportedTypeError(
            f"Unit type {raw_type.strip()!r} cannot be used as a function parameter."
        )
    return spec
