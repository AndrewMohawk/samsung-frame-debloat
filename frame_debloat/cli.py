"""Dry-run-first controls for capability-compatible Tizen 9 Samsung TVs."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import plistlib
import re
import secrets
import shlex
import sys
import time
import urllib.request
import uuid
from pathlib import Path
from contextlib import contextmanager
from typing import Any

from .bootstrap import (
    BootstrapError,
    ReceiptIntegrityError,
    arm_root_uninstall,
    bootstrap_current_boot,
    cleanup_uninstall_attempt_command,
    expected_recovery_asset_hashes,
    private_ipv4,
    sdb_preflight,
    state_directory,
    wait_uninstall_receipt,
)
from .home import (
    HomeError,
    THEMES,
    cleanup_home_stage,
    get_home_theme,
    inspect_home,
    install_prepared_home,
    prepare_home,
    preflight_host as home_preflight_host,
    rollback_home,
    set_home_theme,
)
from .transport import TlsRootTransport, TransportError


MANIFEST_PATH = Path(__file__).resolve().parent / "manifest.json"
MAX_IDENTITY_BYTES = 1024 * 1024
PACKAGE_DB_PATH = "/opt/dbspace/.pkgmgr_parser.db"
PACKAGE_DB_SCHEMAS = (
    ("current", "package_app_info", "app_id"),
    ("legacy", "app_info", "appid"),
)


class DebloatError(RuntimeError):
    pass


def load_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def write_private_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def write_private_json_exclusive(path: Path, value: object) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


@contextmanager
def device_transaction_lock(tv_address: str, state_root: Path | None):
    address = private_ipv4(tv_address)
    directory = state_directory(address, state_root)
    path = directory / ".transaction.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise DebloatError("another modifying transaction is already active for this TV") from exc
        yield
    finally:
        os.close(fd)


def _bounded_read(response: Any) -> bytes:
    body = response.read(MAX_IDENTITY_BYTES + 1)
    if len(body) > MAX_IDENTITY_BYTES:
        raise DebloatError("TV identity response was unexpectedly large")
    return body


def fetch_identity(address: str, timeout: float) -> dict[str, Any]:
    """Read the two public identity endpoints used during the original work."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{address}:7000/info", timeout=timeout) as response:
            airplay = plistlib.loads(_bounded_read(response))
        with opener.open(f"http://{address}:8001/api/v2/", timeout=timeout) as response:
            api = json.loads(_bounded_read(response))
    except (OSError, ValueError, plistlib.InvalidFileException, json.JSONDecodeError) as exc:
        raise DebloatError(f"could not read TV identity: {exc}") from exc
    device = api.get("device") if isinstance(api, dict) else None
    if not isinstance(airplay, dict) or not isinstance(device, dict):
        raise DebloatError("TV identity response had an unexpected format")
    return {
        "model": device.get("modelName"),
        "firmware": airplay.get("firmwareRevision"),
        "operating_system": airplay.get("operatingSystem"),
        "power_state": device.get("PowerState"),
    }


def require_runtime_compatible(identity: dict[str, Any], target: dict[str, str]) -> None:
    for key in ("model", "firmware", "operating_system"):
        value = identity.get(key)
        limit = 64 if key == "model" else 128
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > limit
            or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
        ):
            raise DebloatError(f"TV identity is missing {key}")
    if identity["operating_system"] != target["operating_system"]:
        raise DebloatError(
            "compatibility check failed for operating_system: "
            f"expected {target['operating_system']!r}, got {identity['operating_system']!r}"
        )


def require_same_device(live: dict[str, Any], recorded: dict[str, Any]) -> None:
    for key in ("model", "firmware", "operating_system"):
        if live.get(key) != recorded.get(key):
            raise DebloatError(
                f"live TV identity changed since installation for {key}: "
                f"recorded {recorded.get(key)!r}, got {live.get(key)!r}"
            )


def _package_schema_lines(database_path: str = PACKAGE_DB_PATH) -> list[str]:
    """Select exactly one supported package database schema before querying it."""
    lines = [f"pkg_db={q(database_path)}"]
    for schema, table, id_column in PACKAGE_DB_SCHEMAS:
        match_query = (
            "SELECT CASE WHEN "
            f"(SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='{table}')=1 "
            f"AND (SELECT COUNT(*) FROM pragma_table_info('{table}') WHERE name='{id_column}')=1 "
            f"AND (SELECT COUNT(*) FROM pragma_table_info('{table}') WHERE name='app_disable')=1 "
            "THEN 1 ELSE 0 END;"
        )
        lines.append(
            f'pkg_{schema}_match=$(sqlite3 -readonly "$pkg_db" {q(match_query)})'
        )
    lines.extend(
        [
            'case "$pkg_current_match:$pkg_legacy_match" in',
            "  1:0) pkg_schema=current ;;",
            "  0:1) pkg_schema=legacy ;;",
            "  *) printf '%s\\n' 'unsupported or ambiguous package database schema' >&2; exit 78 ;;",
            "esac",
        ]
    )
    return lines


def _package_query(
    query_template: str, *, capture: bool = False, separator: str | None = None
) -> str:
    """Render a query with identifiers chosen only by _package_schema_lines."""
    lines = ['case "$pkg_schema" in']
    options = "-readonly" if separator is None else f"-separator {q(separator)} -readonly"
    for schema, table, id_column in PACKAGE_DB_SCHEMAS:
        query = query_template.format(
            table=f'"{table}"', id_column=f'"{id_column}"'
        )
        command = f'sqlite3 {options} "$pkg_db" {q(query)}'
        if capture:
            command = f"value=$({command})"
        lines.append(f"  {schema}) {command} ;;")
    lines.extend(["  *) exit 78 ;;", "esac"])
    return "\n".join(lines)


def exact_status_command(manifest: dict[str, Any]) -> str:
    """Machine checked postconditions for the supported cleanup manifest."""
    lines = ["set -eu", *_package_schema_lines()]
    for app in manifest["applications"]:
        app_id = app["id"].replace("'", "''")
        query = (
            "SELECT COUNT(*)||':'||lower(MIN(\"app_disable\"))||':'||"
            "lower(MAX(\"app_disable\")) FROM {table} "
            f"WHERE {{id_column}}='{app_id}';"
        )
        lines.extend(
            [_package_query(query, capture=True), "test \"$value\" = '1:true:true'"]
        )
    for blocker in manifest["condition_blockers"]:
        path = q(blocker["path"])
        lines.append(f"test \"$(stat -c '%u:%g:%a:%s' {path})\" = '0:0:644:0'")
        for unit in blocker["services"]:
            lines.append(f"test \"$(systemctl show {q(unit)} -p ActiveState --value)\" = inactive")
            lines.append(f"test \"$(systemctl show {q(unit)} -p ConditionResult --value)\" = no")
            lines.append(f"test \"$(systemctl show {q(unit)} -p MainPID --value)\" = 0")
    for unit in manifest["runtime_masks"]:
        path = q(f"/run/systemd/system/{unit}")
        lines.append(f"test -L {path} && test \"$(readlink {path})\" = /dev/null")
        lines.append(f"test \"$(systemctl show {q(unit)} -p LoadState --value)\" = masked")
        lines.append(f"test \"$(systemctl show {q(unit)} -p ActiveState --value)\" = inactive")
    lines.append("printf 'debloat postconditions verified\\n'")
    return "\n".join(lines)


def baseline_command(manifest: dict[str, Any]) -> str:
    app_ids = ",".join("'" + app["id"].replace("'", "''") + "'" for app in manifest["applications"])
    lines = [
        "set -eu",
        *_package_schema_lines(),
        "printf 'BOOT_ID=%s\\n' \"$(cat /proc/sys/kernel/random/boot_id)\"",
        _package_query(
            "SELECT 'APP:'||{id_column},\"app_disable\" FROM {table} "
            f"WHERE {{id_column}} IN ({app_ids}) ORDER BY {{id_column}};",
            separator="=",
        ),
    ]
    for blocker in manifest["condition_blockers"]:
        path = q(blocker["path"])
        lines.append(
            f"if test -L {path}; then exit 78; "
            f"elif test -e {path}; then test \"$(stat -c '%u:%g:%a:%s' {path})\" = '0:0:644:0'; "
            f"printf 'PATH:%s=present\\n' {path}; "
            f"else printf 'PATH:%s=absent\\n' {path}; fi"
        )
    for unit in manifest["runtime_masks"]:
        path = q(f"/run/systemd/system/{unit}")
        lines.append(
            f"if test -L {path}; then exit 78; "
            f"elif test -e {path}; then exit 78; "
            f"else printf 'MASK:%s=absent\\n' {path}; fi"
        )
    return "\n".join(lines)


def parse_baseline(raw: str, manifest: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"applications": {}, "paths": {}, "masks": {}}
    for line in raw.splitlines():
        if line.startswith("BOOT_ID="):
            result["boot_id"] = line.split("=", 1)[1]
        elif line.startswith("APP:"):
            key, value = line[4:].split("=", 1)
            result["applications"][key] = value.lower()
        elif line.startswith("PATH:"):
            key, value = line[5:].split("=", 1)
            result["paths"][key] = value
        elif line.startswith("MASK:"):
            key, value = line[5:].split("=", 1)
            result["masks"][key] = value
    return validate_baseline(result, manifest)


def validate_baseline(result: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    expected_keys = {"boot_id", "applications", "paths", "masks"}
    if not isinstance(result, dict) or set(result) != expected_keys:
        raise DebloatError("baseline output was incomplete or ambiguous")
    if not all(isinstance(result.get(key), dict) for key in ("applications", "paths", "masks")):
        raise DebloatError("baseline output was incomplete or ambiguous")
    try:
        uuid.UUID(str(result["boot_id"]))
    except (ValueError, AttributeError):
        raise DebloatError("baseline output was incomplete or ambiguous") from None
    expected_apps = {item["id"] for item in manifest["applications"]}
    expected_paths = {item["path"] for item in manifest["condition_blockers"]}
    expected_masks = {f"/run/systemd/system/{unit}" for unit in manifest["runtime_masks"]}
    if (
        set(result["applications"]) != expected_apps
        or set(result["paths"]) != expected_paths
        or set(result["masks"]) != expected_masks
        or any(value not in ("true", "false") for value in result["applications"].values())
        or any(value not in ("absent", "present") for value in result["paths"].values())
        or any(value != "absent" for value in result["masks"].values())
    ):
        raise DebloatError("baseline output was incomplete or ambiguous")
    return result


def validate_install_state(
    state: dict[str, Any], address: str, directory: Path, manifest: dict[str, Any]
) -> dict[str, Any]:
    if not isinstance(state, dict) or state.get("schema") != 1 or state.get("tv_address") != address:
        raise DebloatError("install journal is not bound to this TV")
    package = state.get("package")
    stage = state.get("stage")
    if (
        not isinstance(package, str)
        or re.fullmatch(r"archive-root-[0-9a-f]{16}", package) is None
        or stage != f"/home/owner/share/tmp/sdk_tools/{package}"
    ):
        raise DebloatError("install journal has an invalid bootstrap identity")
    identity = state.get("identity")
    if not isinstance(identity, dict):
        raise DebloatError("install journal is missing the target identity")
    require_runtime_compatible(identity, manifest["target"])
    phase = state.get("phase")
    allowed = {
        "baseline_saved",
        "home_prepared",
        "failed_during_home_prepare",
        "manifest_applied",
        "home_commit_dispatched",
        "failed_during_home_install",
        "home_overlay_applied",
        "debloat_verified_current_boot",
        "rollback_dispatched",
        "rolled_back_current_boot",
        "uninstall_dispatching",
        "uninstall_armed",
        "uninstall_failed_recoverable",
        "uninstalled_verified",
    }
    if phase not in allowed and not (
        isinstance(phase, str) and re.fullmatch(r"failed_during_manifest_step_(?:[1-9]|1[0-3])", phase)
    ):
        raise DebloatError("install journal has an unsupported transaction phase")
    hashes = state.get("asset_hashes")
    expected_hashes = expected_recovery_asset_hashes(address, directory)
    if hashes != expected_hashes:
        raise DebloatError("install journal asset hashes do not match the local recovery material")
    if phase in {
        "uninstall_dispatching",
        "uninstall_armed",
        "uninstall_failed_recoverable",
        "uninstalled_verified",
    } and (not isinstance(state.get("uninstall_token"), str) or re.fullmatch(
        r"uninstall-[0-9a-f]{16}", state["uninstall_token"]
    ) is None):
        raise DebloatError("uninstall journal has an invalid finalizer token")
    if phase == "uninstall_failed_recoverable" and re.fullmatch(
        r"[0-9a-f]{64}", str(state.get("uninstall_failed_receipt_sha256"))
    ) is None:
        raise DebloatError("failed uninstall journal is missing its receipt hash")
    if phase == "uninstalled_verified" and (
        re.fullmatch(r"[0-9a-f]{64}", str(state.get("uninstall_receipt_sha256"))) is None
        or not isinstance(state.get("uninstall_verified_at"), int)
        or state["uninstall_verified_at"] <= 0
    ):
        raise DebloatError("terminal uninstall journal is incomplete")
    return state


def _baseline_validation_lines(manifest: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    lines = ["set -eu", *_package_schema_lines()]
    for app in manifest["applications"]:
        app_id = app["id"]
        escaped = app_id.replace("'", "''")
        expected = baseline["applications"][app_id]
        query = (
            "SELECT COUNT(*)||':'||lower(MIN(\"app_disable\"))||':'||"
            "lower(MAX(\"app_disable\")) FROM {table} "
            f"WHERE {{id_column}}='{escaped}';"
        )
        lines.append(_package_query(query, capture=True))
        lines.append(
            f"case \"$value\" in '1:true:true'|'1:{expected}:{expected}') ;; *) exit 78;; esac"
        )
    for blocker in manifest["condition_blockers"]:
        path = blocker["path"]
        quoted = q(path)
        recorded = baseline["paths"][path]
        if recorded == "absent":
            lines.append(
                f"if test -L {quoted}; then exit 78; "
                f"elif test -e {quoted}; then test \"$(stat -c '%u:%g:%a:%s' {quoted})\" = '0:0:644:0'; fi"
            )
        else:
            lines.append(f"test ! -L {quoted} && test \"$(stat -c '%u:%g:%a:%s' {quoted})\" = '0:0:644:0'")
    for unit in manifest["runtime_masks"]:
        path = f"/run/systemd/system/{unit}"
        quoted = q(path)
        recorded = baseline["masks"][path]
        if recorded == "absent":
            lines.append(
                f"if test -L {quoted}; then test \"$(readlink {quoted})\" = /dev/null; "
                f"else test ! -e {quoted}; fi"
            )
        else:
            lines.append(f"test -L {quoted} && test \"$(readlink {quoted})\" = /dev/null")
    return lines


def baseline_rollback_preflight_command(manifest: dict[str, Any], baseline: dict[str, Any]) -> str:
    return "\n".join(_baseline_validation_lines(manifest, baseline) + ["printf 'baseline rollback preflight ok\\n'"])


def strict_baseline_postcondition_command(manifest: dict[str, Any], baseline: dict[str, Any]) -> str:
    """Prove rollback is complete without accepting any applied-state alternative."""
    lines = ["set -eu", *_package_schema_lines()]
    for app in manifest["applications"]:
        app_id = app["id"]
        escaped = app_id.replace("'", "''")
        expected = baseline["applications"][app_id]
        query = (
            "SELECT COUNT(*)||':'||lower(MIN(\"app_disable\"))||':'||"
            "lower(MAX(\"app_disable\")) FROM {table} "
            f"WHERE {{id_column}}='{escaped}';"
        )
        lines.extend(
            [
                _package_query(query, capture=True),
                f"test \"$value\" = '1:{expected}:{expected}'",
            ]
        )
    for blocker in manifest["condition_blockers"]:
        raw = blocker["path"]
        path = q(raw)
        if baseline["paths"][raw] == "absent":
            lines.append(f"test ! -e {path} && test ! -L {path}")
        else:
            lines.append(f"test ! -L {path} && test \"$(stat -c '%u:%g:%a:%s' {path})\" = '0:0:644:0'")
    for unit in manifest["runtime_masks"]:
        path = q(f"/run/systemd/system/{unit}")
        lines.append(f"test ! -e {path} && test ! -L {path}")
    lines.append("printf 'strict rollback postconditions verified\\n'")
    return "\n".join(lines)


def baseline_rollback_command(manifest: dict[str, Any], baseline: dict[str, Any]) -> str:
    """Idempotently restore recorded state and verify every postcondition."""
    lines = _baseline_validation_lines(manifest, baseline)
    for app in manifest["applications"]:
        app_id = app["id"]
        lines.append(app_command(app_id, baseline["applications"][app_id] == "false"))
    for blocker in manifest["condition_blockers"]:
        path = q(blocker["path"])
        if baseline["paths"][blocker["path"]] == "absent":
            lines.append(f"if test -e {path}; then rm -- {path}; fi")
    masks_removed = False
    for unit in manifest["runtime_masks"]:
        raw = f"/run/systemd/system/{unit}"
        path = q(raw)
        if baseline["masks"][raw] == "absent":
            lines.append(f"if test -L {path}; then rm -- {path}; fi")
            masks_removed = True
    if masks_removed:
        lines.append("systemctl daemon-reload")
    for app in manifest["applications"]:
        app_id = app["id"]
        escaped = app_id.replace("'", "''")
        expected = baseline["applications"][app_id]
        query = (
            "SELECT COUNT(*)||':'||lower(MIN(\"app_disable\"))||':'||"
            "lower(MAX(\"app_disable\")) FROM {table} "
            f"WHERE {{id_column}}='{escaped}';"
        )
        lines.extend(
            [
                _package_query(query, capture=True),
                f"test \"$value\" = '1:{expected}:{expected}'",
            ]
        )
    for blocker in manifest["condition_blockers"]:
        raw = blocker["path"]
        path = q(raw)
        lines.append(
            f"test {'!' if baseline['paths'][raw] == 'absent' else ''} -e {path}"
            if baseline["paths"][raw] == "absent"
            else f"test \"$(stat -c '%u:%g:%a:%s' {path})\" = '0:0:644:0'"
        )
    for unit in manifest["runtime_masks"]:
        raw = f"/run/systemd/system/{unit}"
        path = q(raw)
        if baseline["masks"][raw] == "absent":
            lines.append(f"test ! -e {path} && test ! -L {path}")
        else:
            lines.append(f"test -L {path} && test \"$(readlink {path})\" = /dev/null")
    lines.append("printf 'baseline rollback completed\\n'")
    return "\n".join(lines)


def q(value: str) -> str:
    return shlex.quote(value)


def preflight_command(target: dict[str, str]) -> str:
    return "\n".join(
        [
            "set -eu",
            'test "$(id -u)" = 0',
            f'test "$(uname -m)" = {q(target["architecture"])}',
            'context=$(cat /proc/self/attr/current)',
            f'case "$context" in *{q(target["security_context"])}*) ;; *) exit 77 ;; esac',
            "printf 'root preflight ok: %s / %s\\n' \"$(uname -m)\" \"$context\"",
        ]
    )


def app_command(app_id: str, enable: bool) -> str:
    action = "-A" if enable else "-D"
    return f"pkgcmd {action} -t app -n {q(app_id)} --global"


def blocker_apply_command(item: dict[str, Any]) -> str:
    path = q(item["path"])
    services = " ".join(q(unit) for unit in item["services"])
    return "\n".join(
        [
            "set -eu",
            f"if test -L {path}; then",
            "  exit 78",
            f"elif test -e {path}; then",
            f"  test \"$(stat -c '%u:%g:%a:%s' {path})\" = '0:0:644:0'",
            "else",
            "  umask 022",
            f"  : > {path}",
            f"  chown 0:0 {path}",
            f"  chmod 0644 {path}",
            "fi",
            f"systemctl stop {services}",
            f"for unit in {services}; do systemctl start \"$unit\" >/dev/null 2>&1 || true; done",
            f"systemctl stop {services}",
        ]
    )


def masks_apply_command(units: list[str]) -> str:
    lines = ["set -eu"]
    for unit in units:
        unit_q = q(unit)
        mask_q = q(f"/run/systemd/system/{unit}")
        lines.extend(
            [
                f"if test -L {mask_q}; then",
                f"  test \"$(readlink {mask_q})\" = /dev/null",
                "else",
                f"  test ! -e {mask_q}",
                f"  ln -s /dev/null {mask_q}",
                "fi",
            ]
        )
    services = " ".join(q(unit) for unit in units)
    lines.extend(["systemctl daemon-reload", f"systemctl stop {services}"])
    return "\n".join(lines)


def apply_plan(manifest: dict[str, Any]) -> list[tuple[str, str]]:
    steps: list[tuple[str, str]] = []
    for app in manifest["applications"]:
        steps.append((f"disable {app['name']} ({app['id']})", app_command(app["id"], False)))
    for blocker in manifest["condition_blockers"]:
        steps.append((f"install condition blocker {blocker['path']}", blocker_apply_command(blocker)))
    steps.append(("mask Remote PC units for this boot", masks_apply_command(manifest["runtime_masks"])))
    return steps


def status_command(manifest: dict[str, Any]) -> str:
    app_ids = ",".join("'" + app["id"].replace("'", "''") + "'" for app in manifest["applications"])
    lines = [
        "set -eu",
        *_package_schema_lines(),
        "printf '%s\\n' '[applications: 1 means disabled]'",
        _package_query(
            "SELECT {id_column},\"app_disable\" FROM {table} "
            f"WHERE {{id_column}} IN ({app_ids}) ORDER BY {{id_column}};",
            separator="=",
        ),
        "printf '%s\\n' '[condition blockers]'",
    ]
    for blocker in manifest["condition_blockers"]:
        path = q(blocker["path"])
        lines.append(
            f"if test -e {path}; then stat -c '%n=%u:%g:%a:%s' {path}; "
            f"else printf '%s\\n' {q(blocker['path'] + '=absent')}; fi"
        )
    lines.append("printf '%s\\n' '[services]'")
    services = [unit for b in manifest["condition_blockers"] for unit in b["services"]]
    services.extend(manifest["runtime_masks"])
    for unit in services:
        lines.append(
            f"printf '[%s]\\n' {q(unit)}; systemctl show {q(unit)} "
            "-p LoadState -p ActiveState -p ConditionResult"
        )
    return "\n".join(lines)


def install_plan(manifest: dict[str, Any]) -> None:
    print("DRY RUN: install will:")
    print("  1. Require Tizen 9.0, ARMv7 and an SDB model matching the public TV identity.")
    print("  2. Generate a fresh per-TV client/server certificate set on this computer.")
    print("  3. Use the tested SDB filename injection and signed archive primitive once.")
    print("  4. Start a pinned mutual-TLS root service for the current boot.")
    print("  5. Validate the packaged source-owned Home plugin and artwork against this TV.")
    for number, (description, _) in enumerate(apply_plan(manifest), 6):
        print(f" {number:2}. {description}")
    print("  *. Install the Home plugin and artwork with a guarded read-only mount.")
    print("  --apply is required before any TV state is changed.")


def execute_install(tv_address: str, state_root: Path | None, manifest: dict[str, Any]) -> None:
    address = private_ipv4(tv_address)
    identity = fetch_identity(address, 10)
    require_runtime_compatible(identity, manifest["target"])
    home_dotnet = home_preflight_host()
    # Repeat the independent SDB gate before any credential or TV mutation.
    sdb_preflight(address, manifest["target"], identity["model"])
    directory = state_directory(address, state_root)
    baseline_path = directory / "baseline.json"
    if baseline_path.exists():
        raise DebloatError(
            "an immutable install baseline already exists; use recover-root, status, or guarded rollback instead of reinstalling"
        )
    transport, directory = bootstrap_current_boot(
        address, manifest["target"], identity["model"], state_root, timeout=45
    )
    proof = transport.run(preflight_command(manifest["target"]))
    if "root preflight ok" not in proof:
        raise DebloatError("root transport returned an unexpected preflight result")
    baseline_raw = transport.run(baseline_command(manifest))
    baseline = parse_baseline(baseline_raw, manifest)
    write_private_json_exclusive(baseline_path, baseline)
    state_path = directory / "install-state.json"
    state = json.loads((directory / "bootstrap-state.json").read_text(encoding="utf-8"))
    state["phase"] = "baseline_saved"
    state["identity"] = identity
    write_private_json(state_path, state)
    print("[Home] validating the packaged source-owned Home plugin and artwork against this TV")
    try:
        prepare_home(transport, directory, home_dotnet)
    except BaseException:
        state["phase"] = "failed_during_home_prepare"
        write_private_json(state_path, state)
        raise
    state["phase"] = "home_prepared"
    write_private_json(state_path, state)
    plan = apply_plan(manifest)
    for number, (description, command) in enumerate(plan, 1):
        print(f"[{number}/{len(plan)}] {description}")
        try:
            transport.run(command)
        except BaseException:
            state["phase"] = f"failed_during_manifest_step_{number}"
            write_private_json(state_path, state)
            raise
    state["phase"] = "manifest_applied"
    write_private_json(state_path, state)
    print("[Home] installing the prepared Home plugin and artwork with a guarded read-only mount")
    state["phase"] = "home_commit_dispatched"
    state["home_overlay"] = "unknown"
    write_private_json(state_path, state)
    try:
        install_prepared_home(transport, directory)
    except BaseException:
        state["phase"] = "failed_during_home_install"
        write_private_json(state_path, state)
        raise
    state["phase"] = "home_overlay_applied"
    state["home_overlay"] = True
    write_private_json(state_path, state)
    verified = transport.run(exact_status_command(manifest))
    if "debloat postconditions verified" not in verified:
        raise DebloatError("cleanup finished but its postconditions were not verified")
    state["phase"] = "debloat_verified_current_boot"
    write_private_json(state_path, state)
    print("Root and debloat postconditions verified for the current boot.")
    print(f"Private recovery state: {directory}")
    print("Reboot persistence is not installed by this release.")


def execute_root_recovery(tv_address: str, state_root: Path | None, manifest: dict[str, Any]) -> None:
    address = private_ipv4(tv_address)
    directory = state_directory(address, state_root)
    try:
        baseline = json.loads((directory / "baseline.json").read_text(encoding="utf-8"))
        state = json.loads((directory / "install-state.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DebloatError(f"cannot read the local recovery transaction: {exc}") from exc
    validate_baseline(baseline, manifest)
    validate_install_state(state, address, directory, manifest)
    if state["phase"].startswith("uninstall_") or state["phase"] == "uninstalled_verified":
        raise DebloatError("recover-root is unavailable during or after root uninstall")
    identity = fetch_identity(address, 10)
    require_runtime_compatible(identity, manifest["target"])
    require_same_device(identity, state["identity"])
    sdb_preflight(address, manifest["target"], identity["model"])
    transport, recovered_directory = bootstrap_current_boot(
        address, manifest["target"], identity["model"], state_root, timeout=45
    )
    if recovered_directory != directory:
        raise DebloatError("root recovery returned an unexpected state directory")
    proof = transport.run(preflight_command(manifest["target"]))
    if "root preflight ok" not in proof:
        raise DebloatError("root recovery returned an unexpected preflight result")
    print("Pinned current-boot root recovered; the original install journal was preserved.")


def local_tls_transport(tv_address: str, state_root: Path | None, timeout: float = 30) -> tuple[TlsRootTransport, Path]:
    address = private_ipv4(tv_address)
    directory = state_directory(address, state_root)
    tls = directory / "tls"
    if not tls.is_dir():
        raise DebloatError(f"no local credentials for {address}")
    return TlsRootTransport(address, tls, timeout=timeout), directory


def execute_local_rollback(tv_address: str, state_root: Path | None, manifest: dict[str, Any]) -> None:
    address = private_ipv4(tv_address)
    directory = state_directory(address, state_root)
    baseline_path = directory / "baseline.json"
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DebloatError(f"cannot read rollback baseline: {exc}") from exc
    state_path = directory / "install-state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DebloatError(f"cannot read install state: {exc}") from exc
    validate_baseline(baseline, manifest)
    validate_install_state(state, address, directory, manifest)
    if state["phase"].startswith("uninstall_") or state["phase"] == "uninstalled_verified":
        raise DebloatError("rollback is unavailable during or after root uninstall")
    identity = fetch_identity(address, 10)
    require_runtime_compatible(identity, manifest["target"])
    require_same_device(identity, state["identity"])
    transport, transport_directory = local_tls_transport(address, state_root)
    if transport_directory != directory:
        raise DebloatError("rollback transport returned an unexpected state directory")
    rollback_preflight = baseline_rollback_preflight_command(manifest, baseline)
    preflight_output = transport.run(rollback_preflight)
    if "baseline rollback preflight ok" not in preflight_output:
        raise DebloatError("rollback preflight returned an unexpected result")
    cleanup_home_stage(transport, directory)
    home_state = inspect_home(transport)
    state["phase"] = "rollback_dispatched"
    write_private_json(state_path, state)
    if state.get("home_overlay") in (True, "unknown") or home_state in ("managed", "recoverable", "legacy"):
        rollback_home(transport)
    output = transport.run(baseline_rollback_command(manifest, baseline))
    if "baseline rollback completed" not in output:
        raise DebloatError("rollback returned an unexpected result")
    state["phase"] = "rolled_back_current_boot"
    state["home_overlay"] = False
    write_private_json(state_path, state)
    print("Recorded application, blocker and runtime-mask state restored.")
    print("The current-boot root service remains available for recovery.")


def bootstrap_stage_absent_command(state: dict[str, Any]) -> str:
    """Prove that the exact root bootstrap staging paths were already cleaned."""
    stage = q(state["stage"])
    archive = q(f"/home/owner/share/tmp/sdk_tools/on-demand/{state['package']}.tar.gz")
    signature = q(f"/home/owner/share/tmp/sdk_tools/on-demand/{state['package']}.tar.gz.signature")
    return "\n".join(
        [
            "set -eu",
            f"test ! -e {stage} && test ! -L {stage}",
            f"test ! -e {archive} && test ! -L {archive}",
            f"test ! -e {signature} && test ! -L {signature}",
            "printf 'bootstrap staging absent\\n'",
        ]
    )


def _uninstall_asset_digest(state: dict[str, Any]) -> str:
    encoded = json.dumps(state["asset_hashes"], sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _validate_uninstall_receipt(
    receipt: dict[str, Any], token: str, state: dict[str, Any]
) -> dict[str, Any]:
    expected = {
        "schema": 1,
        "token": token,
        "status": "success",
        "phase": "complete",
        "asset_digest": _uninstall_asset_digest(state),
        "root_directory": "absent",
        "root_unit_load_state": "not-found",
        "root_unit_active_state": "inactive",
        "root_unit_main_pid": "0",
    }
    if not isinstance(receipt, dict):
        raise DebloatError("uninstall receipt had an unexpected format")
    normalized = dict(receipt)
    normalized["root_unit_main_pid"] = str(normalized.get("root_unit_main_pid"))
    if any(normalized.get(key) != value for key, value in expected.items()):
        raise DebloatError("uninstall receipt did not prove complete root removal")
    try:
        uuid.UUID(str(normalized.get("boot_id")))
    except (ValueError, AttributeError):
        raise DebloatError("uninstall receipt had an invalid boot identity") from None
    if set(normalized) != {*expected, "boot_id"}:
        raise DebloatError("uninstall receipt contained unexpected fields")
    return normalized


def _validate_failure_receipt(
    receipt: dict[str, Any], token: str, state: dict[str, Any]
) -> dict[str, Any]:
    if not isinstance(receipt, dict):
        raise DebloatError("failed uninstall receipt had an unexpected format")
    normalized = dict(receipt)
    normalized["root_unit_main_pid"] = str(normalized.get("root_unit_main_pid"))
    expected = {
        "schema": 1,
        "token": token,
        "status": "failure",
        "asset_digest": _uninstall_asset_digest(state),
        "root_directory": "unknown",
        "root_unit_load_state": "unknown",
        "root_unit_active_state": "unknown",
        "root_unit_main_pid": "unknown",
    }
    if any(normalized.get(key) != value for key, value in expected.items()):
        raise DebloatError("failed uninstall receipt did not match this transaction")
    if not isinstance(normalized.get("phase"), str) or not normalized["phase"]:
        raise DebloatError("failed uninstall receipt had no failure phase")
    try:
        uuid.UUID(str(normalized.get("boot_id")))
    except (ValueError, AttributeError):
        raise DebloatError("failed uninstall receipt had an invalid boot identity") from None
    if set(normalized) != {*expected, "phase", "boot_id"}:
        raise DebloatError("failed uninstall receipt contained unexpected fields")
    return normalized


def _save_uninstall_receipt(directory: Path, receipt: dict[str, Any]) -> Path:
    path = directory / "uninstall-receipt.json"
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DebloatError(f"cannot validate the existing uninstall receipt: {exc}") from exc
        if existing != receipt:
            raise DebloatError("existing uninstall receipt does not match the TV receipt")
    else:
        write_private_json_exclusive(path, receipt)
    return path


def _remote_receipt_sha256(receipt: dict[str, Any]) -> str:
    field_order = (
        "schema",
        "token",
        "status",
        "phase",
        "boot_id",
        "asset_digest",
        "root_directory",
        "root_unit_load_state",
        "root_unit_active_state",
        "root_unit_main_pid",
    )
    ordered = {key: receipt[key] for key in field_order}
    raw = (json.dumps(ordered, separators=(",", ":")) + "\n").encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _record_failed_uninstall(
    receipt: dict[str, Any], token: str, state: dict[str, Any], state_path: Path, directory: Path
) -> None:
    verified = _validate_failure_receipt(receipt, token, state)
    path = directory / f"uninstall-attempt-{token}.json"
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != verified:
            raise DebloatError("saved failed uninstall receipt does not match the TV receipt")
    else:
        write_private_json_exclusive(path, verified)
    state["phase"] = "uninstall_failed_recoverable"
    state["uninstall_failed_receipt_sha256"] = _remote_receipt_sha256(receipt)
    write_private_json(state_path, state)


def _validate_retained_failed_attempt(directory: Path, state: dict[str, Any]) -> dict[str, Any]:
    token = state["uninstall_token"]
    path = directory / f"uninstall-attempt-{token}.json"
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DebloatError(f"cannot validate retained failed uninstall evidence: {exc}") from exc
    verified = _validate_failure_receipt(receipt, token, state)
    if _remote_receipt_sha256(verified) != state["uninstall_failed_receipt_sha256"]:
        raise DebloatError("retained failed uninstall receipt hash does not match the journal")
    return verified


def _finish_uninstall(
    receipt: dict[str, Any], token: str, state: dict[str, Any], state_path: Path, directory: Path
) -> None:
    verified = _validate_uninstall_receipt(receipt, token, state)
    receipt_path = _save_uninstall_receipt(directory, verified)
    state["phase"] = "uninstalled_verified"
    state["uninstall_token"] = token
    state["uninstall_receipt_sha256"] = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
    state["uninstall_verified_at"] = int(time.time())
    write_private_json(state_path, state)


def execute_full_uninstall(tv_address: str, state_root: Path | None, manifest: dict[str, Any]) -> None:
    """Remove root only after a strict, fully rolled-back state proof."""
    address = private_ipv4(tv_address)
    directory = state_directory(address, state_root)
    baseline_path = directory / "baseline.json"
    state_path = directory / "install-state.json"
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DebloatError(f"cannot read the local uninstall transaction: {exc}") from exc
    validate_baseline(baseline, manifest)
    validate_install_state(state, address, directory, manifest)
    if state["phase"] == "uninstall_failed_recoverable":
        _validate_retained_failed_attempt(directory, state)
    if state["phase"] == "uninstalled_verified":
        if (
            re.fullmatch(r"[0-9a-f]{64}", str(state.get("uninstall_receipt_sha256"))) is None
            or not isinstance(state.get("uninstall_verified_at"), int)
            or state["uninstall_verified_at"] <= 0
        ):
            raise DebloatError("terminal uninstall journal is incomplete")
        receipt_path = directory / "uninstall-receipt.json"
        try:
            raw = receipt_path.read_bytes()
            receipt = json.loads(raw)
        except (OSError, json.JSONDecodeError) as exc:
            raise DebloatError(f"cannot validate retained uninstall evidence: {exc}") from exc
        if hashlib.sha256(raw).hexdigest() != state.get("uninstall_receipt_sha256"):
            raise DebloatError("retained uninstall receipt hash does not match the journal")
        _validate_uninstall_receipt(receipt, state["uninstall_token"], state)
        print("Root uninstall was already verified; private local recovery evidence was retained.")
        return
    if state["phase"] not in {
        "rolled_back_current_boot",
        "uninstall_dispatching",
        "uninstall_armed",
        "uninstall_failed_recoverable",
    }:
        raise DebloatError("full uninstall requires a completed guarded rollback first")

    token = state.get("uninstall_token")
    if state["phase"] in {"uninstall_dispatching", "uninstall_armed"}:
        try:
            receipt = wait_uninstall_receipt(
                address, token, state["identity"]["model"], timeout=50
            )
        except ReceiptIntegrityError:
            raise
        except BootstrapError:
            receipt = None
        if receipt is not None:
            if receipt.get("status") == "failure":
                _record_failed_uninstall(receipt, token, state, state_path, directory)
                raise DebloatError("root uninstall failed safely; rerun uninstall to reconcile and retry")
            _finish_uninstall(receipt, token, state, state_path, directory)
            print("Root service and its TV-side credentials were removed and verified by SDB receipt.")
            print(f"Private local evidence retained at: {directory}")
            return

    identity = fetch_identity(address, 10)
    require_runtime_compatible(identity, manifest["target"])
    require_same_device(identity, state["identity"])
    transport, transport_directory = local_tls_transport(address, state_root)
    if transport_directory != directory:
        raise DebloatError("root transport returned an unexpected state directory")
    try:
        preflight = transport.run(preflight_command(manifest["target"]))
    except (OSError, TimeoutError, TransportError):
        if state["phase"] not in {
            "uninstall_dispatching",
            "uninstall_armed",
            "uninstall_failed_recoverable",
        }:
            raise
        sdb_preflight(address, manifest["target"], identity["model"])
        transport, recovered_directory = bootstrap_current_boot(
            address, manifest["target"], identity["model"], state_root, timeout=45
        )
        if recovered_directory != directory:
            raise DebloatError("uninstall recovery returned an unexpected state directory")
        preflight = transport.run(preflight_command(manifest["target"]))
    if "root preflight ok" not in preflight:
        raise DebloatError("root transport returned an unexpected preflight result")
    if state["phase"] == "uninstall_failed_recoverable":
        failed_hash = state.get("uninstall_failed_receipt_sha256")
        cleanup = cleanup_uninstall_attempt_command(
            token, state["asset_hashes"], failed_hash
        )
        cleaned = transport.run(cleanup)
        if "failed uninstall attempt cleaned" not in cleaned:
            raise DebloatError("failed uninstall attempt cleanup returned an unexpected result")
        state.pop("uninstall_failed_receipt_sha256", None)
        state["phase"] = "rolled_back_current_boot"
        write_private_json(state_path, state)
    strict = transport.run(strict_baseline_postcondition_command(manifest, baseline))
    if "strict rollback postconditions verified" not in strict:
        raise DebloatError("strict rollback verification returned an unexpected result")
    cleanup_home_stage(transport, directory)
    if inspect_home(transport) != "absent":
        raise DebloatError("Home cleanup is not fully rolled back")
    staging = transport.run(bootstrap_stage_absent_command(state))
    if "bootstrap staging absent" not in staging:
        raise DebloatError("root bootstrap staging cleanup was not verified")

    if token is None:
        token = "uninstall-" + secrets.token_hex(8)
        state["uninstall_token"] = token
    state["phase"] = "uninstall_dispatching"
    write_private_json(state_path, state)
    arm_root_uninstall(transport, address, directory, token)
    state["phase"] = "uninstall_armed"
    write_private_json(state_path, state)
    receipt = wait_uninstall_receipt(
        address, token, state["identity"]["model"], timeout=45
    )
    if receipt.get("status") == "failure":
        _record_failed_uninstall(receipt, token, state, state_path, directory)
        raise DebloatError("root uninstall failed safely; rerun uninstall to reconcile and retry")
    _finish_uninstall(receipt, token, state, state_path, directory)
    print("Root service and its TV-side credentials were removed and verified by SDB receipt.")
    print(f"Private local evidence retained at: {directory}")


def execute_home_theme(
    tv_address: str, state_root: Path | None, manifest: dict[str, Any], theme: str
) -> None:
    address = private_ipv4(tv_address)
    directory = state_directory(address, state_root)
    try:
        baseline = json.loads((directory / "baseline.json").read_text(encoding="utf-8"))
        state = json.loads((directory / "install-state.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DebloatError(f"cannot read install state for Home theme: {exc}") from exc
    validate_baseline(baseline, manifest)
    validate_install_state(state, address, directory, manifest)
    if state["phase"].startswith("uninstall_") or state["phase"] == "uninstalled_verified":
        raise DebloatError("Home theme selection is unavailable during or after root uninstall")
    identity = fetch_identity(address, 10)
    require_runtime_compatible(identity, manifest["target"])
    require_same_device(identity, state["identity"])
    transport, transport_directory = local_tls_transport(address, state_root)
    if transport_directory != directory:
        raise DebloatError("Home theme transport returned an unexpected state directory")
    proof = transport.run(preflight_command(manifest["target"]))
    if "root preflight ok" not in proof:
        raise DebloatError("Home theme root preflight returned an unexpected result")
    previous = get_home_theme(transport)
    set_home_theme(transport, theme)
    print(f"Home theme changed from {previous} to {theme}.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    identify = sub.add_parser("identify", help="read public model and firmware metadata")
    identify.add_argument("--tv", required=True, help="one literal private IPv4 address")
    status = sub.add_parser("status", help="read the selected application and service states")
    status.add_argument("--tv", required=True, help="use locally generated mTLS credentials for this private IPv4")
    status.add_argument("--state-root", type=Path)
    install = sub.add_parser("install", help="bootstrap root and apply the exact cleanup manifest")
    install.add_argument("--tv", required=True, help="one literal private IPv4 address")
    install.add_argument("--state-root", type=Path, help="private local state parent directory")
    install.add_argument("--apply", action="store_true", help="perform the root bootstrap and cleanup")
    recover = sub.add_parser("recover-root", help="restore current-boot root without changing debloat state")
    recover.add_argument("--tv", required=True, help="one literal private IPv4 address")
    recover.add_argument("--state-root", type=Path)
    recover.add_argument("--apply", action="store_true", help="perform the root recovery")
    rollback = sub.add_parser("rollback", help="restore the immutable baseline recorded by install")
    rollback.add_argument("--tv", required=True, help="one literal private IPv4 address")
    rollback.add_argument("--state-root", type=Path)
    rollback.add_argument("--execute", action="store_true", help="perform the guarded rollback")
    uninstall = sub.add_parser("uninstall", help="remove root after a completed guarded rollback")
    uninstall.add_argument("--tv", required=True, help="one literal private IPv4 address")
    uninstall.add_argument("--state-root", type=Path)
    uninstall.add_argument("--execute", action="store_true", help="perform the verified root teardown")
    theme = sub.add_parser(
        "theme", help="switch the managed Home among Gallery, Cinema, and Launcher layouts",
        description="Switch the managed Home among Gallery, Cinema, and Launcher layouts and artwork.",
    )
    theme.add_argument("--tv", required=True, help="use locally generated mTLS credentials for this private IPv4")
    theme.add_argument("--state-root", type=Path)
    theme.add_argument("--set", required=True, choices=THEMES, dest="home_theme")
    theme.add_argument("--apply", action="store_true", help="apply the selected Home layout and artwork")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        manifest = load_manifest()
        if args.action == "install" and not args.apply:
            install_plan(manifest)
        elif args.action == "install":
            with device_transaction_lock(args.tv, args.state_root):
                execute_install(args.tv, args.state_root, manifest)
        elif args.action == "recover-root" and not args.apply:
            print("DRY RUN: recover-root will re-establish pinned root without changing the install baseline.")
        elif args.action == "recover-root":
            with device_transaction_lock(args.tv, args.state_root):
                execute_root_recovery(args.tv, args.state_root, manifest)
        elif args.action == "rollback" and not args.execute:
            print("DRY RUN: rollback will validate every tracked object, then restore the recorded baseline.")
        elif args.action == "rollback":
            with device_transaction_lock(args.tv, args.state_root):
                execute_local_rollback(args.tv, args.state_root, manifest)
        elif args.action == "uninstall" and not args.execute:
            print("DRY RUN: uninstall requires a completed rollback, proves the stock state, then removes root.")
        elif args.action == "uninstall":
            with device_transaction_lock(args.tv, args.state_root):
                execute_full_uninstall(args.tv, args.state_root, manifest)
        elif args.action == "theme" and not args.apply:
            print(f"DRY RUN: theme will switch the managed Home layout and artwork to {args.home_theme}.")
        elif args.action == "theme":
            with device_transaction_lock(args.tv, args.state_root):
                execute_home_theme(args.tv, args.state_root, manifest, args.home_theme)
        elif args.action == "status":
            address = private_ipv4(args.tv)
            directory = state_directory(address, args.state_root)
            try:
                baseline = json.loads((directory / "baseline.json").read_text(encoding="utf-8"))
                state = json.loads((directory / "install-state.json").read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise DebloatError(f"cannot read install state for status: {exc}") from exc
            validate_baseline(baseline, manifest)
            validate_install_state(state, address, directory, manifest)
            if state["phase"].startswith("uninstall_") or state["phase"] == "uninstalled_verified":
                raise DebloatError("status is unavailable during or after root uninstall")
            identity = fetch_identity(address, 10)
            require_runtime_compatible(identity, manifest["target"])
            require_same_device(identity, state["identity"])
            transport, transport_directory = local_tls_transport(address, args.state_root)
            if transport_directory != directory:
                raise DebloatError("status transport returned an unexpected state directory")
            transport.run(preflight_command(manifest["target"]))
            print(transport.run(status_command(manifest)), end="")
        if args.action == "identify":
            address = private_ipv4(args.tv)
            print(json.dumps(fetch_identity(address, 10), indent=2))
        return 0
    except (DebloatError, BootstrapError, HomeError, TransportError, OSError, TimeoutError) as exc:
        print(f"frame-debloat: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
