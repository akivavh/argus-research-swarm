from __future__ import annotations

import pytest

from research_swarm.source_origin import claim_verification_class, source_origin


@pytest.mark.parametrize(
    "url",
    [
        "https://api.fxtwitter.com/bcherny/status/2114884479965929643",
        "https://fxtwitter.com/bcherny/status/2114884479965929643",
        "https://vxtwitter.com/bcherny/status/2114884479965929643",
        "https://fixupx.com/bcherny/status/2114884479965929643",
    ],
)
def test_x_mirror_hosts_are_x(url: str) -> None:
    assert source_origin(url) == "x"


def test_lookalike_host_stays_web() -> None:
    assert source_origin("https://notfxtwitter.com/a/status/1") == "web"


def _source(source_id: str, url: str, **extra: object) -> dict:
    return {"source_id": source_id, "url": url, "access_state": "retrieved", **extra}


def _packet(source_id: str) -> dict:
    return {
        "claim_id": "c1",
        "source_id": source_id,
        "relation": "supports",
        "retrieved": True,
        "citation": {"artifact_sha256": "a" * 64},
    }


def test_claim_resting_on_a_mirror_post_is_only_x() -> None:
    sources = [_source("s1", "https://api.fxtwitter.com/a/status/1")]

    assert claim_verification_class("c1", evidence=[_packet("s1")], sources=sources) == "only_x"


def test_mirror_lead_verified_on_the_web_is_x_verified_web() -> None:
    sources = [
        _source("s1", "https://api.fxtwitter.com/a/status/1"),
        _source("s2", "https://docs.example.org/page", discovered_via="s1"),
    ]

    assert claim_verification_class("c1", evidence=[_packet("s2")], sources=sources) == "x_verified_web"
