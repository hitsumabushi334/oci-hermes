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

"${PYTHON_BIN}" -m runtime.preflight --require-api-server-key

calendar_provider="${CALENDAR_PROVIDER:-google}"
if [[ "${calendar_provider}" == "google" ]]; then
  "${PYTHON_BIN}" -c "from google.auth.transport.requests import AuthorizedSession"
fi

for profile_name in general calendar; do
  if [[ ! -f "${HERMES_HOME}/profiles/${profile_name}/system-prompt.md" ]]; then
    echo "missing ${HERMES_HOME}/profiles/${profile_name}/system-prompt.md" >&2
    exit 1
  fi
done

"${HERMES_BIN}" plugins list
"${HERMES_BIN}" tools list | grep -E 'secretary_(calendar|invoke|time)'

health_url="${HERMES_GATEWAY_BASE_URL:-http://127.0.0.1:8642}/health"
curl --fail --silent --show-error "${health_url}"
printf '\nMinimal Hermes Secretary smoke test passed.\n'
