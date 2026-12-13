#!/usr/bin/env bash
# Mandatory Post-Job Teardown: runs as root via systemd ExecStopPost=+
# Order:
#   1. Shred JIT config
#   2. Stop Rootless Docker cleanly
#   3. Stop user@<uid>.service and pkill -KILL -u gh-runner
#   4. Wipe all writable Docker state (images/cache/volumes/networks) & runner workspace
#   5. Recreate clean workspace skeleton and restart Rootless Docker cleanly
#   (Preserves /opt/actions-runner and /etc/sei-runner)
set -uo pipefail

JIT_FILE="/run/sei-runner/jitconfig"
GH_UID=$(id -u gh-runner)

# 1. Shred single-use JIT config
if [[ -f "${JIT_FILE}" ]]; then
  shred -u "${JIT_FILE}" 2>/dev/null || rm -f "${JIT_FILE}"
fi

# 2. Stop Rootless Docker gracefully before wiping its storage
if [[ -S "/run/user/${GH_UID}/bus" ]]; then
  sudo -u gh-runner XDG_RUNTIME_DIR="/run/user/${GH_UID}" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${GH_UID}/bus" \
    systemctl --user stop docker.service docker.socket >/dev/null 2>&1 || true
fi

# 3. Stop user systemd manager and terminate any remaining gh-runner processes
systemctl stop "user@${GH_UID}.service" >/dev/null 2>&1 || true
pkill -KILL -u gh-runner 2>/dev/null || true

# 4. Wipe all writable Rootless Docker data, cache, workspace, diag logs, and temp files
rm -rf /home/gh-runner/.local/share/docker \
       /home/gh-runner/.docker \
       /home/gh-runner/_work \
       /home/gh-runner/_diag
find /tmp -maxdepth 2 -user gh-runner -exec rm -rf {} + 2>/dev/null || true

# 5. Recreate clean workspace skeleton and restart Rootless Docker cleanly
install -d -m 0700 -o gh-runner -g gh-runner /home/gh-runner/_work /home/gh-runner/_diag
systemctl start "user@${GH_UID}.service" >/dev/null 2>&1 || true
if [[ -S "/run/user/${GH_UID}/bus" ]]; then
  sudo -u gh-runner XDG_RUNTIME_DIR="/run/user/${GH_UID}" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${GH_UID}/bus" \
    systemctl --user start docker.service >/dev/null 2>&1 || true
fi
