#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${ENV_FILE:-/etc/hermes-secretary/gateway.env}"
HERMES_HOME="${HERMES_HOME:-/var/lib/hermes}"
HERMES_BIN="${HERMES_BIN:-/opt/hermes/venv/bin/hermes}"
PYTHON_BIN="${PYTHON_BIN:-/opt/hermes/venv/bin/python}"
PREFIX="${PREFIX:-/opt/hermes-secretary}"

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "missing ${ENV_FILE}" >&2
  exit 1
fi
if [[ "$(stat -c '%a' "${ENV_FILE}")" != "600" ]]; then
  echo "${ENV_FILE} must have mode 0600" >&2
  exit 1
fi
set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a
if [[ -z "${PI_REPO_ROOT:-}" ]]; then
  echo "PI_REPO_ROOT must be set to the provisioned Pi checkout." >&2
  exit 1
fi
if ! command -v git >/dev/null 2>&1; then
  echo "git is required to verify PI_REPO_ROOT." >&2
  exit 1
fi
if ! id hermes >/dev/null 2>&1; then
  echo "hermes user is required to verify PI_REPO_ROOT." >&2
  exit 1
fi
if ! command -v runuser >/dev/null 2>&1; then
  echo "runuser is required to verify PI_REPO_ROOT as hermes." >&2
  exit 1
fi
pi_git_dir="$(runuser --user hermes -- git -C "${PI_REPO_ROOT}" rev-parse --git-dir 2>/dev/null || true)"
if [[ -z "${pi_git_dir}" ]]; then
  echo "PI_REPO_ROOT is not a Git checkout accessible by hermes: ${PI_REPO_ROOT}" >&2
  exit 1
fi
pi_commit="$(runuser --user hermes -- git -C "${PI_REPO_ROOT}" rev-parse HEAD 2>/dev/null || true)"
if [[ -z "${pi_commit}" ]]; then
  echo "PI_REPO_ROOT has no readable HEAD commit for hermes: ${PI_REPO_ROOT}" >&2
  exit 1
fi
if ! runuser --user hermes -- test -w "${PI_REPO_ROOT}"; then
  echo "PI_REPO_ROOT is not writable by hermes: ${PI_REPO_ROOT}" >&2
  exit 1
fi

export HERMES_HOME HERMES_BIN
export PYTHONPATH="${PREFIX}:${PREFIX}/lib${PYTHONPATH:+:${PYTHONPATH}}"
cd "${PREFIX}"

"${PYTHON_BIN}" -m runtime.preflight --require-api-server-key
runuser -u hermes -- "${PYTHON_BIN}" -m runtime.config --output "${HERMES_HOME}"


# Resolve expected model blocks from the registry and verify every generated profile.
# HERMES_MODEL_PROVIDER is legacy-only; when unset, each profile must match its
# effective registry provider/default/base_url/api_mode. Unknown legacy values fail closed.
SMOKE_REGISTRY_JSON="$(
  "${PYTHON_BIN}" - "${HERMES_HOME}" <<'PY'
import json
import os
import sys
from pathlib import Path

import yaml

import runtime.config as runtime_config

hermes_home = Path(sys.argv[1])
profile_ids = runtime_config.list_profile_ids()
if not profile_ids:
    print("no profiles declared in config/profiles.yml", file=sys.stderr)
    sys.exit(1)

legacy_provider = str(os.environ.get("HERMES_MODEL_PROVIDER", "")).strip()
expected_by_profile = {}
used_providers = set()
for profile_id in profile_ids:
    block = runtime_config.resolve_model_block(profile_id)
    if legacy_provider:
        settings = runtime_config.RuntimeSettings(
            discord_guild_id="smoke",
            general_channel_id="smoke",
            calendar_channel_id="smoke",
            model=os.environ.get("HERMES_MODEL", ""),
            model_provider=legacy_provider,
            openai_base_url=os.environ.get("OPENAI_BASE_URL", ""),
        )
        block = runtime_config.apply_legacy_model_override(block, settings)
    provider = str(block["provider"]).strip().lower()
    expected_by_profile[profile_id] = {
        "provider": provider,
        "default": str(block.get("default", "")).strip(),
        "base_url": str(block.get("base_url", "")).strip(),
        "api_mode": str(block.get("api_mode", "")).strip(),
    }
    used_providers.add(provider)

paths = [(hermes_home / "config.yaml", "general")]
paths.extend(
    (hermes_home / "profiles" / profile_id / "config.yaml", profile_id)
    for profile_id in profile_ids
)

for path, profile_id in paths:
    if not path.is_file():
        print(f"missing {path}", file=sys.stderr)
        sys.exit(1)
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    model = data.get("model") or {}
    expected = expected_by_profile[profile_id]
    for field in ("provider", "default", "base_url", "api_mode"):
        actual = str(model.get(field, "") or "").strip()
        if field == "provider":
            actual = actual.lower()
        if not actual:
            print(f"{path}: model.{field} is empty or missing", file=sys.stderr)
            sys.exit(1)
        if actual != expected[field]:
            print(
                f"{path}: model.{field}={actual!r} expected {expected[field]!r}",
                file=sys.stderr,
            )
            sys.exit(1)

opencodex_canary_model = ""
for _profile_id, values in expected_by_profile.items():
    if values["provider"] == "opencodex" and values["default"]:
        opencodex_canary_model = values["default"]
        break

print(
    json.dumps(
        {
            "profile_ids": list(profile_ids),
            "used_providers": sorted(used_providers),
            "expected_by_profile": {
                profile_id: values["provider"]
                for profile_id, values in expected_by_profile.items()
            },
            "expected_api_modes": {
                profile_id: values["api_mode"]
                for profile_id, values in expected_by_profile.items()
            },
            "opencodex_canary_model": opencodex_canary_model,
            "opencode_go_routes": {
                profile_id: {"provider": values["provider"], "model": values["default"]}
                for profile_id, values in expected_by_profile.items()
                if values["provider"] == "opencode-go"
                or (values["provider"] == "opencodex" and values["default"].startswith("opencode-go/"))
            },
        },
        ensure_ascii=False,
    )
)
PY
)" || {
  echo "registry model verification failed" >&2
  exit 1
}
export SMOKE_REGISTRY_JSON

mapfile -t PROFILE_NAMES < <(
  SMOKE_REGISTRY_JSON="${SMOKE_REGISTRY_JSON}" "${PYTHON_BIN}" - <<'PY'
import json
import os

print("\n".join(json.loads(os.environ["SMOKE_REGISTRY_JSON"])["profile_ids"]))
PY
)
if [[ "${#PROFILE_NAMES[@]}" -eq 0 ]]; then
  echo "no canonical profiles resolved from registry" >&2
  exit 1
fi

mapfile -t USED_PROVIDERS < <(
  SMOKE_REGISTRY_JSON="${SMOKE_REGISTRY_JSON}" "${PYTHON_BIN}" - <<'PY'
import json
import os

print("\n".join(json.loads(os.environ["SMOKE_REGISTRY_JSON"])["used_providers"]))
PY
)

uses_opencodex=0
uses_cursor=0
uses_claude_directsdk=0
for provider_name in "${USED_PROVIDERS[@]}"; do
  if [[ "${provider_name}" == "opencodex" ]]; then
    uses_opencodex=1
  fi
  if [[ "${provider_name}" == "cursor" ]]; then
    uses_cursor=1
  fi
  if [[ "${provider_name}" == "claude-subscription-directsdk-experimental" ]]; then
    uses_claude_directsdk=1
  fi
done

claude_directsdk_ready=0
if [[ "${uses_claude_directsdk}" -eq 1 ]]; then
  if runuser -u hermes -- env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN \
      SMOKE_REGISTRY_JSON="${SMOKE_REGISTRY_JSON}" "${PYTHON_BIN}" - <<'PY'
import json
import os
import subprocess
import sys
from pathlib import Path

provider_id = "claude-subscription-directsdk-experimental"
root = Path(os.environ["HERMES_HOME"])
profiles = json.loads(os.environ["SMOKE_REGISTRY_JSON"])["expected_by_profile"]
homes = [root / "profiles" / name for name, provider in profiles.items() if provider == provider_id]
if profiles.get("general") == provider_id:
    homes.insert(0, root)

for home in homes:
    result = subprocess.run(
        [sys.executable, "-c", """
from providers import get_provider_profile

profile = get_provider_profile("claude-subscription-directsdk-experimental")
if profile is None:
    raise SystemExit("Claude DirectSDK plugin not installed")
status = profile.setup_status(timeout=10)
raise SystemExit(0 if status.get("logged_in") else 1)
"""],
        env={**os.environ, "HERMES_HOME": str(home)},
        check=False,
    )
    if result.returncode:
        raise SystemExit(f"Claude DirectSDK plugin or Claude Code login not ready in {home}")
PY
  then
    claude_directsdk_ready=1
  fi
fi

if [[ "${uses_opencodex}" -eq 1 ]]; then
  OPENCODEX_PLUGIN_DIR="${HERMES_HOME}/plugins/model-providers/opencodex"
  if [[ ! -f "${OPENCODEX_PLUGIN_DIR}/plugin.yaml" || ! -f "${OPENCODEX_PLUGIN_DIR}/__init__.py" ]]; then
    echo "missing OpenCodex provider plugin under ${OPENCODEX_PLUGIN_DIR}" >&2
    exit 1
  fi
fi

if [[ "${uses_cursor}" -eq 1 ]]; then
  CURSOR_PLUGIN_DIR="${HERMES_HOME}/plugins/model-providers/cursor"
  CURSOR_PLUGIN_YAML="${CURSOR_PLUGIN_DIR}/plugin.yaml"
  CURSOR_BRIDGE_MJS="${CURSOR_PLUGIN_DIR}/runtime/dist/cursor-direct-bridge.mjs"
  if [[ ! -f "${CURSOR_PLUGIN_YAML}" ]]; then
    echo "missing Cursor Direct plugin manifest: ${CURSOR_PLUGIN_YAML}" >&2
    exit 1
  fi
  if [[ ! -f "${CURSOR_BRIDGE_MJS}" ]]; then
    echo "missing Cursor Direct bridge bundle: ${CURSOR_BRIDGE_MJS}" >&2
    exit 1
  fi

  CURSOR_NODE="${HERMES_CURSOR_DIRECT_NODE:-node}"
  if [[ "${CURSOR_NODE}" == */* ]]; then
    if [[ ! -x "${CURSOR_NODE}" ]]; then
      echo "HERMES_CURSOR_DIRECT_NODE is not executable: ${CURSOR_NODE}" >&2
      exit 1
    fi
  elif ! command -v "${CURSOR_NODE}" >/dev/null 2>&1; then
    echo "node executable not found (HERMES_CURSOR_DIRECT_NODE=${CURSOR_NODE})" >&2
    exit 1
  fi
  node_version="$("${CURSOR_NODE}" -p "process.versions.node")"
  node_major="${node_version%%.*}"
  node_minor_patch="${node_version#*.}"
  node_minor="${node_minor_patch%%.*}"
  if [[ "${node_major}" -lt 20 ]] || { [[ "${node_major}" -eq 20 ]] && [[ "${node_minor}" -lt 11 ]]; }; then
    echo "Node.js >= 20.11 required (found ${node_version})" >&2
    exit 1
  fi
fi

calendar_provider="${CALENDAR_PROVIDER:-google}"
if [[ "${calendar_provider}" == "google" ]]; then
  "${PYTHON_BIN}" -c "from google.auth.transport.requests import AuthorizedSession"
fi

for profile_name in "${PROFILE_NAMES[@]}"; do
  if [[ ! -f "${HERMES_HOME}/profiles/${profile_name}/SOUL.md" ]]; then
    echo "missing ${HERMES_HOME}/profiles/${profile_name}/SOUL.md" >&2
    exit 1
  fi
done

"${HERMES_BIN}" plugins list
"${HERMES_BIN}" tools list | grep -E 'secretary_(calendar|bridge|time)'

health_url="${HERMES_GATEWAY_BASE_URL:-http://127.0.0.1:8642}/health"
curl --fail --silent --show-error "${health_url}"

opencodex_ready=0
if [[ "${uses_opencodex}" -eq 1 ]]; then
  opencodex_health_url="http://127.0.0.1:10100/healthz"
  if curl --fail --silent --show-error --connect-timeout 1 --max-time 2 \
    "${opencodex_health_url}" >/dev/null; then
    printf 'OpenCodex gateway /healthz is ready.\n'
    opencodex_canary_model="$(
      SMOKE_REGISTRY_JSON="${SMOKE_REGISTRY_JSON}" "${PYTHON_BIN}" - <<'PY'
import json
import os

payload = json.loads(os.environ["SMOKE_REGISTRY_JSON"])
print(payload.get("opencodex_canary_model") or "gpt-5.6-sol")
PY
    )"
    opencodex_key="${HERMES_OPENCODEX_KEY:-}"
    if [[ -z "${opencodex_key}" && -n "${HERMES_OPENCODEX_KEY_FILE:-}" && -f "${HERMES_OPENCODEX_KEY_FILE}" ]]; then
      opencodex_key="$(<"${HERMES_OPENCODEX_KEY_FILE}")"
    fi
    canary_body_file="$(mktemp)"
    canary_status="$(
      curl --silent --show-error --connect-timeout 2 --max-time 10 \
        -o "${canary_body_file}" -w '%{http_code}' \
        -X POST "http://127.0.0.1:10100/v1/responses" \
        -H "Authorization: Bearer ${opencodex_key}" \
        -H "Content-Type: application/json" \
        -d "{\"model\":\"${opencodex_canary_model}\",\"input\":\"ping\",\"max_output_tokens\":1}"
    )" || canary_status="000"
    direct_opencodex_ok=0
    if [[ "${canary_status}" =~ ^2 ]]; then
      direct_opencodex_ok=1
      printf 'OpenCodex /v1/responses canary succeeded.\n'
    elif [[ "${canary_status}" == "401" || "${canary_status}" == "403" ]]; then
      printf 'OpenCodex is installed (/healthz OK) but upstream auth is not ready — NOT PASS for deploy-ready.\n' >&2
    else
      printf 'OpenCodex /v1/responses canary failed (HTTP %s) — NOT PASS for deploy-ready.\n' "${canary_status}" >&2
    fi
    rm -f "${canary_body_file}"

    # Direct OpenCodex success is necessary but not sufficient: exercise Hermes
    # provider plugin → OpenCodex → upstream via the loopback API server.
    if [[ "${direct_opencodex_ok}" -eq 1 ]]; then
      hermes_api_key="${API_SERVER_KEY:-${HERMES_API_KEY:-}}"
      hermes_base="${HERMES_GATEWAY_BASE_URL:-http://127.0.0.1:8642}"
      if [[ -z "${hermes_api_key}" ]]; then
        printf 'Hermes → OpenCodex E2E skipped: API_SERVER_KEY/HERMES_API_KEY missing — NOT PASS for deploy-ready.\n' >&2
      else
        hermes_e2e_body="$(mktemp)"
        hermes_e2e_status="$(
          curl --silent --show-error --connect-timeout 5 --max-time 90 \
            -o "${hermes_e2e_body}" -w '%{http_code}' \
            -X POST "${hermes_base}/v1/chat/completions" \
            -H "Authorization: Bearer ${hermes_api_key}" \
            -H "Content-Type: application/json" \
            -d "{\"model\":\"${opencodex_canary_model}\",\"provider\":\"opencodex\",\"messages\":[{\"role\":\"user\",\"content\":\"Canary ${hermes_e2e_body##*.}: reply exactly OK\"}],\"stream\":false,\"max_tokens\":16}"
        )" || hermes_e2e_status="000"
        if [[ "${hermes_e2e_status}" =~ ^2 ]] && \
          HERMES_E2E_BODY_FILE="${hermes_e2e_body}" "${PYTHON_BIN}" - <<'PY'
import json
import os
import sys
from pathlib import Path

path = Path(os.environ["HERMES_E2E_BODY_FILE"])
try:
    payload = json.loads(path.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    sys.exit(1)
choices = payload.get("choices")
if not isinstance(choices, list) or not choices:
    sys.exit(1)
message = choices[0].get("message") if isinstance(choices[0], dict) else None
if not isinstance(message, dict):
    sys.exit(1)
content = message.get("content")
if not isinstance(content, str) or not content.strip():
    sys.exit(1)
sys.exit(0)
PY
        then
          opencodex_ready=1
          printf 'Hermes → OpenCodex E2E canary succeeded.\n'
        else
          printf 'Hermes → OpenCodex E2E canary failed (HTTP %s or empty completion) — NOT PASS for deploy-ready.\n' "${hermes_e2e_status}" >&2
        fi
        rm -f "${hermes_e2e_body}"
      fi
    fi
  else
    printf 'OpenCodex gateway /healthz is unavailable.\n' >&2
  fi
else
  printf 'OpenCodex health skipped (no generated profile uses opencodex).\n'
fi

mapfile -t go_routes < <(SMOKE_REGISTRY_JSON="${SMOKE_REGISTRY_JSON}" "${PYTHON_BIN}" - <<'PY'
import json
import os

for profile, route in json.loads(os.environ["SMOKE_REGISTRY_JSON"])["opencode_go_routes"].items():
    print(f"{profile}\t{route['provider']}\t{route['model']}")
PY
)
opencode_go_failures=()
for route in "${go_routes[@]}"; do
  IFS=$'\t' read -r profile provider model <<< "${route}"
  if answer="$(runuser -u hermes -- env -u OPENCODE_GO_API_KEY \
      HERMES_HOME="${HERMES_HOME}/profiles/${profile}" timeout 90 \
      "${HERMES_BIN}" chat -Q --ignore-rules --provider "${provider}" -m "${model}" \
      -q 'Reply exactly OK' 2>/dev/null)" && [[ "${answer}" == "OK" ]]; then
    printf 'Hermes → OpenCode Go canary succeeded (%s via %s).\n' "${profile}" "${provider}"
  else
    printf 'Hermes → OpenCode Go canary failed (%s via %s) — NOT PASS for deploy-ready.\n' "${profile}" "${provider}" >&2
    opencode_go_failures+=("${profile}")
  fi
done

cursor_ready=0
if [[ "${uses_cursor}" -eq 1 ]]; then
  if [[ -z "${HERMES_CURSOR_DIRECT_KEY_FILE:-}" || ! -f "${HERMES_CURSOR_DIRECT_KEY_FILE}" ]]; then
    echo "HERMES_CURSOR_DIRECT_KEY_FILE is missing or unreadable" >&2
    exit 1
  fi

  cursor_api_key_file="${CURSOR_API_KEY_FILE:-}"
  cursor_access_token_file="${CURSOR_ACCESS_TOKEN_FILE:-}"
  cursor_refresh_token_file="${CURSOR_REFRESH_TOKEN_FILE:-}"
  cursor_api_key_configured=0
  cursor_access_token_configured=0
  if [[ -n "${cursor_api_key_file}" ]]; then
    cursor_api_key_configured=1
  fi
  if [[ -n "${cursor_access_token_file}" ]]; then
    cursor_access_token_configured=1
  fi
  if [[ "${cursor_api_key_configured}" -eq "${cursor_access_token_configured}" ]]; then
    echo "exactly one of CURSOR_API_KEY_FILE or CURSOR_ACCESS_TOKEN_FILE must be set" >&2
    exit 1
  fi
  if [[ "${cursor_api_key_configured}" -eq 1 ]]; then
    if [[ ! -f "${cursor_api_key_file}" ]]; then
      echo "CURSOR_API_KEY_FILE is missing or unreadable" >&2
      exit 1
    fi
  else
    if [[ ! -f "${cursor_access_token_file}" ]]; then
      echo "CURSOR_ACCESS_TOKEN_FILE is missing or unreadable" >&2
      exit 1
    fi
  fi
  if [[ -n "${cursor_refresh_token_file}" ]]; then
    if [[ "${cursor_access_token_configured}" -ne 1 || ! -f "${cursor_access_token_file}" ]]; then
      echo "CURSOR_REFRESH_TOKEN_FILE requires CURSOR_ACCESS_TOKEN_FILE" >&2
      exit 1
    fi
    if [[ "${cursor_api_key_configured}" -eq 1 ]]; then
      echo "CURSOR_REFRESH_TOKEN_FILE cannot be used with CURSOR_API_KEY_FILE" >&2
      exit 1
    fi
    if [[ ! -f "${cursor_refresh_token_file}" ]]; then
      echo "CURSOR_REFRESH_TOKEN_FILE is missing or unreadable" >&2
      exit 1
    fi
  fi

  cursor_host="${HERMES_CURSOR_DIRECT_HOST:-127.0.0.1}"
  cursor_port="${HERMES_CURSOR_DIRECT_PORT:-8764}"
  cursor_health_url="http://${cursor_host}:${cursor_port}/health"
  for _ in $(seq 1 30); do
    if curl --fail --silent --show-error \
      -H "Authorization: Bearer $(<"${HERMES_CURSOR_DIRECT_KEY_FILE}")" \
      "${cursor_health_url}" >/dev/null; then
      cursor_ready=1
      break
    fi
    sleep 1
  done
  if [[ "${cursor_ready}" -ne 1 ]]; then
    echo "Cursor Direct /health did not become ready" >&2
  fi
else
  printf 'Cursor Direct health skipped (no generated profile uses cursor).\n'
fi

SMOKE_READY_JSON="$(
  SMOKE_REGISTRY_JSON="${SMOKE_REGISTRY_JSON}" \
  OPENCODEX_READY="${opencodex_ready}" \
  OPENCODE_GO_FAILURES="${opencode_go_failures[*]}" \
  CURSOR_READY="${cursor_ready}" \
  CLAUDE_DIRECTSDK_READY="${claude_directsdk_ready}" \
  "${PYTHON_BIN}" - <<'PY'
import json
import os
import sys

payload = json.loads(os.environ["SMOKE_REGISTRY_JSON"])
used = set(payload["used_providers"])
expected = payload["expected_by_profile"]
opencodex_ready = os.environ.get("OPENCODEX_READY", "0") == "1"
cursor_ready = os.environ.get("CURSOR_READY", "0") == "1"
opencode_go_failures = set(os.environ["OPENCODE_GO_FAILURES"].split())

# Provider health is independent and only gates profiles that use that provider.
provider_status = {
    "opencodex": "ready" if opencodex_ready else "not_ready",
    "opencode-go": "ready" if not opencode_go_failures.intersection(
        name for name, provider in expected.items() if provider == "opencode-go"
    ) else "not_ready",
    "cursor": "ready" if cursor_ready else "not_ready",
    "claude-subscription-directsdk-experimental": (
        "ready" if os.environ["CLAUDE_DIRECTSDK_READY"] == "1" else "not_ready"
    ),
}
profile_ready = {}
failures = []
for profile_id, provider in expected.items():
    ready = provider_status.get(provider) == "ready" and profile_id not in opencode_go_failures
    profile_ready[profile_id] = ready
    if not ready:
        failures.append(
            f"{profile_id} provider={provider} status=not_ready"
        )

if "opencodex" in used and not opencodex_ready:
    failures.append(
        "opencodex readiness failed; profiles using opencodex are not ready"
    )
if "cursor" in used and not cursor_ready:
    failures.append(
        "cursor /health failed; profiles using cursor are not ready"
    )

summary = {
    "used_providers": sorted(used),
    "provider_status": {
        name: provider_status[name] for name in sorted(used)
    },
    "profile_ready": profile_ready,
    "failures": failures,
}
print(json.dumps(summary, ensure_ascii=False, indent=2))
if failures:
    sys.exit(1)
PY
)" || {
  printf '%s\n' "${SMOKE_READY_JSON}" >&2
  echo "provider-specific readiness failed (providers are judged independently)" >&2
  exit 1
}

printf '%s\n' "${SMOKE_READY_JSON}"
printf '\nMinimal Hermes Secretary smoke test passed.\n'
