from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parents[1]
GUARD_PATH = ROOT / "cursor" / "runtime_guard.py"


@pytest.fixture
def guard_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hermes_cursor_runtime_guard_test", GUARD_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["hermes_cursor_runtime_guard_test"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def models_policy(guard_module: ModuleType):
    return guard_module.load_models_policy(ROOT / "config" / "models.yml")


class HttpSpy:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1


def _input(guard_module: ModuleType, **kwargs):
    defaults = {
        "profile_id": "general",
        "selected_model_alias": "cursor-auto@1",
    }
    defaults.update(kwargs)
    return guard_module.CursorAccessInput(**defaults)


def _guard(
    guard_module: ModuleType,
    http: HttpSpy,
    models_policy,
    **kwargs,
):
    return guard_module.guard_cursor_provider_request(
        _input(guard_module, **kwargs),
        http,
        models_policy=models_policy,
    )


def test_restricted_denies_with_zero_http(
    guard_module: ModuleType,
    models_policy,
) -> None:
    """Break caught: RESTRICTED context still triggers Cursor adapter HTTP."""
    http = HttpSpy()
    decision = _guard(
        guard_module,
        http,
        models_policy,
        selected_model_alias="cursor-confidential@1",
        context_classifications=("RESTRICTED",),
    )

    assert decision.allowed is False
    assert decision.reason_code == guard_module.REASON_CLASSIFICATION_DENIED
    assert http.calls == 0


def test_confidential_cursor_auto_denies_with_zero_http(
    guard_module: ModuleType,
    models_policy,
) -> None:
    """Break caught: CONFIDENTIAL data routed through cursor-auto@1."""
    http = HttpSpy()
    decision = _guard(
        guard_module,
        http,
        models_policy,
        selected_model_alias="cursor-auto@1",
        context_classifications=("CONFIDENTIAL",),
        user_input_classification="PUBLIC",
    )

    assert decision.allowed is False
    assert decision.reason_code == guard_module.REASON_CLASSIFICATION_DENIED
    assert decision.effective_classification == "CONFIDENTIAL"
    assert http.calls == 0


def test_confidential_cursor_confidential_allows_http(
    guard_module: ModuleType,
    models_policy,
) -> None:
    """Break caught: certified confidential alias blocked for CONFIDENTIAL turns."""
    http = HttpSpy()
    decision = _guard(
        guard_module,
        http,
        models_policy,
        selected_model_alias="cursor-confidential@1",
        context_classifications=("CONFIDENTIAL",),
        user_input_classification="PUBLIC",
    )

    assert decision.allowed is True
    assert decision.reason_code == guard_module.REASON_ALLOWED
    assert decision.selected_alias == "cursor-confidential@1"
    assert http.calls == 1


def test_header_spoof_cannot_relax_typed_classification(
    guard_module: ModuleType,
    models_policy,
) -> None:
    """Break caught: X-Hermes-Data-Classification header downgrades typed CONFIDENTIAL."""
    http = HttpSpy()
    decision = _guard(
        guard_module,
        http,
        models_policy,
        selected_model_alias="cursor-auto@1",
        context_classifications=("CONFIDENTIAL",),
        claimed_data_classification="PUBLIC",
    )

    assert decision.effective_classification == "CONFIDENTIAL"
    assert decision.allowed is False
    assert http.calls == 0


def test_missing_free_form_user_input_is_not_public(
    guard_module: ModuleType,
    models_policy,
) -> None:
    """Break caught: absent user-input classification treated as PUBLIC."""
    decision = guard_module.evaluate_cursor_access(
        _input(
            guard_module,
            selected_model_alias="cursor-confidential@1",
            user_input_classification=None,
            context_classifications=(),
        ),
        models_policy=models_policy,
    )

    assert decision.effective_classification == "CONFIDENTIAL"
    assert decision.allowed is True


def test_profile_policy_unknown_alias_denies(
    guard_module: ModuleType,
    models_policy,
) -> None:
    """Break caught: profile selects a Cursor alias outside selectable_aliases."""
    narrowed_policy = {
        "cursor_aliases": models_policy.cursor_aliases,
        "profile_selectable_aliases": {
            **dict(models_policy.profile_selectable_aliases),
            "researcher": frozenset({"cursor-auto@1"}),
        },
    }
    http = HttpSpy()
    decision = _guard(
        guard_module,
        http,
        narrowed_policy,
        profile_id="researcher",
        selected_model_alias="cursor-confidential@1",
        context_classifications=("PUBLIC",),
        user_input_classification="PUBLIC",
    )

    assert decision.allowed is False
    assert decision.reason_code == guard_module.REASON_PROFILE_POLICY_DENIED
    assert http.calls == 0


def test_same_guard_classification_logic_across_profiles(
    guard_module: ModuleType,
    models_policy,
) -> None:
    """Break caught: profile-specific guard drift for identical typed inputs."""
    payload = {
        "selected_model_alias": "cursor-confidential@1",
        "context_classifications": ("INTERNAL",),
        "user_input_classification": "PUBLIC",
    }
    general = guard_module.evaluate_cursor_access(
        _input(guard_module, profile_id="general", **payload),
        models_policy=models_policy,
    )
    briefing = guard_module.evaluate_cursor_access(
        _input(guard_module, profile_id="briefing", **payload),
        models_policy=models_policy,
    )

    assert general.allowed is True
    assert briefing.allowed is True
    assert general.effective_classification == briefing.effective_classification == "INTERNAL"
    assert general.reason_code == briefing.reason_code == guard_module.REASON_ALLOWED


def test_dynamic_cursor_model_alias_is_allowed_only_for_confidential_turns(
    guard_module: ModuleType,
    models_policy,
) -> None:
    alias = "cursor-model-anthropic-claude-4-1-opus@1"
    allowed = guard_module.evaluate_cursor_access(
        _input(
            guard_module,
            selected_model_alias=alias,
            context_classifications=("CONFIDENTIAL",),
            user_input_classification="PUBLIC",
        ),
        models_policy=models_policy,
        provider_available=True,
    )
    public = guard_module.evaluate_cursor_access(
        _input(
            guard_module,
            selected_model_alias=alias,
            context_classifications=("PUBLIC",),
            user_input_classification="PUBLIC",
        ),
        models_policy=models_policy,
        provider_available=True,
    )

    assert allowed.allowed is True
    assert public.allowed is False
    assert public.reason_code == guard_module.REASON_CLASSIFICATION_DENIED


def test_legacy_hex_dynamic_cursor_model_alias_remains_allowed(
    guard_module: ModuleType,
    models_policy,
) -> None:
    alias = "cursor-model-616e7468726f7069632f636c617564652d342e312d6f707573@1"
    decision = guard_module.evaluate_cursor_access(
        _input(
            guard_module,
            selected_model_alias=alias,
            context_classifications=("CONFIDENTIAL",),
            user_input_classification="PUBLIC",
        ),
        models_policy=models_policy,
        provider_available=True,
    )

    assert decision.allowed is True


@pytest.mark.parametrize(
    "raw_alias",
    ["auto", "cursor-auto", "gpt-4", "cursor-restricted@1"],
)
def test_rejects_raw_cursor_model_ids_and_unknown_aliases(
    guard_module: ModuleType,
    models_policy,
    raw_alias: str,
) -> None:
    """Break caught: uncertified raw model IDs reach the adapter."""
    http = HttpSpy()
    decision = _guard(
        guard_module,
        http,
        models_policy,
        selected_model_alias=raw_alias,
        context_classifications=("PUBLIC",),
        user_input_classification="PUBLIC",
    )

    assert decision.allowed is False
    assert decision.reason_code == guard_module.REASON_MODEL_NOT_FOUND
    assert http.calls == 0


def test_provider_unavailable_denies_with_zero_http(
    guard_module: ModuleType,
    models_policy,
) -> None:
    """Break caught: Cursor HTTP proceeds while provider_availability is false."""
    http = HttpSpy()
    decision = guard_module.guard_cursor_provider_request(
        _input(
            guard_module,
            selected_model_alias="cursor-auto@1",
            context_classifications=("PUBLIC",),
            user_input_classification="PUBLIC",
        ),
        http,
        models_policy=models_policy,
        provider_available=False,
        provider_unavailable_reason="CURSOR_ADAPTER_DOWN",
    )

    assert decision.allowed is False
    assert decision.reason_code == "CURSOR_ADAPTER_DOWN"
    assert http.calls == 0


def test_provider_availability_state_file_denies_with_zero_http(
    guard_module: ModuleType,
    models_policy,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    """Break caught: guard ignores SupervisorRuntime availability state file."""
    availability_path = ROOT / "cursor" / "provider_availability.py"
    spec = importlib.util.spec_from_file_location(
        "hermes_cursor_provider_availability_test",
        availability_path,
    )
    assert spec and spec.loader
    availability = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = availability
    # Also register as cursor.provider_availability so runtime_guard's optional
    # import_module hook resolves without relying on pytest sys.path layout.
    sys.modules["cursor.provider_availability"] = availability
    if "cursor" not in sys.modules:
        pkg = ModuleType("cursor")
        pkg.__path__ = [str(ROOT / "cursor")]  # type: ignore[attr-defined]
        sys.modules["cursor"] = pkg
    spec.loader.exec_module(availability)

    state_path = tmp_path / "cursor-provider-availability.json"
    monkeypatch.setenv("HERMES_CURSOR_PROVIDER_AVAILABILITY_FILE", str(state_path))
    availability.mark_cursor_unavailable(reason="cursor-api-proxy unhealthy", path=state_path)

    http = HttpSpy()
    decision = guard_module.guard_cursor_provider_request(
        _input(
            guard_module,
            selected_model_alias="cursor-auto@1",
            context_classifications=("PUBLIC",),
            user_input_classification="PUBLIC",
        ),
        http,
        models_policy=models_policy,
    )

    assert decision.allowed is False
    assert decision.reason_code == "cursor-api-proxy unhealthy"
    assert http.calls == 0


def test_models_policy_matches_certified_catalog(
    guard_module: ModuleType,
    models_policy,
) -> None:
    """Break caught: runtime guard diverges from config/models.yml Cursor aliases."""
    assert set(models_policy.cursor_aliases) == {"cursor-auto@1", "cursor-confidential@1"}
    assert models_policy.cursor_aliases["cursor-auto@1"] == frozenset({"PUBLIC", "INTERNAL"})
    assert models_policy.cursor_aliases["cursor-confidential@1"] == frozenset(
        {"PUBLIC", "INTERNAL", "CONFIDENTIAL"}
    )
