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

cp -a "${DESIGN_ROOT}/runtime/." "${PREFIX}/runtime/"
for package_name in calendar_adapter calendar_tool shared_reference jobs; do
  cp -a "${REPO_ROOT}/tools/Calendar-agent/${package_name}" "${PREFIX}/lib/"
done
for plugin_name in secretary_time secretary_calendar secretary_invoke; do
  cp -a "${DESIGN_ROOT}/plugins/${plugin_name}" "${HERMES_HOME}/plugins/"
done

# Keep the two runtime profiles intentionally small. Existing operator files
# are preserved; the templates are only installed when a profile is absent.
for profile_name in general calendar; do
  install -d -o hermes -g hermes -m 0750 "${HERMES_HOME}/profiles/${profile_name}"
done
if [[ ! -f "${HERMES_HOME}/profiles/general/SOUL.md" ]]; then
  install -o hermes -g hermes -m 0640 \
    "${SCRIPT_DIR}/profiles/general/SOUL.md" \
    "${HERMES_HOME}/profiles/general/SOUL.md"
fi
if [[ ! -f "${HERMES_HOME}/profiles/calendar/SOUL.md" ]]; then
  install -o hermes -g hermes -m 0640 \
    "${SCRIPT_DIR}/profiles/calendar/SOUL.md" \
    "${HERMES_HOME}/profiles/calendar/SOUL.md"
fi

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
if [[ -f "${DESIGN_ROOT}/runtime/requirements.txt" ]]; then
  "${PYTHON_BIN}" -m pip install --disable-pip-version-check --no-input \
    -r "${DESIGN_ROOT}/runtime/requirements.txt"
fi
"${PYTHON_BIN}" -m runtime.preflight --require-api-server-key
"${PYTHON_BIN}" -m runtime.config --output "${HERMES_HOME}"

chown -R hermes:hermes "${HERMES_HOME}"
chmod 0600 "${ENV_FILE}"

install -o root -g root -m 0644 \
  "${SCRIPT_DIR}/hermes-secretary-minimal.service" \
  /etc/systemd/system/hermes-secretary-minimal.service
systemctl daemon-reload
systemctl enable hermes-secretary-minimal.service
if [[ "${START_SERVICE:-1}" == "1" ]]; then
  systemctl restart hermes-secretary-minimal.service
fi

echo "Installed Hermes Secretary minimal runtime."
echo "Check: systemctl status hermes-secretary-minimal.service"
echo "Smoke: ${SCRIPT_DIR}/smoke-test.sh"
