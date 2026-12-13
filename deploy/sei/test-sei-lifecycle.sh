#!/usr/bin/env bash
# Simulated lifecycle & cleanup verification exercising the actual sei-cleanup.sh
# in an isolated sandbox with controlled command mocks (no VM/root/secrets required).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SANDBOX="$(mktemp -d /tmp/sei-sim.XXXXXX)"
trap 'rm -rf "${SANDBOX}"' EXIT

# 1. Verify systemd unit security invariants
UNIT_FILE="${SCRIPT_DIR}/sei-actions-runner.service"
if grep -q 'LoadCredential=' "${UNIT_FILE}"; then
  echo "FAIL: LoadCredential must not be present in ${UNIT_FILE}" >&2
  exit 1
fi
grep -q '^ExecStartPre=+/usr/local/sbin/sei-jit-gen.sh$' "${UNIT_FILE}"
grep -q '^ExecStopPost=+/usr/local/sbin/sei-cleanup.sh$' "${UNIT_FILE}"
grep -q '^User=gh-runner$' "${UNIT_FILE}"
grep -q '^StartLimitBurst=5$' "${UNIT_FILE}"

# 2. Verify controller key isolation invariants
JIT_SCRIPT="${SCRIPT_DIR}/sei-jit-gen.sh"
if grep -q 'CREDENTIALS_DIRECTORY' "${JIT_SCRIPT}"; then
  echo "FAIL: sei-jit-gen.sh must read /etc/sei-runner/app.pem directly, not CREDENTIALS_DIRECTORY" >&2
  exit 1
fi
# shellcheck disable=SC2016
grep -q 'chmod 0400 "\${KEY_FILE}"' "${JIT_SCRIPT}"
grep -q 'chmod 0700 /etc/sei-runner' "${JIT_SCRIPT}"
# shellcheck disable=SC2016
grep -q 'chmod 0440 "\${JIT_FILE}"' "${JIT_SCRIPT}"

# 3. Build isolated sandbox & controlled command mocks
MOCK_BIN="${SANDBOX}/mock-bin"
LOG_FILE="${SANDBOX}/calls.log"
mkdir -p \
  "${MOCK_BIN}" \
  "${SANDBOX}/opt/actions-runner" \
  "${SANDBOX}/etc/sei-runner" \
  "${SANDBOX}/run/sei-runner" \
  "${SANDBOX}/run/user/999" \
  "${SANDBOX}/tmp" \
  "${SANDBOX}/home/gh-runner/_work/icpe" \
  "${SANDBOX}/home/gh-runner/_diag" \
  "${SANDBOX}/home/gh-runner/.local/share/docker/overlay2" \
  "${SANDBOX}/home/gh-runner/.local/bin" \
  "${SANDBOX}/home/gh-runner/.docker" \
  "${SANDBOX}/home/gh-runner/.ssh" \
  "${SANDBOX}/home/gh-runner/.config/systemd/user"

# Create mock persistent/compromised job artifacts
touch \
  "${SANDBOX}/opt/actions-runner/run.sh" \
  "${SANDBOX}/etc/sei-runner/app.pem" \
  "${SANDBOX}/etc/sei-runner/gh-runner-docker.service" \
  "${SANDBOX}/run/sei-runner/jitconfig" \
  "${SANDBOX}/home/gh-runner/_work/icpe/secret.tmp" \
  "${SANDBOX}/home/gh-runner/_diag/Worker.log" \
  "${SANDBOX}/home/gh-runner/.local/share/docker/overlay2/layer1" \
  "${SANDBOX}/home/gh-runner/.local/bin/backdoor" \
  "${SANDBOX}/home/gh-runner/.docker/config.json" \
  "${SANDBOX}/home/gh-runner/.bashrc" \
  "${SANDBOX}/home/gh-runner/.profile" \
  "${SANDBOX}/home/gh-runner/.ssh/authorized_keys" \
  "${SANDBOX}/home/gh-runner/.config/systemd/user/evil.service"

# Mock system commands (never touch real host)
cat > "${MOCK_BIN}/id" <<'EOF'
#!/usr/bin/env bash
if [[ "${1:-}" == "-u" ]]; then echo "999"; else /usr/bin/id "$@"; fi
EOF
cat > "${MOCK_BIN}/systemctl" <<EOF
#!/usr/bin/env bash
echo "systemctl \$*" >> "${LOG_FILE}"
EOF
cat > "${MOCK_BIN}/sudo" <<EOF
#!/usr/bin/env bash
echo "sudo \$*" >> "${LOG_FILE}"
# Skip -u <user> and env assignments, execute remaining command (e.g., mock systemctl)
shift 2
while [[ "\${1:-}" == *=* ]]; do shift; done
"\$@"
EOF
cat > "${MOCK_BIN}/pkill" <<EOF
#!/usr/bin/env bash
echo "pkill \$*" >> "${LOG_FILE}"
EOF
cat > "${MOCK_BIN}/pgrep" <<EOF
#!/usr/bin/env bash
echo "pgrep \$*" >> "${LOG_FILE}"
exit 1
EOF
cat > "${MOCK_BIN}/install" <<'EOF'
#!/usr/bin/env bash
# Strip -o <owner> and -g <group> for unprivileged sandbox execution
args=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    -o|-g) shift 2 ;;
    *) args+=("$1"); shift ;;
  esac
done
/usr/bin/install "${args[@]}"
EOF
cat > "${MOCK_BIN}/find" <<'EOF'
#!/usr/bin/env bash
# Strip -user <user> for unprivileged sandbox execution
args=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    -user) shift 2 ;;
    *) args+=("$1"); shift ;;
  esac
done
/usr/bin/find "${args[@]}"
EOF
chmod +x "${MOCK_BIN}"/*

# Execute the actual sei-cleanup.sh against the sandbox
PATH="${MOCK_BIN}:${PATH}" \
  SEI_RUNNER_USER="gh-runner" \
  SEI_GH_HOME="${SANDBOX}/home/gh-runner" \
  SEI_JIT_FILE="${SANDBOX}/run/sei-runner/jitconfig" \
  SEI_TMP_DIR="${SANDBOX}/tmp" \
  SEI_RUN_USER_DIR="${SANDBOX}/run/user" \
  SEI_DOCKER_UNIT_BACKUP="${SANDBOX}/etc/sei-runner/gh-runner-docker.service" \
  "${SCRIPT_DIR}/sei-cleanup.sh"

# Assert all job-controlled files, dotfiles, user systemd units, Docker data, and temp files are wiped
for gone in \
  "${SANDBOX}/run/sei-runner/jitconfig" \
  "${SANDBOX}/home/gh-runner/.local/share/docker" \
  "${SANDBOX}/home/gh-runner/.local/bin/backdoor" \
  "${SANDBOX}/home/gh-runner/.docker" \
  "${SANDBOX}/home/gh-runner/.bashrc" \
  "${SANDBOX}/home/gh-runner/.profile" \
  "${SANDBOX}/home/gh-runner/.ssh" \
  "${SANDBOX}/home/gh-runner/.config/systemd/user/evil.service" \
  "${SANDBOX}/home/gh-runner/_work/icpe" \
  "${SANDBOX}/home/gh-runner/_diag/Worker.log"; do
  if [[ -e "${gone}" ]]; then
    echo "FAIL: expected ${gone} to be wiped" >&2
    exit 1
  fi
done

# Assert required clean skeleton, restored docker.service unit, and root-owned assets are preserved
for kept in \
  "${SANDBOX}/home/gh-runner/_work" \
  "${SANDBOX}/home/gh-runner/_diag" \
  "${SANDBOX}/home/gh-runner/.config/systemd/user/docker.service" \
  "${SANDBOX}/opt/actions-runner/run.sh" \
  "${SANDBOX}/etc/sei-runner/app.pem"; do
  if [[ ! -e "${kept}" ]]; then
    echo "FAIL: expected ${kept} to be preserved" >&2
    exit 1
  fi
done

# Assert cleanup stopped user@999.service before restarting it
grep -q '^systemctl stop user@999.service$' "${LOG_FILE}"
grep -q '^systemctl start user@999.service$' "${LOG_FILE}"

echo "SEI lifecycle simulation (actual sei-cleanup.sh): PASS"
