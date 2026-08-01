from __future__ import annotations

import argparse
import json
import os
import shutil
from collections.abc import Mapping
from pathlib import Path

from runtime.config import normalize_model_provider, parse_custom_providers


class PreflightError(ValueError):
    """Deployment input is incomplete or still contains a placeholder."""


def _required(env: Mapping[str, str], name: str) -> str:
    value = str(env.get(name, "")).strip()
    if not value:
        raise PreflightError(f"{name} is required")
    if value.startswith("<") or value.endswith(">"):
        raise PreflightError(f"{name} still contains a placeholder")
    return value


def _required_any(env: Mapping[str, str], *names: str) -> str:
    for name in names:
        value = str(env.get(name, "")).strip()
        if value and not value.startswith("<") and not value.endswith(">"):
            return value
    raise PreflightError(f"one of {', '.join(names)} is required")


def _required_non_empty_file(env: Mapping[str, str], name: str) -> Path:
    path = Path(_required(env, name))
    if not path.is_file():
        raise PreflightError(f"{name} does not exist")
    if path.stat().st_size == 0:
        raise PreflightError(f"{name} is empty")
    return path


def _validate_cursor_direct(env: Mapping[str, str]) -> None:
    _required_non_empty_file(env, "HERMES_CURSOR_DIRECT_KEY_FILE")

    api_key_file = str(env.get("CURSOR_API_KEY_FILE", "")).strip()
    access_token_file = str(env.get("CURSOR_ACCESS_TOKEN_FILE", "")).strip()
    if api_key_file and access_token_file:
        raise PreflightError(
            "CURSOR_API_KEY_FILE and CURSOR_ACCESS_TOKEN_FILE cannot both be set"
        )
    if not api_key_file and not access_token_file:
        raise PreflightError(
            "one of CURSOR_API_KEY_FILE, CURSOR_ACCESS_TOKEN_FILE is required"
        )
    if api_key_file:
        _required_non_empty_file(env, "CURSOR_API_KEY_FILE")
    else:
        _required_non_empty_file(env, "CURSOR_ACCESS_TOKEN_FILE")

    refresh_token_file = str(env.get("CURSOR_REFRESH_TOKEN_FILE", "")).strip()
    if refresh_token_file:
        if api_key_file:
            raise PreflightError(
                "CURSOR_REFRESH_TOKEN_FILE requires CURSOR_ACCESS_TOKEN_FILE"
            )
        _required_non_empty_file(env, "CURSOR_REFRESH_TOKEN_FILE")

    node_override = str(env.get("HERMES_CURSOR_DIRECT_NODE", "")).strip()
    if node_override:
        # Absolute/relative path → must exist as a file; bare command name → PATH lookup.
        if "/" in node_override or "\\" in node_override:
            if not Path(node_override).is_file():
                raise PreflightError("HERMES_CURSOR_DIRECT_NODE does not exist")
        elif shutil.which(node_override) is None:
            raise PreflightError(
                f"HERMES_CURSOR_DIRECT_NODE not found on PATH: {node_override}"
            )
    elif shutil.which("node") is None:
        raise PreflightError("node is required")


def _validate_model_provider(env: Mapping[str, str]) -> list[dict[str, object]]:
    custom_raw = str(env.get("HERMES_CUSTOM_PROVIDERS_JSON", "")).strip()
    custom_providers: list[dict[str, object]] = []
    if custom_raw:
        try:
            custom_providers = parse_custom_providers(custom_raw)
        except ValueError as exc:
            raise PreflightError(str(exc)) from exc
        for provider in custom_providers:
            key_env = str(provider.get("key_env", "")).strip()
            if key_env and not str(env.get(key_env, "")).strip():
                raise PreflightError(f"{key_env} is required")

    model_provider = normalize_model_provider(str(env.get("HERMES_MODEL_PROVIDER", "")))
    if model_provider == "openai-api":
        _required(env, "OPENAI_API_KEY")
    elif model_provider == "openai-codex":
        pass
    elif model_provider == "custom":
        openai_base_url = str(env.get("OPENAI_BASE_URL", "")).strip()
        if not openai_base_url and not custom_providers:
            raise PreflightError(
                "OPENAI_BASE_URL or HERMES_CUSTOM_PROVIDERS_JSON is required for custom provider"
            )

    return custom_providers


def validate_environment(
    env: Mapping[str, str] | None = None,
    *,
    require_api_server_key: bool = False,
) -> dict[str, str | int]:
    values = env if env is not None else os.environ
    for name in (
        "DISCORD_BOT_TOKEN",
        "DISCORD_GUILD_ID",
        "DISCORD_GENERAL_CHANNEL_ID",
        "DISCORD_CALENDAR_CHANNEL_ID",
        "HERMES_MODEL",
        "GOOGLE_CALENDAR_ID",
    ):
        _required(values, name)
    _required_any(values, "HERMES_API_KEY", "API_SERVER_KEY")
    if require_api_server_key:
        api_server_key = _required(values, "API_SERVER_KEY")
        if len(api_server_key) < 16:
            raise PreflightError("API_SERVER_KEY must be at least 16 characters")

    _validate_cursor_direct(values)
    custom_providers = _validate_model_provider(values)

    provider_name = str(values.get("CALENDAR_PROVIDER", "google")).strip().lower()
    inline_json = str(values.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")).strip()
    credentials_file = str(values.get("GOOGLE_SERVICE_ACCOUNT_FILE", "")).strip()
    if provider_name not in {"google", "fake"}:
        raise PreflightError("CALENDAR_PROVIDER must be google or fake")
    if provider_name == "fake":
        credential_source = "fake"
    elif inline_json:
        try:
            parsed = json.loads(inline_json)
        except json.JSONDecodeError as exc:
            raise PreflightError("GOOGLE_SERVICE_ACCOUNT_JSON is not valid JSON") from exc
        if not isinstance(parsed, dict) or parsed.get("type") != "service_account":
            raise PreflightError("GOOGLE_SERVICE_ACCOUNT_JSON must be a service account object")
        credential_source = "inline_json"
    elif credentials_file:
        path = Path(credentials_file)
        if not path.is_file():
            raise PreflightError("GOOGLE_SERVICE_ACCOUNT_FILE does not exist")
        credential_source = "file"
    else:
        raise PreflightError(
            "one of GOOGLE_SERVICE_ACCOUNT_JSON or GOOGLE_SERVICE_ACCOUNT_FILE is required"
        )

    if provider_name == "google":
        try:
            from google.auth.transport.requests import AuthorizedSession  # noqa: F401
        except ImportError as exc:
            raise PreflightError(
                "google-auth[requests] is required for CALENDAR_PROVIDER=google; "
                "install google-auth[requests] or ensure runtime requirements are installed"
            ) from exc

    return {
        "calendar_credentials": credential_source,
        "timezone": str(values.get("HERMES_TIMEZONE", "Asia/Tokyo")),
        "cursor_direct": "ready",
        "custom_providers_count": len(custom_providers),
        "model_provider": normalize_model_provider(
            str(values.get("HERMES_MODEL_PROVIDER", ""))
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate minimal Hermes Secretary deployment environment")
    parser.add_argument(
        "--require-api-server-key",
        action="store_true",
        help="Require the strong API_SERVER_KEY used by the loopback Hermes API server.",
    )
    args = parser.parse_args()
    print(
        json.dumps(
            validate_environment(require_api_server_key=args.require_api_server_key),
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
