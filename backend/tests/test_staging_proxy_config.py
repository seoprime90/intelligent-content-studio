"""Validation tests for staging Compose proxy IP pinning and Uvicorn trust boundary."""

from __future__ import annotations

import asyncio
import ipaddress
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi import FastAPI, Request
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

_REPO_ROOT = Path(__file__).resolve().parents[2]
_STAGING_COMPOSE_PATH = _REPO_ROOT / "docker-compose.staging.yml"
_STAGING_ENV_EXAMPLE_PATH = _REPO_ROOT / ".env.staging.example"
_STAGING_NGINX_CONF_PATH = _REPO_ROOT / "deploy" / "staging" / "nginx.conf"


def _load_env_example(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip()
    return values


def test_staging_compose_pins_nginx_static_ip_and_restricts_uvicorn_forwarded_allow_ips() -> None:
    compose_data: dict[str, Any] = yaml.safe_load(_STAGING_COMPOSE_PATH.read_text(encoding="utf-8"))
    env_values = _load_env_example(_STAGING_ENV_EXAMPLE_PATH)

    services: dict[str, Any] = compose_data["services"]
    proxy_ip = services["proxy"]["networks"]["icpe_staging_net"]["ipv4_address"]
    assert ipaddress.ip_address(proxy_ip) == ipaddress.ip_address("172.28.0.10")

    ipam_cfg = compose_data["networks"]["icpe_staging_net"]["ipam"]["config"][0]
    subnet_net = ipaddress.ip_network(ipam_cfg["subnet"], strict=False)
    ip_range_net = ipaddress.ip_network(ipam_cfg["ip_range"], strict=False)
    assert ipaddress.ip_address(proxy_ip) in subnet_net
    assert ip_range_net.subnet_of(subnet_net)
    assert ipaddress.ip_address(proxy_ip) not in ip_range_net

    assert services["worker-media-retention"]["healthcheck"]["timeout"] == "10s"

    api_cmd: list[str] = services["api"]["command"]
    assert "--proxy-headers" in api_cmd
    idx = api_cmd.index("--forwarded-allow-ips")
    forwarded_arg = api_cmd[idx + 1]
    assert forwarded_arg == proxy_ip
    assert "$" not in forwarded_arg
    assert ipaddress.ip_address(forwarded_arg) == ipaddress.ip_address(proxy_ip)

    assert "FORWARDED_ALLOW_IPS" not in env_values

    assert services["proxy"]["ports"] == ["127.0.0.1:8443:8443"]
    assert "./certs:/etc/nginx/certs:ro" in services["proxy"]["volumes"]
    expected_cors = "https://127.0.0.1:8443,https://localhost:8443"
    assert env_values["ICPE_CORS_ORIGINS"] == expected_cors
    assert services["api"]["environment"]["ICPE_CORS_ORIGINS"] == (
        f"${{ICPE_CORS_ORIGINS:-{expected_cors}}}"
    )
    for internal_service in ("postgres", "redis", "minio", "api", "frontend"):
        assert "ports" not in services[internal_service]

    assert services["api"]["environment"]["CP07_WORKFLOWS_ENABLED"] == "false"
    assert env_values["CP07_WORKFLOWS_ENABLED"] == "false"
    assert "worker-workflow-coordinator" not in services


@pytest.mark.asyncio
async def test_staging_proxy_ip_trust_boundary_rejects_sibling_container_spoofing() -> None:
    app = FastAPI()

    @app.get("/probe")
    async def _probe(request: Request) -> dict[str, str | None]:
        return {
            "client_host": request.client.host if request.client is not None else None,
            "scheme": request.url.scheme,
        }

    wrapped = ProxyHeadersMiddleware(app, trusted_hosts=["172.28.0.10"])  # type: ignore[arg-type]

    # Trusted Nginx static IP on icpe_staging_net may forward client IP and proto.
    nginx_transport = httpx.ASGITransport(app=wrapped, client=("172.28.0.10", 45000))  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=nginx_transport, base_url="http://api") as nginx_client:
        trusted_resp = await nginx_client.get(
            "/probe",
            headers={"X-Forwarded-For": "198.51.100.42", "X-Forwarded-Proto": "https"},
        )
        assert trusted_resp.status_code == 200
        assert trusted_resp.json() == {"client_host": "198.51.100.42", "scheme": "https"}

    # A sibling container in 172.28.0.0/24 cannot spoof forwarding headers.
    sibling_transport = httpx.ASGITransport(app=wrapped, client=("172.28.0.20", 45000))  # type: ignore[arg-type]
    async with httpx.AsyncClient(
        transport=sibling_transport, base_url="http://api"
    ) as sibling_client:
        untrusted_resp = await sibling_client.get(
            "/probe",
            headers={"X-Forwarded-For": "198.51.100.42", "X-Forwarded-Proto": "https"},
        )
        assert untrusted_resp.status_code == 200
        assert untrusted_resp.json() == {"client_host": "172.28.0.20", "scheme": "http"}


@pytest.mark.asyncio
async def test_staging_media_retention_healthcheck_uses_lightweight_probe() -> None:
    from icpe.workers.health import WorkerHealthServer

    compose_data: dict[str, Any] = yaml.safe_load(_STAGING_COMPOSE_PATH.read_text(encoding="utf-8"))
    svc = compose_data["services"]["worker-media-retention"]
    hc = svc["healthcheck"]
    assert hc["interval"] == "15s"
    assert hc["timeout"] == "10s"
    assert hc["retries"] == 5
    assert svc["cpus"] == 0.25
    assert svc["mem_limit"] == "256m"

    test_cmd: list[str] = hc["test"]
    assert test_cmd[0:3] == ["CMD", "/app/backend/.venv/bin/python", "-c"]
    probe_code = test_cmd[3]
    assert "http://127.0.0.1:8081/readyz" in probe_code
    assert "uv" not in " ".join(test_cmd)
    assert "icpe.cli" not in probe_code

    ready_flag = True

    async def _probe() -> tuple[bool, dict[str, str]]:
        return ready_flag, {"postgres": "ok" if ready_flag else "error"}

    server = WorkerHealthServer(
        worker_name="media-retention",
        readiness_probe=_probe,
        host="127.0.0.1",
        port=0,
    )
    await server.start()
    try:
        assert server.bound_port is not None
        port_probe_code = probe_code.replace(":8081", f":{server.bound_port}")

        res_ok = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", port_probe_code],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert res_ok.returncode == 0

        ready_flag = False
        res_not_ready = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", port_probe_code],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert res_not_ready.returncode != 0

        ready_flag = True
        server.mark_stopping()
        res_stopping = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", port_probe_code],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert res_stopping.returncode != 0
    finally:
        await server.close()


def test_staging_nginx_config_enforces_tls_and_internal_only_healthcheck() -> None:
    nginx_conf = _STAGING_NGINX_CONF_PATH.read_text(encoding="utf-8")

    assert "listen 8443 ssl;" in nginx_conf
    assert "ssl_certificate /etc/nginx/certs/staging.crt;" in nginx_conf
    assert "ssl_certificate_key /etc/nginx/certs/staging.key;" in nginx_conf
    assert "ssl_protocols TLSv1.2 TLSv1.3;" in nginx_conf
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in nginx_conf

    # Plain HTTP listener must be restricted to container loopback for healthcheck only.
    assert "listen 127.0.0.1:8080;" in nginx_conf
    assert "location = /api/v1/health/live" in nginx_conf
    assert "return 404;" in nginx_conf
    assert "listen 8080;" not in nginx_conf
