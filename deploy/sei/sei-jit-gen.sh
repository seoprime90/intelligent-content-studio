#!/usr/bin/env bash
# Trusted Controller: generates a single-use GitHub Actions JIT runner config
# Runs as root via systemd ExecStartPre=+ and reads /etc/sei-runner/app.pem directly (root-only).
set -euo pipefail

CONFIG_FILE="/etc/sei-runner/config.env"
KEY_FILE="/etc/sei-runner/app.pem"
JIT_FILE="/run/sei-runner/jitconfig"

if [[ ! -f "${CONFIG_FILE}" ]]; then
  echo "ERROR: Missing ${CONFIG_FILE}" >&2
  exit 1
fi
if [[ ! -f "${KEY_FILE}" ]]; then
  echo "ERROR: Missing ${KEY_FILE}" >&2
  exit 1
fi

# Enforce strict root-only permissions on /etc/sei-runner
chown -R root:root /etc/sei-runner
chmod 0700 /etc/sei-runner
chmod 0600 "${CONFIG_FILE}"
chmod 0400 "${KEY_FILE}"

# shellcheck source=/dev/null
source "${CONFIG_FILE}"

: "${GITHUB_APP_ID:?GITHUB_APP_ID is required}"
: "${GITHUB_INSTALLATION_ID:?GITHUB_INSTALLATION_ID is required}"
: "${GITHUB_REPO:=seoprime90/intelligent-content-studio}"
: "${RUNNER_NAME:=sei-vm-1}"
: "${RUNNER_GROUP_ID:=1}"

GH_UID=$(id -u gh-runner)

# Ensure clean workspace & diag dirs and active Rootless Docker user session
install -d -m 0700 -o gh-runner -g gh-runner /home/gh-runner/_work /home/gh-runner/_diag
systemctl start "user@${GH_UID}.service"
sudo -u gh-runner XDG_RUNTIME_DIR="/run/user/${GH_UID}" \
  DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${GH_UID}/bus" \
  systemctl --user start docker.service

# Base64url helper
b64url() {
  openssl base64 -e -A | tr '+/' '-_' | tr -d '='
}

now=$(date +%s)
iat=$((now - 60))
exp=$((now + 540))

header=$(printf '{"alg":"RS256","typ":"JWT"}' | b64url)
payload=$(printf '{"iat":%d,"exp":%d,"iss":"%s"}' "${iat}" "${exp}" "${GITHUB_APP_ID}" | b64url)
sig=$(printf '%s.%s' "${header}" "${payload}" | openssl dgst -sha256 -sign "${KEY_FILE}" | b64url)
jwt="${header}.${payload}.${sig}"

# Exchange JWT for short-lived installation token (kept in memory only)
inst_token=$(curl -fsSL -X POST \
  -H "Authorization: Bearer ${jwt}" \
  -H "Accept: application/vnd.github+json" \
  -H "X-GitHub-Api-Version: 2022-11-28" \
  "https://api.github.com/app/installations/${GITHUB_INSTALLATION_ID}/access_tokens" | jq -r '.token')

if [[ -z "${inst_token}" || "${inst_token}" == "null" ]]; then
  echo "ERROR: Failed to obtain GitHub App installation token" >&2
  exit 1
fi

# Generate single-use JIT runner configuration
jit_config=$(curl -fsSL -X POST \
  -H "Authorization: Bearer ${inst_token}" \
  -H "Accept: application/vnd.github+json" \
  -H "X-GitHub-Api-Version: 2022-11-28" \
  -d "$(jq -n \
    --arg name "${RUNNER_NAME}" \
    --argjson rgid "${RUNNER_GROUP_ID}" \
    '{name: $name, runner_group_id: $rgid, labels: ["self-hosted", "linux", "x64", "sei-phase1"], work_folder: "/home/gh-runner/_work"}')" \
  "https://api.github.com/repos/${GITHUB_REPO}/actions/runners/generate-jitconfig" | jq -r '.encoded_jit_config')

if [[ -z "${jit_config}" || "${jit_config}" == "null" ]]; then
  echo "ERROR: Failed to generate JIT runner config" >&2
  exit 1
fi

install -d -m 0750 -o root -g gh-runner /run/sei-runner
umask 0337
printf '%s' "${jit_config}" > "${JIT_FILE}"
chown root:gh-runner "${JIT_FILE}"
chmod 0440 "${JIT_FILE}"
