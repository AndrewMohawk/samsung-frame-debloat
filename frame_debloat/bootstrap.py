"""Exact-target Tizen 9 root bootstrap used by the debloat installer."""

from __future__ import annotations

import base64
import hashlib
import io
import ipaddress
import json
import os
import re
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
ROOT_FILES = (
    "client.crt",
    "enabled",
    "frame-debloat-root.service",
    "frame-root-shell.sh",
    "server.crt",
    "server.key",
)
HASHED_ROOT_FILES = frozenset(ROOT_FILES) - {"enabled"}
EXPECTED_ASSET_HASHES = {
    "ArchiveRoot.dll": "7a86d3fa7d87d96a546b8089c6737ae7a3d371c26bec408cb6ea6dbbb640c078",
    "ArchiveRoot.runtimeconfig.json": "1c8ca1264f44c242a3b903efab9b75f578e051a7c71f67c8d1449bd26afd1361",
}


class BootstrapError(RuntimeError):
    pass


class ReceiptIntegrityError(BootstrapError):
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


def _inject(
    host: str, script: str, expected_model: str, timeout: float = 30
) -> dict[str, object]:
    encoded = base64.b64encode(script.encode("ascii")).decode("ascii")
    service = (
        "shell:0 appinstall tpk new2.tpk`printf${IFS}%s${IFS}"
        + encoded
        + "|base64${IFS}-d|bash`.tpk"
    )
    if len(service) >= 510:
        raise BootstrapError("bootstrap command exceeds the tested filename bound")
    return request(host, service, timeout=timeout, expected_model=expected_model)


def sdb_preflight(
    host: str, target: dict[str, str], expected_model: str
) -> dict[str, str]:
    result = request(host, "capability:", timeout=10, expected_model=expected_model)
    if not result["stream_opened"] or not str(result["output"]).strip():
        raise BootstrapError("SDB capability service did not return data; enable Developer Mode and restart the TV")
    fields = {
        line.split(":", 1)[0]: line.split(":", 1)[1]
        for line in str(result["output"]).splitlines()
        if ":" in line
    }
    if fields.get("cpu_arch") != target["architecture"]:
        raise BootstrapError(f"SDB architecture mismatch: {fields.get('cpu_arch')!r}")
    expected_platform = target["operating_system"].removeprefix("Tizen ")
    if fields.get("platform_version") != expected_platform:
        raise BootstrapError(f"SDB platform mismatch: {fields.get('platform_version')!r}")
    fields["sdb_model"] = str(result["model"])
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
StartLimitIntervalSec=0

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


def root_artifact_preflight_command(file_hashes: dict[str, str]) -> str:
    """Reject any drift or foreign entry before root teardown."""
    if set(file_hashes) & HASHED_ROOT_FILES != HASHED_ROOT_FILES or any(
        re.fullmatch(r"[0-9a-f]{64}", file_hashes[name]) is None for name in HASHED_ROOT_FILES
    ):
        raise BootstrapError("root teardown requires every exact root artifact hash")
    expected = "\n".join(ROOT_FILES)
    checks = "\n".join(
        f"test \"$(sha256sum {shlex.quote(ROOT_DIR + '/' + name)} | cut -d' ' -f1)\" = {shlex.quote(digest)}"
        for name, digest in file_hashes.items()
        if name in ROOT_FILES
    )
    unit_hash = file_hashes["frame-debloat-root.service"]
    return f"""set -eu
test -d {ROOT_DIR} && test ! -L {ROOT_DIR}
test "$(stat -c '%u:%g:%a' {ROOT_DIR})" = 0:0:700
test "$(ls -1A {ROOT_DIR} | LC_ALL=C sort)" = "$(printf '%s\\n' {shlex.quote(expected)} | LC_ALL=C sort)"
{checks}
test -f {ROOT_DIR}/frame-root-shell.sh && test ! -L {ROOT_DIR}/frame-root-shell.sh
test "$(stat -c '%u:%g:%a' {ROOT_DIR}/frame-root-shell.sh)" = '0:0:700'
test -f {ROOT_DIR}/frame-debloat-root.service && test ! -L {ROOT_DIR}/frame-debloat-root.service
test "$(stat -c '%u:%g:%a' {ROOT_DIR}/frame-debloat-root.service)" = '0:0:600'
test -f {ROOT_DIR}/server.key && test ! -L {ROOT_DIR}/server.key
test "$(stat -c '%u:%g:%a' {ROOT_DIR}/server.key)" = '0:0:600'
test -f {ROOT_DIR}/server.crt && test ! -L {ROOT_DIR}/server.crt
test "$(stat -c '%u:%g:%a' {ROOT_DIR}/server.crt)" = '0:0:644'
test -f {ROOT_DIR}/client.crt && test ! -L {ROOT_DIR}/client.crt
test "$(stat -c '%u:%g:%a' {ROOT_DIR}/client.crt)" = '0:0:644'
test -f {ROOT_DIR}/enabled && test ! -L {ROOT_DIR}/enabled
test "$(stat -c '%u:%g:%a:%s' {ROOT_DIR}/enabled)" = '0:0:600:0'
test -f /run/systemd/system/{ROOT_UNIT} && test ! -L /run/systemd/system/{ROOT_UNIT}
test "$(sha256sum /run/systemd/system/{ROOT_UNIT} | cut -d' ' -f1)" = {unit_hash}
test "$(systemctl show {ROOT_UNIT} -p FragmentPath --value)" = /run/systemd/system/{ROOT_UNIT}
test "$(systemctl show {ROOT_UNIT} -p ActiveState --value)" = active
test "$(systemctl show {ROOT_UNIT} -p Restart --value)" = always
test "$(systemctl show {ROOT_UNIT} -p MainPID --value)" -gt 0
printf 'root artifact preflight verified\\n'
"""


def _uninstall_names(token: str) -> dict[str, str]:
    if not isinstance(token, str) or not token.startswith("uninstall-") or len(token) != 26:
        raise BootstrapError("invalid uninstall token")
    suffix = token.removeprefix("uninstall-")
    if any(ch not in "0123456789abcdef" for ch in suffix):
        raise BootstrapError("invalid uninstall token")
    base = f"frame-debloat-{token}"
    return {
        "script": f"/run/{base}.sh",
        "service": f"{base}.service",
        "timer": f"{base}.timer",
        "receipt": f"{STAGING}/{base}.receipt.json",
        "receipt_temp": f"/opt/.{base}.receipt.json",
        "tombstone": f"/opt/.frame-debloat-root.{token}",
    }


def uninstall_finalizer_script(token: str, file_hashes: dict[str, str]) -> bytes:
    names = _uninstall_names(token)
    preflight = root_artifact_preflight_command(file_hashes)
    asset_digest = hashlib.sha256(
        json.dumps(file_hashes, sort_keys=True, separators=(",", ":")).encode("ascii")
    ).hexdigest()
    receipt = shlex.quote(names["receipt"])
    receipt_temp = shlex.quote(names["receipt_temp"])
    tombstone = shlex.quote(names["tombstone"])
    script = shlex.quote(names["script"])
    service_path = shlex.quote("/run/systemd/system/" + names["service"])
    timer_path = shlex.quote("/run/systemd/system/" + names["timer"])
    stale_checks = "\n".join(
        f"if test -e \"$tomb/{name}\" || test -L \"$tomb/{name}\"; then "
        f"test -f \"$tomb/{name}\" && test ! -L \"$tomb/{name}\"; "
        f"test \"$(sha256sum \"$tomb/{name}\" | cut -d' ' -f1)\" = {shlex.quote(file_hashes[name])}; fi"
        for name in ROOT_FILES
        if name != "enabled"
    )
    return f"""#!/bin/sh
set -eu
token={shlex.quote(token)}
receipt={receipt}
receipt_tmp={receipt_temp}
tomb={tombstone}
phase=preflight
deletion_started=0
write_receipt() {{
  status=$1
  tmp="$receipt_tmp"
  boot_id=$(cat /proc/sys/kernel/random/boot_id)
  test ! -e "$receipt" && test ! -L "$receipt"
  test ! -e "$tmp" && test ! -L "$tmp"
  set -C
  umask 077
  printf '{{"schema":1,"token":"%s","status":"%s","phase":"%s","boot_id":"%s","asset_digest":"{asset_digest}","root_directory":"%s","root_unit_load_state":"%s","root_unit_active_state":"%s","root_unit_main_pid":"%s"}}\\n' \
    "$token" "$status" "$phase" "$boot_id" "$5" "$6" "$7" "$8" > "$tmp"
  set +C
  chmod 644 "$tmp"
  chsmack -a _ "$tmp"
  ln "$tmp" "$receipt"
  rm -- "$tmp"
}}
recover() {{
  rc=$1
  trap - EXIT HUP INT TERM
  if test "$rc" -ne 0; then
    if test "$deletion_started" = 0; then
      if test -d "$tomb" && test ! -e {ROOT_DIR}; then mv "$tomb" {ROOT_DIR} || true; fi
      if test -d {ROOT_DIR}; then
        if test ! -e {ROOT_DIR}/enabled; then
          umask 077
          : > {ROOT_DIR}/enabled
          chown 0:0 {ROOT_DIR}/enabled
          chmod 600 {ROOT_DIR}/enabled
          chsmack -a System::Privileged {ROOT_DIR}/enabled 2>/dev/null || true
        fi
        cp {ROOT_DIR}/frame-debloat-root.service /run/systemd/system/{ROOT_UNIT} || true
        chmod 600 /run/systemd/system/{ROOT_UNIT} 2>/dev/null || true
        chsmack -a System::Privileged /run/systemd/system/{ROOT_UNIT} 2>/dev/null || true
        systemctl daemon-reload || true
        systemctl start {ROOT_UNIT} || true
      fi
    fi
    write_receipt failure x x x unknown unknown unknown unknown || true
  fi
  exit "$rc"
}}
trap 'recover $?' EXIT
trap 'recover 129' HUP
trap 'recover 130' INT
trap 'recover 143' TERM
{preflight}
test "$(stat -c '%d' /opt)" = "$(stat -c '%d' {STAGING})"
if test -e "$tomb" || test -L "$tomb"; then
  test -d "$tomb" && test ! -L "$tomb"
  for entry in "$tomb"/* "$tomb"/.[!.]* "$tomb"/..?*; do
    test ! -e "$entry" && test ! -L "$entry" && continue
    case "${{entry##*/}}" in client.crt|frame-debloat-root.service|frame-root-shell.sh|server.crt|server.key) ;; *) exit 78;; esac
  done
  {stale_checks}
  rm -f -- "$tomb/client.crt" "$tomb/frame-debloat-root.service" "$tomb/frame-root-shell.sh" "$tomb/server.crt" "$tomb/server.key"
  rmdir "$tomb"
fi
phase=stop-root
rm -- {ROOT_DIR}/enabled
systemctl stop {ROOT_UNIT}
i=0
while test "$i" -lt 50; do
  active=$(systemctl show {ROOT_UNIT} -p ActiveState --value 2>/dev/null || true)
  pid=$(systemctl show {ROOT_UNIT} -p MainPID --value 2>/dev/null || printf 0)
  test "$active" = inactive && test "${{pid:-0}}" = 0 && break
  i=$((i + 1)); sleep 0.1
done
test "$(systemctl show {ROOT_UNIT} -p ActiveState --value)" = inactive
test "$(systemctl show {ROOT_UNIT} -p MainPID --value)" = 0
phase=remove-unit
rm -- /run/systemd/system/{ROOT_UNIT}
systemctl daemon-reload
load=$(systemctl show {ROOT_UNIT} -p LoadState --value 2>/dev/null || true)
active=$(systemctl show {ROOT_UNIT} -p ActiveState --value 2>/dev/null || true)
pid=$(systemctl show {ROOT_UNIT} -p MainPID --value 2>/dev/null || printf 0)
test "$load" = not-found
test "$active" = inactive
test "${{pid:-0}}" = 0
for table in /proc/net/tcp /proc/net/tcp6; do
  test ! -r "$table" || ! awk '$2 ~ /:674E$/ && $4 == "0A" {{found=1}} END {{exit found ? 0 : 1}}' "$table"
done
phase=detach-root
mv {ROOT_DIR} "$tomb"
test ! -e {ROOT_DIR}
test "$(ls -1A "$tomb" | LC_ALL=C sort)" = "$(printf '%s\\n' client.crt frame-debloat-root.service frame-root-shell.sh server.crt server.key | LC_ALL=C sort)"
phase=delete-root
deletion_started=1
rm -- "$tomb/client.crt" "$tomb/frame-debloat-root.service" "$tomb/frame-root-shell.sh" "$tomb/server.crt" "$tomb/server.key"
rmdir "$tomb"
phase=complete
systemctl stop {shlex.quote(names['timer'])} 2>/dev/null || true
rm -f -- {timer_path} {service_path} {script}
systemctl daemon-reload
test ! -e {timer_path} && test ! -L {timer_path}
test ! -e {service_path} && test ! -L {service_path}
test ! -e {script} && test ! -L {script}
write_receipt success x x x absent not-found inactive 0
trap - EXIT HUP INT TERM
exit 0
""".encode("ascii")


def uninstall_finalizer_units(token: str) -> tuple[bytes, bytes]:
    names = _uninstall_names(token)
    service = f"""[Unit]
Description=Samsung Frame debloat root uninstall finalizer

[Service]
Type=oneshot
User=root
Group=root
SmackProcessLabel=System::Privileged
ExecStart={names['script']}
TimeoutStartSec=45
""".encode("ascii")
    timer = f"""[Unit]
Description=Delay Samsung Frame root uninstall until TLS exits

[Timer]
OnActiveSec=5s
AccuracySec=1s
Unit={names['service']}

[Install]
WantedBy=timers.target
""".encode("ascii")
    return service, timer


def arm_root_uninstall(
    transport: TlsRootTransport,
    tv_address: str,
    directory: Path,
    token: str,
) -> dict[str, str]:
    file_hashes = expected_recovery_asset_hashes(tv_address, directory)
    names = _uninstall_names(token)
    service, timer = uninstall_finalizer_units(token)
    payloads = {
        names["script"]: uninstall_finalizer_script(token, file_hashes),
        "/run/systemd/system/" + names["service"]: service,
        "/run/systemd/system/" + names["timer"]: timer,
    }
    lines = [root_artifact_preflight_command(file_hashes)]
    receipt = shlex.quote(names["receipt"])
    receipt_temp = shlex.quote(names["receipt_temp"])
    lines.extend(
        [
            f"test \"$(stat -c '%d' /opt)\" = \"$(stat -c '%d' {STAGING})\"",
            f"test ! -e {receipt} && test ! -L {receipt}",
            f"if test -e {receipt_temp} || test -L {receipt_temp}; then",
            f"  test -f {receipt_temp} && test ! -L {receipt_temp}",
            f"  test \"$(stat -c '%u:%g' {receipt_temp})\" = 0:0",
            f"  rm -- {receipt_temp}",
            "fi",
        ]
    )
    for path, data in payloads.items():
        quoted = shlex.quote(path)
        encoded = base64.b64encode(data).decode("ascii")
        digest = _sha(data)
        lines.extend(
            [
                f"if test -e {quoted}.tmp || test -L {quoted}.tmp; then",
                f"  test -f {quoted}.tmp && test ! -L {quoted}.tmp",
                f"  test \"$(stat -c '%u:%g' {quoted}.tmp)\" = 0:0",
                f"  rm -- {quoted}.tmp",
                "fi",
                f"if test -e {quoted}; then",
                f"  test ! -L {quoted}",
                f"  test \"$(sha256sum {quoted} | cut -d' ' -f1)\" = {digest}",
                "else",
                f"  (set -C; umask 077; printf '%s' {shlex.quote(encoded)} | base64 -d > {quoted}.tmp)",
                f"  test \"$(sha256sum {quoted}.tmp | cut -d' ' -f1)\" = {digest}",
                f"  chmod {'700' if path.endswith('.sh') else '600'} {quoted}.tmp",
                f"  chown 0:0 {quoted}.tmp",
                f"  chsmack -a System::Privileged {quoted}.tmp",
                f"  mv {quoted}.tmp {quoted}",
                "fi",
            ]
        )
    lines.extend(
        [
            "systemctl daemon-reload",
            f"systemctl start {shlex.quote(names['timer'])}",
            f"printf 'UNINSTALL_ARMED={token}\\n'",
        ]
    )
    output = transport.run("\n".join(lines))
    if f"UNINSTALL_ARMED={token}" not in output:
        raise BootstrapError("root uninstall finalizer returned an unexpected result")
    return names


def cleanup_uninstall_attempt_command(
    token: str, file_hashes: dict[str, str], receipt_sha256: str
) -> str:
    """Remove only a hash-matched failed attempt before issuing a new token."""
    if re.fullmatch(r"[0-9a-f]{64}", receipt_sha256) is None:
        raise BootstrapError("invalid failed uninstall receipt hash")
    names = _uninstall_names(token)
    service, timer = uninstall_finalizer_units(token)
    payloads = {
        names["script"]: uninstall_finalizer_script(token, file_hashes),
        "/run/systemd/system/" + names["service"]: service,
        "/run/systemd/system/" + names["timer"]: timer,
    }
    lines = ["set -eu"]
    lines.extend(
        [
            f"systemctl stop {shlex.quote(names['timer'])} 2>/dev/null || true",
            "i=0",
            f"while test \"$i\" -lt 50; do pid=$(systemctl show {shlex.quote(names['service'])} -p MainPID --value 2>/dev/null || printf 0); test \"${{pid:-0}}\" = 0 && break; i=$((i + 1)); sleep 0.1; done",
            f"pid=$(systemctl show {shlex.quote(names['service'])} -p MainPID --value 2>/dev/null || printf 0)",
            'test "${pid:-0}" = 0',
        ]
    )
    for path, data in payloads.items():
        quoted = shlex.quote(path)
        lines.extend(
            [
                f"if test -e {quoted} || test -L {quoted}; then",
                f"  test -f {quoted} && test ! -L {quoted}",
                f"  test \"$(sha256sum {quoted} | cut -d' ' -f1)\" = {_sha(data)}",
                f"  rm -- {quoted}",
                "fi",
            ]
        )
    receipt = shlex.quote(names["receipt"])
    lines.extend(
        [
            f"test -f {receipt} && test ! -L {receipt}",
            f"test \"$(sha256sum {receipt} | cut -d' ' -f1)\" = {receipt_sha256}",
            f"rm -- {receipt}",
            f"if test -e {shlex.quote(names['receipt_temp'])} || test -L {shlex.quote(names['receipt_temp'])}; then",
            f"  test -f {shlex.quote(names['receipt_temp'])} && test ! -L {shlex.quote(names['receipt_temp'])}",
            f"  test \"$(stat -c '%u:%g' {shlex.quote(names['receipt_temp'])})\" = 0:0",
            f"  rm -- {shlex.quote(names['receipt_temp'])}",
            "fi",
            "systemctl daemon-reload",
            "printf 'failed uninstall attempt cleaned\\n'",
        ]
    )
    return "\n".join(lines)


def wait_uninstall_receipt(
    tv_address: str, token: str, expected_model: str, timeout: float = 30
) -> dict[str, object]:
    names = _uninstall_names(token)
    deadline = time.monotonic() + timeout
    last_error: BaseException | None = None
    while time.monotonic() < deadline:
        try:
            with Sync(
                tv_address,
                timeout=min(10, max(1, deadline - time.monotonic())),
                expected_model=expected_model,
            ) as sync:
                raw = sync.get(names["receipt"], limit=16384)
        except (OSError, TimeoutError, SdbError) as exc:
            last_error = exc
            time.sleep(0.5)
            continue
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ReceiptIntegrityError("uninstall receipt was present but malformed") from exc
        if not isinstance(value, dict) or value.get("schema") != 1 or value.get("token") != token:
            raise ReceiptIntegrityError("uninstall receipt identity mismatch")
        return value
    raise BootstrapError(f"uninstall receipt was not available: {last_error}")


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
    expected_model: str,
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

    capabilities = sdb_preflight(host, target, expected_model)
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
        _inject(host, cleanup, expected_model)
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
    _inject(
        host,
        f"umask 077;mkdir -p {stage} {STAGING}/on-demand;chmod 700 {stage} {STAGING}/on-demand",
        expected_model,
    )
    with Sync(host, expected_model=expected_model) as sync:
        for name, data in uploads.items():
            sync.put(f"{stage}/{name}", data, 0o600 if name == "server.key" else 0o644)
        sync.put(f"{STAGING}/on-demand/{package}.tar.gz", action)
        sync.put(f"{STAGING}/on-demand/{package}.tar.gz.signature", signature)
    journal["phase"] = "bootstrap_staged"
    _write_json(bootstrap_state_path, journal)

    command = f"mkdir {stage}/once 2>/dev/null&&/usr/bin/dotnet {stage}/ArchiveRoot.dll {package}"
    try:
        _inject(host, command, expected_model)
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
