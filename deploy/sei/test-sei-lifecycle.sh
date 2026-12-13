#!/usr/bin/env bash
# Simulated fail-closed lifecycle, reboot-safe recovery & Docker health verification
# exercising the actual sei-cleanup.sh and sei-jit-gen.sh scripts in an isolated sandbox.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SANDBOX="$(mktemp -d /tmp/sei-sim.XXXXXX)"
trap 'rm -rf "${SANDBOX}"' EXIT

# 1. Verify systemd unit invariants
UNIT_FILE="${SCRIPT_DIR}/sei-actions-runner.service"
if grep -q 'LoadCredential=' "${UNIT_FILE}"; then
  echo "FAIL: LoadCredential must not be present in ${UNIT_FILE}" >&2
  exit 1
fi
grep -q '^ExecStartPre=+/usr/local/sbin/sei-jit-gen.sh$' "${UNIT_FILE}"
grep -q '^ExecStopPost=+/usr/local/sbin/sei-cleanup.sh$' "${UNIT_FILE}"
grep -q '^User=gh-runner$' "${UNIT_FILE}"
grep -q '^StartLimitBurst=5$' "${UNIT_FILE}"

# 2. Prepare isolated sandbox & controlled command mocks
MOCK_BIN="${SANDBOX}/mock-bin"
LOG_FILE="${SANDBOX}/calls.log"
STATE_DIR="${SANDBOX}/mock-state"
mkdir -p \
  "${MOCK_BIN}" \
  "${STATE_DIR}" \
  "${SANDBOX}/opt/actions-runner" \
  "${SANDBOX}/etc/sei-runner" \
  "${SANDBOX}/run/sei-runner" \
  "${SANDBOX}/run/sei-runner-state" \
  "${SANDBOX}/var/lib/sei-runner" \
  "${SANDBOX}/run/user/999" \
  "${SANDBOX}/tmp"

openssl genrsa -out "${SANDBOX}/etc/sei-runner/app.pem" 2048 2>/dev/null
cat > "${SANDBOX}/etc/sei-runner/config.env" <<'EOF'
GITHUB_APP_ID=12345
GITHUB_INSTALLATION_ID=67890
GITHUB_REPO=seoprime90/intelligent-content-studio
RUNNER_NAME=sei-vm-1
RUNNER_GROUP_ID=1
EOF
touch "${SANDBOX}/opt/actions-runner/run.sh" \
      "${SANDBOX}/etc/sei-runner/gh-runner-docker.service"
python3 -c "import socket; s = socket.socket(socket.AF_UNIX); s.bind('${SANDBOX}/run/user/999/bus')"

# Mocks
cat > "${MOCK_BIN}/id" <<'EOF'
#!/usr/bin/env bash
if [[ "${1:-}" == "-u" ]]; then echo "999"; else /usr/bin/id "$@"; fi
EOF
cat > "${MOCK_BIN}/systemctl" <<EOF
#!/usr/bin/env bash
echo "systemctl \$*" >> "${LOG_FILE}"
if [[ "\$*" == *"is-active --quiet docker.service"* ]]; then
  if [[ -f "${STATE_DIR}/docker_stuck" ]]; then exit 0; fi
  if [[ -f "${STATE_DIR}/docker_down_after_start" ]]; then exit 3; fi
  if [[ -f "${STATE_DIR}/docker_started" ]]; then exit 0; fi
  exit 3
fi
if [[ "\$*" == *"--user start docker.service"* ]]; then
  touch "${STATE_DIR}/docker_started"
  exit 0
fi
if [[ "\$*" == *"--user stop docker.service"* ]]; then
  rm -f "${STATE_DIR}/docker_started"
  exit 0
fi
if [[ "\$*" == *"is-active --quiet"* ]]; then
  exit 3
fi
EOF
cat > "${MOCK_BIN}/docker" <<EOF
#!/usr/bin/env bash
echo "docker \$*" >> "${LOG_FILE}"
if [[ "\$1" == "info" && -f "${STATE_DIR}/docker_unhealthy" ]]; then
  exit 1
fi
exit 0
EOF
cat > "${MOCK_BIN}/sudo" <<EOF
#!/usr/bin/env bash
echo "sudo \$*" >> "${LOG_FILE}"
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
if [[ -f "${STATE_DIR}/proc_stuck" ]]; then exit 0; fi
exit 1
EOF
cat > "${MOCK_BIN}/chown" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
cat > "${MOCK_BIN}/install" <<'EOF'
#!/usr/bin/env bash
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
args=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    -user) shift 2 ;;
    *) args+=("$1"); shift ;;
  esac
done
/usr/bin/find "${args[@]}"
EOF
cat > "${MOCK_BIN}/curl" <<'EOF'
#!/usr/bin/env bash
if [[ "$*" == *"access_tokens"* ]]; then
  echo '{"token":"ghs_mock_token"}'
elif [[ "$*" == *"generate-jitconfig"* ]]; then
  echo '{"encoded_jit_config":"bW9ja19qaXRfY29uZmln"}'
fi
EOF
chmod +x "${MOCK_BIN}"/*

export SEI_RUNNER_USER="gh-runner"
export SEI_GH_HOME="${SANDBOX}/home/gh-runner"
export SEI_CONFIG_FILE="${SANDBOX}/etc/sei-runner/config.env"
export SEI_KEY_FILE="${SANDBOX}/etc/sei-runner/app.pem"
export SEI_JIT_FILE="${SANDBOX}/run/sei-runner/jitconfig"
export SEI_FAIL_MARKER="${SANDBOX}/run/sei-runner-state/cleanup.failed"
export SEI_CLEAN_MARKER="${SANDBOX}/var/lib/sei-runner/home.clean"
export SEI_CLEANUP_SCRIPT="${SCRIPT_DIR}/sei-cleanup.sh"
export SEI_TMP_DIR="${SANDBOX}/tmp"
export SEI_RUN_USER_DIR="${SANDBOX}/run/user"
export SEI_DOCKER_UNIT_BACKUP="${SANDBOX}/etc/sei-runner/gh-runner-docker.service"
SEI_EXPECT_OWNER="$(/usr/bin/id -un):$(/usr/bin/id -gn)"
export SEI_EXPECT_OWNER

run_cleanup() {
  PATH="${MOCK_BIN}:${PATH}" "${SCRIPT_DIR}/sei-cleanup.sh"
}

run_jit() {
  PATH="${MOCK_BIN}:${PATH}" "${SCRIPT_DIR}/sei-jit-gen.sh"
}

populate_dirty_home() {
  mkdir -p \
    "${SEI_GH_HOME}/_work/icpe" \
    "${SEI_GH_HOME}/_diag" \
    "${SEI_GH_HOME}/.local/share/docker/overlay2" \
    "${SEI_GH_HOME}/.docker" \
    "${SEI_GH_HOME}/.ssh" \
    "${SEI_GH_HOME}/.config/systemd/user"
  touch \
    "${SEI_JIT_FILE}" \
    "${SEI_GH_HOME}/_work/icpe/secret.tmp" \
    "${SEI_GH_HOME}/_diag/Worker.log" \
    "${SEI_GH_HOME}/.local/share/docker/overlay2/layer1" \
    "${SEI_GH_HOME}/.docker/config.json" \
    "${SEI_GH_HOME}/.bashrc" \
    "${SEI_GH_HOME}/.ssh/authorized_keys" \
    "${SEI_GH_HOME}/.config/systemd/user/evil.service"
}

# Case A: Simulated Docker stop failure -> fail closed, marker stays, JIT blocked
populate_dirty_home
touch "${STATE_DIR}/docker_stuck"
if run_cleanup 2>/dev/null; then
  echo "FAIL: cleanup should fail when Docker remains active" >&2; exit 1
fi
test -e "${SEI_FAIL_MARKER}"
test ! -e "${SEI_CLEAN_MARKER}"
if run_jit 2>/dev/null; then
  echo "FAIL: sei-jit-gen.sh must refuse to start while cleanup.failed exists" >&2; exit 1
fi
test ! -e "${SEI_JIT_FILE}"
rm -f "${STATE_DIR}/docker_stuck"

# Case B: Simulated remaining gh-runner process -> fail closed, marker stays, JIT blocked
touch "${STATE_DIR}/proc_stuck"
if run_cleanup 2>/dev/null; then
  echo "FAIL: cleanup should fail when gh-runner processes remain" >&2; exit 1
fi
test -e "${SEI_FAIL_MARKER}"
if run_jit 2>/dev/null; then
  echo "FAIL: sei-jit-gen.sh must refuse to start while cleanup.failed exists" >&2; exit 1
fi
rm -f "${STATE_DIR}/proc_stuck"

# Case C: Simulated Docker health check failure (docker info fails after restart) -> marker stays, JIT blocked
touch "${STATE_DIR}/docker_unhealthy"
if run_cleanup 2>/dev/null; then
  echo "FAIL: cleanup should fail when docker info fails" >&2; exit 1
fi
test -e "${SEI_FAIL_MARKER}"
test ! -e "${SEI_CLEAN_MARKER}"
if run_jit 2>/dev/null; then
  echo "FAIL: sei-jit-gen.sh must refuse to start when cleanup.failed exists" >&2; exit 1
fi
rm -f "${STATE_DIR}/docker_unhealthy"

# Case D: Normal cleanup -> wipes dirty state, verifies docker info, sets home.clean, removes cleanup.failed
run_cleanup
test ! -e "${SEI_FAIL_MARKER}"
test -e "${SEI_CLEAN_MARKER}"
for gone in \
  "${SEI_JIT_FILE}" \
  "${SEI_GH_HOME}/.local/share/docker" \
  "${SEI_GH_HOME}/.docker" \
  "${SEI_GH_HOME}/.bashrc" \
  "${SEI_GH_HOME}/.ssh" \
  "${SEI_GH_HOME}/.config/systemd/user/evil.service" \
  "${SEI_GH_HOME}/_work/icpe" \
  "${SEI_GH_HOME}/_diag/Worker.log"; do
  test ! -e "${gone}"
done
for kept in \
  "${SEI_GH_HOME}/_work" \
  "${SEI_GH_HOME}/_diag" \
  "${SEI_GH_HOME}/.config/systemd/user/docker.service" \
  "${SANDBOX}/opt/actions-runner/run.sh" \
  "${SANDBOX}/etc/sei-runner/app.pem"; do
  test -e "${kept}"
done

# Case E: Reboot scenario — /run wiped (no cleanup.failed), home.clean missing, dirty home remains
# 1) If recovery fails (docker_unhealthy), JIT MUST NOT be generated and cleanup.failed is armed
rm -rf "${SANDBOX}/run/sei-runner-state"/* "${SEI_CLEAN_MARKER}"
populate_dirty_home
rm -f "${SEI_JIT_FILE}"
touch "${STATE_DIR}/docker_unhealthy"
if run_jit 2>/dev/null; then
  echo "FAIL: JIT must not be generated when reboot recovery fails" >&2; exit 1
fi
test ! -e "${SEI_JIT_FILE}"
test -e "${SEI_FAIL_MARKER}"
rm -f "${STATE_DIR}/docker_unhealthy"

# 2) Clear failure marker after operator recovery -> reboot with missing home.clean auto-recovers and issues JIT
rm -f "${SEI_FAIL_MARKER}"
run_jit
test -s "${SEI_JIT_FILE}"
test ! -e "${SEI_CLEAN_MARKER}"  # Disarmed while job is active

# Case F: Dirty .config and .local even when home.clean exists -> must reject clean state and force recovery
# First restore clean state, then plant dirty files in .config and .local
rm -f "${SEI_JIT_FILE}"
run_cleanup
test -e "${SEI_CLEAN_MARKER}"

# F1) Unexpected file in .local -> if recovery fails (docker_unhealthy), JIT must be blocked
mkdir -p "${SEI_GH_HOME}/.local/share"
touch "${SEI_GH_HOME}/.local/share/leaked.txt"
touch "${STATE_DIR}/docker_unhealthy"
if run_jit 2>/dev/null; then
  echo "FAIL: dirty .local must fail clean-state check and trigger recovery" >&2; exit 1
fi
test ! -e "${SEI_JIT_FILE}"
rm -f "${STATE_DIR}/docker_unhealthy" "${SEI_FAIL_MARKER}"

# F2) Unexpected file in .config -> triggers recovery, wipes .config/evil.conf and .local, then issues JIT
run_cleanup
mkdir -p "${SEI_GH_HOME}/.local/bin"
touch "${SEI_GH_HOME}/.config/evil.conf" "${SEI_GH_HOME}/.local/bin/persist"
run_jit
test -s "${SEI_JIT_FILE}"
test ! -e "${SEI_GH_HOME}/.config/evil.conf"
test ! -e "${SEI_GH_HOME}/.local"
test -e "${SEI_GH_HOME}/.config/systemd/user/docker.service"

# Case G: Symlink in permitted paths (_work and docker.service) must fail clean-state check
# G1) _work replaced with symlink -> if recovery fails, JIT is blocked
rm -f "${SEI_JIT_FILE}"
run_cleanup
rmdir "${SEI_GH_HOME}/_work"
mkdir -p "${SANDBOX}/tmp/symlink-target"
chmod 700 "${SANDBOX}/tmp/symlink-target"
ln -s "${SANDBOX}/tmp/symlink-target" "${SEI_GH_HOME}/_work"
touch "${STATE_DIR}/docker_unhealthy"
if run_jit 2>/dev/null; then
  echo "FAIL: symlinked _work must fail clean-state check" >&2; exit 1
fi
test ! -e "${SEI_JIT_FILE}"
rm -f "${STATE_DIR}/docker_unhealthy" "${SEI_FAIL_MARKER}"

# G2) docker.service replaced with symlink -> triggers recovery (replaces symlink with regular file) and issues JIT
run_cleanup
rm -f "${SEI_GH_HOME}/.config/systemd/user/docker.service"
ln -s "${SANDBOX}/etc/sei-runner/gh-runner-docker.service" "${SEI_GH_HOME}/.config/systemd/user/docker.service"
run_jit
test -s "${SEI_JIT_FILE}"
test ! -L "${SEI_GH_HOME}/.config/systemd/user/docker.service"
test -f "${SEI_GH_HOME}/.config/systemd/user/docker.service"

echo "SEI reboot-safe fail-closed lifecycle simulation: PASS"
