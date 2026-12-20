"""Static & precedence checks for Plesk domain-level Nginx reverse-proxy routing."""

from __future__ import annotations

import pathlib
import re

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
_NGINX_CONF = _REPO_ROOT / "deploy/plesk/icpe-nginx-additional.conf"
_RUNBOOK = _REPO_ROOT / "docs/operations/plesk-production-deployment.md"
_COMPOSE = _REPO_ROOT / "docker-compose.plesk.yml"


def _strip_comments(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))


def test_plesk_nginx_uses_prefix_override_for_api() -> None:
    raw = _NGINX_CONF.read_text(encoding="utf-8")
    active = _strip_comments(raw)

    # Must use `^~` so `/api/` beats Plesk Docker Proxy Rule's `location ~ ^/.*` regex.
    assert "location ^~ /api/ {" in active
    assert not re.search(r"location\s+/api/\s*\{", active)
    # Must NOT define a duplicate `location /` that conflicts with Plesk-generated config.
    assert not re.search(r"location\s+/\s*\{", active)


def test_plesk_nginx_proxies_only_to_loopback_backend_and_preserves_headers() -> None:
    active = _strip_comments(_NGINX_CONF.read_text(encoding="utf-8"))
    assert "proxy_pass http://127.0.0.1:18000;" in active
    assert "client_max_body_size 12m;" in active
    assert "proxy_http_version 1.1;" in active
    assert "proxy_set_header Host $http_host;" in active
    assert "proxy_set_header X-Real-IP $remote_addr;" in active
    assert "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;" in active
    assert "proxy_set_header X-Forwarded-Proto https;" in active
    assert "proxy_set_header Upgrade $http_upgrade;" in active
    assert 'proxy_set_header Connection "upgrade";' in active
    assert "18000" in _COMPOSE.read_text(encoding="utf-8")


def test_runbook_matches_nginx_additional_conf() -> None:
    runbook = _RUNBOOK.read_text(encoding="utf-8")
    active = _strip_comments(_NGINX_CONF.read_text(encoding="utf-8")).strip()
    assert "location ^~ /api/ {" in runbook
    assert "vhost_nginx.conf" in runbook
    assert "deploy/plesk/icpe-nginx-additional.conf" in runbook
    assert active in runbook


def test_compose_exposes_only_loopback_api_and_frontend_ports() -> None:
    compose = _COMPOSE.read_text(encoding="utf-8")
    published = re.findall(r'-\s*"([^"]+:\d+:\d+)"', compose)
    assert sorted(published) == ["127.0.0.1:13000:3000", "127.0.0.1:18000:8000"]
