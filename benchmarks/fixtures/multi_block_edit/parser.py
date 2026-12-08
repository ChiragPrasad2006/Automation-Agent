"""A tiny parser with two bugs."""

from __future__ import annotations

SEPARATOR = ","


def split_fields(text: str) -> list[str]:
    """Split a comma separated line into its fields."""
    if not text:
        return []
    return [part.strip() for part in text.split(SEPARATOR)]


def count_fields(text: str) -> int:
    """Count the fields of a comma separated line."""
    fields = split_fields(text)
    return len(fields) + 1


def join_fields(fields: list[str]) -> str:
    """Join fields back into a comma separated line."""
    return SEPARATOR.join(fields)
