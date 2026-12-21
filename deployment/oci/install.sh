#!/usr/bin/env bash
set -euo pipefail

# Install the minimal Hermes Secretary runtime on an OCI Linux instance.
# This script intentionally does not create or overwrite the secret env file.

if [[ ${EUID} -ne 0 ]]; then
  echo "run as root" >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
PREFIX="${PREFIX:-/opt/hermes-secretary}"
ENV_FILE="${ENV_FILE:-/etc/hermes-secretary/gateway.env}"

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "Create ${ENV_FILE} from gateway.env.example before installation." >&2
  exit 1
fi
if [[ -L "${ENV_FILE}" ]]; then
  echo "${ENV_FILE} must not be a symlink." >&2
  exit 1
fi
if [[ "$(stat -c '%F' "${ENV_FILE}")" != "regular file" ]]; then
  echo "${ENV_FILE} must be a regular file." >&2
  exit 1
fi
if [[ "$(stat -c '%u' "${ENV_FILE}")" != "0" ]]; then
  echo "${ENV_FILE} must be owned by root." >&2
  exit 1
fi
if [[ "$(stat -c '%a' "${ENV_FILE}")" != "600" ]]; then
  echo "${ENV_FILE} must have mode 0600." >&2
  exit 1
fi

# The operator file is trusted only after its ownership and mode have been
# checked. Keep these roots explicit: systemd EnvironmentFile does not expand
# HERMES_HOME.
set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a
HERMES_HOME="${HERMES_HOME:-/var/lib/hermes}"
HERMES_INSTALL_STATE_DIR="${HERMES_INSTALL_STATE_DIR:-${HERMES_HOME}/oci-install-state}"
HERMES_BIN="${HERMES_BIN:-/opt/hermes/venv/bin/hermes}"
PYTHON_BIN="${PYTHON_BIN:-/opt/hermes/venv/bin/python}"
PI_REPO_ROOT="${PI_REPO_ROOT:-/var/lib/hermes-secretary/pi/repo}"
PI_WORKTREE_ROOT="${PI_WORKTREE_ROOT:-/var/lib/hermes-secretary/pi/worktrees}"
ARTIFACT_ROOT="${ARTIFACT_ROOT:-/var/lib/hermes-secretary/artifacts}"
OBSIDIAN_VAULT="${OBSIDIAN_VAULT:-/var/lib/hermes-secretary/obsidian-vault}"
export HERMES_HOME HERMES_BIN PYTHON_BIN
export PI_REPO_ROOT PI_WORKTREE_ROOT ARTIFACT_ROOT OBSIDIAN_VAULT

if [[ "${OCI_ENCRYPTED_CREDENTIALS:-0}" == "1" ]]; then
  for name in DISCORD_BOT_TOKEN GEMINI_API_KEY API_SERVER_KEY HERMES_API_KEY \
    GOOGLE_CALENDAR_ID GOOGLE_SERVICE_ACCOUNT_JSON GOOGLE_SERVICE_ACCOUNT_FILE \
    HERMES_OPENCODEX_KEY HERMES_OPENCODEX_KEY_FILE OPENCODE_GO_API_KEY \
    OPENCODE_API_KEY TAVILY_API_KEY PARALLEL_API_KEY SUPERMEMORY_API_KEY SHARED_WIKI_TOKEN \
    ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL; do
    if [[ -n "${!name:-}" ]]; then
      echo "Remove ${name} from the install environment in encrypted credential mode." >&2
      exit 1
    fi
  done
fi

if [[ ! -x "${PYTHON_BIN}" ]]; then
  PYTHON_BIN="$(command -v python3 || true)"
fi
if [[ -z "${PYTHON_BIN}" || ! -x "${PYTHON_BIN}" ]]; then
  echo "Python 3 is required." >&2
  exit 1
fi
export PYTHON_BIN

# Update only non-secret runtime roots while preserving comments and all
# operator-managed credentials.  Python is used here because the fallback
# system interpreter is guaranteed to provide the standard library only.
persist_env_value() {
  local key="$1"
  local value="$2"
  "${PYTHON_BIN}" - "${ENV_FILE}" "${key}" "${value}" <<'PY'
import os
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
key = sys.argv[2]
value = sys.argv[3]
if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
    raise SystemExit(f"invalid environment key: {key}")
if "\n" in value or "\r" in value:
    raise SystemExit(f"invalid newline in {key}")

text = path.read_text(encoding="utf-8")
lines = text.splitlines(keepends=True)
replacement = f"{key}={value}\n"
assignment = re.compile(rf"^{re.escape(key)}=")
replaced = False
for index, line in enumerate(lines):
    if assignment.match(line):
        lines[index] = replacement
        replaced = True
if not replaced:
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    lines.append(replacement)
path.write_text("".join(lines), encoding="utf-8")
os.chmod(path, 0o600)
PY
  chown root:root "${ENV_FILE}"
  chmod 0600 "${ENV_FILE}"
}

persist_env_value PI_REPO_ROOT "${PI_REPO_ROOT}"
persist_env_value PI_WORKTREE_ROOT "${PI_WORKTREE_ROOT}"
persist_env_value ARTIFACT_ROOT "${ARTIFACT_ROOT}"
persist_env_value OBSIDIAN_VAULT "${OBSIDIAN_VAULT}"
persist_env_value HERMES_INSTALL_STATE_DIR "${HERMES_INSTALL_STATE_DIR}"
export HERMES_INSTALL_STATE_DIR

if ! command -v gh >/dev/null 2>&1; then
  echo "GitHub CLI (gh) is required for PR review; install gh before running this script." >&2
  exit 1
fi
if ! command -v git >/dev/null 2>&1; then
  echo "git is required to install the Pi checkout." >&2
  exit 1
fi
if ! git -C "${REPO_ROOT}" rev-parse --git-dir >/dev/null 2>&1; then
  echo "REPO_ROOT is not a git checkout: ${REPO_ROOT}" >&2
  exit 1
fi

VERSIONS_LOCK_FILE="${REPO_ROOT}/versions.lock.yml"
if [[ ! -f "${VERSIONS_LOCK_FILE}" ]]; then
  echo "missing Hermes version lock: ${VERSIONS_LOCK_FILE}" >&2
  exit 1
fi
read_lock_value() {
  local section="$1"
  local field="$2"
  local value
  value="$(awk -v section="${section}" -v field="${field}" '
    $0 ~ ("^" section ":") { inside = 1; next }
    inside && $0 ~ /^[^[:space:]]/ { inside = 0 }
    inside && $0 ~ ("^  " field ":") {
      sub(/^[^:]*:[[:space:]]*/, "", $0)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", $0)
      gsub(/"/, "", $0)
      print $0
      exit
    }
  ' "${VERSIONS_LOCK_FILE}")"
  if [[ -z "${value}" ]]; then
    echo "versions.lock.yml is missing ${section}.${field}" >&2
    exit 1
  fi
  printf '%s' "${value}"
}
LOCK_HERMES_VERSION="$(read_lock_value hermes version)"
LOCK_HERMES_RELEASE="$(read_lock_value hermes release)"
LOCK_HERMES_COMMIT="$(read_lock_value hermes commit | tr '[:upper:]' '[:lower:]')"

if [[ ! -x "${HERMES_BIN}" ]]; then
  echo "Hermes executable not found at ${HERMES_BIN}; install Hermes before running this script." >&2
  exit 1
fi
if ! HERMES_VERSION_OUTPUT="$("${HERMES_BIN}" --version 2>&1)"; then
  echo "Hermes executable failed its --version check: ${HERMES_BIN}" >&2
  exit 1
fi
if [[ "${HERMES_VERSION_OUTPUT}" != *"${LOCK_HERMES_VERSION}"* ]]; then
  echo "Hermes version mismatch: expected ${LOCK_HERMES_VERSION}; got ${HERMES_VERSION_OUTPUT}" >&2
  exit 1
fi
if [[ "${HERMES_VERSION_OUTPUT}" != *"${LOCK_HERMES_RELEASE}"* ]]; then
  echo "Hermes release mismatch: expected ${LOCK_HERMES_RELEASE}; got ${HERMES_VERSION_OUTPUT}" >&2
  exit 1
fi

if [[ -n "${HERMES_SOURCE_COMMIT:-}" ]]; then
  HERMES_ACTUAL_COMMIT="$(printf '%s' "${HERMES_SOURCE_COMMIT}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
elif [[ -n "${HERMES_SRC:-}" ]]; then
  HERMES_ACTUAL_COMMIT="$(git -C "${HERMES_SRC}" rev-parse HEAD 2>/dev/null || true)"
  HERMES_ACTUAL_COMMIT="$(printf '%s' "${HERMES_ACTUAL_COMMIT}" | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')"
else
  echo "HERMES_SOURCE_COMMIT or HERMES_SRC is required to verify Hermes commit." >&2
  exit 1
fi
if [[ "${HERMES_ACTUAL_COMMIT}" != "${LOCK_HERMES_COMMIT}" ]]; then
  echo "Hermes source commit mismatch: expected ${LOCK_HERMES_COMMIT}; got ${HERMES_ACTUAL_COMMIT}" >&2
  exit 1
fi

if [[ -f "${REPO_ROOT}/runtime/requirements.txt" ]]; then
  "${PYTHON_BIN}" -m pip install --disable-pip-version-check --no-input \
    -r "${REPO_ROOT}/runtime/requirements.txt"
fi

if ! id hermes >/dev/null 2>&1; then
  useradd --system --home-dir "${HERMES_HOME}" --create-home --shell /usr/sbin/nologin hermes
fi

install -d -o hermes -g hermes -m 0750 \
  "${HERMES_HOME}" "${HERMES_HOME}/data" "${HERMES_HOME}/profiles" \
  "${HERMES_HOME}/plugins"
CANONICAL_CONTROL_PLANE_HOME="/var/lib/hermes-secretary/control-plane"
CONTROL_PLANE_HERMES_HOME="${CONTROL_PLANE_HERMES_HOME:-${CANONICAL_CONTROL_PLANE_HOME}}"
if [[ "${CONTROL_PLANE_HERMES_HOME}" != "${CANONICAL_CONTROL_PLANE_HOME}" ]]; then
  echo "CONTROL_PLANE_HERMES_HOME must be ${CANONICAL_CONTROL_PLANE_HOME}" >&2
  exit 1
fi
install -d -o hermes -g hermes -m 0750 "${CONTROL_PLANE_HERMES_HOME}"
persist_env_value CONTROL_PLANE_HERMES_HOME "${CONTROL_PLANE_HERMES_HOME}"
for data_dir in calendar mail shared artifacts obsidian-vault pi; do
  install -d -o hermes -g hermes -m 0750 "${HERMES_HOME}/data/${data_dir}"
  install -d -o hermes -g hermes -m 0750 "/var/lib/hermes-secretary/${data_dir}"
done
# github-pr-review pending ledger (pre-run script writes, review posting consumes).
install -d -o hermes -g hermes -m 0750 /var/lib/hermes-secretary/github-review
install -d -o hermes -g hermes -m 0750 \
  "${HERMES_HOME}/data/pi/repo" "${HERMES_HOME}/data/pi/worktrees" \
  "/var/lib/hermes-secretary/pi" "${PI_WORKTREE_ROOT}" \
  "$(dirname -- "${PI_REPO_ROOT}")" "${ARTIFACT_ROOT}" "${OBSIDIAN_VAULT}"
install -d -o root -g root -m 0755 \
  "${PREFIX}/runtime" "${PREFIX}/config" "${PREFIX}/policy" "${PREFIX}/lib"
install -o root -g root -m 0644 "${VERSIONS_LOCK_FILE}" "${PREFIX}/versions.lock.yml"
install -d -o root -g root -m 0755 /etc/hermes-secretary
install -d -o root -g hermes -m 0750 /etc/hermes-secrets
# Install the secretary package (runtime, config, policy, validator, schemas,
# prompts) so the registry applier can validate Bot Admin changes in place.
# Files the applier has written are listed in .registry-managed and are kept
# unless REGISTRY_RESET=1.
REGISTRY_MANIFEST="${PREFIX}/.registry-managed"
package_excludes=(
  --exclude=./.github --exclude=./tools --exclude=./graphify-out --exclude=./.omp
  --exclude=./WATCHDOG.yml --exclude=./.gitattributes --exclude=./.gitignore
  --exclude=./.venv --exclude=node_modules --exclude=./tests --exclude=.git
  --exclude=__pycache__ --exclude=.ruff_cache --exclude=./.codex-tmp --exclude=./.serena
)
if [[ -f "${REGISTRY_MANIFEST}" && "${REGISTRY_RESET:-0}" != "1" ]]; then
  echo "Preserving Bot Admin registry changes listed in ${REGISTRY_MANIFEST}"
  while IFS= read -r managed_path; do
    [[ -n "${managed_path}" ]] && package_excludes+=("--exclude=./${managed_path}")
  done < "${REGISTRY_MANIFEST}"
elif [[ "${REGISTRY_RESET:-0}" == "1" ]]; then
  rm -f "${REGISTRY_MANIFEST}"
fi
tar -C "${REPO_ROOT}" "${package_excludes[@]}" -cf - . | tar -C "${PREFIX}" --no-same-owner -xf -
# The overlay never deletes; prompts moved into SOUL.md and the validator rejects leftovers.
rm -f -- "${PREFIX}"/profiles/*/system-prompt.md
chown -R root:root "${PREFIX}/runtime" "${PREFIX}/config" "${PREFIX}/policy"
install -d -o hermes -g hermes -m 0750 \
  "${CONTROL_PLANE_HERMES_HOME}/registry-requests"
# Root-only store of approvals consumed by the registry applier.
install -d -o root -g root -m 0700 /var/lib/hermes-secretary/registry-applier
for package_name in calendar_adapter calendar_tool shared_reference jobs; do
  cp -a "${REPO_ROOT}/tools/Calendar-agent/${package_name}" "${PREFIX}/lib/"
done
for package_name in mail_tool mail_adapter; do
  cp -a "${REPO_ROOT}/tools/Mail-agent/${package_name}" "${PREFIX}/lib/"
done

if [[ ! -e "${PI_REPO_ROOT}" ]]; then
  git clone --depth 1 --single-branch "file://${REPO_ROOT}" "${PI_REPO_ROOT}"
elif [[ ! -d "${PI_REPO_ROOT}/.git" ]]; then
  echo "Pi repository path exists but is not a git checkout: ${PI_REPO_ROOT}" >&2
  exit 1
fi
chown -R hermes:hermes "${PI_REPO_ROOT}"
if ! runuser --user hermes -- git -C "${PI_REPO_ROOT}" rev-parse --git-dir >/dev/null; then
  echo "Pi repository validation failed: ${PI_REPO_ROOT}" >&2
  exit 1
fi

rm -rf "${HERMES_HOME}/plugins/secretary_invoke"
for plugin_name in secretary_time secretary_calendar secretary_bridge secretary_github_review; do
  if [[ ! -d "${REPO_ROOT}/plugins/${plugin_name}" ]]; then
    echo "missing bundled Hermes plugin: ${plugin_name}" >&2
    exit 1
  fi
done
# Copy every bundled plugin; runtime.config bounds discovery to toolset_catalog.
cp -a "${REPO_ROOT}/plugins/." "${HERMES_HOME}/plugins/"

# Opt-in: install the pinned external Supermemory memory provider when
# config/memory.yml selects it. runtime.config owns plugins.enabled and
# memory.provider, so the CLI install leaves the plugin disabled here.
# SUPERMEMORY_API_KEY must already be in the secret env file; it is never
# rendered into config. runtime.config copies it into each memory-enabled
# profile's .env, the only secret source routed profiles read when multiplexed.
if [[ "${SECRETARY_INSTALL_SUPERMEMORY:-0}" == "1" ]]; then
  if [[ -n "${SHARED_WIKI_URL:-}" ]]; then
    echo "Supermemory and shared Wiki are mutually exclusive" >&2
    exit 1
  fi
  if [[ -z "${SUPERMEMORY_API_KEY:-}" ]]; then
    echo "SECRETARY_INSTALL_SUPERMEMORY=1 requires a non-empty SUPERMEMORY_API_KEY in ${ENV_FILE}" >&2
    exit 1
  fi
  SUPERMEMORY_PIN="$(
    "${PYTHON_BIN}" - "${REPO_ROOT}" <<'PY'
import sys
from pathlib import Path

import yaml

root = Path(sys.argv[1])
memory = yaml.safe_load((root / "config" / "memory.yml").read_text(encoding="utf-8")) or {}
if memory.get("provider") != "supermemory":
    sys.exit(0)
lock = yaml.safe_load((root / "versions.lock.yml").read_text(encoding="utf-8")) or {}
pin = lock[memory["plugin"]["lock_key"]]
print(f"{pin['source']} {pin['commit']}")
PY
  )"
  if [[ -n "${SUPERMEMORY_PIN}" ]]; then
    read -r SUPERMEMORY_SOURCE SUPERMEMORY_COMMIT <<<"${SUPERMEMORY_PIN}"
    if [[ ! "${SUPERMEMORY_COMMIT}" =~ ^[0-9a-f]{40}$ ]]; then
      echo "versions.lock.yml supermemory_plugin.commit must be a 40-char SHA" >&2
      exit 1
    fi
    HERMES_HOME="${HERMES_HOME}" "${HERMES_BIN}" plugins install "${SUPERMEMORY_SOURCE}" \
      --ref "${SUPERMEMORY_COMMIT}" --force --yes-deps --no-enable
    chown -R hermes:hermes "${HERMES_HOME}/plugins/supermemory"
  fi
fi

# Install the Bot Desktop system packages (TigerVNC + Xfce core) whenever
# config/bot_desktop.yml enables a profile (INSTALL_BOT_DESKTOP=auto, default);
# INSTALL_BOT_DESKTOP=0 skips and =1 forces. Runs as the installing (root) user
# because the package manager needs privileges; it only installs packages, no
# profile state is created. Starting screens stays a runtime concern.
BOT_DESKTOP_PROFILE_COUNT="$(
  "${PYTHON_BIN}" - "${REPO_ROOT}" <<'PY'
import sys
from pathlib import Path

import yaml

doc = yaml.safe_load((Path(sys.argv[1]) / "config" / "bot_desktop.yml").read_text(encoding="utf-8")) or {}
print(len(doc.get("enabled_profiles") or []))
PY
)"
if [[ "${INSTALL_BOT_DESKTOP:-auto}" == "1" || ( "${INSTALL_BOT_DESKTOP:-auto}" == "auto" && "${BOT_DESKTOP_PROFILE_COUNT}" != "0" ) ]]; then
  HERMES_HOME="${HERMES_HOME}" "${HERMES_BIN}" computer-use screen install -y
fi

# opencli gives the Researcher read-only X / Reddit search by attaching to the
# Bot Desktop browser over CDP, so it follows the Bot Desktop gate
# (INSTALL_OPENCLI=auto, default; 0 skips, 1 forces). postinstall only writes
# shell completions, hence --ignore-scripts. Site logins stay manual.
if [[ "${INSTALL_OPENCLI:-auto}" == "1" || ( "${INSTALL_OPENCLI:-auto}" == "auto" && "${BOT_DESKTOP_PROFILE_COUNT}" != "0" ) ]]; then
  OPENCLI_VERSION="$(read_lock_value opencli version)"
  OPENCLI_PREFIX="$(read_lock_value opencli install_prefix)"
  OPENCLI_BIN="${OPENCLI_PREFIX}/bin/opencli"
  if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
    echo "node and npm (Node >= 20.18.1) are required to install opencli ${OPENCLI_VERSION}." >&2
    exit 1
  fi
  if ! node -e 'const [a,b,c]=process.versions.node.split(".").map(Number);process.exit(a>20||(a===20&&(b>18||(b===18&&c>=1)))?0:1)'; then
    echo "opencli needs Node >= 20.18.1; found $(node --version)." >&2
    exit 1
  fi
  opencli_version=""
  if [[ -x "${OPENCLI_BIN}" ]]; then
    opencli_version="$("${OPENCLI_BIN}" --version 2>&1 || true)"
  fi
  if [[ "${opencli_version}" != *"${OPENCLI_VERSION}"* ]]; then
    npm install -g --ignore-scripts --prefix "${OPENCLI_PREFIX}" "@jackwener/opencli@${OPENCLI_VERSION}"
  fi
  opencli_version="$("${OPENCLI_BIN}" --version 2>&1 || true)"
  if [[ "${opencli_version}" != *"${OPENCLI_VERSION}"* ]]; then
    echo "opencli version check failed; expected ${OPENCLI_VERSION}, got: ${opencli_version}" >&2
    exit 1
  fi
  echo "opencli ${opencli_version} installed. Log in to X / Reddit through Hermes Desktop takeover of the researcher screen."
fi

CURSOR_PLUGIN_SRC="${REPO_ROOT}/cursor/provider-plugin/cursor"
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

OPENCODEX_PLUGIN_SRC="${REPO_ROOT}/opencodex/provider-plugin/opencodex"
if [[ ! -d "${OPENCODEX_PLUGIN_SRC}" ]]; then
  echo "missing OpenCodex plugin source: ${OPENCODEX_PLUGIN_SRC}" >&2
  exit 1
fi
rm -rf "${HERMES_HOME}/plugins/model-providers/opencodex"
if command -v rsync >/dev/null 2>&1; then
  mkdir -p "${HERMES_HOME}/plugins/model-providers/opencodex"
  rsync -a --delete \
    --exclude __pycache__ --exclude .pytest_cache \
    "${OPENCODEX_PLUGIN_SRC}/" "${HERMES_HOME}/plugins/model-providers/opencodex/"
else
  cp -a "${OPENCODEX_PLUGIN_SRC}" "${HERMES_HOME}/plugins/model-providers/opencodex"
  rm -rf "${HERMES_HOME}/plugins/model-providers/opencodex/__pycache__"
fi
if [[ ! -f "${HERMES_HOME}/plugins/model-providers/opencodex/plugin.yaml" || ! -f "${HERMES_HOME}/plugins/model-providers/opencodex/__init__.py" ]]; then
  echo "missing OpenCodex plugin artifacts under ${HERMES_HOME}/plugins/model-providers/opencodex" >&2
  exit 1
fi
install -d -o root -g root -m 0755 /etc/systemd/system
install -o root -g root -m 0644   "${REPO_ROOT}/deployment/systemd/opencodex.service"   /etc/systemd/system/opencodex.service

# The env file is shell-compatible and is only sourced in this process for
# preflight/config generation; it is never copied into the repository or logs.
set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a
export HERMES_HOME
export PYTHONPATH="${PREFIX}:${PREFIX}/lib${PYTHONPATH:+:${PYTHONPATH}}"
cd "${PREFIX}"
OPENCODEX_PREFIX="${OPENCODEX_PREFIX:-/opt/opencodex}"
OPENCODEX_HOME="${OPENCODEX_HOME:-/var/lib/opencodex}"
OPENCODEX_BIN="${OPENCODEX_BIN:-${OPENCODEX_PREFIX}/bin/ocx}"
# Resolve effective providers for the same conditional gates as preflight.
USED_PROVIDER_LIST="$("${PYTHON_BIN}" - <<'PY'
import os

from runtime.config import (
    list_profile_ids,
    load_models_doc,
    normalize_model_provider,
    resolve_model_block,
)

legacy_provider = str(os.environ.get("HERMES_MODEL_PROVIDER", "")).strip()
if legacy_provider:
    used = {normalize_model_provider(legacy_provider, allow_legacy=True)}
else:
    models_doc = load_models_doc()
    used = {
        str(resolve_model_block(profile_id, models_doc)["provider"]).strip().lower()
        for profile_id in list_profile_ids()
    }
for provider_id in sorted(used):
    print(provider_id)
PY
)"
CURSOR_USED=0
OPENCODEX_USED=0
while IFS= read -r provider_id; do
  case "${provider_id}" in
    cursor)
      CURSOR_USED=1
      ;;
    opencodex)
      OPENCODEX_USED=1
      ;;
    opencode-go)
      echo "OpenCode Go is built into Hermes and requires OPENCODE_GO_API_KEY in ${ENV_FILE}."
      ;;
    claude-subscription-directsdk-experimental)
      echo "Claude Code CLI login and the Claude DirectSDK plugin must be provisioned as described in deployment/oci/README.md."
      ;;
    "")
      ;;
    *)
      echo "unsupported model provider from registry: ${provider_id}" >&2
      exit 1
      ;;
  esac
done <<< "${USED_PROVIDER_LIST}"

if [[ "${OPENCODEX_USED}" == "1" ]]; then
  OPENCODEX_VERSION="$(read_lock_value opencodex version)"
  OPENCODEX_PACKAGE="$(read_lock_value opencodex package)"
  if ! getent group opencodex >/dev/null 2>&1; then
    groupadd --system opencodex
  fi
  if ! id opencodex >/dev/null 2>&1; then
    useradd --system \
      --home-dir "${OPENCODEX_HOME}" \
      --create-home \
      --shell /usr/sbin/nologin \
      --gid opencodex \
      opencodex
  fi
  install -d -o opencodex -g opencodex -m 0750 \
    "${OPENCODEX_HOME}" /var/log/opencodex

  opencodex_version=""
  if [[ -x "${OPENCODEX_BIN}" ]]; then
    opencodex_version="$("${OPENCODEX_BIN}" --version 2>&1 || true)"
  fi
  if [[ "${opencodex_version}" != "opencodex ${OPENCODEX_VERSION}" ]]; then
    if ! command -v npm >/dev/null 2>&1; then
      echo "npm is required to install OpenCodex ${OPENCODEX_VERSION}." >&2
      exit 1
    fi
    npm install -g --prefix "${OPENCODEX_PREFIX}" "${OPENCODEX_PACKAGE}@${OPENCODEX_VERSION}"
  else
    echo "OpenCodex ${OPENCODEX_VERSION} is already installed; skipping npm install."
  fi
  if [[ ! -x "${OPENCODEX_BIN}" ]]; then
    echo "OpenCodex binary not found at ${OPENCODEX_BIN} after installation." >&2
    exit 1
  fi
  opencodex_version="$("${OPENCODEX_BIN}" --version 2>&1 || true)"
  if [[ "${opencodex_version}" != "opencodex ${OPENCODEX_VERSION}" ]]; then
    echo "OpenCodex version check failed; expected ${OPENCODEX_VERSION}, got: ${opencodex_version}" >&2
    exit 1
  fi
  echo "OpenCodex version: ${opencodex_version}"
fi

for secret_var in \
  HERMES_OPENCODEX_KEY_FILE \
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

if [[ "${CURSOR_USED}" == "1" ]]; then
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
fi

wait_for_opencodex_health() {
  if ! command -v curl >/dev/null 2>&1; then
    echo "curl is required to verify the OpenCodex health endpoint." >&2
    return 1
  fi
  for _ in {1..30}; do
    if curl --fail --silent --output /dev/null --max-time 5 \
      http://127.0.0.1:10100/healthz; then
      return 0
    fi
    sleep 1
  done
  echo "OpenCodex health endpoint did not become ready." >&2
  return 1
}

check_opencodex_readiness() {
  wait_for_opencodex_health
  echo "OpenCodex installed (healthz is up)."
  if curl --fail --silent --output /dev/null --max-time 15 \
    -X POST \
    -H 'Content-Type: application/json' \
    --data '{"model":"gpt-5.6-sol","input":"Reply exactly \"OK\""}' \
    http://127.0.0.1:10100/v1/responses; then
    echo "OpenCodex authenticated."
  else
    echo "OpenCodex not authenticated: responses canary could not authenticate upstream." >&2
  fi
}


if [[ -n "${GOOGLE_SERVICE_ACCOUNT_FILE:-}" && -f "${GOOGLE_SERVICE_ACCOUNT_FILE}" ]]; then
  # The gateway runs as hermes; keep the credential root-owned but readable by that group.
  chown root:hermes "${GOOGLE_SERVICE_ACCOUNT_FILE}"
  chmod 0640 "${GOOGLE_SERVICE_ACCOUNT_FILE}"
fi
"${PYTHON_BIN}" - "${REPO_ROOT}/config/profiles.yml" <<'PY'
import sys
from pathlib import Path

from runtime.registry_applier import refresh_managed_profile_metadata

refresh_managed_profile_metadata(Path.cwd(), Path(sys.argv[1]))
PY
if [[ "${OCI_ENCRYPTED_CREDENTIALS:-0}" == "1" ]]; then
  OCI_CREDENTIALS_HELPER=/usr/local/lib/hermes-secretary/oci_credentials.py
  install -d -o root -g root -m 0755 "${OCI_CREDENTIALS_HELPER%/*}"
  install -o root -g root -m 0644 "${SCRIPT_DIR}/oci_credentials.py" "${OCI_CREDENTIALS_HELPER}"
  systemd-creds decrypt --name=gateway.json /etc/credstore.encrypted/hermes-secretary/gateway.json - |
    "${PYTHON_BIN}" "${OCI_CREDENTIALS_HELPER}" preflight \
      "${PYTHON_BIN}" -m runtime.preflight --require-api-server-key
else
  "${PYTHON_BIN}" -m runtime.preflight --require-api-server-key
fi
chown -R hermes:hermes "${HERMES_HOME}"
# Renders each SOUL with the shared persona and installs Wiki assets in enabled homes.
runuser -u hermes -- "${PYTHON_BIN}" -m runtime.config --output "${HERMES_HOME}"
if [[ "${OCI_ENCRYPTED_CREDENTIALS:-0}" == "1" ]]; then
  runuser -u hermes -- "${PYTHON_BIN}" "${OCI_CREDENTIALS_HELPER}" link "${HERMES_HOME}"
fi
# Hermes runs cron pre-run scripts only from the profile's scripts/ dir. The
# github-pr-review job uses this shim for deterministic head-SHA dedupe.
if [[ -d "${HERMES_HOME}/profiles/reviewer" ]]; then
  install -d -o hermes -g hermes -m 0750 "${HERMES_HOME}/profiles/reviewer/skills/github-pr-review"
  install -o hermes -g hermes -m 0640 \
    "${REPO_ROOT}/services/skills/github-pr-review/SKILL.md" \
    "${HERMES_HOME}/profiles/reviewer/skills/github-pr-review/SKILL.md"
  install -d -o hermes -g hermes -m 0750 "${HERMES_HOME}/profiles/reviewer/scripts"
  install -o hermes -g hermes -m 0640 \
    "${REPO_ROOT}/services/scripts/github_review_pending.py" \
    "${HERMES_HOME}/profiles/reviewer/scripts/github_review_pending.py"
fi
verify_generated_model_providers() {
  # Generated configs come from config/models.yml/profile inheritance.  A
  # provider env value is only an explicit legacy override and is normalized
  # fail-closed by runtime.config.
  if ! "${PYTHON_BIN}" - "${HERMES_HOME}" <<'PY'
import os
import sys
from pathlib import Path

import yaml

import runtime.config as runtime_config

hermes_home = Path(sys.argv[1])
profile_ids = runtime_config.list_profile_ids()
profile_providers = {
    profile_id: str(runtime_config.resolve_model_block(profile_id)["provider"]).strip().lower()
    for profile_id in profile_ids
}

legacy_provider = str(os.environ.get("HERMES_MODEL_PROVIDER", "")).strip()
expected_override = None
if legacy_provider:
    expected_override = runtime_config.normalize_model_provider(
        legacy_provider,
        allow_legacy=True,
    )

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
    provider = model.get("provider")
    if not provider or not str(provider).strip():
        print(f"{path}: model.provider is empty or missing", file=sys.stderr)
        sys.exit(1)
    actual = str(provider).strip().lower()
    expected = expected_override or profile_providers.get(profile_id)
    if expected is None:
        print(f"{path}: profile {profile_id!r} is not in config/profiles.yml", file=sys.stderr)
        sys.exit(1)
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
for registry_unit in hermes-secretary-registry-applier.service hermes-secretary-registry-applier.path; do
  install -o root -g root -m 0644 "${SCRIPT_DIR}/${registry_unit}" "/etc/systemd/system/${registry_unit}"
done
for entry in hermes-secretary-minimal.service:gateway opencodex.service:opencodex hermes-secretary-registry-applier.service:registry; do
  unit_dir="/etc/systemd/system/${entry%:*}.d"
  if [[ "${OCI_ENCRYPTED_CREDENTIALS:-0}" == "1" ]]; then
    install -d -o root -g root -m 0755 "${unit_dir}"
    install -o root -g root -m 0644 "${SCRIPT_DIR}/credentials.d/${entry#*:}.conf" "${unit_dir}/20-credentials.conf"
  else
    rm -f -- "${unit_dir}/20-credentials.conf"
  fi
done
systemctl daemon-reload
if [[ "${START_SERVICE:-1}" == "1" ]]; then
  systemctl enable --now hermes-secretary-registry-applier.path
  if [[ "${OPENCODEX_USED}" == "1" ]]; then
    systemctl enable opencodex.service
  fi
  systemctl enable hermes-secretary-minimal.service
  systemctl enable hermes-secretary-calendar-retention.timer
  if [[ "${OPENCODEX_USED}" == "1" ]]; then
    systemctl restart opencodex.service
    check_opencodex_readiness
  fi
  systemctl restart hermes-secretary-minimal.service
  systemctl start hermes-secretary-calendar-retention.timer
fi


echo "Installed Hermes Secretary minimal runtime."
echo "Check: systemctl status hermes-secretary-minimal.service"
echo "Retention timer: systemctl list-timers hermes-secretary-calendar-retention.timer"
echo "Smoke: ${SCRIPT_DIR}/smoke-test.sh"
