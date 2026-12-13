#!/usr/bin/env bash
# Trusted Controller: generates a single-use GitHub Actions JIT runner config
# Runs as root via systemd ExecStartPre=+ and reads /etc/sei-runner/app.pem directly (root-only).
set -euo pipefail

CONFIG_FILE="${SEI_CONFIG_FILE:-/etc/sei-runner/config.env}"
KEY_FILE="${SEI_KEY_FILE:-/etc/sei-runner/app.pem}"
JIT_FILE="${SEI_JIT_FILE:-/run/sei-runner/jitconfig}"
FAIL_MARKER="${SEI_FAIL_MARKER:-/run/sei-runner-state/cleanup.failed}"
GH_USER="${SEI_RUNNER_USER:-gh-runner}"
GH_HOME="${SEI_GH_HOME:-/home/gh-runner}"
RUN_USER_DIR="${SEI_RUN_USER_DIR:-/run/user}"

# Fail-closed gate: never start a new runner if previous cleanup failed
if [[ -e "${FAIL_MARKER}" ]]; then
  echo "ERROR: Cleanup failure marker present (${FAIL_MARKER}); refusing to generate JIT config" >&2
  exit 1
fi

if [[ -e "${JIT_FILE}" ]]; then
  echo "ERROR: Stale JIT config present (${JIT_FILE}); refusing to start" >&2
  exit 1
fi

if [[ ! -f "${CONFIG_FILE}" ]]; then
  echo "ERROR: Missing ${CONFIG_FILE}" >&2
  exit 1
fi
if [[ ! -f "${KEY_FILE}" ]]; then
  echo "ERROR: Missing ${KEY_FILE}" >&2
  exit 1
fi

# Enforce strict root-only permissions on /etc/sei-runner
SEI_ETC_DIR="$(dirname "${CONFIG_FILE}")"
chown -R root:root "${SEI_ETC_DIR}"
chmod 0700 "${SEI_ETC_DIR}"
chmod 0600 "${CONFIG_FILE}"
chmod 0400 "${KEY_FILE}"

# shellcheck source=/dev/null
source "${CONFIG_FILE}"

: "${GITHUB_APP_ID:?GITHUB_APP_ID is required}"
: "${GITHUB_INSTALLATION_ID:?GITHUB_INSTALLATION_ID is required}"
: "${GITHUB_REPO:=seoprime90/intelligent-content-studio}"
: "${RUNNER_NAME:=sei-vm-1}"
: "${RUNNER_GROUP_ID:=1}"

GH_UID=$(id -u "${GH_USER}")

# Ensure clean workspace & diag dirs and active Rootless Docker user session
install -d -m 0700 -o "${GH_USER}" -g "${GH_USER}" "${GH_HOME}/_work" "${GH_HOME}/_diag"
systemctl start "user@${GH_UID}.service"
sudo -u "${GH_USER}" XDG_RUNTIME_DIR="${RUN_USER_DIR}/${GH_UID}" \
  DBUS_SESSION_BUS_ADDRESS="unix:path=${RUN_USER_DIR}/${GH_UID}/bus" \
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

install -d -m 0750 -o root -g "${GH_USER}" "$(dirname "${JIT_FILE}")"
umask 0337
printf '%s' "${jit_config}" > "${JIT_FILE}"
chown root:"${GH_USER}" "${JIT_FILE}"
chmod 0440 "${JIT_FILE}"
