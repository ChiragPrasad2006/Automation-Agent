"""Read GGUF metadata and size the llama.cpp KV cache exactly.

The benchmark needs to know whether a given (context length, KV quantisation)
pair fits in the available VRAM *before* it spends an hour loading the model.
The KV cache size is fully determined by the GGUF header, so it can be
computed exactly instead of guessed:

    bytes_per_token = n_layer * n_head_kv * head_dim * (size(k) + size(v))

This module implements a minimal, dependency-free GGUF header reader. It only
parses the metadata block and skips over the tensor data, so it stays fast
even for multi-gigabyte models.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Iterable

GGUF_MAGIC = b"GGUF"

# GGUF metadata value type ids.
T_UINT8 = 0
T_INT8 = 1
T_UINT16 = 2
T_INT16 = 3
T_UINT32 = 4
T_INT32 = 5
T_FLOAT32 = 6
T_BOOL = 7
T_STRING = 8
T_ARRAY = 9
T_UINT64 = 10
T_INT64 = 11
T_FLOAT64 = 12

_FIXED_SIZE = {
    T_UINT8: 1,
    T_INT8: 1,
    T_UINT16: 2,
    T_INT16: 2,
    T_UINT32: 4,
    T_INT32: 4,
    T_FLOAT32: 4,
    T_BOOL: 1,
    T_UINT64: 8,
    T_INT64: 8,
    T_FLOAT64: 8,
}

# Bytes per element for the ggml types llama.cpp can use for the KV cache.
# Values are ggml_type_size() / block_size, i.e. the real on-disk footprint.
KV_TYPE_BYTES_PER_ELEMENT = {
    "f32": 4.0,
    "f16": 2.0,
    "bf16": 2.0,
    "q8_0": 34 / 32,
    "q6_K": 210 / 256,
    "q5_K": 176 / 256,
    "q4_K": 144 / 256,
    "q3_K": 110 / 256,
    "q2_K": 84 / 256,
    "q5_1": 24 / 32,
    "q5_0": 22 / 32,
    "q4_1": 20 / 32,
    "iq4_nl": 18 / 32,
    "q4_0": 18 / 32,
    "q3_0": 110 / 256,
    "q2_0": 84 / 256,
}


class GGUFError(RuntimeError):
    """Raised when a file is not a readable GGUF."""


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise GGUFError(f"Unexpected end of file (wanted {size} bytes, got {len(data)})")
    return data


def _read_string(stream: BinaryIO) -> str:
    (length,) = struct.unpack("<Q", _read_exact(stream, 8))
    if length > 1 << 22:  # 4 MiB — no sane metadata string is longer
        raise GGUFError(f"Implausible metadata string length: {length}")
    raw = _read_exact(stream, length)
    return raw.decode("utf-8", errors="replace")


def _read_value(stream: BinaryIO, value_type: int) -> Any:
    if value_type in _FIXED_SIZE:
        raw = _read_exact(stream, _FIXED_SIZE[value_type])
        fmt = {
            T_UINT8: "<B",
            T_INT8: "<b",
            T_UINT16: "<H",
            T_INT16: "<h",
            T_UINT32: "<I",
            T_INT32: "<i",
            T_FLOAT32: "<f",
            T_BOOL: "<B",
            T_UINT64: "<Q",
            T_INT64: "<q",
            T_FLOAT64: "<d",
        }[value_type]
        return struct.unpack(fmt, raw)[0]
    if value_type == T_STRING:
        return _read_string(stream)
    if value_type == T_ARRAY:
        (item_type,) = struct.unpack("<I", _read_exact(stream, 4))
        (count,) = struct.unpack("<Q", _read_exact(stream, 8))
        if item_type in _FIXED_SIZE:
            stream.seek(_FIXED_SIZE[item_type] * count, 1)
            return None
        if item_type == T_STRING:
            for _ in range(count):
                _read_string(stream)
            return None
        if item_type == T_ARRAY:
            for _ in range(count):
                _read_value(stream, T_ARRAY)
            return None
        raise GGUFError(f"Unsupported GGUF array item type: {item_type}")
    raise GGUFError(f"Unsupported GGUF value type: {value_type}")


def read_gguf_metadata(
    path: str | Path,
    keys: Iterable[str] | None = None,
    *,
    max_keys: int | None = None,
) -> dict[str, Any]:
    """Read selected metadata entries from a GGUF file.

    Only the requested keys are decoded; everything else is skipped. The scan
    stops as soon as all requested keys have been found, so the huge tokenizer
    arrays at the end of the metadata block are never walked.
    """
    wanted = set(keys) if keys is not None else None
    found: dict[str, Any] = {}
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"GGUF file not found: {file_path}")

    with file_path.open("rb") as stream:
        if _read_exact(stream, 4) != GGUF_MAGIC:
            raise GGUFError(f"Not a GGUF file: {file_path}")
        version, = struct.unpack("<I", _read_exact(stream, 4))
        if version not in (2, 3):
            raise GGUFError(f"Unsupported GGUF version: {version}")
        _tensor_count, = struct.unpack("<Q", _read_exact(stream, 8))
        kv_count, = struct.unpack("<Q", _read_exact(stream, 8))

        for _ in range(kv_count):
            key = _read_string(stream)
            (value_type,) = struct.unpack("<I", _read_exact(stream, 4))
            if wanted is None or key in wanted:
                found[key] = _read_value(stream, value_type)
                if wanted is not None and wanted.issubset(found.keys()):
                    break
                if max_keys is not None and len(found) >= max_keys:
                    break
            else:
                _read_value(stream, value_type)
    return found


@dataclass(frozen=True)
class GgufArchitecture:
    """The subset of the GGUF header needed to size the KV cache."""

    architecture: str = ""
    name: str = ""
    n_layer: int = 0
    n_head: int = 0
    n_head_kv: int = 0
    n_embd: int = 0
    head_dim: int = 0
    file_size_bytes: int = 0

    @property
    def kv_elements_per_token(self) -> int:
        """K and V elements stored for every token, summed over all layers."""
        return self.n_layer * self.n_head_kv * self.head_dim * 2


def read_architecture(path: str | Path) -> GgufArchitecture:
    """Read the architecture fields of a GGUF model file."""
    file_path = Path(path)
    metadata = read_gguf_metadata(file_path, max_keys=64)
    architecture = str(metadata.get("general.architecture", "") or "")

    def _arch(name: str, default: Any = 0) -> Any:
        return metadata.get(f"{architecture}.{name}", default) if architecture else default

    n_head = int(_arch("attention.head_count", 0) or 0)
    n_head_kv = int(_arch("attention.head_count_kv", n_head) or 0)
    n_embd = int(_arch("embedding_length", 0) or 0)
    key_length = int(_arch("attention.key_length", 0) or 0)
    head_dim = key_length or (n_embd // n_head if n_head else 0)

    return GgufArchitecture(
        architecture=architecture,
        name=str(metadata.get("general.name", "") or ""),
        n_layer=int(_arch("block_count", 0) or 0),
        n_head=n_head,
        n_head_kv=n_head_kv,
        n_embd=n_embd,
        head_dim=head_dim,
        file_size_bytes=file_path.stat().st_size if file_path.exists() else 0,
    )


def kv_type_bytes_per_element(type_name: str) -> float:
    """Bytes per stored element for a ggml KV cache type."""
    key = type_name.strip().lower()
    if key not in KV_TYPE_BYTES_PER_ELEMENT:
        raise KeyError(f"Unknown KV cache type: {type_name}")
    return KV_TYPE_BYTES_PER_ELEMENT[key]


def estimate_kv_cache_bytes(
    architecture: GgufArchitecture,
    *,
    k_type: str = "q8_0",
    v_type: str = "q8_0",
    context_length: int = 0,
) -> int:
    """Exact size of the llama.cpp KV cache for the given context length."""
    if context_length <= 0:
        raise ValueError("context_length must be positive")
    per_element = kv_type_bytes_per_element(k_type) + kv_type_bytes_per_element(v_type)
    elements = architecture.n_layer * architecture.n_head_kv * architecture.head_dim
    if elements <= 0:
        raise ValueError("The GGUF header did not provide a usable architecture")
    return int(context_length * elements * per_element)


def estimate_vram_bytes(
    architecture: GgufArchitecture,
    *,
    k_type: str = "q8_0",
    v_type: str = "q8_0",
    context_length: int = 0,
    overhead_bytes: int = 0,
) -> int:
    """Weights + KV cache + a fixed allowance for the compute buffer."""
    return (
        architecture.file_size_bytes
        + estimate_kv_cache_bytes(
            architecture,
            k_type=k_type,
            v_type=v_type,
            context_length=context_length,
        )
        + overhead_bytes
    )
