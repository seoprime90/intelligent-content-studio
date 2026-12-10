"""Validation tests for staging Compose proxy IP pinning and Uvicorn trust boundary."""

from __future__ import annotations

import ipaddress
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

    subnet_cfg = compose_data["networks"]["icpe_staging_net"]["ipam"]["config"][0]["subnet"]
    assert ipaddress.ip_address(proxy_ip) in ipaddress.ip_network(subnet_cfg, strict=False)

    api_cmd: list[str] = services["api"]["command"]
    assert "--proxy-headers" in api_cmd
    idx = api_cmd.index("--forwarded-allow-ips")
    forwarded_arg = api_cmd[idx + 1]
    assert forwarded_arg == f"${{FORWARDED_ALLOW_IPS:-{proxy_ip}}}"

    assert env_values["FORWARDED_ALLOW_IPS"] == proxy_ip
    assert ipaddress.ip_address(env_values["FORWARDED_ALLOW_IPS"]) == ipaddress.ip_address(proxy_ip)

    assert services["proxy"]["ports"] == ["127.0.0.1:8080:8080"]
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
