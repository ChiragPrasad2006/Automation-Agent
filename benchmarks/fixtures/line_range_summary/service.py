"""A small service used by the line-range benchmark task."""

from __future__ import annotations

import hashlib
import json

DEFAULT_TIMEOUT = 30


def normalise(record: dict[str, object]) -> dict[str, object]:
    """Lower-case the keys of a record and drop the empty ones."""
    cleaned: dict[str, object] = {}
    for key, value in record.items():
        if value in (None, ""):
            continue
        cleaned[str(key).lower()] = value
    return cleaned


def fingerprint(record: dict[str, object]) -> str:
    """A stable hash of a normalised record."""
    payload = json.dumps(normalise(record), sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def describe(record: dict[str, object]) -> str:
    """A one-line description of a record."""
    cleaned = normalise(record)
    return f"{len(cleaned)} fields, fingerprint {fingerprint(record)}"


def merge(records: list[dict[str, object]]) -> dict[str, object]:
    """Merge every record into one dictionary."""
    merged: dict[str, object] = {}
    for record in records:
        merged.update(normalise(record))
    return merged


def is_complete(record: dict[str, object]) -> bool:
    """Whether the record carries the mandatory fields."""
    cleaned = normalise(record)
    return "id" in cleaned and "name" in cleaned
