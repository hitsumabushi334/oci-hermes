"""Researcher search backed by Tavily with a keyed Parallel fallback."""

from agent.web_search_provider import WebSearchProvider, get_provider_env
from agent.web_search_registry import get_provider
from tools.context import is_interrupted


class SecretaryWebSearch(WebSearchProvider):
    name = "secretary-web-search"
    display_name = "Tavily with Parallel backup"

    def is_available(self) -> bool:
        return bool(get_provider_env("TAVILY_API_KEY") or get_provider_env("PARALLEL_API_KEY"))

    def search(self, query: str, limit: int = 5) -> dict:
        parallel_key = get_provider_env("PARALLEL_API_KEY")
        if parallel_key and not get_provider_env("TAVILY_API_KEY"):
            return self._search("parallel", query, limit)

        primary = self._search("tavily", query, limit)
        if primary.get("success") or is_interrupted() or primary.get("error") == "Interrupted":
            return primary
        if not parallel_key:
            return primary

        backup = self._search("parallel", query, limit)
        if backup.get("success") or backup.get("error") == "Interrupted":
            return backup
        return {"success": False, "error": "Tavily and Parallel web search both failed."}

    @staticmethod
    def _search(backend: str, query: str, limit: int) -> dict:
        provider = get_provider(backend)
        if provider is not None:
            try:
                return provider.search(query, limit)
            except Exception:
                pass
        return {"success": False, "error": f"{backend.title()} web search failed."}


def register(ctx) -> None:
    ctx.register_web_search_provider(SecretaryWebSearch())
