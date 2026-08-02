#!/usr/bin/env bash
set -euo pipefail

# Install the minimal Hermes Secretary runtime on an OCI Linux instance.
# This script intentionally does not create or overwrite the secret env file.

if [[ ${EUID} -ne 0 ]]; then
  echo "run as root" >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DESIGN_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
REPO_ROOT="$(cd -- "${DESIGN_ROOT}/.." && pwd)"
PREFIX="${PREFIX:-/opt/hermes-secretary}"
HERMES_HOME="${HERMES_HOME:-/var/lib/hermes}"
ENV_FILE="${ENV_FILE:-/etc/hermes-secretary/gateway.env}"
HERMES_BIN="${HERMES_BIN:-/opt/hermes/venv/bin/hermes}"
PYTHON_BIN="${PYTHON_BIN:-/opt/hermes/venv/bin/python}"

if [[ ! -x "${HERMES_BIN}" ]]; then
  echo "Hermes executable not found at ${HERMES_BIN}; install Hermes before running this script." >&2
  exit 1
fi
if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="$(command -v python3 || true)"
fi
if [[ -z "${PYTHON_BIN}" || ! -x "${PYTHON_BIN}" ]]; then
  echo "Python 3 is required." >&2
  exit 1
fi
if [[ ! -f "${ENV_FILE}" ]]; then
  echo "Create ${ENV_FILE} from gateway.env.example before installation." >&2
  exit 1
fi
if [[ "$(stat -c '%a' "${ENV_FILE}")" != "600" ]]; then
  echo "${ENV_FILE} must have mode 0600." >&2
  exit 1
fi

if ! id hermes >/dev/null 2>&1; then
  useradd --system --home-dir "${HERMES_HOME}" --create-home --shell /usr/sbin/nologin hermes
fi

install -d -o hermes -g hermes -m 0750 "${HERMES_HOME}"
install -d -o hermes -g hermes -m 0750 "${HERMES_HOME}/data"
install -d -o hermes -g hermes -m 0750 "${HERMES_HOME}/profiles"
install -d -o hermes -g hermes -m 0750 "${HERMES_HOME}/plugins"
install -d -o root -g root -m 0755 "${PREFIX}/runtime" "${PREFIX}/lib"
install -d -o root -g root -m 0755 /etc/hermes-secretary
install -d -o root -g hermes -m 0750 /etc/hermes-secrets

cp -a "${DESIGN_ROOT}/runtime/." "${PREFIX}/runtime/"
for package_name in calendar_adapter calendar_tool shared_reference jobs; do
  cp -a "${REPO_ROOT}/tools/Calendar-agent/${package_name}" "${PREFIX}/lib/"
done
for plugin_name in secretary_time secretary_calendar secretary_invoke; do
  cp -a "${DESIGN_ROOT}/plugins/${plugin_name}" "${HERMES_HOME}/plugins/"
done

CURSOR_PLUGIN_SRC="${DESIGN_ROOT}/cursor/provider-plugin/cursor"
if [[ ! -d "${CURSOR_PLUGIN_SRC}" ]]; then
  echo "missing Cursor Direct plugin source: ${CURSOR_PLUGIN_SRC}" >&2
  exit 1
fi
install -d -o hermes -g hermes -m 0750 "${HERMES_HOME}/plugins/model-providers"
rm -rf "${HERMES_HOME}/plugins/model-providers/cursor"
if command -v rsync >/dev/null 2>&1; then
  mkdir -p "${HERMES_HOME}/plugins/model-providers/cursor"
  rsync -a --delete \
    --exclude node_modules --exclude __pycache__ --exclude .pytest_cache \
    "${CURSOR_PLUGIN_SRC}/" "${HERMES_HOME}/plugins/model-providers/cursor/"
else
  cp -a "${CURSOR_PLUGIN_SRC}" "${HERMES_HOME}/plugins/model-providers/cursor"
  rm -rf \
    "${HERMES_HOME}/plugins/model-providers/cursor/runtime/node_modules" \
    "${HERMES_HOME}/plugins/model-providers/cursor/__pycache__" \
    "${HERMES_HOME}/plugins/model-providers/cursor/runtime/__pycache__"
fi
CURSOR_BRIDGE_MJS="${HERMES_HOME}/plugins/model-providers/cursor/runtime/dist/cursor-direct-bridge.mjs"
if [[ ! -f "${CURSOR_BRIDGE_MJS}" ]]; then
  echo "missing Cursor Direct bridge bundle: ${CURSOR_BRIDGE_MJS}" >&2
  exit 1
fi

# Install profile assets from design profiles when absent. Existing operator
# files are never overwritten. OCI-only templates under SCRIPT_DIR/profiles are
# used only when the matching design profile file is missing.
install_profile_assets() {
  local profile_name="$1"
  local profile_dir="${HERMES_HOME}/profiles/${profile_name}"
  local design_profile_dir="${DESIGN_ROOT}/profiles/${profile_name}"
  local oci_profile_dir="${SCRIPT_DIR}/profiles/${profile_name}"

  install -d -o hermes -g hermes -m 0750 "${profile_dir}"

  local design_system_prompt="${design_profile_dir}/system-prompt.md"
  local oci_system_prompt="${oci_profile_dir}/system-prompt.md"
  local design_soul="${design_profile_dir}/SOUL.md"
  local oci_soul="${oci_profile_dir}/SOUL.md"

  if [[ ! -f "${profile_dir}/system-prompt.md" ]]; then
    if [[ -f "${design_system_prompt}" ]]; then
      install -o hermes -g hermes -m 0640 \
        "${design_system_prompt}" \
        "${profile_dir}/system-prompt.md"
    elif [[ -f "${oci_system_prompt}" ]]; then
      install -o hermes -g hermes -m 0640 \
        "${oci_system_prompt}" \
        "${profile_dir}/system-prompt.md"
    fi
  fi

  if [[ ! -f "${profile_dir}/SOUL.md" ]]; then
    local soul_source=""
    local system_prompt_source=""
    if [[ -f "${design_soul}" ]]; then
      soul_source="${design_soul}"
    elif [[ -f "${oci_soul}" ]]; then
      soul_source="${oci_soul}"
    fi
    if [[ -f "${design_system_prompt}" ]]; then
      system_prompt_source="${design_system_prompt}"
    elif [[ -f "${oci_system_prompt}" ]]; then
      system_prompt_source="${oci_system_prompt}"
    fi

    if [[ -n "${soul_source}" ]]; then
      if [[ -n "${system_prompt_source}" ]]; then
        {
          cat "${soul_source}"
          printf '\n'
          cat "${system_prompt_source}"
        } > "${profile_dir}/SOUL.md"
        chown hermes:hermes "${profile_dir}/SOUL.md"
        chmod 0640 "${profile_dir}/SOUL.md"
      else
        install -o hermes -g hermes -m 0640 \
          "${soul_source}" \
          "${profile_dir}/SOUL.md"
      fi
    fi
  fi
}

for profile_name in general calendar researcher; do
  install_profile_assets "${profile_name}"
done

# The env file is shell-compatible and is only sourced in this process for
# preflight/config generation; it is never copied into the repository or logs.
set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a
export HERMES_HOME
export PYTHONPATH="${PREFIX}/runtime:${PREFIX}/lib${PYTHONPATH:+:${PYTHONPATH}}"
if [[ -n "${GOOGLE_SERVICE_ACCOUNT_FILE:-}" && -f "${GOOGLE_SERVICE_ACCOUNT_FILE}" ]]; then
  # The gateway runs as hermes; keep the credential root-owned but readable by that group.
  chown root:hermes "${GOOGLE_SERVICE_ACCOUNT_FILE}"
  chmod 0640 "${GOOGLE_SERVICE_ACCOUNT_FILE}"
fi
for secret_var in \
  HERMES_CURSOR_DIRECT_KEY_FILE \
  CURSOR_API_KEY_FILE \
  CURSOR_ACCESS_TOKEN_FILE \
  CURSOR_REFRESH_TOKEN_FILE; do
  secret_path="${!secret_var:-}"
  if [[ -n "${secret_path}" && -f "${secret_path}" ]]; then
    chown root:hermes "${secret_path}"
    chmod 0640 "${secret_path}"
  fi
done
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
if [[ -f "${DESIGN_ROOT}/runtime/requirements.txt" ]]; then
  "${PYTHON_BIN}" -m pip install --disable-pip-version-check --no-input \
    -r "${DESIGN_ROOT}/runtime/requirements.txt"
fi
"${PYTHON_BIN}" -m runtime.preflight --require-api-server-key
"${PYTHON_BIN}" -m runtime.config --output "${HERMES_HOME}"
verify_generated_model_providers() {
  # Match runtime.config.normalize_model_provider: empty/cursor → cursor, else → opencodex.
  local env_provider="${HERMES_MODEL_PROVIDER:-}"
  env_provider="${env_provider,,}"
  if [[ -z "${env_provider}" || "${env_provider}" == "cursor" ]]; then
    env_provider="cursor"
  else
    env_provider="opencodex"
  fi

  if ! "${PYTHON_BIN}" - "${HERMES_HOME}" "${env_provider}" <<'PY'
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
    echo "generated model.provider verification failed" >&2
    exit 1
  fi
}
verify_generated_model_providers

chown -R hermes:hermes "${HERMES_HOME}"
chmod 0600 "${ENV_FILE}"

install -o root -g root -m 0644 \
  "${SCRIPT_DIR}/hermes-secretary-minimal.service" \
  /etc/systemd/system/hermes-secretary-minimal.service
install -o root -g root -m 0644 \
  "${SCRIPT_DIR}/hermes-secretary-calendar-retention.service" \
  /etc/systemd/system/hermes-secretary-calendar-retention.service
install -o root -g root -m 0644 \
  "${SCRIPT_DIR}/hermes-secretary-calendar-retention.timer" \
  /etc/systemd/system/hermes-secretary-calendar-retention.timer
systemctl daemon-reload
systemctl enable hermes-secretary-minimal.service
systemctl enable hermes-secretary-calendar-retention.timer
if [[ "${START_SERVICE:-1}" == "1" ]]; then
  systemctl restart hermes-secretary-minimal.service
  systemctl start hermes-secretary-calendar-retention.timer
fi

echo "Installed Hermes Secretary minimal runtime."
echo "Check: systemctl status hermes-secretary-minimal.service"
echo "Retention timer: systemctl list-timers hermes-secretary-calendar-retention.timer"
echo "Smoke: ${SCRIPT_DIR}/smoke-test.sh"
