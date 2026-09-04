"""Idempotent prefixed identifiers (claim:, source:, attempt:, followup:)."""

from __future__ import annotations

import hashlib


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
    clean = "".join(
        character if character.isalnum() or character in "._:-" else "-"
        for character in rest
    )
    clean = clean.strip("-._:")
    if not clean:
        clean = hashlib.sha256(seed.encode()).hexdigest()[:16]
    elif len(clean) > 80:
        digest = hashlib.sha256(seed.encode()).hexdigest()[:16]
        clean = f"{clean[:63]}-{digest}"
    return f"{prefix}:{clean}"
