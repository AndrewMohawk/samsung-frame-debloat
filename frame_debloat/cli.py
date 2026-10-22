"""Dry-run-first controls for the one verified 2025 Samsung Frame target."""

from __future__ import annotations

import argparse
import ipaddress
import json
import plistlib
import re
import shlex
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any, Callable


ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "manifest.json"
MAX_IDENTITY_BYTES = 1024 * 1024


class DebloatError(RuntimeError):
    pass


def load_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def load_config(path: Path) -> dict[str, Any]:
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DebloatError(f"cannot read config {path}: {exc}") from exc
    address = config.get("tv_address")
    command = config.get("root_command")
    timeout = config.get("timeout_seconds", 30)
    if not isinstance(address, str) or not address:
        raise DebloatError("tv_address must be one host or IP address")
    try:
        parsed_address = ipaddress.ip_address(address)
        if parsed_address.version != 4:
            raise DebloatError("tv_address currently supports IPv4 or a DNS hostname")
    except ValueError:
        hostname = re.fullmatch(
            r"(?=.{1,253}\Z)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))*",
            address,
        )
        if hostname is None:
            raise DebloatError("tv_address must be one IPv4 address or DNS hostname")
    if not isinstance(command, list) or not command or not all(isinstance(v, str) and v for v in command):
        raise DebloatError("root_command must be a non-empty JSON array of arguments")
    if not isinstance(timeout, (int, float)) or not 1 <= timeout <= 300:
        raise DebloatError("timeout_seconds must be between 1 and 300")
    return config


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


def require_compatible(identity: dict[str, Any], target: dict[str, str]) -> None:
    for key in ("model", "firmware", "operating_system"):
        if identity.get(key) != target[key]:
            raise DebloatError(
                f"compatibility check failed for {key}: "
                f"expected {target[key]!r}, got {identity.get(key)!r}"
            )


class RootTransport:
    """Run one fixed shell command through an explicitly configured client."""

    def __init__(self, argv: list[str], timeout: float):
        self.argv = argv
        self.timeout = timeout

    def run(self, command: str) -> str:
        if "\0" in command:
            raise DebloatError("remote command contains NUL")
        try:
            result = subprocess.run(
                [*self.argv, command],
                check=False,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DebloatError(f"root transport failed: {exc}") from exc
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip() or "no output"
            raise DebloatError(f"remote command failed ({result.returncode}): {detail}")
        return result.stdout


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
            f"if test -e {path}; then",
            f"  test \"$(stat -c '%u:%g:%a:%s' {path})\" = '0:0:644:0'",
            "else",
            "  umask 022",
            f"  : > {path}",
            f"  chown 0:0 {path}",
            f"  chmod 0644 {path}",
            "fi",
            f"systemctl stop {services}",
        ]
    )


def blocker_rollback_command(item: dict[str, Any]) -> str:
    path = q(item["path"])
    return "\n".join(
        [
            "set -eu",
            f"test -e {path} || exit 0",
            f"test \"$(stat -c '%u:%g:%a:%s' {path})\" = '0:0:644:0'",
            f"rm -- {path}",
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


def masks_rollback_command(units: list[str]) -> str:
    lines = ["set -eu"]
    for unit in units:
        mask_q = q(f"/run/systemd/system/{unit}")
        lines.extend(
            [
                f"if test -L {mask_q}; then",
                f"  test \"$(readlink {mask_q})\" = /dev/null",
                f"  rm -- {mask_q}",
                f"else test ! -e {mask_q}; fi",
            ]
        )
    lines.append("systemctl daemon-reload")
    return "\n".join(lines)


def apply_plan(manifest: dict[str, Any]) -> list[tuple[str, str]]:
    steps: list[tuple[str, str]] = []
    for app in manifest["applications"]:
        steps.append((f"disable {app['name']} ({app['id']})", app_command(app["id"], False)))
    for blocker in manifest["condition_blockers"]:
        steps.append((f"install condition blocker {blocker['path']}", blocker_apply_command(blocker)))
    steps.append(("mask Remote PC units for this boot", masks_apply_command(manifest["runtime_masks"])))
    return steps


def rollback_plan(manifest: dict[str, Any]) -> list[tuple[str, str]]:
    steps: list[tuple[str, str]] = [
        ("remove verified Remote PC runtime masks", masks_rollback_command(manifest["runtime_masks"]))
    ]
    for blocker in reversed(manifest["condition_blockers"]):
        steps.append((f"remove verified condition blocker {blocker['path']}", blocker_rollback_command(blocker)))
    for app in reversed(manifest["applications"]):
        steps.append((f"enable {app['name']} ({app['id']})", app_command(app["id"], True)))
    return steps


def status_command(manifest: dict[str, Any]) -> str:
    app_ids = ",".join("'" + app["id"].replace("'", "''") + "'" for app in manifest["applications"])
    lines = [
        "set -eu",
        "printf '%s\\n' '[applications: 1 means disabled]'",
        "sqlite3 -separator '=' /opt/dbspace/.pkgmgr_parser.db "
        + q(f"SELECT appid,app_disable FROM app_info WHERE appid IN ({app_ids}) ORDER BY appid;"),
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


def print_plan(kind: str, manifest: dict[str, Any]) -> None:
    plan = apply_plan(manifest) if kind == "apply" else rollback_plan(manifest)
    print(f"DRY RUN: {kind} would perform {len(plan)} remote steps after compatibility checks:")
    for number, (description, _) in enumerate(plan, 1):
        print(f"  {number:2}. {description}")
    print(f"Run `{kind} --execute` only after reviewing this plan and manifest.json.")


def execute_change(
    kind: str,
    config: dict[str, Any],
    manifest: dict[str, Any],
    identity_fetcher: Callable[[str, float], dict[str, Any]] = fetch_identity,
) -> None:
    target = manifest["target"]
    identity = identity_fetcher(config["tv_address"], float(config.get("timeout_seconds", 30)))
    require_compatible(identity, target)
    transport = RootTransport(config["root_command"], float(config.get("timeout_seconds", 30)))
    print(transport.run(preflight_command(target)).strip())
    plan = apply_plan(manifest) if kind == "apply" else rollback_plan(manifest)
    for number, (description, command) in enumerate(plan, 1):
        print(f"[{number}/{len(plan)}] {description}")
        transport.run(command)
    print(f"{kind} completed; run `frame-debloat status` to inspect the resulting state.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("identify", help="read public model and firmware metadata")
    sub.add_parser("status", help="read the selected application and service states")
    for action in ("apply", "rollback"):
        child = sub.add_parser(action, help=f"plan or execute {action}")
        child.add_argument("--execute", action="store_true", help=f"perform the {action}")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        manifest = load_manifest()
        if args.action == "identify":
            print(json.dumps(fetch_identity(config["tv_address"], config["timeout_seconds"]), indent=2))
        elif args.action in ("apply", "rollback") and not args.execute:
            print_plan(args.action, manifest)
        elif args.action in ("apply", "rollback"):
            execute_change(args.action, config, manifest)
        elif args.action == "status":
            identity = fetch_identity(config["tv_address"], config["timeout_seconds"])
            require_compatible(identity, manifest["target"])
            transport = RootTransport(config["root_command"], config["timeout_seconds"])
            transport.run(preflight_command(manifest["target"]))
            print(transport.run(status_command(manifest)), end="")
        return 0
    except DebloatError as exc:
        print(f"frame-debloat: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
