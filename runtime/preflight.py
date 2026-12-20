from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

import runtime.config as runtime_config


class PreflightError(ValueError):
    """Deployment input is incomplete or still contains a placeholder."""

_CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
_ALLOWED_PROVIDERS = runtime_config.ALLOWED_PROVIDERS
_VERSIONS_LOCK_PATH = _CONFIG_DIR.parent / "versions.lock.yml"
_HERMES_VERSION_TIMEOUT_SECONDS = 10
REQUIRED_SUBCOMMANDS = (
    ("profile",),
    ("plugins",),
    ("gateway",),
    ("cron",),
    ("config",),
    ("logs",),
    ("computer-use", "screen"),
)


def _lock_hermes_pin() -> tuple[str, str, str]:
    document = _load_yaml_document(_VERSIONS_LOCK_PATH, "versions.lock.yml")
    hermes = document.get("hermes")
    if not isinstance(hermes, Mapping):
        raise PreflightError("versions.lock.yml must define a hermes mapping")

    values: list[str] = []
    for field in ("version", "release", "commit"):
        value = str(hermes.get(field, "")).strip()
        if not value:
            raise PreflightError(f"versions.lock.yml hermes.{field} is required")
        values.append(value)
    return values[0], values[1], values[2].lower()


def _pin_token_matches(output: str, expected: str, *, allow_v_prefix: bool = False) -> bool:
    prefix = "v?" if allow_v_prefix else ""
    pattern = rf"(?<![0-9A-Za-z_.-]){prefix}{re.escape(expected)}(?![0-9A-Za-z_.-])"
    return re.search(pattern, output, flags=re.IGNORECASE) is not None


def _validate_hermes_binary(
    binary: str,
    *,
    expected_version: str,
    expected_release: str,
) -> str:
    resolved_binary = binary
    binary_path = Path(binary).expanduser()
    if not binary_path.is_file():
        resolved_binary = shutil.which(binary) or ""
    if not resolved_binary:
        raise PreflightError(
            f"HERMES_BIN does not exist or is not executable: {binary}"
        )

    try:
        completed = subprocess.run(
            [resolved_binary, "--version"],
            check=False,
            capture_output=True,
            text=True,
            timeout=_HERMES_VERSION_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PreflightError(f"could not execute HERMES_BIN for version check: {exc}") from exc
    if completed.returncode != 0:
        output = (completed.stdout or "") + (completed.stderr or "")
        raise PreflightError(
            f"HERMES_BIN --version failed with exit code {completed.returncode}: "
            f"{output.strip()}"
        )

    output = f"{completed.stdout or ''}\n{completed.stderr or ''}"
    version_match = re.search(
        r"\bHermes(?:\s+Agent)?\s+v?([0-9]+(?:\.[0-9]+)+)\b",
        output,
        flags=re.IGNORECASE,
    )
    if version_match and version_match.group(1) != expected_version:
        raise PreflightError(
            f"Hermes version mismatch: expected {expected_version}, "
            f"got {version_match.group(1)}"
        )
    if not _pin_token_matches(output, expected_version, allow_v_prefix=True):
        raise PreflightError(
            f"Hermes version mismatch: expected {expected_version}; "
            "HERMES_BIN --version did not report the pinned version"
        )

    release_match = re.search(
        r"\brelease(?:\s+date)?\s*[:=]?\s*v?([0-9]{4}\.[0-9]+\.[0-9]+)\b",
        output,
        flags=re.IGNORECASE,
    )
    if release_match and release_match.group(1) != expected_release.removeprefix("v"):
        raise PreflightError(
            f"Hermes release mismatch: expected {expected_release}, "
            f"got {release_match.group(1)}"
        )
    if not _pin_token_matches(output, expected_release.removeprefix("v"), allow_v_prefix=True):
        raise PreflightError(
            f"Hermes release mismatch: expected {expected_release}; "
            "HERMES_BIN --version did not report the pinned release"
        )
    return resolved_binary


def _read_hermes_source_commit(env: Mapping[str, str]) -> str:
    configured_commit = str(env.get("HERMES_SOURCE_COMMIT", "")).strip()
    if configured_commit:
        return configured_commit

    source = str(env.get("HERMES_SRC", "")).strip()
    if not source:
        raise PreflightError(
            "HERMES_SOURCE_COMMIT or HERMES_SRC is required to verify Hermes commit"
        )
    source_path = Path(source).expanduser()
    if not source_path.is_dir():
        raise PreflightError(f"HERMES_SRC does not exist: {source}")
    try:
        completed = subprocess.run(
            ["git", "-C", str(source_path), "rev-parse", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            timeout=_HERMES_VERSION_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PreflightError(f"could not read Hermes source commit: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise PreflightError(f"could not read Hermes source commit: {detail}")
    commit = (completed.stdout or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
        raise PreflightError("git -C HERMES_SRC returned an invalid Hermes commit")
    return commit


def validate_hermes_capabilities(env: Mapping[str, str] | None = None) -> None:
    """Verify the configured Hermes binary exposes the required CLI commands."""
    values = env if env is not None else os.environ
    binary = str(values.get("HERMES_BIN", "")).strip()
    if not binary:
        return

    binary_path = Path(binary).expanduser()
    binary_available = binary_path.is_file() or shutil.which(binary) is not None
    for subcommand in REQUIRED_SUBCOMMANDS:
        command_name = " ".join(subcommand)
        try:
            completed = subprocess.run(
                [binary, *subcommand, "--help"],
                check=False,
                capture_output=True,
                text=True,
                timeout=_HERMES_VERSION_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            if (
                not binary_available
                and str(values.get("HERMES_PREFLIGHT_ALLOW_MISSING", "")).strip() == "1"
            ):
                return
            raise PreflightError(
                f"could not execute HERMES_BIN for capability check "
                f"({command_name}): {exc}"
            ) from exc
        if completed.returncode != 0:
            output = (completed.stdout or "") + (completed.stderr or "")
            raise PreflightError(
                f"Hermes capability check failed for {command_name} with exit code "
                f"{completed.returncode}: {output.strip()}"
            )


def validate_hermes_version(env: Mapping[str, str] | None = None) -> None:
    """Verify the configured Hermes binary and source match versions.lock.yml."""
    values = env if env is not None else os.environ
    binary = str(values.get("HERMES_BIN", "")).strip()
    if not binary:
        return

    expected_version, expected_release, expected_commit = _lock_hermes_pin()
    binary_path = Path(binary).expanduser()
    binary_available = binary_path.is_file() or shutil.which(binary) is not None
    try:
        _validate_hermes_binary(
            binary,
            expected_version=expected_version,
            expected_release=expected_release,
        )
    except PreflightError:
        if (
            not binary_available
            and str(values.get("HERMES_PREFLIGHT_ALLOW_MISSING", "")).strip() == "1"
        ):
            return
        raise

    actual_commit = _read_hermes_source_commit(values)
    if actual_commit.lower() != expected_commit:
        raise PreflightError(
            f"Hermes commit mismatch: expected {expected_commit}, got {actual_commit}"
        )

_LEGACY_PROVIDER_MAP = {
    "openai-api": "opencodex",
    "openai-codex": "opencodex",
    "custom": "opencodex",
}


def _load_yaml_document(path: Path, label: str) -> Mapping[str, Any]:
    try:
        with path.open(encoding="utf-8") as handle:
            parsed = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        raise PreflightError(f"{label} could not be loaded: {exc}") from exc
    if not isinstance(parsed, Mapping):
        raise PreflightError(f"{label} must contain a YAML mapping")
    return parsed


def _load_registry_document(helper_name: str, path: Path, label: str) -> Mapping[str, Any]:
    helper = getattr(runtime_config, helper_name, None)
    if callable(helper):
        try:
            parsed = helper()
        except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
            raise PreflightError(f"{label} could not be loaded: {exc}") from exc
        if not isinstance(parsed, Mapping):
            raise PreflightError(f"{label} must contain a YAML mapping")
        return parsed
    return _load_yaml_document(path, label)


def _load_registry() -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    models = _load_registry_document(
        "load_models_doc",
        _CONFIG_DIR / "models.yml",
        "config/models.yml",
    )
    profiles = _load_registry_document(
        "load_profiles_doc",
        _CONFIG_DIR / "profiles.yml",
        "config/profiles.yml",
    )
    return models, profiles


def _profile_ids(profiles_doc: Mapping[str, Any]) -> list[str]:
    helper = getattr(runtime_config, "list_profile_ids", None)
    if callable(helper):
        try:
            raw_ids = helper(profiles_doc)
        except (TypeError, ValueError, KeyError) as exc:
            raise PreflightError(f"profiles.yml profile registry is invalid: {exc}") from exc
        if not isinstance(raw_ids, (list, tuple)):
            raise PreflightError("profiles.yml profile registry must be a list")
        profile_ids = [str(profile_id).strip() for profile_id in raw_ids]
    else:
        profiles = profiles_doc.get("profiles")
        if not isinstance(profiles, Mapping):
            raise PreflightError("config/profiles.yml must define profiles")
        profile_ids = [str(profile_id).strip() for profile_id in profiles]
    if not profile_ids or any(not profile_id for profile_id in profile_ids):
        raise PreflightError("config/profiles.yml must define at least one profile")
    return profile_ids


def _deep_merge(
    base: Mapping[str, Any],
    override: Mapping[str, Any],
) -> dict[str, Any]:
    merged: dict[str, Any] = {str(key): deepcopy(value) for key, value in base.items()}
    for key, value in override.items():
        current = merged.get(str(key))
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            merged[str(key)] = _deep_merge(current, value)
        else:
            merged[str(key)] = deepcopy(value)
    return merged


def _effective_policy(
    profile_id: str,
    models_doc: Mapping[str, Any],
) -> Mapping[str, Any]:
    helper = getattr(runtime_config, "effective_model_policy", None)
    if callable(helper):
        try:
            policy = helper(profile_id, models_doc)
        except TypeError:
            policy = helper(profile_id)
        except (ValueError, KeyError, TypeError) as exc:
            raise PreflightError(
                f"profile {profile_id} model policy is invalid: {exc}"
            ) from exc
        if not isinstance(policy, Mapping):
            raise PreflightError(f"profile {profile_id} model policy must be a mapping")
        return policy

    defaults = models_doc.get("profile_model_defaults")
    if not isinstance(defaults, Mapping) or not defaults:
        raise PreflightError("config/models.yml must define profile_model_defaults")
    overrides = models_doc.get("profile_model_overrides", {})
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, Mapping):
        raise PreflightError("config/models.yml profile_model_overrides must be a mapping")
    override = overrides.get(profile_id, {})
    if override is None:
        override = {}
    if not isinstance(override, Mapping):
        raise PreflightError(f"profile {profile_id} model override must be a mapping")
    return _deep_merge(defaults, override)


def _resolve_model_block(
    profile_id: str,
    models_doc: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    helper = getattr(runtime_config, "resolve_model_block", None)
    if not callable(helper):
        return None
    try:
        block = helper(profile_id, models_doc)
    except TypeError:
        block = helper(profile_id)
    except (ValueError, KeyError, TypeError) as exc:
        raise PreflightError(
            f"profile {profile_id} model provider resolution failed: {exc}"
        ) from exc
    if not isinstance(block, Mapping):
        raise PreflightError(f"profile {profile_id} model block must be a mapping")
    return block


def _validate_model_registry() -> tuple[int, str, set[str]]:
    models_doc, profiles_doc = _load_registry()
    defaults = models_doc.get("profile_model_defaults")
    if not isinstance(defaults, Mapping) or not defaults:
        raise PreflightError("config/models.yml must define profile_model_defaults")
    default_alias = str(defaults.get("default_alias", "")).strip()
    if not default_alias:
        raise PreflightError("config/models.yml profile_model_defaults.default_alias is required")

    providers = models_doc.get("providers")
    aliases = models_doc.get("model_aliases")
    if not isinstance(providers, Mapping) or not providers:
        raise PreflightError("config/models.yml must define providers")
    if not isinstance(aliases, Mapping) or not aliases:
        raise PreflightError("config/models.yml must define model_aliases")

    # v3 policy/profiles.yml owns routing and capabilities, while the bootstrap
    # config registry still owns model defaults used by this preflight check.
    config_profiles_doc: Mapping[str, Any] = {}
    if "profile_defaults" not in profiles_doc:
        config_profiles_doc = _load_yaml_document(_CONFIG_DIR / "profiles.yml", "config/profiles.yml")
    profile_defaults = profiles_doc.get("profile_defaults")
    if not isinstance(profile_defaults, Mapping):
        profile_defaults = config_profiles_doc.get("profile_defaults", {})
    if not isinstance(profile_defaults, Mapping):
        raise PreflightError("config/profiles.yml profile_defaults must be a mapping")
    profiles = profiles_doc.get("profiles")
    if not isinstance(profiles, Mapping):
        raise PreflightError("config/profiles.yml must define profiles")
    config_profiles = config_profiles_doc.get("profiles", {})
    if not isinstance(config_profiles, Mapping):
        config_profiles = {}

    profile_ids = _profile_ids(profiles_doc)
    first_provider = ""
    used_providers: set[str] = set()
    for profile_id in profile_ids:
        profile = profiles.get(profile_id)
        if not isinstance(profile, Mapping):
            raise PreflightError(f"config/profiles.yml profile {profile_id} must be a mapping")
        config_profile = config_profiles.get(profile_id, {})
        if not isinstance(config_profile, Mapping):
            config_profile = {}
        model_profile = {**config_profile, **profile}

        policy = _effective_policy(profile_id, models_doc)
        alias_name = str(policy.get("default_alias", "")).strip()
        if not alias_name:
            raise PreflightError(f"profile {profile_id} effective default_alias is required")
        alias = aliases.get(alias_name)
        if not isinstance(alias, Mapping):
            raise PreflightError(
                f"profile {profile_id} references unknown model alias: {alias_name}"
            )
        provider_id = str(alias.get("provider_id", "")).strip().lower()
        if not str(alias.get("upstream_model", "")).strip():
            raise PreflightError(f"model alias {alias_name} upstream_model is required")
        if not provider_id:
            raise PreflightError(f"model alias {alias_name} provider_id is required")
        if provider_id not in _ALLOWED_PROVIDERS:
            raise PreflightError(f"unknown model provider: {provider_id}")
        provider = providers.get(provider_id)
        if not isinstance(provider, Mapping):
            raise PreflightError(
                f"model alias {alias_name} references unknown provider: {provider_id}"
            )
        if provider.get("enabled") is not True:
            raise PreflightError(f"model provider {provider_id} is disabled")
        if not str(provider.get("base_url", "")).strip():
            raise PreflightError(f"model provider {provider_id} base_url is required")
        if not str(provider.get("api_mode", "")).strip():
            raise PreflightError(f"model provider {provider_id} api_mode is required")

        classification = model_profile.get(
            "default_classification",
            model_profile.get(
                "classification_ceiling",
                profile_defaults.get("default_classification", "CONFIDENTIAL"),
            ),
        )
        classification = str(classification or "").strip().upper()
        if not classification:
            raise PreflightError(f"profile {profile_id} default_classification is required")
        allowed_classifications = alias.get("allowed_classifications")
        if not isinstance(allowed_classifications, (list, tuple)):
            raise PreflightError(
                f"model alias {alias_name} allowed_classifications is required"
            )
        normalized_classifications = {
            str(item).strip().upper() for item in allowed_classifications
        }
        if classification not in normalized_classifications:
            raise PreflightError(
                f"profile {profile_id} classification {classification} is not allowed "
                f"for model alias {alias_name}"
            )

        allowed_model_providers = model_profile.get(
            "allowed_model_providers",
            profile_defaults.get("allowed_model_providers"),
        )
        if allowed_model_providers is not None and not isinstance(
            allowed_model_providers, (list, tuple)
        ):
            raise PreflightError(
                f"profile {profile_id} allowed_model_providers must be a list"
            )
        if isinstance(allowed_model_providers, (list, tuple)):
            normalized_providers = {
                str(item).strip().lower() for item in allowed_model_providers
            }
            if provider_id not in normalized_providers:
                raise PreflightError(
                    f"profile {profile_id} does not allow model provider {provider_id}"
                )

        resolved_block = _resolve_model_block(profile_id, models_doc)
        if resolved_block is not None:
            if not str(resolved_block.get("default", "")).strip():
                raise PreflightError(f"profile {profile_id} resolved model is empty")
            if str(resolved_block.get("provider", "")).strip().lower() != provider_id:
                raise PreflightError(
                    f"profile {profile_id} resolved provider does not match alias {alias_name}"
                )
            if not str(resolved_block.get("api_mode", "")).strip():
                raise PreflightError(f"profile {profile_id} resolved api_mode is empty")
        used_providers.add(provider_id)
        if not first_provider:
            first_provider = provider_id

    if not first_provider:
        raise PreflightError("config/profiles.yml must define at least one profile")
    return len(profile_ids), first_provider, used_providers



def _normalize_legacy_provider(raw: str) -> str:
    value = str(raw).strip().lower()
    if not value:
        raise PreflightError("HERMES_MODEL_PROVIDER cannot be empty")
    if value not in _ALLOWED_PROVIDERS and value not in _LEGACY_PROVIDER_MAP:
        raise PreflightError(f"unknown model provider: {raw}")

    helper = getattr(runtime_config, "normalize_model_provider", None)
    if callable(helper):
        try:
            try:
                normalized = helper(value, allow_legacy=True)
            except TypeError:
                normalized = helper(value)
        except (ValueError, KeyError, TypeError) as exc:
            raise PreflightError(f"unknown model provider: {raw}") from exc
    else:
        normalized = _LEGACY_PROVIDER_MAP.get(value, value)
    normalized = str(normalized).strip().lower()
    if normalized not in _ALLOWED_PROVIDERS:
        raise PreflightError(f"unknown model provider: {raw}")
    return normalized


def _parse_custom_providers(raw: str) -> list[dict[str, Any]]:
    parser = getattr(runtime_config, "parse_custom_providers", None)
    if callable(parser):
        try:
            parsed = parser(raw)
        except (ValueError, TypeError) as exc:
            raise PreflightError(str(exc)) from exc
        if not isinstance(parsed, list):
            raise PreflightError("HERMES_CUSTOM_PROVIDERS_JSON must be a JSON array")
        return parsed

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PreflightError("HERMES_CUSTOM_PROVIDERS_JSON is not valid JSON") from exc
    if not isinstance(parsed, list):
        raise PreflightError("HERMES_CUSTOM_PROVIDERS_JSON must be a JSON array")
    providers: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, Mapping):
            raise PreflightError("each custom provider must be an object")
        name = str(item.get("name", "")).strip()
        base_url = str(item.get("base_url", "")).strip()
        if not name or not base_url:
            raise PreflightError("each custom provider requires name and base_url")
        provider: dict[str, Any] = {"name": name, "base_url": base_url}
        key_env = str(item.get("key_env", "")).strip()
        if key_env:
            provider["key_env"] = key_env
        provider["api_mode"] = (
            str(item.get("api_mode", "chat_completions")).strip() or "chat_completions"
        )
        providers.append(provider)
    return providers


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


def _validate_model_provider(
    env: Mapping[str, str],
) -> tuple[list[dict[str, Any]], str | None, bool]:
    custom_configured = "HERMES_CUSTOM_PROVIDERS_JSON" in env
    custom_raw = str(env.get("HERMES_CUSTOM_PROVIDERS_JSON", "")).strip()
    custom_providers: list[dict[str, Any]] = []
    if custom_configured:
        custom_providers = _parse_custom_providers(custom_raw)
        for provider in custom_providers:
            key_env = str(provider.get("key_env", "")).strip()
            if key_env and not str(env.get(key_env, "")).strip():
                raise PreflightError(f"{key_env} is required")

    explicit_provider: str | None = None
    if "HERMES_MODEL_PROVIDER" in env:
        explicit_provider = _normalize_legacy_provider(
            str(env.get("HERMES_MODEL_PROVIDER", ""))
        )
    return custom_providers, explicit_provider, custom_configured


def validate_environment(
    env: Mapping[str, str] | None = None,
    *,
    require_api_server_key: bool = False,
) -> dict[str, str | int | bool]:
    values = env if env is not None else os.environ
    validate_hermes_version(values)
    validate_hermes_capabilities(values)
    for name in (
        "DISCORD_BOT_TOKEN",
        "DISCORD_GUILD_ID",
        "DISCORD_GENERAL_CHANNEL_ID",
        "DISCORD_CALENDAR_CHANNEL_ID",
        "GOOGLE_CALENDAR_ID",
    ):
        _required(values, name)
    _required_any(values, "HERMES_API_KEY", "API_SERVER_KEY")
    if require_api_server_key:
        api_server_key = _required(values, "API_SERVER_KEY")
        if len(api_server_key) < 16:
            raise PreflightError("API_SERVER_KEY must be at least 16 characters")

    registry_profile_count, registry_provider, used_providers = _validate_model_registry()
    custom_providers, explicit_provider, legacy_custom = _validate_model_provider(values)

    # Legacy provider override participates in used-provider health/credential gating.
    gated_providers = set(used_providers)
    if explicit_provider:
        gated_providers.add(explicit_provider)

    cursor_direct_status = "not_required"
    if "cursor" in gated_providers:
        _validate_cursor_direct(values)
        cursor_direct_status = "ready"

    if "opencodex" in gated_providers:
        opencodex_key = str(values.get("HERMES_OPENCODEX_KEY", "")).strip()
        key_file = str(values.get("HERMES_OPENCODEX_KEY_FILE", "")).strip()
        if not opencodex_key and not key_file:
            raise PreflightError(
                "HERMES_OPENCODEX_KEY or HERMES_OPENCODEX_KEY_FILE is required when "
                "opencodex profiles are in use"
            )
        if key_file and not opencodex_key:
            _required_non_empty_file(values, "HERMES_OPENCODEX_KEY_FILE")

    if runtime_config.OPENCODE_GO_PROVIDER in gated_providers:
        _required(values, runtime_config.OPENCODE_GO_KEY_ENV)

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

    legacy_model_override = any(
        name in values
        for name in (
            "HERMES_MODEL",
            "HERMES_MODEL_PROVIDER",
            "OPENAI_BASE_URL",
            "HERMES_CUSTOM_PROVIDERS_JSON",
        )
    )
    return {
        "calendar_credentials": credential_source,
        "timezone": str(values.get("HERMES_TIMEZONE", "Asia/Tokyo")),
        "cursor_direct": cursor_direct_status,
        "used_model_providers": ",".join(sorted(gated_providers)),
        "custom_providers_count": len(custom_providers),
        "model_provider": explicit_provider or registry_provider,
        "model_registry_profiles": registry_profile_count,
        "legacy_model_provider": "HERMES_MODEL_PROVIDER" in values,
        "legacy_custom_providers": legacy_custom,
        "legacy_model_override": legacy_model_override,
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
