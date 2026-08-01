#!/usr/bin/env bash
set -euo pipefail

# OCI user-data bootstrap. It installs host prerequisites and optionally
# checks out this repository, but never receives application secrets.

REPOSITORY_URL_B64="__REPOSITORY_URL_B64__"
REPOSITORY_REF_B64="__REPOSITORY_REF_B64__"
REPOSITORY_URL="$(printf '%s' "$REPOSITORY_URL_B64" | base64 --decode)"
REPOSITORY_REF="$(printf '%s' "$REPOSITORY_REF_B64" | base64 --decode)"
SOURCE_DIR="/opt/hermes-secretary-source"

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl git openssl python3 python3-venv

if ! id hermes >/dev/null 2>&1; then
  useradd --system --home-dir /var/lib/hermes --create-home --shell /usr/sbin/nologin hermes
fi
install -d -o hermes -g hermes -m 0750 /var/lib/hermes
install -d -o root -g root -m 0755 /etc/hermes-secretary

if [[ -n "${REPOSITORY_URL}" ]]; then
  if [[ ! -d "${SOURCE_DIR}/.git" ]]; then
    git clone --branch "${REPOSITORY_REF}" --depth 1 "${REPOSITORY_URL}" "${SOURCE_DIR}"
  else
    git -C "${SOURCE_DIR}" fetch --depth 1 origin "${REPOSITORY_REF}"
    git -C "${SOURCE_DIR}" checkout --force FETCH_HEAD
  fi
  echo "Repository checked out at ${SOURCE_DIR}."
else
  echo "No repository_url was supplied. Copy the repository to the instance, then run deployment/oci/install.sh."
fi

echo "Install Hermes into /opt/hermes/venv, copy gateway.env and Google credentials, then run:"
echo "  chmod 600 /etc/hermes-secretary/gateway.env"
echo "  /opt/hermes-secretary-source/hermes-secretary-design/deployment/oci/install.sh"
