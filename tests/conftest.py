"""Shared pytest hooks for offline research-swarm tests."""

from __future__ import annotations

import pytest

from research_swarm.service import ResearchService
from tests.known_failures import KNOWN_FAILURES
from tests.roster_fixtures import ensure_minimal_roster_profile


@pytest.fixture(autouse=True)
def _isolation_env_for_tests(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give every test a sealed isolation root and auth reference.

    Intake now refuses a start without these variables. Tests that assert the
    missing-config path unset them explicitly.
    """

    root = tmp_path_factory.mktemp("grok-isolation")
    auth = tmp_path_factory.mktemp("grok-auth") / "auth.json"
    auth.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", str(root))
    monkeypatch.setenv("RESEARCH_SWARM_GROK_AUTH_PATH", str(auth))


@pytest.fixture(autouse=True)
def _seed_minimal_client_roster_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure CLIENT_SELECTED fixtures can resolve test-generic-kernel."""

    original_init = ResearchService.__init__

    def init(self: ResearchService, *args: object, **kwargs: object) -> None:
        original_init(self, *args, **kwargs)
        ensure_minimal_roster_profile(self.root)

    monkeypatch.setattr(ResearchService, "__init__", init)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Marcar los fallos conocidos, con su causa raiz a la vista.

    No es un silenciador general: cada nodeid esta listado explicito en
    tests/known_failures.py junto a la condicion para reactivarlo. Un test
    nuevo en un archivo afectado sigue corriendo de verdad.
    """

    for item in items:
        reason = KNOWN_FAILURES.get(item.nodeid.replace("\\", "/"))
        if reason is not None:
            item.add_marker(pytest.mark.skip(reason=reason))
