"""Exact-target Tizen 9 root bootstrap used by the debloat installer."""

from __future__ import annotations

import base64
import hashlib
import io
import ipaddress
import json
import os
import secrets
import shlex
import socket
import ssl
import tarfile
import time
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .certificates import FILES as CREDENTIAL_FILES, ensure_credentials
from .sdb import SdbError, Sync, request
from .transport import TlsRootTransport, TransportError


ASSETS = Path(__file__).resolve().parent / "assets"
STAGING = "/home/owner/share/tmp/sdk_tools"
ROOT_DIR = "/opt/frame-debloat-root"
ROOT_UNIT = "frame-debloat-root.service"
PORT = 26446
EXPECTED_ASSET_HASHES = {
    "ArchiveRoot.dll": "7a86d3fa7d87d96a546b8089c6737ae7a3d371c26bec408cb6ea6dbbb640c078",
    "ArchiveRoot.runtimeconfig.json": "1c8ca1264f44c242a3b903efab9b75f578e051a7c71f67c8d1449bd26afd1361",
}


class BootstrapError(RuntimeError):
    pass


def private_ipv4(value: str) -> str:
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise BootstrapError("--tv must be one literal private IPv4 address") from exc
    if address.version != 4 or not address.is_private or address.is_loopback or address.is_multicast:
        raise BootstrapError("--tv must be one literal private IPv4 address")
    return str(address)


def state_directory(tv_address: str, override: Path | None = None) -> Path:
    root = override.expanduser().resolve() if override else Path.home() / ".local/share/samsung-frame-debloat"
    if override is not None and any((candidate / ".git").exists() for candidate in (root, *root.parents)):
        raise BootstrapError("--state-root cannot be inside a Git checkout")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    directory = root / tv_address
    directory.mkdir(exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    return directory


def _write_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_assets() -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    for name, expected in EXPECTED_ASSET_HASHES.items():
        data = (ASSETS / name).read_bytes()
        if _sha(data) != expected:
            raise BootstrapError(f"packaged bootstrap asset failed its hash check: {name}")
        result[name] = data
    return result


def expected_recovery_asset_hashes(tv_address: str, directory: Path) -> dict[str, str]:
    """Recompute the exact journal hashes without creating recovery credentials."""
    host = private_ipv4(tv_address)
    packaged = verify_assets()
    tls = directory / "tls"
    if not all((tls / name).is_file() for name in CREDENTIAL_FILES):
        raise BootstrapError("the complete existing TLS credential set is required for recovery")
    try:
        ensure_credentials(tls, host)
    except RuntimeError as exc:
        raise BootstrapError(str(exc)) from exc
    server_files = {
        "frame-root-shell.sh": _root_shell_script(),
        "frame-debloat-root.service": _root_unit(host),
        "server.key": (tls / "server.key").read_bytes(),
        "server.crt": (tls / "server.crt").read_bytes(),
        "client.crt": (tls / "client.crt").read_bytes(),
    }
    return {
        **{name: _sha(data) for name, data in packaged.items()},
        **{name: _sha(data) for name, data in server_files.items()},
    }


def _signed_archive(script: str) -> tuple[bytes, bytes, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    data = script.encode("utf-8")
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        entry = tarfile.TarInfo("launch.sh")
        entry.size = len(data)
        entry.mode = 0o600
        entry.mtime = 0
        archive.addfile(entry, io.BytesIO(data))
    blob = stream.getvalue()
    signature = key.sign(blob, padding.PKCS1v15(), hashes.SHA256())
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    key.public_key().verify(signature, blob, padding.PKCS1v15(), hashes.SHA256())
    return blob, signature, public


def _inject(host: str, script: str, timeout: float = 30) -> dict[str, object]:
    encoded = base64.b64encode(script.encode("ascii")).decode("ascii")
    service = (
        "shell:0 appinstall tpk new2.tpk`printf${IFS}%s${IFS}"
        + encoded
        + "|base64${IFS}-d|bash`.tpk"
    )
    if len(service) >= 510:
        raise BootstrapError("bootstrap command exceeds the tested filename bound")
    return request(host, service, timeout=timeout)


def sdb_preflight(host: str, target: dict[str, str]) -> dict[str, str]:
    result = request(host, "capability:", timeout=10)
    if not result["stream_opened"] or not str(result["output"]).strip():
        raise BootstrapError("SDB capability service did not return data; enable Developer Mode and restart the TV")
    fields = {
        line.split(":", 1)[0]: line.split(":", 1)[1]
        for line in str(result["output"]).splitlines()
        if ":" in line
    }
    if fields.get("cpu_arch") != target["architecture"]:
        raise BootstrapError(f"SDB architecture mismatch: {fields.get('cpu_arch')!r}")
    if fields.get("platform_version") != "9.0":
        raise BootstrapError(f"SDB platform mismatch: {fields.get('platform_version')!r}")
    return fields


def _root_shell_script() -> bytes:
    return b"""#!/bin/sh
set -u
umask 077
base=/run/frame-debloat-root.$$
input=$base.in
output=$base.out
shell_pid=
tls_pid=
cleanup() {
  test -z "$shell_pid" || kill "$shell_pid" 2>/dev/null || true
  test -z "$tls_pid" || kill "$tls_pid" 2>/dev/null || true
  rm -f -- "$input" "$output"
}
trap cleanup EXIT HUP INT TERM
mkfifo -m 600 "$input" "$output"
# Keep both FIFOs open so neither side sees an early EOF while the TLS peer
# and the shell are starting.
exec 3<>"$input"
exec 4<>"$output"
/bin/sh -i 3>&- 4>&- <"$input" >"$output" 2>&1 &
shell_pid=$!
/usr/bin/openssl s_server -accept "$1:26446" \
  -cert /opt/frame-debloat-root/server.crt \
  -key /opt/frame-debloat-root/server.key \
  -Verify 0 -verify_return_error \
  -verifyCAfile /opt/frame-debloat-root/client.crt \
  -quiet -no_ign_eof -naccept 1 \
  3>&- 4>&- <"$output" >"$input" 2>/dev/null &
tls_pid=$!
exec 3>&-
exec 4>&-
wait "$tls_pid"
result=$?
wait "$shell_pid" 2>/dev/null || true
exit "$result"
"""


def _root_unit(tv_address: str) -> bytes:
    return f"""[Unit]
Description=Samsung Frame owner mTLS root service
After=network.target
ConditionPathExists={ROOT_DIR}/enabled

[Service]
Type=simple
User=root
Group=root
SmackProcessLabel=System::Privileged
UMask=0077
ExecStart={ROOT_DIR}/frame-root-shell.sh {tv_address}
Restart=always
RestartSec=1
StandardInput=null
StandardOutput=null
StandardError=journal
""".encode("ascii")


def _install_action(stage: str, file_hashes: dict[str, str]) -> str:
    stage_checks = "\n".join(
        f"printf '%s  %s\\n' {shlex.quote(digest)} {shlex.quote(stage + '/' + name)} | sha256sum -c -"
        for name, digest in file_hashes.items()
    )
    final_checks = "\n".join(
        f"printf '%s  %s\\n' {shlex.quote(digest)} {shlex.quote(ROOT_DIR + '/' + name)} | sha256sum -c -"
        for name, digest in file_hashes.items()
    )
    package = stage.rsplit("/", 1)[-1]
    temporary = f"{ROOT_DIR}.stage-{package}"
    return f"""#!/bin/sh
set -eu
umount /etc/passwd
umount /usr/share/sdbd/public.pem
test "$(id -u)" = 0
test "$(uname -m)" = armv7l
{stage_checks}
if test -e {ROOT_DIR}; then
  test -d {ROOT_DIR}
  test -f {ROOT_DIR}/enabled
  {final_checks}
else
  tmp={shlex.quote(temporary)}
  test ! -e "$tmp"
  cleanup() {{ rc=$?; trap - EXIT; rm -rf -- "$tmp"; exit "$rc"; }}
  trap cleanup EXIT HUP INT TERM
  umask 077
  mkdir -m 700 "$tmp"
  cp {stage}/frame-root-shell.sh "$tmp/frame-root-shell.sh"
  cp {stage}/frame-debloat-root.service "$tmp/frame-debloat-root.service"
  cp {stage}/server.key "$tmp/server.key"
  cp {stage}/server.crt "$tmp/server.crt"
  cp {stage}/client.crt "$tmp/client.crt"
  chmod 700 "$tmp/frame-root-shell.sh"
  chmod 600 "$tmp/frame-debloat-root.service" "$tmp/server.key"
  chmod 644 "$tmp/server.crt" "$tmp/client.crt"
  touch "$tmp/enabled"
  chown -R 0:0 "$tmp"
  chsmack -a System::Privileged "$tmp" "$tmp"/*
  mv "$tmp" {ROOT_DIR}
  trap - EXIT HUP INT TERM
  {final_checks}
fi
cp {ROOT_DIR}/frame-debloat-root.service /run/systemd/system/{ROOT_UNIT}
chmod 600 /run/systemd/system/{ROOT_UNIT}
chsmack -a System::Privileged /run/systemd/system/{ROOT_UNIT}
systemctl daemon-reload
systemctl start {ROOT_UNIT}
"""


def _port_open(host: str) -> bool:
    try:
        with socket.create_connection((host, PORT), timeout=1):
            return True
    except OSError:
        return False


def _require_client_certificate(host: str, timeout: float) -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, PORT), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=host):
                raise BootstrapError("root service accepted a client without its certificate")
    except ssl.SSLError:
        return


def bootstrap_current_boot(
    tv_address: str,
    target: dict[str, str],
    state_root: Path | None = None,
    timeout: float = 30,
) -> tuple[TlsRootTransport, Path]:
    host = private_ipv4(tv_address)
    directory = state_directory(host, state_root)
    tls = directory / "tls"
    try:
        ensure_credentials(tls, host)
    except RuntimeError as exc:
        raise BootstrapError(str(exc)) from exc
    transport = TlsRootTransport(host, tls, timeout=timeout)
    if _port_open(host):
        try:
            transport.run("test \"$(id -u)\" = 0 && printf 'existing-root-ok\\n'")
            return transport, directory
        except (OSError, TimeoutError, TransportError) as exc:
            raise BootstrapError("TCP 26446 is already in use by an unrecognized service") from exc

    capabilities = sdb_preflight(host, target)
    assets = verify_assets()
    bootstrap_state_path = directory / "bootstrap-state.json"
    if bootstrap_state_path.exists():
        try:
            previous = json.loads(bootstrap_state_path.read_text(encoding="utf-8"))
            old_package = str(previous["package"])
            old_stage = str(previous["stage"])
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise BootstrapError("cannot validate the previous bootstrap recovery journal") from exc
        if (
            not old_package.startswith("archive-root-")
            or len(old_package) != len("archive-root-") + 16
            or any(ch not in "0123456789abcdef" for ch in old_package.removeprefix("archive-root-"))
            or old_stage != f"{STAGING}/{old_package}"
        ):
            raise BootstrapError("previous bootstrap recovery journal contains unsafe paths")
        cleanup = (
            f"rm -rf -- {shlex.quote(old_stage)};"
            f"rm -f -- {shlex.quote(STAGING + '/on-demand/' + old_package + '.tar.gz')} "
            f"{shlex.quote(STAGING + '/on-demand/' + old_package + '.tar.gz.signature')}"
        )
        _inject(host, cleanup)
    package = "archive-root-" + secrets.token_hex(8)
    stage = f"{STAGING}/{package}"
    server_files = {
        "frame-root-shell.sh": _root_shell_script(),
        "frame-debloat-root.service": _root_unit(host),
        "server.key": (tls / "server.key").read_bytes(),
        "server.crt": (tls / "server.crt").read_bytes(),
        "client.crt": (tls / "client.crt").read_bytes(),
    }
    action_hashes = {name: _sha(data) for name, data in server_files.items()}
    action, signature, public = _signed_archive(_install_action(stage, action_hashes))
    uploads = {
        **assets,
        **server_files,
        "public.pem": public,
        "passwd": b"owner:x:0:0:owner:/home/owner:/bin/sh\n",
    }
    journal = {
        "schema": 1,
        "tv_address": host,
        "package": package,
        "stage": stage,
        "phase": "bootstrap_prepared",
        "sdb_capabilities": {key: capabilities.get(key) for key in ("cpu_arch", "platform_version", "sdbd_version")},
        "asset_hashes": {**EXPECTED_ASSET_HASHES, **action_hashes},
    }
    _write_json(bootstrap_state_path, journal)
    _inject(host, f"umask 077;mkdir -p {stage} {STAGING}/on-demand;chmod 700 {stage} {STAGING}/on-demand")
    with Sync(host) as sync:
        for name, data in uploads.items():
            sync.put(f"{stage}/{name}", data, 0o600 if name == "server.key" else 0o644)
        sync.put(f"{STAGING}/on-demand/{package}.tar.gz", action)
        sync.put(f"{STAGING}/on-demand/{package}.tar.gz.signature", signature)
    journal["phase"] = "bootstrap_staged"
    _write_json(bootstrap_state_path, journal)

    command = f"mkdir {stage}/once 2>/dev/null&&/usr/bin/dotnet {stage}/ArchiveRoot.dll {package}"
    try:
        _inject(host, command)
    except (OSError, TimeoutError, SdbError):
        pass
    deadline = time.monotonic() + timeout
    last_error: BaseException | None = None
    while time.monotonic() < deadline:
        try:
            proof = transport.run(
                "set -eu; test \"$(id -u)\" = 0; test \"$(uname -m)\" = armv7l; "
                "case \"$(cat /proc/self/attr/current)\" in *System::Privileged*) ;; *) exit 77;; esac; "
                "printf 'root bootstrap verified\\n'"
            )
            if "root bootstrap verified" not in proof:
                raise BootstrapError("root proof returned unexpected output")
            _require_client_certificate(host, min(timeout, 10))
            # The rejected handshake consumes the one-shot OpenSSL listener;
            # prove that systemd started a fresh authenticated listener.
            proof = transport.run("test \"$(id -u)\" = 0; printf 'post-negative-auth-ok\\n'")
            if "post-negative-auth-ok" not in proof:
                raise BootstrapError("root service did not recover after the negative authentication test")
            journal["phase"] = "root_verified_current_boot"
            _write_json(bootstrap_state_path, journal)
            cleanup = "\n".join(
                [
                    "set -eu",
                    f"rm -rf -- {shlex.quote(stage)}",
                    f"rm -f -- {shlex.quote(STAGING + '/on-demand/' + package + '.tar.gz')} {shlex.quote(STAGING + '/on-demand/' + package + '.tar.gz.signature')}",
                ]
            )
            transport.run(cleanup)
            return transport, directory
        except (OSError, TimeoutError, TransportError, BootstrapError) as exc:
            last_error = exc
            time.sleep(0.5)
    raise BootstrapError(f"root service did not become available: {last_error}")
