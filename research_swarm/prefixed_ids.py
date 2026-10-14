"""Idempotent prefixed identifiers (claim:, source:, attempt:, followup:)."""

from __future__ import annotations

import hashlib
import unicodedata


def strip_repeated_prefix(prefix: str, value: str) -> str:
    """Apply ``prefix:`` at most once. Unprefixed values are left unchanged."""

    marker = f"{prefix}:"
    if not value.startswith(marker):
        return value
    rest = value
    while rest.startswith(marker):
        rest = rest[len(marker) :]
    return f"{prefix}:{rest}" if rest else value


def safe_id(prefix: str, value: str) -> str:
    """Sanitize ``value`` and return ``prefix:rest`` with the prefix applied once."""

    marker = f"{prefix}:"
    rest = value
    while rest.startswith(marker):
        rest = rest[len(marker) :]
    seed = rest if rest else value
    # Contract ids are ASCII [A-Za-z0-9._:-]. str.isalnum() keeps ó.
    decomposed = unicodedata.normalize("NFKD", rest)
    without_marks = "".join(
        character
        for character in decomposed
        if not unicodedata.combining(character)
    )
    clean = "".join(
        character
        if character.isascii() and (character.isalnum() or character in "._:-")
        else "-"
        for character in without_marks
    )
    clean = clean.strip("-._:")
    if not clean:
        clean = hashlib.sha256(seed.encode()).hexdigest()[:16]
    elif len(clean) > 80:
        digest = hashlib.sha256(seed.encode()).hexdigest()[:16]
        clean = f"{clean[:63]}-{digest}"
    return f"{prefix}:{clean}"
