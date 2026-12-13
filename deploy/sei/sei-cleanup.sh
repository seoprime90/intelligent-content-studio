#!/usr/bin/env bash
# Mandatory Post-Job Teardown (Fail-Closed): runs as root via systemd ExecStopPost=+
# Creates root-owned failure marker at start and removes it ONLY if every step succeeds.
set -euo pipefail

GH_USER="${SEI_RUNNER_USER:-gh-runner}"
GH_HOME="${SEI_GH_HOME:-/home/gh-runner}"
JIT_FILE="${SEI_JIT_FILE:-/run/sei-runner/jitconfig}"
FAIL_MARKER="${SEI_FAIL_MARKER:-/run/sei-runner-state/cleanup.failed}"
TMP_DIR="${SEI_TMP_DIR:-/tmp}"
RUN_USER_DIR="${SEI_RUN_USER_DIR:-/run/user}"
DOCKER_UNIT_BACKUP="${SEI_DOCKER_UNIT_BACKUP:-/etc/sei-runner/gh-runner-docker.service}"

if [[ -z "${GH_HOME}" || "${GH_HOME}" == "/" ]]; then
  echo "ERROR: Invalid GH_HOME=${GH_HOME}" >&2
  exit 1
fi

# Fail-closed: arm root-owned failure marker immediately before any teardown
install -d -m 0700 -o root -g root "$(dirname "${FAIL_MARKER}")"
touch "${FAIL_MARKER}"
chmod 0600 "${FAIL_MARKER}"

GH_UID=$(id -u "${GH_USER}")

# 1. Shred single-use JIT config
if [[ -f "${JIT_FILE}" ]]; then
  shred -u "${JIT_FILE}" || rm -f "${JIT_FILE}"
  if [[ -e "${JIT_FILE}" ]]; then
    echo "ERROR: Failed to remove ${JIT_FILE}" >&2
    exit 1
  fi
fi

# 2. Stop Rootless Docker and verify it is stopped before deleting its data root
if [[ -S "${RUN_USER_DIR}/${GH_UID}/bus" ]]; then
  sudo -u "${GH_USER}" XDG_RUNTIME_DIR="${RUN_USER_DIR}/${GH_UID}" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=${RUN_USER_DIR}/${GH_UID}/bus" \
    systemctl --user stop docker.service docker.socket >/dev/null 2>&1 || true

  if sudo -u "${GH_USER}" XDG_RUNTIME_DIR="${RUN_USER_DIR}/${GH_UID}" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=${RUN_USER_DIR}/${GH_UID}/bus" \
    systemctl --user is-active --quiet docker.service 2>/dev/null; then
    echo "ERROR: Rootless docker.service is still active; aborting data wipe" >&2
    exit 1
  fi
fi

# 3. Stop user systemd manager, kill any remaining gh-runner processes, and verify zero remain
systemctl stop "user@${GH_UID}.service" >/dev/null 2>&1 || true
if systemctl is-active --quiet "user@${GH_UID}.service" 2>/dev/null; then
  echo "ERROR: user@${GH_UID}.service is still active; aborting wipe" >&2
  exit 1
fi

pkill -KILL -u "${GH_USER}" 2>/dev/null || true
if pgrep -u "${GH_USER}" >/dev/null 2>&1; then
  echo "ERROR: Processes still running for ${GH_USER}; aborting wipe" >&2
  exit 1
fi

# 4. Wipe ALL writable home content (including dotfiles, .bashrc, .ssh, .config/systemd/user, Docker data)
if [[ -d "${GH_HOME}" ]]; then
  find "${GH_HOME}" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
fi
find "${TMP_DIR}" -mindepth 1 -maxdepth 2 -user "${GH_USER}" -exec rm -rf -- {} +

# 5. Recreate required clean skeleton and restore root-owned docker.service unit if backed up
install -d -m 0700 -o "${GH_USER}" -g "${GH_USER}" "${GH_HOME}/_work" "${GH_HOME}/_diag"
if [[ -f "${DOCKER_UNIT_BACKUP}" ]]; then
  install -d -m 0755 -o "${GH_USER}" -g "${GH_USER}" \
    "${GH_HOME}/.config" "${GH_HOME}/.config/systemd" "${GH_HOME}/.config/systemd/user"
  install -m 0644 -o "${GH_USER}" -g "${GH_USER}" \
    "${DOCKER_UNIT_BACKUP}" "${GH_HOME}/.config/systemd/user/docker.service"
fi

# 6. Restart user systemd manager and Rootless Docker cleanly
systemctl start "user@${GH_UID}.service"
if [[ -S "${RUN_USER_DIR}/${GH_UID}/bus" ]]; then
  sudo -u "${GH_USER}" XDG_RUNTIME_DIR="${RUN_USER_DIR}/${GH_UID}" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=${RUN_USER_DIR}/${GH_UID}/bus" \
    systemctl --user start docker.service
fi

# 7. Disarm failure marker only after all cleanup and Docker restoration steps succeed
rm -f "${FAIL_MARKER}"
