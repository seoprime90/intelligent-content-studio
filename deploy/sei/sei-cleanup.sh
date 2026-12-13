#!/usr/bin/env bash
# Mandatory Post-Job Teardown: runs as root via systemd ExecStopPost=+
# Order:
#   1. Shred JIT config
#   2. Remove all Rootless Docker containers, volumes, and networks (while dockerd is still up)
#   3. Stop user@<uid>.service cleanly, then pkill -KILL -u gh-runner as safety net
#   4. Wipe writable workspace, diag logs, and /tmp files owned by gh-runner
#   5. Recreate clean workspace skeleton
set -uo pipefail

JIT_FILE="/run/sei-runner/jitconfig"
GH_UID=$(id -u gh-runner)

# 1. Shred single-use JIT config
if [[ -f "${JIT_FILE}" ]]; then
  shred -u "${JIT_FILE}" 2>/dev/null || rm -f "${JIT_FILE}"
fi

# 2. Force-remove all containers, volumes, and custom networks in Rootless Docker
if [[ -S "/run/user/${GH_UID}/docker.sock" ]]; then
  sudo -u gh-runner DOCKER_HOST="unix:///run/user/${GH_UID}/docker.sock" bash -c '
    docker ps -aq | xargs -r docker rm -f >/dev/null 2>&1 || true
    docker volume prune -af >/dev/null 2>&1 || true
    docker network prune -f >/dev/null 2>&1 || true
  ' || true
fi

# 3. Stop user systemd manager and terminate any remaining gh-runner processes
systemctl stop "user@${GH_UID}.service" >/dev/null 2>&1 || true
pkill -KILL -u gh-runner 2>/dev/null || true

# 4. Wipe writable workspace, diag logs, docker client state, and gh-runner temp files
rm -rf /home/gh-runner/_work /home/gh-runner/_diag /home/gh-runner/.docker
find /tmp -maxdepth 2 -user gh-runner -exec rm -rf {} + 2>/dev/null || true

# 5. Recreate clean workspace skeleton
install -d -m 0700 -o gh-runner -g gh-runner /home/gh-runner/_work /home/gh-runner/_diag
