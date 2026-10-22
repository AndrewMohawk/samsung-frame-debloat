"""Generate private, per-TV mutual-TLS credentials."""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import os
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


FILES = ("server.key", "server.crt", "client.key", "client.crt", "server-pin.sha256")


def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _certificate(
    common_name: str,
    key: rsa.RSAPrivateKey,
    purpose: x509.ObjectIdentifier,
    address: ipaddress.IPv4Address | None = None,
) -> x509.Certificate:
    now = dt.datetime.now(dt.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(
            digital_signature=True,
            content_commitment=False,
            key_encipherment=True,
            data_encipherment=False,
            key_agreement=False,
            key_cert_sign=True,
            crl_sign=True,
            encipher_only=None,
            decipher_only=None,
        ), critical=True)
        .add_extension(x509.ExtendedKeyUsage([purpose]), critical=False)
    )
    if address is not None:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.IPAddress(address)]), critical=False)
    return builder.sign(key, hashes.SHA256())


def ensure_credentials(directory: Path, tv_address: str) -> dict[str, Path]:
    """Create credentials once, or validate that the complete set already exists."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    paths = {name: directory / name for name in FILES}
    present = {name: path.exists() for name, path in paths.items()}
    if any(present.values()) and not all(present.values()):
        raise RuntimeError("partial TLS credential set; refusing to overwrite it")
    if all(present.values()):
        for path in paths.values():
            if path.stat().st_mode & 0o077:
                raise RuntimeError(f"unsafe credential permissions: {path}")
        try:
            server_key = serialization.load_pem_private_key(paths["server.key"].read_bytes(), password=None)
            client_key = serialization.load_pem_private_key(paths["client.key"].read_bytes(), password=None)
            server_cert = x509.load_pem_x509_certificate(paths["server.crt"].read_bytes())
            client_cert = x509.load_pem_x509_certificate(paths["client.crt"].read_bytes())
            public_bytes = lambda value: value.public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
            if public_bytes(server_key.public_key()) != public_bytes(server_cert.public_key()):
                raise RuntimeError("server certificate does not match server key")
            if public_bytes(client_key.public_key()) != public_bytes(client_cert.public_key()):
                raise RuntimeError("client certificate does not match client key")
            san = server_cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            if ipaddress.IPv4Address(tv_address) not in san.get_values_for_type(x509.IPAddress):
                raise RuntimeError("server certificate is for a different TV address")
            pin = hashlib.sha256(server_cert.public_bytes(serialization.Encoding.DER)).hexdigest()
            if paths["server-pin.sha256"].read_text(encoding="ascii").strip().lower() != pin:
                raise RuntimeError("server certificate pin does not match the certificate")
        except (ValueError, TypeError, x509.ExtensionNotFound) as exc:
            raise RuntimeError("existing TLS credential set is invalid") from exc
        return paths

    address = ipaddress.IPv4Address(tv_address)
    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server_cert = _certificate("Samsung Frame local root service", server_key, ExtendedKeyUsageOID.SERVER_AUTH, address)
    client_cert = _certificate("Samsung Frame owner client", client_key, ExtendedKeyUsageOID.CLIENT_AUTH)
    key_bytes = lambda key: key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    cert_bytes = lambda cert: cert.public_bytes(serialization.Encoding.PEM)
    values = {
        "server.key": key_bytes(server_key),
        "server.crt": cert_bytes(server_cert),
        "client.key": key_bytes(client_key),
        "client.crt": cert_bytes(client_cert),
        "server-pin.sha256": (hashlib.sha256(server_cert.public_bytes(serialization.Encoding.DER)).hexdigest() + "\n").encode("ascii"),
    }
    try:
        for name in FILES:
            _write_private(paths[name], values[name])
    except BaseException:
        for path in paths.values():
            path.unlink(missing_ok=True)
        raise
    return paths
