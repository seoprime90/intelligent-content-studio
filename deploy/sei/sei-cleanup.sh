#!/usr/bin/env bash
# Mandatory Post-Job Teardown & Recovery (Fail-Closed): runs as root
# - Arms /run/sei-runner-state/cleanup.failed at start and removes /var/lib/sei-runner/home.clean.
# - Verifies Docker & all gh-runner processes are stopped before wiping /home/gh-runner.
# - Restarts Rootless Docker and verifies real daemon responsiveness (docker info).
# - Marks /var/lib/sei-runner/home.clean and removes cleanup.failed ONLY on 100% success.
set -euo pipefail

GH_USER="${SEI_RUNNER_USER:-gh-runner}"
GH_HOME="${SEI_GH_HOME:-/home/gh-runner}"
JIT_FILE="${SEI_JIT_FILE:-/run/sei-runner/jitconfig}"
FAIL_MARKER="${SEI_FAIL_MARKER:-/run/sei-runner-state/cleanup.failed}"
CLEAN_MARKER="${SEI_CLEAN_MARKER:-/var/lib/sei-runner/home.clean}"
TMP_DIR="${SEI_TMP_DIR:-/tmp}"
RUN_USER_DIR="${SEI_RUN_USER_DIR:-/run/user}"
DOCKER_UNIT_BACKUP="${SEI_DOCKER_UNIT_BACKUP:-/etc/sei-runner/gh-runner-docker.service}"

if [[ -z "${GH_HOME}" || "${GH_HOME}" == "/" ]]; then
  echo "ERROR: Invalid GH_HOME=${GH_HOME}" >&2
  exit 1
fi

# Fail-closed: disarm clean proof and arm failure marker immediately
install -d -m 0700 -o root -g root "$(dirname "${FAIL_MARKER}")" "$(dirname "${CLEAN_MARKER}")"
rm -f "${CLEAN_MARKER}"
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

# 6. Restart user systemd manager & Rootless Docker, then verify real daemon health
systemctl start "user@${GH_UID}.service"
if [[ -S "${RUN_USER_DIR}/${GH_UID}/bus" ]]; then
  sudo -u "${GH_USER}" XDG_RUNTIME_DIR="${RUN_USER_DIR}/${GH_UID}" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=${RUN_USER_DIR}/${GH_UID}/bus" \
    systemctl --user start docker.service

  if ! sudo -u "${GH_USER}" XDG_RUNTIME_DIR="${RUN_USER_DIR}/${GH_UID}" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=${RUN_USER_DIR}/${GH_UID}/bus" \
    systemctl --user is-active --quiet docker.service 2>/dev/null; then
    echo "ERROR: Rootless docker.service failed active check after restart" >&2
    exit 1
  fi

  docker_ready=0
  for _ in 1 2 3 4 5; do
    if sudo -u "${GH_USER}" DOCKER_HOST="unix://${RUN_USER_DIR}/${GH_UID}/docker.sock" \
      docker info >/dev/null 2>&1; then
      docker_ready=1
      break
    fi
    sleep 1
  done
  if [[ "${docker_ready}" -ne 1 ]]; then
    echo "ERROR: Rootless Docker daemon did not respond to docker info" >&2
    exit 1
  fi
fi

# 7. Record persistent clean-state proof and disarm failure marker
touch "${CLEAN_MARKER}"
chmod 0600 "${CLEAN_MARKER}"
rm -f "${FAIL_MARKER}"
