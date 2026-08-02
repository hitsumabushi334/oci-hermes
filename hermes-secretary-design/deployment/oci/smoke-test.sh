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
export HERMES_HOME
export PYTHONPATH="${PREFIX}/runtime:${PREFIX}/lib${PYTHONPATH:+:${PYTHONPATH}}"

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

"${PYTHON_BIN}" -m runtime.preflight --require-api-server-key

# Match runtime.config.normalize_model_provider: empty/cursor → cursor, else → opencodex.
expected_model_provider="${HERMES_MODEL_PROVIDER:-}"
expected_model_provider="${expected_model_provider,,}"
if [[ -z "${expected_model_provider}" || "${expected_model_provider}" == "cursor" ]]; then
  expected_model_provider="cursor"
else
  expected_model_provider="opencodex"
fi
if ! "${PYTHON_BIN}" - "${HERMES_HOME}" "${expected_model_provider}" <<'PY'
import sys
import yaml
from pathlib import Path

hermes_home = Path(sys.argv[1])
expected = sys.argv[2]

paths = [
    hermes_home / "config.yaml",
    hermes_home / "profiles" / "general" / "config.yaml",
    hermes_home / "profiles" / "calendar" / "config.yaml",
    hermes_home / "profiles" / "researcher" / "config.yaml",
]

for path in paths:
    if not path.is_file():
        print(f"missing {path}", file=sys.stderr)
        sys.exit(1)
    with path.open() as fh:
        data = yaml.safe_load(fh) or {}
    model = data.get("model") or {}
    provider = model.get("provider")
    if not provider or not str(provider).strip():
        print(f"{path}: model.provider is empty or missing", file=sys.stderr)
        sys.exit(1)
    actual = str(provider).strip().lower()
    if actual != expected:
        print(f"{path}: model.provider={actual!r} expected {expected!r}", file=sys.stderr)
        sys.exit(1)
PY
then
  echo "model.provider verification failed" >&2
  exit 1
fi

calendar_provider="${CALENDAR_PROVIDER:-google}"
if [[ "${calendar_provider}" == "google" ]]; then
  "${PYTHON_BIN}" -c "from google.auth.transport.requests import AuthorizedSession"
fi

for profile_name in general calendar researcher; do
  if [[ ! -f "${HERMES_HOME}/profiles/${profile_name}/system-prompt.md" ]]; then
    echo "missing ${HERMES_HOME}/profiles/${profile_name}/system-prompt.md" >&2
    exit 1
  fi
  if [[ ! -f "${HERMES_HOME}/profiles/${profile_name}/SOUL.md" ]]; then
    echo "missing ${HERMES_HOME}/profiles/${profile_name}/SOUL.md" >&2
    exit 1
  fi
done

"${HERMES_BIN}" plugins list
"${HERMES_BIN}" tools list | grep -E 'secretary_(calendar|invoke|time)'

health_url="${HERMES_GATEWAY_BASE_URL:-http://127.0.0.1:8642}/health"
curl --fail --silent --show-error "${health_url}"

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
cursor_ready=0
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
  exit 1
fi

printf '\nMinimal Hermes Secretary smoke test passed.\n'
