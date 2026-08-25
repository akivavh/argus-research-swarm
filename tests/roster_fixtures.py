"""Shared offline roster fixture for controlled tests (no provider calls)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from research_swarm.profiles import ProfileRegistry, ProfileRegistryError
from research_swarm.roster import build_roster
from tests.test_specialist_profiles import profile as make_profile

# Real snapshot so CLIENT_SELECTED supervise can resolve and archive a method.
MINIMAL_ROSTER_PROFILE: dict[str, Any] = make_profile(
    profile_id="test-generic-kernel",
    version="1.0.0",
    state="CANDIDATE",
    capability="DISCOVERY",
    required_inputs=[],
)


def minimal_qualified_roster(
    *,
    roster_id: str = "test-single-roster",
    client_kind: str = "CLI",
    client_name: str = "offline-test",
) -> dict[str, Any]:
    snapshot = MINIMAL_ROSTER_PROFILE
    return build_roster(
        roster_id=roster_id,
        topology="SINGLE",
        selecting_client={"client_kind": client_kind, "client_name": client_name},
        members=[
            {
                "member_id": "principal",
                "profile_id": snapshot["profile_id"],
                "profile_version": snapshot["version"],
                "profile_content_sha256": snapshot["content_sha256"],
                "qualification_state": snapshot["qualification_state"],
                "mission": snapshot["mission"],
                "focus": "Answer the request with retained evidence or an explicit gap.",
                "starter_queries": ["controlled offline query"],
            }
        ],
        selection_reason="Offline test roster; not a live qualification claim.",
        candidate_experimental_acknowledgement=True,
        candidate_acknowledgement_reason=(
            "Controlled fixture acknowledgement for test-generic-kernel CANDIDATE."
        ),
    )


def ensure_minimal_roster_profile(root: str | Path) -> dict[str, Any]:
    """Register the minimal roster profile into a service archive root."""

    registry = ProfileRegistry(Path(root) / "profile-registry")
    snapshot = MINIMAL_ROSTER_PROFILE
    try:
        existing = registry.get(snapshot["profile_id"], snapshot["version"])
        if existing.snapshot["content_sha256"] == snapshot["content_sha256"]:
            return snapshot
    except ProfileRegistryError:
        pass
    registry.register(snapshot)
    return snapshot
