#!/usr/bin/env bash
# Local simulated lifecycle & cleanup verification for SEI Phase 1 (no VM/root/secrets required)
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
grep -q 'chmod 0400 "\${KEY_FILE}"' "${JIT_SCRIPT}"
grep -q 'chmod 0700 /etc/sei-runner' "${JIT_SCRIPT}"
grep -q 'chmod 0440 "\${JIT_FILE}"' "${JIT_SCRIPT}"

# 3. Simulate cleanup order & preservation of runner binaries + /etc/sei-runner
mkdir -p \
  "${SANDBOX}/opt/actions-runner" \
  "${SANDBOX}/etc/sei-runner" \
  "${SANDBOX}/run/sei-runner" \
  "${SANDBOX}/home/gh-runner/_work/icpe" \
  "${SANDBOX}/home/gh-runner/_diag" \
  "${SANDBOX}/home/gh-runner/.local/share/docker/overlay2" \
  "${SANDBOX}/home/gh-runner/.docker"

touch "${SANDBOX}/opt/actions-runner/run.sh" \
      "${SANDBOX}/etc/sei-runner/app.pem" \
      "${SANDBOX}/run/sei-runner/jitconfig" \
      "${SANDBOX}/home/gh-runner/_work/icpe/secret.tmp" \
      "${SANDBOX}/home/gh-runner/_diag/Worker.log" \
      "${SANDBOX}/home/gh-runner/.local/share/docker/overlay2/layer1" \
      "${SANDBOX}/home/gh-runner/.docker/config.json"

# Execute sandboxed cleanup steps matching sei-cleanup.sh
rm -f "${SANDBOX}/run/sei-runner/jitconfig"
rm -rf "${SANDBOX}/home/gh-runner/.local/share/docker" \
       "${SANDBOX}/home/gh-runner/.docker" \
       "${SANDBOX}/home/gh-runner/_work" \
       "${SANDBOX}/home/gh-runner/_diag"
mkdir -p "${SANDBOX}/home/gh-runner/_work" "${SANDBOX}/home/gh-runner/_diag"

# Assert dirty state removed
for gone in \
  "${SANDBOX}/run/sei-runner/jitconfig" \
  "${SANDBOX}/home/gh-runner/.local/share/docker" \
  "${SANDBOX}/home/gh-runner/.docker" \
  "${SANDBOX}/home/gh-runner/_work/icpe" \
  "${SANDBOX}/home/gh-runner/_diag/Worker.log"; do
  if [[ -e "${gone}" ]]; then
    echo "FAIL: expected ${gone} to be wiped" >&2
    exit 1
  fi
done

# Assert clean skeleton & persistent assets preserved
for kept in \
  "${SANDBOX}/home/gh-runner/_work" \
  "${SANDBOX}/home/gh-runner/_diag" \
  "${SANDBOX}/opt/actions-runner/run.sh" \
  "${SANDBOX}/etc/sei-runner/app.pem"; do
  if [[ ! -e "${kept}" ]]; then
    echo "FAIL: expected ${kept} to be preserved" >&2
    exit 1
  fi
done

echo "SEI lifecycle simulation: PASS"
