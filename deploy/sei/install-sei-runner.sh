#!/usr/bin/env bash
# Idempotent installer for SEI Phase 1 GitHub Actions Runner on Debian 13 (192.168.10.12)
set -euo pipefail

RUNNER_VERSION="2.339.0"
RUNNER_SHA256="f0838d46be1acab720e7d01fdb60ff7b3b5b6c763c3de9d045aadfcbbb4a1599"
RUNNER_TAR="actions-runner-linux-x64-${RUNNER_VERSION}.tar.gz"
RUNNER_URL="https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/${RUNNER_TAR}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ $EUID -ne 0 ]]; then
  echo "Run as root (or via sudo)" >&2
  exit 1
fi

GH_UID=$(id -u gh-runner)

# 1. Harden amdci home directory permissions
chmod 700 /home/amdci

# 2. Install immutable actions-runner binaries in /opt/actions-runner (root-owned)
VERSION_MARKER="/opt/actions-runner/.sei-runner-version"
if [[ ! -x /opt/actions-runner/run.sh ]] || [[ "$(cat "${VERSION_MARKER}" 2>/dev/null || true)" != "${RUNNER_VERSION}" ]]; then
  mkdir -p /opt/actions-runner
  tmp_tar=$(mktemp /tmp/actions-runner.XXXXXX.tar.gz)
  curl -fsSL -o "${tmp_tar}" "${RUNNER_URL}"
  echo "${RUNNER_SHA256}  ${tmp_tar}" | sha256sum -c -
  tar xzf "${tmp_tar}" -C /opt/actions-runner
  rm -f "${tmp_tar}"
  /opt/actions-runner/bin/installdependencies.sh
  printf '%s\n' "${RUNNER_VERSION}" > "${VERSION_MARKER}"
fi

chown -R root:root /opt/actions-runner
chmod -R go-w /opt/actions-runner

# Symlink _diag to gh-runner writable home so binaries remain read-only
rm -rf /opt/actions-runner/_diag
ln -s /home/gh-runner/_diag /opt/actions-runner/_diag
install -d -m 0700 -o gh-runner -g gh-runner /home/gh-runner/_work /home/gh-runner/_diag

# 3. Install controller & cleanup scripts (root-owned)
install -m 0700 -o root -g root "${SCRIPT_DIR}/sei-jit-gen.sh" /usr/local/sbin/sei-jit-gen.sh
install -m 0700 -o root -g root "${SCRIPT_DIR}/sei-cleanup.sh" /usr/local/sbin/sei-cleanup.sh

# 4. Prepare /etc/sei-runner (0700 root:root) and enforce permissions on existing secrets
install -d -m 0700 -o root -g root /etc/sei-runner
chown -R root:root /etc/sei-runner
[[ -f /etc/sei-runner/app.pem ]] && chmod 0400 /etc/sei-runner/app.pem
[[ -f /etc/sei-runner/config.env ]] && chmod 0600 /etc/sei-runner/config.env
if [[ -f /home/gh-runner/.config/systemd/user/docker.service && ! -f /etc/sei-runner/gh-runner-docker.service ]]; then
  install -m 0644 -o root -g root /home/gh-runner/.config/systemd/user/docker.service /etc/sei-runner/gh-runner-docker.service
fi
if [[ ! -f /etc/sei-runner/config.env ]]; then
  cat <<'CONF' > /etc/sei-runner/config.env.example
GITHUB_APP_ID=REPLACE_WITH_APP_ID
GITHUB_INSTALLATION_ID=REPLACE_WITH_INSTALLATION_ID
GITHUB_REPO=seoprime90/intelligent-content-studio
RUNNER_NAME=sei-vm-1
RUNNER_GROUP_ID=1
CONF
  chmod 0600 /etc/sei-runner/config.env.example
fi

# 5. Install systemd service (does not start until app.pem + config.env exist)
sed "s/__GH_UID__/${GH_UID}/g" "${SCRIPT_DIR}/sei-actions-runner.service" > /etc/systemd/system/sei-actions-runner.service
chmod 0644 /etc/systemd/system/sei-actions-runner.service
systemctl daemon-reload
systemctl enable sei-actions-runner.service

echo "SEI Phase 1 runner binaries & systemd unit installed (GH_UID=${GH_UID})."
echo "Next: place /etc/sei-runner/app.pem (0400) and /etc/sei-runner/config.env (0600), then run: systemctl start sei-actions-runner.service"
