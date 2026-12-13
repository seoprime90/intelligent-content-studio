#!/usr/bin/env bash
# Trusted Controller: generates a single-use GitHub Actions JIT runner config
# Runs as root via systemd ExecStartPre=+ and reads /etc/sei-runner/app.pem directly (root-only).
# Enforces reboot-safe recovery if /var/lib/sei-runner/home.clean is missing or home is dirty.
set -euo pipefail

CONFIG_FILE="${SEI_CONFIG_FILE:-/etc/sei-runner/config.env}"
KEY_FILE="${SEI_KEY_FILE:-/etc/sei-runner/app.pem}"
JIT_FILE="${SEI_JIT_FILE:-/run/sei-runner/jitconfig}"
FAIL_MARKER="${SEI_FAIL_MARKER:-/run/sei-runner-state/cleanup.failed}"
CLEAN_MARKER="${SEI_CLEAN_MARKER:-/var/lib/sei-runner/home.clean}"
CLEANUP_SCRIPT="${SEI_CLEANUP_SCRIPT:-/usr/local/sbin/sei-cleanup.sh}"
GH_USER="${SEI_RUNNER_USER:-gh-runner}"
GH_HOME="${SEI_GH_HOME:-/home/gh-runner}"
RUN_USER_DIR="${SEI_RUN_USER_DIR:-/run/user}"
DOCKER_UNIT_BACKUP="${SEI_DOCKER_UNIT_BACKUP:-/etc/sei-runner/gh-runner-docker.service}"
EXPECT_OWNER="${SEI_EXPECT_OWNER:-${GH_USER}:${GH_USER}}"

# 1. Fail-closed gate: never start if explicit cleanup failure marker exists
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

# 2. Reboot-safe clean-state verification (strict allowlist + non-symlink + ownership/mode check)
check_entry() {
  local path="$1" expected_type="$2" expected_mode="$3"
  [[ ! -L "${path}" ]] || return 1
  if [[ "${expected_type}" == "dir" ]]; then
    [[ -d "${path}" ]] || return 1
  else
    [[ -f "${path}" ]] || return 1
  fi
  local actual
  actual=$(stat -c '%U:%G %a' "${path}" 2>/dev/null || true)
  [[ "${actual}" == "${EXPECT_OWNER} ${expected_mode}" ]]
}

home_is_clean() {
  [[ -f "${CLEAN_MARKER}" ]] || return 1
  [[ ! -L "${GH_HOME}" && -d "${GH_HOME}" ]] || return 1

  check_entry "${GH_HOME}/_work" "dir" "700" || return 1
  check_entry "${GH_HOME}/_diag" "dir" "700" || return 1
  [[ -z "$(ls -A "${GH_HOME}/_work" 2>/dev/null || true)" ]] || return 1
  [[ -z "$(ls -A "${GH_HOME}/_diag" 2>/dev/null || true)" ]] || return 1

  # Reject .local and any unexpected top-level file/directory
  local top_unexpected
  if [[ -f "${DOCKER_UNIT_BACKUP}" ]]; then
    top_unexpected=$(find "${GH_HOME}" -mindepth 1 -maxdepth 1 \
      ! -name "_work" ! -name "_diag" ! -name ".config" 2>/dev/null || true)
    [[ -z "${top_unexpected}" ]] || return 1

    # Only .config/systemd/user/docker.service is permitted under .config (no symlinks)
    local cfg_unexpected
    cfg_unexpected=$(find "${GH_HOME}/.config" -mindepth 1 \
      ! -path "${GH_HOME}/.config/systemd" \
      ! -path "${GH_HOME}/.config/systemd/user" \
      ! -path "${GH_HOME}/.config/systemd/user/docker.service" 2>/dev/null || true)
    [[ -z "${cfg_unexpected}" ]] || return 1

    check_entry "${GH_HOME}/.config" "dir" "755" || return 1
    check_entry "${GH_HOME}/.config/systemd" "dir" "755" || return 1
    check_entry "${GH_HOME}/.config/systemd/user" "dir" "755" || return 1
    check_entry "${GH_HOME}/.config/systemd/user/docker.service" "file" "644" || return 1
  else
    top_unexpected=$(find "${GH_HOME}" -mindepth 1 -maxdepth 1 \
      ! -name "_work" ! -name "_diag" 2>/dev/null || true)
    [[ -z "${top_unexpected}" ]] || return 1
  fi

  return 0
}

if ! home_is_clean; then
  echo "INFO: Clean-state proof missing or dirty home detected; running root-controlled recovery..." >&2
  "${CLEANUP_SCRIPT}"
fi

# Re-verify clean state and Docker health after potential recovery
if ! home_is_clean || [[ -e "${FAIL_MARKER}" ]]; then
  echo "ERROR: Post-recovery clean-state verification failed; refusing JIT generation" >&2
  exit 1
fi

if [[ -S "${RUN_USER_DIR}/${GH_UID}/bus" ]]; then
  if ! sudo -u "${GH_USER}" XDG_RUNTIME_DIR="${RUN_USER_DIR}/${GH_UID}" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=${RUN_USER_DIR}/${GH_UID}/bus" \
    systemctl --user is-active --quiet docker.service 2>/dev/null || \
    ! sudo -u "${GH_USER}" DOCKER_HOST="unix://${RUN_USER_DIR}/${GH_UID}/docker.sock" \
    docker info >/dev/null 2>&1; then
    echo "ERROR: Rootless Docker failed health check before JIT generation" >&2
    install -d -m 0700 -o root -g root "$(dirname "${FAIL_MARKER}")"
    touch "${FAIL_MARKER}"
    chmod 0600 "${FAIL_MARKER}"
    rm -f "${CLEAN_MARKER}"
    exit 1
  fi
fi

# 3. Disarm clean-state proof right before issuing JIT (so mid-job crash/reboot forces recovery)
rm -f "${CLEAN_MARKER}"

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
