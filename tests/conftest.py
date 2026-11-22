import pytest


@pytest.fixture(autouse=True)
def _isolate_hermes_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep plugins from persisting state into the developer's real ``$HERMES_HOME``."""
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.delenv("SECRETARY_ROUTER_STATE_DB", raising=False)
