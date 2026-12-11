#!/usr/bin/env python3
"""Interactive operator tool: configure the tenant 9Router provider via the ICPE API.

Stores the 9Router API key only through `PATCH /api/v1/ai/providers/{id}` (server-side
Fernet-encrypted CredentialVault storage), registers one model, and runs a bounded
real-model test (`POST /api/v1/ai/models/{id}/test`, "Reply with OK only.").

Secrets (ICPE password, 9Router API key) are read with getpass, kept in memory only,
never passed as arguments, and redacted from all output. Standard library only.

Usage (interactive TTY on the production host):
    python3 deploy/prod/configure-9router.py [--icpe-url https://icpe.pishrotak.ir]
"""

from __future__ import annotations

import argparse
import getpass
import json
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_SECRETS: list[str] = []
_CTX = ssl.create_default_context()


def _redact(text: str) -> str:
    for s in _SECRETS:
        if s:
            text = text.replace(s, "[REDACTED]")
    return text


def _out(msg: str) -> None:
    print(_redact(msg), flush=True)


def _fail(msg: str) -> None:
    _out(f"FAIL: {msg}")
    sys.exit(1)


def _request(
    method: str,
    url: str,
    *,
    token: str | None = None,
    origin: str | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = 60.0,
) -> tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if origin:
        req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read() or b"null")
        except ValueError:
            detail = None
        return exc.code, detail
    except (urllib.error.URLError, TimeoutError, ssl.SSLError) as exc:
        _fail(f"{method} {urllib.parse.urlsplit(url).path}: {type(exc).__name__}")
        raise  # unreachable


def _detail(payload: Any) -> str:
    if isinstance(payload, dict) and "detail" in payload:
        return _redact(str(payload["detail"]))[:300]
    return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--icpe-url", default="https://icpe.pishrotak.ir")
    args = ap.parse_args()
    if not sys.stdin.isatty():
        _fail("must be run from an interactive terminal")

    base = args.icpe_url.rstrip("/")
    api = f"{base}/api/v1"
    email = input("ICPE owner email: ").strip()
    password = getpass.getpass("ICPE owner password: ")
    _SECRETS.append(password)
    nr_url = input("9Router base URL (https://.../v1): ").strip().rstrip("/")
    nr_key = getpass.getpass("9Router API key: ").strip()
    _SECRETS.append(nr_key)
    model_key = input("9Router model key: ").strip()
    if not (email and password and nr_key and model_key):
        _fail("all inputs are required")
    if urllib.parse.urlsplit(nr_url).scheme != "https":
        _fail("9Router base URL must use https")

    status, login = _request(
        "POST", f"{api}/auth/login", origin=base, body={"email": email, "password": password}
    )
    if status != 200 or not isinstance(login, dict):
        _fail(f"login status={status} {_detail(login)}")
    token = login["access_token"]
    _SECRETS.append(token)
    role = login["active_tenant"]["role"]
    tenant_id = login["active_tenant"]["id"]
    _out(f"login_status=200 tenant_id={tenant_id} role={role}")
    if role not in ("owner", "admin"):
        _fail("owner/admin role required")

    try:
        status, providers = _request("GET", f"{api}/ai/providers", token=token)
        if status != 200:
            _fail(f"list providers status={status} {_detail(providers)}")
        nr = next((p for p in providers if p.get("vendor") == "9router"), None)
        if nr is None:
            _fail("9router provider not found for tenant")
        _out(f"provider_id={nr['id']} has_credentials_before={nr['has_credentials']}")

        status, upd = _request(
            "PATCH",
            f"{api}/ai/providers/{nr['id']}",
            token=token,
            origin=base,
            body={
                "base_url": nr_url,
                "api_key": nr_key,
                "is_enabled": True,
                "config": {"default_model": model_key},
            },
        )
        if status != 200 or not isinstance(upd, dict):
            _fail(f"update provider status={status} {_detail(upd)}")
        if nr_key in json.dumps(upd):
            _fail("SECURITY: API key echoed in provider response")
        if upd.get("has_credentials") is not True:
            _fail("provider has_credentials is not true after update")
        _out(f"provider_update_status=200 has_credentials=true is_enabled={upd['is_enabled']}")

        # Model availability (direct read-only discovery against 9Router).
        disc = urllib.request.Request(f"{nr_url}/models", method="GET")
        disc.add_header("Authorization", f"Bearer {nr_key}")
        disc.add_header("Accept", "application/json")
        try:
            with urllib.request.urlopen(disc, timeout=30, context=_CTX) as resp:
                listing = json.loads(resp.read() or b"{}")
            ids = [m.get("id") for m in listing.get("data", []) if isinstance(m, dict)]
            _out(
                f"discovery_status=200 models_available={len(ids)} "
                f"target_present={model_key in ids}"
            )
        except urllib.error.HTTPError as exc:
            _out(f"discovery_status={exc.code}")
        except (urllib.error.URLError, TimeoutError, ssl.SSLError) as exc:
            _out(f"discovery_error={type(exc).__name__}")

        existing = next((m for m in upd.get("models", []) if m.get("model_key") == model_key), None)
        if existing is None:
            status, model = _request(
                "POST",
                f"{api}/ai/models",
                token=token,
                origin=base,
                body={
                    "provider_id": nr["id"],
                    "model_key": model_key,
                    "display_name": model_key,
                    "capabilities": ["text_generation"],
                },
            )
            if status != 201 or not isinstance(model, dict):
                _fail(f"register model status={status} {_detail(model)}")
            _out(f"model_registered id={model['id']}")
        else:
            model = existing
            _out(f"model_exists id={model['id']}")

        status, test = _request(
            "POST", f"{api}/ai/models/{model['id']}/test", token=token, origin=base, timeout=90
        )
        if status != 200 or not isinstance(test, dict):
            _fail(f"model test status={status} {_detail(test)}")
        _out(
            f"model_test ok={test['ok']} status={test['status']} latency_ms={test['latency_ms']} "
            f"message={_redact(str(test['message']))[:200]}"
        )

        status, ptest = _request(
            "POST",
            f"{api}/ai/providers/{nr['id']}/test?model_id={urllib.parse.quote(model['id'])}",
            token=token,
            origin=base,
            timeout=90,
        )
        if status == 200 and isinstance(ptest, dict):
            _out(
                f"provider_probe ok={ptest['ok']} status={ptest['status']} "
                f"latency_ms={ptest['latency_ms']}"
            )
        else:
            _out(f"provider_probe status={status} {_detail(ptest)}")

        if not test["ok"]:
            _fail("bounded model test did not succeed")
        _out("NINE_ROUTER_CONFIGURED_OK")
    finally:
        _request("POST", f"{api}/auth/logout", token=token, origin=base)


if __name__ == "__main__":
    main()
