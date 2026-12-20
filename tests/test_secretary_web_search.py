"""Researcher keeps the native web tool and backs up Tavily with Parallel."""

import importlib.util
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from _support import REPO_ROOT
from runtime.config import RuntimeSettings, write_configs


PLUGIN = "secretary_web_search"
QUERY = "Python datetime documentation"
TAVILY_FAILURE = {"success": False, "error": "Tavily returned HTTP 429"}


def _success(hits):
    return {"success": True, "data": {"web": hits}}


@pytest.fixture
def backends(monkeypatch):
    tavily = Mock()
    parallel = Mock()
    secrets = {"TAVILY_API_KEY": "test-tavily", "PARALLEL_API_KEY": "test-parallel"}
    for name, members in {
        "agent.web_search_provider": {"WebSearchProvider": object, "get_provider_env": secrets.get},
        "agent.web_search_registry": {"get_provider": {"tavily": tavily, "parallel": parallel}.get},
        "tools.context": {"is_interrupted": lambda: False},
    }.items():
        module = ModuleType(name)
        vars(module).update(members)
        monkeypatch.setitem(sys.modules, name, module)

    spec = importlib.util.spec_from_file_location(PLUGIN, REPO_ROOT / "plugins" / PLUGIN / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    register = Mock()
    module.register(SimpleNamespace(register_web_search_provider=register))
    register.assert_called_once()
    provider = register.call_args.args[0]
    return SimpleNamespace(provider=provider, secrets=secrets, tavily=tavily, parallel=parallel)


@pytest.mark.parametrize("hits", [[], [{"url": "https://docs.python.org/"}]])
def test_tavily_success_is_not_retried(backends, hits):
    backends.tavily.search.return_value = _success(hits)

    assert backends.provider.search(QUERY, 3) == _success(hits)
    backends.tavily.search.assert_called_once_with(QUERY, 3)
    backends.parallel.search.assert_not_called()


@pytest.mark.parametrize("raises", [False, True])
def test_tavily_failure_routes_to_parallel(backends, raises):
    if raises:
        backends.tavily.search.side_effect = TimeoutError()
    else:
        backends.tavily.search.return_value = TAVILY_FAILURE
    hits = [{"url": "https://docs.python.org/"}]
    backends.parallel.search.return_value = _success(hits)

    assert backends.provider.search(QUERY, 3) == _success(hits)
    backends.parallel.search.assert_called_once_with(QUERY, 3)


@pytest.mark.parametrize("result", [
    _success([{"url": "https://docs.python.org/"}]),
    _success([]),
    {"success": False, "error": "Parallel returned HTTP 503"},
])
def test_parallel_only_skips_tavily(backends, result):
    del backends.secrets["TAVILY_API_KEY"]
    backends.parallel.search.return_value = result

    assert backends.provider.search(QUERY, 3) == result
    backends.tavily.search.assert_not_called()
    backends.parallel.search.assert_called_once_with(QUERY, 3)


def test_missing_parallel_key_keeps_the_tavily_error(backends):
    del backends.secrets["PARALLEL_API_KEY"]
    backends.tavily.search.return_value = TAVILY_FAILURE

    assert backends.provider.search(QUERY) == TAVILY_FAILURE
    backends.parallel.search.assert_not_called()


def test_both_backends_failing_returns_a_clean_error(backends):
    backends.tavily.search.return_value = TAVILY_FAILURE
    backends.parallel.search.return_value = {"success": False, "error": "Parallel returned HTTP 503"}

    assert backends.provider.search(QUERY) == {
        "success": False, "error": "Tavily and Parallel web search both failed.",
    }


def test_interrupted_search_does_not_retry(backends):
    interrupted = {"success": False, "error": "Interrupted"}
    backends.tavily.search.return_value = interrupted

    assert backends.provider.search(QUERY) == interrupted
    backends.parallel.search.assert_not_called()


def test_rendered_backend_and_plugin_are_researcher_only(tmp_path):
    source = tmp_path / "plugins" / PLUGIN
    source.mkdir(parents=True)
    settings = RuntimeSettings("guild-1", "general-1", "calendar-1")

    write_configs(tmp_path, settings)
    write_configs(tmp_path, settings)

    for path in [tmp_path / "config.yaml", *tmp_path.glob("profiles/*/config.yaml")]:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        researcher = path.parent.name == "researcher"
        assert (PLUGIN in config["plugins"]["enabled"]) == researcher
        assert (config.get("web", {}).get("search_backend") == "secretary-web-search") == researcher
        assert PLUGIN not in config["toolsets"]
        if researcher:
            assert "web" in config["toolsets"]
            assert (path.parent / "plugins" / PLUGIN).resolve() == source
