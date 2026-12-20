"""Tests for the inline tls-init X.509 certificate generator in docker-compose.plesk.yml."""

from __future__ import annotations

import datetime
import http.server
import ipaddress
import pathlib
import ssl
import threading
import urllib.request

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
_COMPOSE_PATH = _REPO_ROOT / "docker-compose.plesk.yml"


def _load_tls_init_script(target_dir: pathlib.Path) -> str:
    compose = yaml.safe_load(_COMPOSE_PATH.read_text(encoding="utf-8"))
    raw_code = compose["services"]["tls-init"]["command"][0]
    assert isinstance(raw_code, str) and "/certs" in raw_code
    return raw_code.replace('pathlib.Path("/certs")', f'pathlib.Path("{target_dir}")').replace(
        "os.chown(path, uid, gid)", "pass"
    )


def _run_tls_init(target_dir: pathlib.Path) -> None:
    exec(_load_tls_init_script(target_dir), {})


def _write_legacy_ca_without_ski(
    target_dir: pathlib.Path,
) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    """Reproduce the original broken CA lacking SubjectKeyIdentifier."""
    now = datetime.datetime.now(datetime.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "icpe-plesk-internal-ca")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "internal-ca.key").write_bytes(
        ca_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (target_dir / "internal-ca.crt").write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    return ca_key, ca_cert


def _write_legacy_leaf_without_aki(
    name: str,
    ca_key: ec.EllipticCurvePrivateKey,
    ca_cert: x509.Certificate,
    key_path: pathlib.Path,
    crt_path: pathlib.Path,
) -> None:
    now = datetime.datetime.now(datetime.UTC)
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName(name),
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    crt_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def test_tls_init_generates_strict_x509_extensions_and_perms(tmp_path: pathlib.Path) -> None:
    _run_tls_init(tmp_path)

    ca_cert = x509.load_pem_x509_certificate((tmp_path / "internal-ca.crt").read_bytes())
    ca_ski = ca_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
    ca_aki = ca_cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value
    assert ca_aki.key_identifier == ca_ski.digest

    for name, rel_key, rel_crt in [
        ("minio", "minio/private.key", "minio/public.crt"),
        ("redis", "redis/redis.key", "redis/redis.crt"),
    ]:
        leaf_cert = x509.load_pem_x509_certificate((tmp_path / rel_crt).read_bytes())
        assert leaf_cert.issuer == ca_cert.subject
        leaf_cert.verify_directly_issued_by(ca_cert)

        leaf_aki = leaf_cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value
        assert leaf_aki.key_identifier == ca_ski.digest

        san = leaf_cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        assert name in san.get_values_for_type(x509.DNSName)

        assert ((tmp_path / rel_key).stat().st_mode & 0o777) == 0o600

    assert ((tmp_path / "internal-ca.key").stat().st_mode & 0o777) == 0o600


def test_tls_init_is_idempotent_for_valid_certs(tmp_path: pathlib.Path) -> None:
    _run_tls_init(tmp_path)
    before = {
        rel: (tmp_path / rel).read_bytes()
        for rel in (
            "internal-ca.crt",
            "internal-ca.key",
            "minio/public.crt",
            "minio/private.key",
            "redis/redis.crt",
            "redis/redis.key",
        )
    }

    _run_tls_init(tmp_path)
    for rel, content in before.items():
        assert (tmp_path / rel).read_bytes() == content


def test_tls_init_regenerates_ca_and_both_leaves_when_ca_missing_ski(
    tmp_path: pathlib.Path,
) -> None:
    old_ca_key, old_ca_cert = _write_legacy_ca_without_ski(tmp_path)
    _write_legacy_leaf_without_aki(
        "minio",
        old_ca_key,
        old_ca_cert,
        tmp_path / "minio/private.key",
        tmp_path / "minio/public.crt",
    )
    _write_legacy_leaf_without_aki(
        "redis", old_ca_key, old_ca_cert, tmp_path / "redis/redis.key", tmp_path / "redis/redis.crt"
    )
    old_ca_bytes = (tmp_path / "internal-ca.crt").read_bytes()
    old_minio_bytes = (tmp_path / "minio/public.crt").read_bytes()
    old_redis_bytes = (tmp_path / "redis/redis.crt").read_bytes()

    _run_tls_init(tmp_path)

    new_ca_bytes = (tmp_path / "internal-ca.crt").read_bytes()
    assert new_ca_bytes != old_ca_bytes
    new_ca = x509.load_pem_x509_certificate(new_ca_bytes)
    new_ca_ski = new_ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value

    for rel_crt, old_bytes in [
        ("minio/public.crt", old_minio_bytes),
        ("redis/redis.crt", old_redis_bytes),
    ]:
        new_bytes = (tmp_path / rel_crt).read_bytes()
        assert new_bytes != old_bytes
        leaf = x509.load_pem_x509_certificate(new_bytes)
        leaf.verify_directly_issued_by(new_ca)
        assert (
            leaf.extensions.get_extension_for_class(
                x509.AuthorityKeyIdentifier
            ).value.key_identifier
            == new_ca_ski.digest
        )


def test_tls_init_regenerates_only_invalid_leaf_without_rotating_ca(tmp_path: pathlib.Path) -> None:
    _run_tls_init(tmp_path)
    ca_bytes = (tmp_path / "internal-ca.crt").read_bytes()
    ca_key = serialization.load_pem_private_key(
        (tmp_path / "internal-ca.key").read_bytes(), password=None
    )
    ca_cert = x509.load_pem_x509_certificate(ca_bytes)
    assert isinstance(ca_key, ec.EllipticCurvePrivateKey)
    redis_bytes = (tmp_path / "redis/redis.crt").read_bytes()

    _write_legacy_leaf_without_aki(
        "minio", ca_key, ca_cert, tmp_path / "minio/private.key", tmp_path / "minio/public.crt"
    )
    broken_minio_bytes = (tmp_path / "minio/public.crt").read_bytes()

    _run_tls_init(tmp_path)

    assert (tmp_path / "internal-ca.crt").read_bytes() == ca_bytes
    assert (tmp_path / "redis/redis.crt").read_bytes() == redis_bytes
    repaired_minio_bytes = (tmp_path / "minio/public.crt").read_bytes()
    assert repaired_minio_bytes != broken_minio_bytes
    repaired_minio = x509.load_pem_x509_certificate(repaired_minio_bytes)
    repaired_minio.verify_directly_issued_by(ca_cert)
    repaired_minio.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier)


def test_strict_python_ssl_verification_for_minio_health_ready(tmp_path: pathlib.Path) -> None:
    _run_tls_init(tmp_path)

    class _HealthHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/minio/health/ready":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(
        certfile=str(tmp_path / "minio/public.crt"),
        keyfile=str(tmp_path / "minio/private.key"),
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _HealthHandler)
    server.socket = server_ctx.wrap_socket(server.socket, server_side=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client_ctx = ssl.create_default_context(cafile=str(tmp_path / "internal-ca.crt"))
        client_ctx.check_hostname = True
        client_ctx.verify_mode = ssl.CERT_REQUIRED
        if hasattr(ssl, "VERIFY_X509_STRICT"):
            client_ctx.verify_flags |= ssl.VERIFY_X509_STRICT

        with urllib.request.urlopen(
            f"https://127.0.0.1:{port}/minio/health/ready", timeout=3, context=client_ctx
        ) as resp:
            assert resp.status == 200
            assert resp.read() == b"ok"
    finally:
        server.shutdown()
        server.server_close()
