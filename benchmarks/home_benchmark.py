"""Same-boot Samsung stock Home versus managed source Home benchmark.

Run from the repository root with::

    python -m benchmarks.home_benchmark --tv 192.168.1.50 --execute

Without ``--execute`` this module prints the plan and makes no TV connection.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shlex
import stat
import statistics
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable

from frame_debloat import cli, home
from frame_debloat.bootstrap import BootstrapError, private_ipv4, state_directory
from frame_debloat.transport import TlsRootTransport, TransportError


SCHEMA = 1
PROTOCOLS = ("paired", "mirrored")
PAIRED_BLOCK_ORDER = ("stock", "managed")
BLOCK_ORDERS = (
    ("managed", "stock", "stock", "managed"),
    ("stock", "managed", "managed", "stock"),
)
PROCESS_TARGETS = {
    "csfs": "/opt/usr/apps/com.samsung.tv.csfs/bin/csfs.dll",
    "home_media": "/opt/usr/apps/com.samsung.tv.home.media/bin/HomeMedia.dll",
}
TRACE_ROOT = "/sys/kernel/debug/tracing"
SOURCE_APP_ID = "com.samsung.tv.aria-video"
SOURCE_WINDOW_TOKEN = "com.samsung.tv.aria-video"
HOME_WINDOW_TOKEN = "com.samsung.tv.csfs"
HOME_KEY = "XF86Home"
AMBIGUOUS_ERRORS = (OSError, TimeoutError, TransportError)
MINIMUM_TLS_COMMAND_GAP_S = 0.75
READ_ONLY_RETRY_DELAYS_S = (0.75, 1.0, 1.25, 1.5)
READ_ONLY_MAX_ATTEMPTS = len(READ_ONLY_RETRY_DELAYS_S) + 1
OWNER_SURFACE_MANIFEST = Path("surface-migration-v1/home/surface-manifest.json")
OWNER_HOME_STAGE = Path("surface-migration-v1/home-stage.json")
TLS_FILES = ("client.crt", "client.key", "server-pin.sha256")
VMSTAT_INTERVAL_KEYS = ("pgfault", "pgmajfault", "pswpin", "pswpout")
MANAGED_PRIMARY_DLL = "ViewPluginPageFrameSurface.dll"
RELEASE_GATE_PRIMARY_METRIC = "cold_start_to_opaque_uptime_ms"
RELEASE_GATE_MINIMUM_BLOCKS = 2
RELEASE_GATE_MINIMUM_TRIALS_PER_PHASE = 4
DEFAULT_OUTPUT_DIRECTORY = Path(__file__).resolve().parent / "results"
SECTION_BEGIN = re.compile(r"^@@BEGIN ([A-Za-z0-9_.-]+)$")
SECTION_END = re.compile(r"^@@END ([A-Za-z0-9_.-]+)$")
TRACE_TIMESTAMP = re.compile(r"\s(?P<timestamp>\d+\.\d+):\s+(?P<payload>.*)$")


class BenchmarkError(RuntimeError):
    """The benchmark could not maintain or prove its comparison invariants."""


@dataclass(frozen=True)
class Options:
    tv: str
    state_root: Path | None
    existing_owner_state: bool
    output_directory: Path
    protocol: str
    blocks: int
    trials: int
    warmups: int
    poll_ms: int
    opaque_timeout_s: Decimal
    source_settle_s: Decimal
    trace_window_ms: int
    settle_s: Decimal
    transport_timeout_s: float
    cold_home: bool
    expected_managed_dll_sha256: str | None = None
    expected_starting_theme: str | None = None
    release_gate: bool = False


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def managed_candidate_attestation(
    bundle: dict[str, str],
    starting_theme: str,
    expected_managed_dll_sha256: str | None,
    expected_starting_theme: str | None,
) -> dict[str, Any]:
    """Describe the exact managed candidate and evaluate opt-in expectations."""
    bundle_sha256 = dict(sorted(bundle.items()))
    if not bundle_sha256 or any(
        not isinstance(name, str)
        or not isinstance(digest, str)
        or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        for name, digest in bundle_sha256.items()
    ):
        raise BenchmarkError("managed Home bundle contains an invalid SHA-256 map")
    primary_sha256 = bundle_sha256.get(MANAGED_PRIMARY_DLL)
    if primary_sha256 is None:
        raise BenchmarkError(
            f"managed Home bundle does not identify {MANAGED_PRIMARY_DLL}"
        )
    checks = {
        "managed_dll_sha256": (
            expected_managed_dll_sha256 is None
            or primary_sha256 == expected_managed_dll_sha256
        ),
        "starting_theme": (
            expected_starting_theme is None
            or starting_theme == expected_starting_theme
        ),
    }
    return {
        "bundle_sha256": bundle_sha256,
        "primary_dll": MANAGED_PRIMARY_DLL,
        "primary_dll_sha256": primary_sha256,
        "starting_theme": starting_theme,
        "expectations": {
            "primary_dll_sha256": expected_managed_dll_sha256,
            "starting_theme": expected_starting_theme,
        },
        "expectation_checks": checks,
        "expectations_passed": all(checks.values()),
    }


def condition_order_for_block(block: int, protocol: str = "paired") -> tuple[str, ...]:
    if block < 0:
        raise BenchmarkError("block index must be nonnegative")
    if protocol == "paired":
        return PAIRED_BLOCK_ORDER
    if protocol != "mirrored":
        raise BenchmarkError(f"unsupported benchmark protocol: {protocol}")
    return BLOCK_ORDERS[block % len(BLOCK_ORDERS)]


def path_lexists(path: Path) -> bool:
    return os.path.lexists(os.fspath(path))


def require_private_real_directory(path: Path, label: str) -> Path:
    try:
        detail = path.lstat()
    except OSError as exc:
        raise BenchmarkError(f"{label} is unavailable: {exc}") from exc
    if stat.S_ISLNK(detail.st_mode) or not stat.S_ISDIR(detail.st_mode):
        raise BenchmarkError(f"{label} must be a real directory")
    if stat.S_IMODE(detail.st_mode) & 0o077:
        raise BenchmarkError(f"{label} must not be accessible to group or other users")
    return path.resolve(strict=True)


def describe_private_real_directory(path: Path, label: str) -> tuple[Path, dict[str, Any]]:
    resolved = require_private_real_directory(path, label)
    detail = path.lstat()
    return resolved, {
        "path": str(resolved),
        "mode": format(stat.S_IMODE(detail.st_mode), "04o"),
        "uid": detail.st_uid,
        "gid": detail.st_gid,
        "device": detail.st_dev,
        "inode": detail.st_ino,
    }


def read_local_evidence(path: Path, base: Path, max_bytes: int = 1024 * 1024) -> tuple[bytes, dict[str, Any]]:
    """Read and describe a bounded regular file without following its final symlink."""
    try:
        relative = path.relative_to(base).as_posix()
    except ValueError as exc:
        raise BenchmarkError(f"local evidence escaped its state directory: {path}") from exc
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise BenchmarkError(f"cannot open local evidence {relative}: {exc}") from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise BenchmarkError(f"local evidence {relative} is not a regular file")
        if stat.S_IMODE(before.st_mode) & 0o077:
            raise BenchmarkError(f"local evidence {relative} is not private")
        if before.st_size < 1 or before.st_size > max_bytes:
            raise BenchmarkError(f"local evidence {relative} has an invalid size")
        chunks: list[bytes] = []
        length = 0
        while True:
            chunk = os.read(fd, min(65536, max_bytes + 1 - length))
            if not chunk:
                break
            chunks.append(chunk)
            length += len(chunk)
            if length > max_bytes:
                raise BenchmarkError(f"local evidence {relative} exceeded its size bound")
        after = os.fstat(fd)
    finally:
        os.close(fd)
    stable_fields = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid", "st_size", "st_mtime_ns")
    if any(getattr(before, field) != getattr(after, field) for field in stable_fields):
        raise BenchmarkError(f"local evidence {relative} changed while it was read")
    data = b"".join(chunks)
    if len(data) != before.st_size:
        raise BenchmarkError(f"local evidence {relative} was read incompletely")
    record = {
        "sha256": sha256_bytes(data),
        "size": before.st_size,
        "mode": format(stat.S_IMODE(before.st_mode), "04o"),
        "uid": before.st_uid,
        "gid": before.st_gid,
        "device": before.st_dev,
        "inode": before.st_ino,
        "mtime_ns": before.st_mtime_ns,
    }
    return data, record


def validate_existing_owner_layout(address: str, state_root: Path) -> tuple[Path, Path]:
    root_input = state_root.expanduser()
    root = require_private_real_directory(root_input, "--state-root")
    directory = require_private_real_directory(root / address, "existing owner TV state directory")
    tls_directory = require_private_real_directory(directory / "tls", "existing owner TLS directory")
    for name in ("baseline.json", "install-state.json"):
        if path_lexists(directory / name):
            raise BenchmarkError(
                "--existing-owner-state requires baseline.json and install-state.json to both be absent"
            )
    tls_data: dict[str, bytes] = {}
    for name in TLS_FILES:
        data, _ = read_local_evidence(tls_directory / name, directory)
        tls_data[name] = data
    try:
        pin = tls_data["server-pin.sha256"].decode("ascii").strip()
    except UnicodeError as exc:
        raise BenchmarkError("existing owner server certificate pin is not ASCII") from exc
    if re.fullmatch(r"[0-9a-fA-F]{64}", pin) is None:
        raise BenchmarkError("existing owner server certificate pin is malformed")

    migration = directory / "surface-migration-v1"
    local_manifest = directory / OWNER_SURFACE_MANIFEST
    local_stage = directory / OWNER_HOME_STAGE
    if path_lexists(local_manifest) or path_lexists(local_stage):
        require_private_real_directory(migration, "existing owner migration directory")
    if path_lexists(local_manifest):
        require_private_real_directory(migration / "home", "existing owner migration Home directory")
        read_local_evidence(local_manifest, directory)
    if path_lexists(local_stage):
        read_local_evidence(local_stage, directory)
    return root, directory


def validate_existing_owner_identity(identity: dict[str, Any], manifest: dict[str, Any]) -> None:
    for key in ("model", "firmware", "operating_system"):
        value = identity.get(key)
        limit = 64 if key == "model" else 128
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > limit
            or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
        ):
            raise BenchmarkError(f"TV identity is missing or has an invalid {key}")
    reference = manifest["tested_reference"]
    for key in ("model", "firmware"):
        if identity[key] != reference[key]:
            raise BenchmarkError(
                f"existing owner state is only valid for tested {key} {reference[key]!r}; "
                f"live identity reported {identity[key]!r}"
            )


def require_power_on(identity: dict[str, Any]) -> None:
    if identity.get("power_state") != "on":
        raise BenchmarkError(
            "TV API PowerState must be 'on' for a controlled Home benchmark; "
            f"reported {identity.get('power_state')!r}"
        )


def validate_local_surface_manifest(data: bytes, remote_profile: dict[str, Any]) -> dict[str, Any]:
    try:
        local_profile = home._parse_manifest(data)
        local_canonical = home._manifest_bytes(local_profile)
        remote_canonical = home._manifest_bytes(remote_profile)
    except home.HomeError as exc:
        raise BenchmarkError(f"local migration surface manifest is invalid: {exc}") from exc
    if data != local_canonical:
        raise BenchmarkError("local migration surface manifest is not in validated canonical form")
    if local_profile != remote_profile or local_canonical != remote_canonical:
        raise BenchmarkError("local migration surface manifest does not match the managed remote profile")
    return local_profile


def decimal_text(value: Decimal) -> str:
    return format(value, "f")


def milliseconds(later: Decimal, earlier: Decimal) -> float:
    return float((later - earlier) * Decimal(1000))


def percentile_nearest_rank(values: Iterable[float], percentile: float) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    rank = max(1, math.ceil(percentile * len(ordered)))
    return ordered[rank - 1]


def distribution(values: Iterable[float]) -> dict[str, Any]:
    materialized = list(values)
    if not materialized:
        return {"count": 0, "median": None, "p95_nearest_rank": None, "min": None, "max": None}
    return {
        "count": len(materialized),
        "median": statistics.median(materialized),
        "p95_nearest_rank": percentile_nearest_rank(materialized, 0.95),
        "min": min(materialized),
        "max": max(materialized),
    }


def release_gate_report(
    enabled: bool,
    benchmark_status: str,
    options: Any,
    aggregate: dict[str, dict[str, dict[str, Any]]],
    phases: list[dict[str, Any]],
    block_differences: list[dict[str, Any]],
    adjacent_phase_pair_differences: list[dict[str, Any]],
    managed_candidate: dict[str, Any],
    restoration: dict[str, Any],
    errors: list[dict[str, str]],
) -> dict[str, Any]:
    """Evaluate the opt-in publication gate without changing benchmark status."""
    requirements = {
        "trial_mode": "cold_renderer_restart",
        "protocol": "mirrored",
        "minimum_complete_blocks": RELEASE_GATE_MINIMUM_BLOCKS,
        "minimum_trials_per_phase": RELEASE_GATE_MINIMUM_TRIALS_PER_PHASE,
        "minimum_measured_samples_per_condition": (
            RELEASE_GATE_MINIMUM_BLOCKS
            * 2
            * RELEASE_GATE_MINIMUM_TRIALS_PER_PHASE
        ),
        "primary_metric": RELEASE_GATE_PRIMARY_METRIC,
        "wall_clock_metrics_are_diagnostic_only": True,
        "aggregate_comparisons": ["median", "p95_nearest_rank"],
        "effect_rule": "every primary stock_minus_managed effect must be greater than zero",
        "exact_candidate_expectations_required": True,
        "restoration_verified_required": True,
        "zero_errors_required": True,
    }
    if not enabled:
        return {
            "enabled": False,
            "status": "not_requested",
            "passed": None,
            "requirements": requirements,
        }

    blocks = int(getattr(options, "blocks", 0))
    trials = int(getattr(options, "trials", 0))
    protocol = getattr(options, "protocol", None)
    cold_home = bool(getattr(options, "cold_home", False))
    if protocol in PROTOCOLS:
        expected_phase_rows = [
            (block, position, condition, trials)
            for block in range(blocks)
            for position, condition in enumerate(
                condition_order_for_block(block, protocol)
            )
        ]
    else:
        expected_phase_rows = []
    observed_phase_rows = sorted(
        (
            phase.get("block"),
            phase.get("position"),
            phase.get("condition"),
            len(phase.get("trials", [])),
        )
        for phase in phases
    )
    expected_samples_per_condition = blocks * 2 * trials
    expected_blocks = list(range(blocks))
    observed_complete_blocks = [item.get("block") for item in block_differences]
    expected_pairs = {
        (block, first_position, first_position + 1)
        for block in range(blocks)
        for first_position in (0, 2)
    }
    observed_pairs = {
        (item.get("block"), *item.get("positions", [None, None]))
        for item in adjacent_phase_pair_differences
    }
    effect_key = f"{RELEASE_GATE_PRIMARY_METRIC}_stock_minus_managed"

    stock_primary = aggregate.get("stock", {}).get(RELEASE_GATE_PRIMARY_METRIC, {})
    managed_primary = aggregate.get("managed", {}).get(RELEASE_GATE_PRIMARY_METRIC, {})
    stock_median = stock_primary.get("median")
    managed_median = managed_primary.get("median")
    stock_p95 = stock_primary.get("p95_nearest_rank")
    managed_p95 = managed_primary.get("p95_nearest_rank")

    def less_than(left: Any, right: Any) -> bool:
        return (
            isinstance(left, (int, float))
            and not isinstance(left, bool)
            and isinstance(right, (int, float))
            and not isinstance(right, bool)
            and math.isfinite(left)
            and math.isfinite(right)
            and left < right
        )

    def positive_effects(items: list[dict[str, Any]], expected_count: int) -> bool:
        values = [item.get(effect_key) for item in items]
        return len(values) == expected_count and all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value > 0
            for value in values
        )

    expectations = managed_candidate.get("expectations", {})
    checks = {
        "benchmark_complete": benchmark_status == "complete",
        "cold_mirrored_configuration": cold_home and protocol == "mirrored",
        "minimum_block_count": blocks >= RELEASE_GATE_MINIMUM_BLOCKS,
        "minimum_trials_per_phase": trials >= RELEASE_GATE_MINIMUM_TRIALS_PER_PHASE,
        "exact_managed_dll_expectation_provided": bool(
            expectations.get("primary_dll_sha256")
        ),
        "exact_starting_theme_expectation_provided": bool(
            expectations.get("starting_theme")
        ),
        "candidate_expectations_passed": managed_candidate.get(
            "expectations_passed"
        ) is True,
        "zero_errors": not errors,
        "restoration_verified": restoration.get("verified") is True,
        "all_requested_phases_complete": observed_phase_rows == expected_phase_rows,
        "stock_primary_sample_count_complete": stock_primary.get("count")
        == expected_samples_per_condition,
        "managed_primary_sample_count_complete": managed_primary.get("count")
        == expected_samples_per_condition,
        "all_requested_blocks_complete": observed_complete_blocks == expected_blocks,
        "all_adjacent_pairs_complete": observed_pairs == expected_pairs
        and len(adjacent_phase_pair_differences) == len(expected_pairs),
        "managed_primary_median_below_stock": less_than(managed_median, stock_median),
        "managed_primary_p95_below_stock": less_than(managed_p95, stock_p95),
        "all_complete_block_primary_effects_positive": positive_effects(
            block_differences, blocks
        ),
        "all_adjacent_pair_primary_effects_positive": positive_effects(
            adjacent_phase_pair_differences, blocks * 2
        ),
    }
    failed_checks = [name for name, passed in checks.items() if not passed]
    return {
        "enabled": True,
        "status": "passing" if not failed_checks else "non_passing",
        "passed": not failed_checks,
        "requirements": requirements,
        "expected": {
            "phases": len(expected_phase_rows),
            "complete_blocks": blocks,
            "adjacent_pairs": blocks * 2,
            "measured_samples_per_condition": expected_samples_per_condition,
        },
        "observed": {
            "completed_phases": len(phases),
            "complete_blocks": len(block_differences),
            "adjacent_pairs": len(adjacent_phase_pair_differences),
            "stock_primary_count": stock_primary.get("count", 0),
            "managed_primary_count": managed_primary.get("count", 0),
            "stock_primary_median_ms": stock_median,
            "managed_primary_median_ms": managed_median,
            "stock_primary_p95_nearest_rank_ms": stock_p95,
            "managed_primary_p95_nearest_rank_ms": managed_p95,
            "complete_block_primary_effects_ms": [
                item.get(effect_key) for item in block_differences
            ],
            "adjacent_pair_primary_effects_ms": [
                item.get(effect_key) for item in adjacent_phase_pair_differences
            ],
        },
        "checks": checks,
        "failed_checks": failed_checks,
    }


class RawJournal:
    """Append one fsynced JSON object at a time to private evidence."""

    def __init__(self, path: Path, run_id: str):
        self.path = path
        self.run_id = run_id
        self.sequence = 0
        self._fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    def append(self, kind: str, **payload: Any) -> dict[str, Any]:
        event = {
            "schema": SCHEMA,
            "run_id": self.run_id,
            "sequence": self.sequence,
            "recorded_at_utc": utc_now(),
            "kind": kind,
            **payload,
        }
        encoded = (
            json.dumps(
                event,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")
        view = memoryview(encoded)
        while view:
            written = os.write(self._fd, view)
            if written <= 0:
                raise OSError("short write while appending benchmark evidence")
            view = view[written:]
        os.fsync(self._fd)
        self.sequence += 1
        return event

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1


class PacedTransport:
    """Enforce a minimum gap between TLS commands without retrying them."""

    def __init__(
        self,
        transport: TlsRootTransport,
        minimum_gap_s: float = MINIMUM_TLS_COMMAND_GAP_S,
        clock: Any = time.monotonic,
        sleeper: Any = time.sleep,
    ):
        if not math.isfinite(minimum_gap_s) or minimum_gap_s < 0:
            raise BenchmarkError("TLS command pacing gap is invalid")
        self._transport = transport
        self._minimum_gap_s = minimum_gap_s
        self._clock = clock
        self._sleeper = sleeper
        self._last_completion: float | None = None

    def run(self, command: str) -> str:
        if self._last_completion is not None:
            elapsed = self._clock() - self._last_completion
            remaining = self._minimum_gap_s - elapsed
            if remaining > 0:
                self._sleeper(remaining)
        try:
            return self._transport.run(command)
        finally:
            self._last_completion = self._clock()


class ReadOnlyRetryTransport:
    """Retry only the individual read command passed to ``run``.

    This proxy is intentionally limited to helpers and attestations that are
    known to be read-only.  It never wraps a mutation, timing, input, snapshot,
    or tracing operation.
    """

    def __init__(self, transport: PacedTransport, journal: RawJournal, context: str):
        self._transport = transport
        self._journal = journal
        self._context = context
        self._command_ordinal = 0

    def run(self, command: str) -> str:
        self._command_ordinal += 1
        command_ordinal = self._command_ordinal
        command_sha256 = sha256_bytes(command.encode("utf-8"))
        for attempt in range(1, READ_ONLY_MAX_ATTEMPTS + 1):
            try:
                return self._transport.run(command)
            except AMBIGUOUS_ERRORS as exc:
                if attempt == READ_ONLY_MAX_ATTEMPTS:
                    raise
                delay = READ_ONLY_RETRY_DELAYS_S[attempt - 1]
                self._journal.append(
                    "read_only_retry",
                    context=self._context,
                    retry_scope="individual_transport_run",
                    command_ordinal=command_ordinal,
                    command_sha256=command_sha256,
                    failed_attempt=attempt,
                    next_attempt=attempt + 1,
                    maximum_attempts=READ_ONLY_MAX_ATTEMPTS,
                    listener_restart_delay_seconds=delay,
                    error=f"{type(exc).__name__}: {exc}",
                )
                time.sleep(delay)
        raise AssertionError("unreachable read-only transport retry loop")


def parse_sections(raw: str) -> tuple[dict[str, str], dict[str, str]]:
    metadata: dict[str, str] = {}
    sections: dict[str, str] = {}
    active: str | None = None
    lines: list[str] = []
    for line in raw.splitlines():
        begin = SECTION_BEGIN.fullmatch(line)
        end = SECTION_END.fullmatch(line)
        if begin:
            if active is not None or begin.group(1) in sections:
                raise BenchmarkError("snapshot contained overlapping or duplicate sections")
            active = begin.group(1)
            lines = []
        elif end:
            if active != end.group(1):
                raise BenchmarkError("snapshot section terminator did not match")
            sections[active] = "\n".join(lines) + ("\n" if lines else "")
            active = None
            lines = []
        elif active is not None:
            lines.append(line)
        elif "=" in line:
            key, value = line.split("=", 1)
            if key in metadata:
                raise BenchmarkError(f"snapshot repeated metadata field {key}")
            metadata[key] = value
        elif line.strip():
            raise BenchmarkError("snapshot contained an unframed line")
    if active is not None:
        raise BenchmarkError("snapshot ended inside a section")
    return metadata, sections


def parse_process_stat(raw: str) -> dict[str, Any]:
    line = raw.strip()
    opening = line.find("(")
    closing = line.rfind(")")
    if opening <= 0 or closing <= opening or closing + 2 > len(line):
        raise BenchmarkError("malformed /proc/PID/stat record")
    try:
        pid = int(line[:opening].strip())
        fields = line[closing + 2 :].split()
        if len(fields) < 20:
            raise ValueError
        return {
            "pid": pid,
            "comm": line[opening + 1 : closing],
            "state": fields[0],
            "utime_ticks": int(fields[11]),
            "stime_ticks": int(fields[12]),
            "start_ticks": int(fields[19]),
        }
    except ValueError as exc:
        raise BenchmarkError("malformed numeric field in /proc/PID/stat") from exc


def parse_process_identity(raw: str) -> dict[str, Any]:
    metadata, sections = parse_sections(raw)
    required_metadata = {
        "PROCESS_IDENTITY_SCHEMA",
        "BOOT_ID",
        "CSFS_PID",
        "HOME_MEDIA_PID",
    }
    required_sections = {
        "csfs_stat",
        "csfs_stat_after",
        "home_media_stat",
        "home_media_stat_after",
    }
    if metadata.keys() != required_metadata or sections.keys() != required_sections:
        raise BenchmarkError("process identity probe was incomplete")
    if metadata["PROCESS_IDENTITY_SCHEMA"] != str(SCHEMA):
        raise BenchmarkError("process identity probe schema was unsupported")
    try:
        uuid.UUID(metadata["BOOT_ID"])
    except ValueError as exc:
        raise BenchmarkError("process identity probe boot ID was malformed") from exc

    processes: dict[str, dict[str, int]] = {}
    for label in PROCESS_TARGETS:
        first = parse_process_stat(sections[f"{label}_stat"])
        second = parse_process_stat(sections[f"{label}_stat_after"])
        try:
            expected_pid = int(metadata[f"{label.upper()}_PID"])
        except ValueError as exc:
            raise BenchmarkError(f"{label} identity PID was malformed") from exc
        if expected_pid < 1 or first["start_ticks"] < 1 or second["start_ticks"] < 1:
            raise BenchmarkError(f"{label} identity contained a nonpositive field")
        if first["pid"] != expected_pid or second["pid"] != expected_pid:
            raise BenchmarkError(f"{label} PID changed during the identity probe")
        if first["start_ticks"] != second["start_ticks"]:
            raise BenchmarkError(f"{label} start ticks changed during the identity probe")
        processes[label] = {
            "pid": expected_pid,
            "start_ticks": first["start_ticks"],
        }
    return {"boot_id": metadata["BOOT_ID"], "processes": processes}


def parse_system_stat(raw: str) -> dict[str, Any]:
    first = raw.splitlines()[0].split() if raw.splitlines() else []
    if not first or first[0] != "cpu" or len(first) < 5:
        raise BenchmarkError("/proc/stat did not begin with an aggregate cpu row")
    try:
        counters = [int(value) for value in first[1:]]
    except ValueError as exc:
        raise BenchmarkError("/proc/stat contained a nonnumeric cpu counter") from exc
    if any(value < 0 for value in counters):
        raise BenchmarkError("/proc/stat contained a negative cpu counter")
    cpu_count = sum(1 for line in raw.splitlines() if re.match(r"^cpu[0-9]+\s", line))
    if cpu_count < 1:
        raise BenchmarkError("/proc/stat contained no per-CPU rows")
    idle = counters[3] + (counters[4] if len(counters) > 4 else 0)
    total = sum(counters[:8])
    return {"counters": counters, "total_ticks": total, "idle_ticks": idle, "cpu_count": cpu_count}


def parse_key_value_counters(raw: str, suffix: str) -> dict[str, int]:
    result: dict[str, int] = {}
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) != 3 or fields[2] != suffix:
            continue
        try:
            result[fields[0].rstrip(":")] = int(fields[1])
        except ValueError:
            continue
    return result


def parse_unitless_counters(raw: str) -> dict[str, int]:
    result: dict[str, int] = {}
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) != 2:
            continue
        try:
            result[fields[0].rstrip(":")] = int(fields[1])
        except ValueError:
            continue
    return result


def parse_snapshot(raw: str) -> dict[str, Any]:
    metadata, sections = parse_sections(raw)
    required_metadata = {"SNAPSHOT_SCHEMA", "BOOT_ID", "CAPTURED_WALL_UTC", "CSFS_PID", "HOME_MEDIA_PID"}
    required_sections = {
        "uptime",
        "stat",
        "meminfo",
        "vmstat",
        "csfs_stat",
        "csfs_status",
        "csfs_smaps_rollup",
        "csfs_stat_after",
        "home_media_stat",
        "home_media_status",
        "home_media_smaps_rollup",
        "home_media_stat_after",
    }
    if metadata.keys() < required_metadata or sections.keys() != required_sections:
        raise BenchmarkError("snapshot was incomplete")
    if metadata["SNAPSHOT_SCHEMA"] != str(SCHEMA):
        raise BenchmarkError("snapshot schema was unsupported")
    try:
        uuid.UUID(metadata["BOOT_ID"])
        uptime = Decimal(sections["uptime"].split()[0])
    except (ValueError, InvalidOperation, IndexError) as exc:
        raise BenchmarkError("snapshot boot identity or uptime was malformed") from exc

    processes: dict[str, dict[str, Any]] = {}
    for label in PROCESS_TARGETS:
        parsed = parse_process_stat(sections[f"{label}_stat"])
        parsed_after = parse_process_stat(sections[f"{label}_stat_after"])
        expected_pid = int(metadata[f"{label.upper()}_PID"])
        if parsed["pid"] != expected_pid or parsed_after["pid"] != expected_pid:
            raise BenchmarkError(f"{label} PID changed while its snapshot was collected")
        if parsed["start_ticks"] != parsed_after["start_ticks"]:
            raise BenchmarkError(f"{label} start ticks changed while its snapshot was collected")
        processes[label] = {
            **parsed,
            "status_kb": parse_key_value_counters(sections[f"{label}_status"], "kB"),
            "smaps_rollup_kb": parse_key_value_counters(sections[f"{label}_smaps_rollup"], "kB"),
        }

    return {
        "boot_id": metadata["BOOT_ID"],
        "captured_wall_utc": metadata["CAPTURED_WALL_UTC"],
        "uptime_seconds": decimal_text(uptime),
        "system_cpu": parse_system_stat(sections["stat"]),
        "meminfo_kb": parse_key_value_counters(sections["meminfo"], "kB"),
        "vmstat": parse_unitless_counters(sections["vmstat"]),
        "processes": processes,
        "sections": sections,
    }


def derive_interval(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    if before["boot_id"] != after["boot_id"]:
        raise BenchmarkError("boot ID changed during a benchmark interval")
    before_cpu = before["system_cpu"]
    after_cpu = after["system_cpu"]
    if before_cpu["cpu_count"] != after_cpu["cpu_count"]:
        raise BenchmarkError("online CPU count changed during a benchmark interval")
    total_delta = after_cpu["total_ticks"] - before_cpu["total_ticks"]
    idle_delta = after_cpu["idle_ticks"] - before_cpu["idle_ticks"]
    if total_delta <= 0 or idle_delta < 0 or idle_delta > total_delta:
        raise BenchmarkError("system CPU counters did not advance monotonically")
    uptime_delta = Decimal(after["uptime_seconds"]) - Decimal(before["uptime_seconds"])
    if uptime_delta <= 0:
        raise BenchmarkError("benchmark interval uptime did not advance")

    processes: dict[str, Any] = {}
    for label in PROCESS_TARGETS:
        old = before["processes"][label]
        new = after["processes"][label]
        if (old["pid"], old["start_ticks"]) != (new["pid"], new["start_ticks"]):
            raise BenchmarkError(f"{label} process identity changed during the measured interval")
        process_delta = (new["utime_ticks"] + new["stime_ticks"]) - (
            old["utime_ticks"] + old["stime_ticks"]
        )
        if process_delta < 0:
            raise BenchmarkError(f"{label} CPU counters moved backwards")
        machine_percent = process_delta * 100.0 / total_delta
        processes[label] = {
            "pid": old["pid"],
            "start_ticks": old["start_ticks"],
            "cpu_ticks_delta": process_delta,
            "cpu_machine_capacity_percent": machine_percent,
            "cpu_one_core_percent": machine_percent * before_cpu["cpu_count"],
            "start_status_kb": old["status_kb"],
            "end_status_kb": new["status_kb"],
            "start_smaps_rollup_kb": old["smaps_rollup_kb"],
            "end_smaps_rollup_kb": new["smaps_rollup_kb"],
        }

    vmstat_delta: dict[str, int] = {}
    for key, old in before["vmstat"].items():
        if key in after["vmstat"] and after["vmstat"][key] >= old:
            vmstat_delta[key] = after["vmstat"][key] - old
    selected_vmstat: dict[str, dict[str, float | int]] = {}
    for key in VMSTAT_INTERVAL_KEYS:
        if key not in before["vmstat"] or key not in after["vmstat"]:
            raise BenchmarkError(f"/proc/vmstat was missing required counter {key}")
        delta = after["vmstat"][key] - before["vmstat"][key]
        if delta < 0:
            raise BenchmarkError(f"/proc/vmstat counter {key} moved backwards")
        selected_vmstat[key] = {
            "delta": delta,
            "per_second": delta / float(uptime_delta),
        }

    combined_process_memory = {"Pss": 0, "Rss": 0, "Swap": 0}
    for label, process in after["processes"].items():
        for key in combined_process_memory:
            if key not in process["smaps_rollup_kb"]:
                raise BenchmarkError(f"{label} smaps_rollup was missing {key}")
            combined_process_memory[key] += process["smaps_rollup_kb"][key]
    end_meminfo = after["meminfo_kb"]
    for key in ("MemAvailable", "SwapTotal", "SwapFree"):
        if key not in end_meminfo:
            raise BenchmarkError(f"/proc/meminfo was missing {key}")
    if end_meminfo["SwapFree"] > end_meminfo["SwapTotal"]:
        raise BenchmarkError("/proc/meminfo reported SwapFree greater than SwapTotal")
    end_system_memory = {
        "MemAvailable": end_meminfo["MemAvailable"],
        "SwapUsed": end_meminfo["SwapTotal"] - end_meminfo["SwapFree"],
    }
    return {
        "boot_id": before["boot_id"],
        "uptime_delta_seconds": decimal_text(uptime_delta),
        "cpu_count": before_cpu["cpu_count"],
        "system_total_ticks_delta": total_delta,
        "system_idle_ticks_delta": idle_delta,
        "system_busy_percent": (total_delta - idle_delta) * 100.0 / total_delta,
        "processes": processes,
        "vmstat_delta": vmstat_delta,
        "selected_vmstat": selected_vmstat,
        "end_combined_process_memory_kb": combined_process_memory,
        "end_system_memory_kb": end_system_memory,
        "start_meminfo_kb": before["meminfo_kb"],
        "end_meminfo_kb": after["meminfo_kb"],
    }


def parse_home_trial(raw: str) -> dict[str, Any]:
    values: dict[str, str] = {}
    reset_polls: list[dict[str, Any]] = []
    home_polls: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if line.startswith("RESET_POLL=") or line.startswith("HOME_POLL="):
            kind, encoded = line.split("=", 1)
            parts = encoded.split("|")
            if len(parts) != 4:
                raise BenchmarkError("Home trial poll record was malformed")
            try:
                item = {
                    "index": int(parts[0]),
                    "wall_seconds": parts[1],
                    "uptime_seconds": parts[2],
                    "matched": parts[3] == "1",
                }
                Decimal(parts[1])
                Decimal(parts[2])
            except (ValueError, InvalidOperation) as exc:
                raise BenchmarkError("Home trial poll record was malformed") from exc
            (reset_polls if kind == "RESET_POLL" else home_polls).append(item)
        elif re.match(
            r"^(?:TRIAL_(?:SCHEMA|STATUS)|POLL_(?:MS|LIMIT)|SOURCE_(?:READY_(?:WALL|UPTIME)|SETTLE_SECONDS)|"
            r"HOME_(?:KEY|OPAQUE)_(?:WALL|UPTIME))=",
            line,
        ):
            key, value = line.split("=", 1)
            if key in values:
                raise BenchmarkError(f"Home trial repeated {key}")
            values[key] = value
    if values.get("TRIAL_STATUS") != "ok":
        raise BenchmarkError(f"Home trial did not reach its endpoint: {values.get('TRIAL_STATUS', 'missing status')}")
    required = {
        "TRIAL_SCHEMA",
        "POLL_MS",
        "SOURCE_SETTLE_SECONDS",
        "SOURCE_READY_WALL",
        "SOURCE_READY_UPTIME",
        "HOME_KEY_WALL",
        "HOME_KEY_UPTIME",
        "HOME_OPAQUE_WALL",
        "HOME_OPAQUE_UPTIME",
    }
    if values.keys() < required or values["TRIAL_SCHEMA"] != str(SCHEMA):
        raise BenchmarkError("Home trial output was incomplete")
    try:
        source_settle = Decimal(values["SOURCE_SETTLE_SECONDS"])
        wall_start = Decimal(values["HOME_KEY_WALL"])
        wall_end = Decimal(values["HOME_OPAQUE_WALL"])
        uptime_start = Decimal(values["HOME_KEY_UPTIME"])
        uptime_end = Decimal(values["HOME_OPAQUE_UPTIME"])
    except InvalidOperation as exc:
        raise BenchmarkError("Home trial endpoint timestamp was malformed") from exc
    if source_settle < 0:
        raise BenchmarkError("Home trial source settle was malformed")
    if wall_end < wall_start or uptime_end < uptime_start:
        raise BenchmarkError("Home trial endpoint preceded its injected key")
    if not reset_polls or not reset_polls[-1]["matched"] or not home_polls or not home_polls[-1]["matched"]:
        raise BenchmarkError("Home trial did not retain its endpoint poll evidence")
    return {
        "poll_ms": int(values["POLL_MS"]),
        "source_settle_seconds": decimal_text(source_settle),
        "source_ready_wall": values["SOURCE_READY_WALL"],
        "source_ready_uptime": values["SOURCE_READY_UPTIME"],
        "home_key_wall": values["HOME_KEY_WALL"],
        "home_key_uptime": values["HOME_KEY_UPTIME"],
        "home_opaque_wall": values["HOME_OPAQUE_WALL"],
        "home_opaque_uptime": values["HOME_OPAQUE_UPTIME"],
        "home_to_opaque_wall_ms": milliseconds(wall_end, wall_start),
        "home_to_opaque_uptime_ms": milliseconds(uptime_end, uptime_start),
        "reset_polls": reset_polls,
        "home_polls": home_polls,
    }


def parse_cold_home_trial(raw: str) -> dict[str, Any]:
    values: dict[str, str] = {}
    stop_polls: list[dict[str, Any]] = []
    opaque_polls: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if line.startswith("STOP_POLL=") or line.startswith("OPAQUE_POLL="):
            kind, encoded = line.split("=", 1)
            parts = encoded.split("|")
            if len(parts) != 4:
                raise BenchmarkError("cold Home trial poll record was malformed")
            try:
                item = {
                    "index": int(parts[0]),
                    "wall_seconds": parts[1],
                    "uptime_seconds": parts[2],
                    "matched": parts[3] == "1",
                }
                Decimal(parts[1])
                Decimal(parts[2])
            except (ValueError, InvalidOperation) as exc:
                raise BenchmarkError("cold Home trial poll record was malformed") from exc
            (stop_polls if kind == "STOP_POLL" else opaque_polls).append(item)
        elif re.match(
            r"^(?:TRIAL_(?:SCHEMA|STATUS)|BOOT_ID_(?:START|END)|POLL_(?:MS|LIMIT)|"
            r"OLD_CSFS_(?:PID|START_TICKS|UIDS)|CSFS_(?:PID|START_TICKS|UIDS)|"
            r"HOME_MEDIA_(?:PID|START_TICKS|UIDS)|"
            r"COLD_START_(?:WALL|UPTIME|RETURN_WALL|RETURN_UPTIME)|"
            r"SOLE_OPAQUE_(?:WALL|UPTIME)|"
            r"ENDPOINT_(?:CSFS|HOME_MEDIA)_(?:PSS|RSS|SWAP)_KB|"
            r"ENDPOINT_(?:MEM_AVAILABLE|SWAP_TOTAL|SWAP_FREE)_KB)=",
            line,
        ):
            key, value = line.split("=", 1)
            if key in values:
                raise BenchmarkError(f"cold Home trial repeated {key}")
            values[key] = value
    if values.get("TRIAL_STATUS") != "ok":
        raise BenchmarkError(
            "cold Home trial did not reach its endpoint: "
            + values.get("TRIAL_STATUS", "missing status")
        )
    required = {
        "TRIAL_SCHEMA",
        "BOOT_ID_START",
        "BOOT_ID_END",
        "POLL_MS",
        "OLD_CSFS_PID",
        "OLD_CSFS_START_TICKS",
        "OLD_CSFS_UIDS",
        "CSFS_PID",
        "CSFS_START_TICKS",
        "CSFS_UIDS",
        "HOME_MEDIA_PID",
        "HOME_MEDIA_START_TICKS",
        "HOME_MEDIA_UIDS",
        "COLD_START_WALL",
        "COLD_START_UPTIME",
        "COLD_START_RETURN_WALL",
        "COLD_START_RETURN_UPTIME",
        "SOLE_OPAQUE_WALL",
        "SOLE_OPAQUE_UPTIME",
        "ENDPOINT_CSFS_PSS_KB",
        "ENDPOINT_CSFS_RSS_KB",
        "ENDPOINT_CSFS_SWAP_KB",
        "ENDPOINT_HOME_MEDIA_PSS_KB",
        "ENDPOINT_HOME_MEDIA_RSS_KB",
        "ENDPOINT_HOME_MEDIA_SWAP_KB",
        "ENDPOINT_MEM_AVAILABLE_KB",
        "ENDPOINT_SWAP_TOTAL_KB",
        "ENDPOINT_SWAP_FREE_KB",
    }
    if values.keys() < required or values["TRIAL_SCHEMA"] != str(SCHEMA):
        raise BenchmarkError("cold Home trial output was incomplete")
    try:
        old_identity = (
            int(values["OLD_CSFS_PID"]),
            int(values["OLD_CSFS_START_TICKS"]),
        )
        identity = (int(values["CSFS_PID"]), int(values["CSFS_START_TICKS"]))
        home_media_identity = (
            int(values["HOME_MEDIA_PID"]),
            int(values["HOME_MEDIA_START_TICKS"]),
        )
        cold_wall_start = Decimal(values["COLD_START_WALL"])
        cold_uptime_start = Decimal(values["COLD_START_UPTIME"])
        return_wall = Decimal(values["COLD_START_RETURN_WALL"])
        return_uptime = Decimal(values["COLD_START_RETURN_UPTIME"])
        wall_end = Decimal(values["SOLE_OPAQUE_WALL"])
        uptime_end = Decimal(values["SOLE_OPAQUE_UPTIME"])
        endpoint_process_memory = {
            "csfs": {
                key: int(values[f"ENDPOINT_CSFS_{key.upper()}_KB"])
                for key in ("Pss", "Rss", "Swap")
            },
            "home_media": {
                key: int(values[f"ENDPOINT_HOME_MEDIA_{key.upper()}_KB"])
                for key in ("Pss", "Rss", "Swap")
            },
        }
        endpoint_system_memory = {
            "MemAvailable": int(values["ENDPOINT_MEM_AVAILABLE_KB"]),
            "SwapTotal": int(values["ENDPOINT_SWAP_TOTAL_KB"]),
            "SwapFree": int(values["ENDPOINT_SWAP_FREE_KB"]),
        }
    except (ValueError, InvalidOperation) as exc:
        raise BenchmarkError("cold Home trial identity or timestamp was malformed") from exc
    if min(*old_identity, *identity, *home_media_identity) <= 0 or identity == old_identity:
        raise BenchmarkError("cold Home trial did not prove a fresh CSFS identity")
    expected_uids = "5001:5001:5001:5001"
    if any(
        values[key] != expected_uids
        for key in ("OLD_CSFS_UIDS", "CSFS_UIDS", "HOME_MEDIA_UIDS")
    ):
        raise BenchmarkError("cold Home trial did not prove renderer UID 5001")
    if any(
        value < 0
        for process in endpoint_process_memory.values()
        for value in process.values()
    ) or any(value < 0 for value in endpoint_system_memory.values()):
        raise BenchmarkError("cold Home endpoint memory was malformed")
    if endpoint_system_memory["SwapFree"] > endpoint_system_memory["SwapTotal"]:
        raise BenchmarkError("cold Home endpoint SwapFree exceeded SwapTotal")
    if values["BOOT_ID_START"] != values["BOOT_ID_END"]:
        raise BenchmarkError("boot ID changed during cold Home trial")
    uptime_timestamps = (cold_uptime_start, return_uptime, uptime_end)
    if not all(value.is_finite() for value in uptime_timestamps):
        raise BenchmarkError("cold Home monotonic timestamp was malformed")
    if return_uptime < cold_uptime_start:
        raise BenchmarkError("cold Home launcher return preceded its dispatch")
    if uptime_end < return_uptime:
        raise BenchmarkError("cold Home endpoint preceded launcher return")
    if uptime_end < cold_uptime_start:
        raise BenchmarkError("cold Home endpoint preceded its CSFS start dispatch")
    wall_clock_order_valid = (
        all(
            value.is_finite()
            for value in (cold_wall_start, return_wall, wall_end)
        )
        and cold_wall_start <= return_wall <= wall_end
    )
    if not stop_polls or not stop_polls[-1]["matched"]:
        raise BenchmarkError("cold Home trial did not retain CSFS-stop evidence")
    if not opaque_polls or not opaque_polls[-1]["matched"]:
        raise BenchmarkError("cold Home trial did not retain its endpoint poll evidence")
    return {
        "boot_id_start": values["BOOT_ID_START"],
        "boot_id_end": values["BOOT_ID_END"],
        "poll_ms": int(values["POLL_MS"]),
        "old_csfs": {
            "pid": old_identity[0],
            "start_ticks": old_identity[1],
            "uids": [5001, 5001, 5001, 5001],
        },
        "csfs": {
            "pid": identity[0],
            "start_ticks": identity[1],
            "uids": [5001, 5001, 5001, 5001],
        },
        "home_media": {
            "pid": home_media_identity[0],
            "start_ticks": home_media_identity[1],
            "uids": [5001, 5001, 5001, 5001],
        },
        "cold_start_wall": values["COLD_START_WALL"],
        "cold_start_uptime": values["COLD_START_UPTIME"],
        "cold_start_return_wall": values["COLD_START_RETURN_WALL"],
        "cold_start_return_uptime": values["COLD_START_RETURN_UPTIME"],
        "sole_opaque_wall": values["SOLE_OPAQUE_WALL"],
        "sole_opaque_uptime": values["SOLE_OPAQUE_UPTIME"],
        "wall_clock_order_valid": wall_clock_order_valid,
        "cold_start_to_opaque_wall_ms": (
            milliseconds(wall_end, cold_wall_start)
            if wall_clock_order_valid
            else None
        ),
        "cold_start_to_opaque_uptime_ms": milliseconds(uptime_end, cold_uptime_start),
        "cold_start_dispatch_to_return_wall_ms": (
            milliseconds(return_wall, cold_wall_start)
            if wall_clock_order_valid
            else None
        ),
        "cold_start_dispatch_to_return_uptime_ms": milliseconds(
            return_uptime, cold_uptime_start
        ),
        "endpoint_process_memory_kb": endpoint_process_memory,
        "endpoint_combined_process_memory_kb": {
            key: sum(process[key] for process in endpoint_process_memory.values())
            for key in ("Pss", "Rss", "Swap")
        },
        "endpoint_system_memory_kb": {
            "MemAvailable": endpoint_system_memory["MemAvailable"],
            "SwapUsed": (
                endpoint_system_memory["SwapTotal"]
                - endpoint_system_memory["SwapFree"]
            ),
            "SwapTotal": endpoint_system_memory["SwapTotal"],
            "SwapFree": endpoint_system_memory["SwapFree"],
        },
        "stop_polls": stop_polls,
        "opaque_polls": opaque_polls,
    }


def trace_line(line: str) -> tuple[Decimal, str] | None:
    match = TRACE_TIMESTAMP.search(line)
    if not match:
        return None
    try:
        return Decimal(match.group("timestamp")), match.group("payload")
    except InvalidOperation:
        return None


def parse_direction_trace(raw: str, direction: str) -> dict[str, Any]:
    marker = f"FRAME_{direction.upper()}_BEGIN"
    end_marker = f"FRAME_{direction.upper()}_END"
    events: dict[str, Decimal] = {}
    hwc_commits: list[Decimal] = []
    for line in raw.splitlines():
        parsed = trace_line(line)
        if parsed is None:
            continue
        timestamp, payload = parsed
        if marker in payload and "begin" not in events:
            events["begin"] = timestamp
        if end_marker in payload and "end" not in events:
            events["end"] = timestamp
        if (
            "sung.tv.csfs" in line
            and f"INPUT:PROFILER: key down: name: {direction}" in payload
            and "client_key_down" not in events
        ):
            events["client_key_down"] = timestamp
        if (
            "sung.tv.csfs" in line
            and f"INPUT:PROFILER: key up: name: {direction}" in payload
            and "client_key_up" not in events
        ):
            events["client_key_up"] = timestamp
        if f"INPUT:SERVER:wl_keyboard_send_key:PRESS:{direction}" in payload and "server_press" not in events:
            events["server_press"] = timestamp
        if f"INPUT:SERVER:wl_keyboard_send_key:RELEASE:{direction}" in payload and "server_release" not in events:
            events["server_release"] = timestamp
        if re.search(r"(?:^|[\s:])DS:e_hwc_windows_commit(?:\s|$)", payload):
            hwc_commits.append(timestamp)
    required = {"begin", "client_key_down", "client_key_up", "end"}
    if events.keys() < required:
        raise BenchmarkError(f"direction trace was missing: {sorted(required - events.keys())}")
    first_commit = next((value for value in hwc_commits if value >= events["client_key_up"]), None)
    if first_commit is None:
        raise BenchmarkError("direction trace had no exact HWC commit after the CSFS key-up")
    if not (events["begin"] <= events["client_key_down"] <= events["client_key_up"] <= first_commit <= events["end"]):
        raise BenchmarkError("direction trace events were not in causal order")
    result: dict[str, Any] = {
        "direction": direction,
        "timestamps_seconds": {key: decimal_text(value) for key, value in events.items()},
        "first_hwc_commit_after_client_key_up": decimal_text(first_commit),
        "marker_to_client_key_down_ms": milliseconds(events["client_key_down"], events["begin"]),
        "client_key_up_to_first_hwc_commit_ms": milliseconds(first_commit, events["client_key_up"]),
        "marker_to_first_post_key_up_hwc_commit_ms": milliseconds(first_commit, events["begin"]),
    }
    if "server_release" in events:
        result["server_release_to_first_hwc_commit_ms"] = milliseconds(first_commit, events["server_release"])
    if "server_press" in events:
        result["server_press_to_first_hwc_commit_ms"] = milliseconds(first_commit, events["server_press"])
    return result


def process_identity_command() -> str:
    return f'''#!/bin/sh
set -eu
csfs_target={shlex.quote(PROCESS_TARGETS["csfs"])}
home_media_target={shlex.quote(PROCESS_TARGETS["home_media"])}
exact_pid() {{
  target=$1
  matched=
  count=0
  for cmdline in /proc/[0-9]*/cmdline; do
    test -r "$cmdline" || continue
    if grep -Fzx "$target" "$cmdline" >/dev/null 2>&1; then
      pid=${{cmdline#/proc/}}; pid=${{pid%/cmdline}}
      case "$pid" in ''|*[!0-9]*) return 1 ;; esac
      matched=$pid
      count=$((count + 1))
    fi
  done
  test "$count" = 1
  printf '%s\n' "$matched"
}}
emit_stat() {{
  name=$1; pid=$2
  path=/proc/$pid/stat
  test -r "$path"
  printf '@@BEGIN %s\n' "$name"
  cat "$path"
  printf '@@END %s\n' "$name"
}}
printf 'x\\0' | grep -Fzx x >/dev/null
boot_before=$(cat /proc/sys/kernel/random/boot_id)
csfs_pid=$(exact_pid "$csfs_target")
home_media_pid=$(exact_pid "$home_media_target")
printf 'PROCESS_IDENTITY_SCHEMA={SCHEMA}\nBOOT_ID=%s\nCSFS_PID=%s\nHOME_MEDIA_PID=%s\n' \
  "$boot_before" "$csfs_pid" "$home_media_pid"
emit_stat csfs_stat "$csfs_pid"
emit_stat home_media_stat "$home_media_pid"
test "$(exact_pid "$csfs_target")" = "$csfs_pid"
test "$(exact_pid "$home_media_target")" = "$home_media_pid"
emit_stat csfs_stat_after "$csfs_pid"
emit_stat home_media_stat_after "$home_media_pid"
test "$(cat /proc/sys/kernel/random/boot_id)" = "$boot_before"
'''


def snapshot_command() -> str:
    return f'''#!/bin/sh
set -eu
csfs_target={shlex.quote(PROCESS_TARGETS["csfs"])}
home_media_target={shlex.quote(PROCESS_TARGETS["home_media"])}
exact_pid() {{
  target=$1
  matched=
  count=0
  for cmdline in /proc/[0-9]*/cmdline; do
    test -r "$cmdline" || continue
    if grep -Fzx "$target" "$cmdline" >/dev/null 2>&1; then
      pid=${{cmdline#/proc/}}; pid=${{pid%/cmdline}}
      case "$pid" in ''|*[!0-9]*) return 1 ;; esac
      matched=$pid
      count=$((count + 1))
    fi
  done
  test "$count" = 1
  printf '%s\n' "$matched"
}}
emit() {{
  name=$1; path=$2
  test -r "$path"
  printf '@@BEGIN %s\n' "$name"
  cat "$path"
  printf '@@END %s\n' "$name"
}}
printf 'x\\0' | grep -Fzx x >/dev/null
csfs_pid=$(exact_pid "$csfs_target")
home_media_pid=$(exact_pid "$home_media_target")
printf 'SNAPSHOT_SCHEMA={SCHEMA}\n'
printf 'BOOT_ID=%s\n' "$(cat /proc/sys/kernel/random/boot_id)"
printf 'CAPTURED_WALL_UTC=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)"
printf 'CSFS_PID=%s\n' "$csfs_pid"
printf 'HOME_MEDIA_PID=%s\n' "$home_media_pid"
emit uptime /proc/uptime
emit stat /proc/stat
emit meminfo /proc/meminfo
emit vmstat /proc/vmstat
emit csfs_stat "/proc/$csfs_pid/stat"
emit csfs_status "/proc/$csfs_pid/status"
emit csfs_smaps_rollup "/proc/$csfs_pid/smaps_rollup"
emit home_media_stat "/proc/$home_media_pid/stat"
emit home_media_status "/proc/$home_media_pid/status"
emit home_media_smaps_rollup "/proc/$home_media_pid/smaps_rollup"
test "$(exact_pid "$csfs_target")" = "$csfs_pid"
test "$(exact_pid "$home_media_target")" = "$home_media_pid"
emit csfs_stat_after "/proc/$csfs_pid/stat"
emit home_media_stat_after "/proc/$home_media_pid/stat"
'''


def boot_probe_command() -> str:
    return '''set -eu
boot_id=$(cat /proc/sys/kernel/random/boot_id)
uptime=$(cut -d' ' -f1 /proc/uptime)
case "$boot_id" in ????????-????-????-????-????????????) ;; *) exit 78 ;; esac
case "$uptime" in ''|*[!0-9.]*) exit 78 ;; esac
printf 'BOOT_ID=%s\nUPTIME=%s\nUID=%s\nARCH=%s\nWALL_UTC=%s\n' \
  "$boot_id" "$uptime" "$(id -u)" "$(uname -m)" "$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)"
'''


def parse_simple_fields(raw: str, required: set[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in raw.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key in result:
            raise BenchmarkError(f"remote output repeated {key}")
        result[key] = value
    if result.keys() < required:
        raise BenchmarkError(f"remote output was missing {sorted(required - result.keys())}")
    return result


def opaque_exact_shell(function_name: str = "opaque_exact") -> str:
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", function_name) is None:
        raise BenchmarkError("invalid shell function name")
    return f'''{function_name}() {{
  wanted=$1
  top=$(enlightenment_info -topvwins 2>/dev/null) || return 2
  printf '%s\n' "$top" | awk -v wanted="$wanted" '
    /Top level windows/ {{
      blocks++
      if (blocks == 1) {{ in_block=1; next }}
      if (in_block) exit
    }}
    !in_block {{ next }}
    opaque_start == 0 {{
      opaque_start=index($0, "Opaq")
      next
    }}
    NF == 0 {{ next }}
    $0 ~ /^[[:space:]]*[-=]+[[:space:]]*$/ {{ next }}
    $1 !~ /^[0-9]+$/ {{ next }}
    {{
      opaque_value=substr($0, opaque_start, 4)
      gsub(/[[:space:]]/, "", opaque_value)
      if (opaque_value != "-1" && opaque_value != "1") {{ invalid=1; next }}
      saw_row=1
      path_match=0
      for (field=1; field<=NF; field++) if ($field == wanted) path_match=1
      if (opaque_value == "1") {{
        opaque++
        if (path_match) target++
      }}
    }}
    END {{
      if (blocks < 1 || opaque_start < 1 || !saw_row || invalid) exit 2
      exit !(target == 1 && opaque == 1)
    }}'
}}
'''


def home_trial_command(poll_ms: int, timeout_s: Decimal, source_settle_s: Decimal) -> str:
    poll_seconds = Decimal(poll_ms) / Decimal(1000)
    poll_limit = math.ceil(timeout_s / poll_seconds)
    return f'''#!/bin/sh
set -u
poll_seconds={shlex.quote(decimal_text(poll_seconds))}
poll_ms={poll_ms}
poll_limit={poll_limit}
source_settle={shlex.quote(decimal_text(source_settle_s))}
opaque_exact() {{
  wanted=$1
  top=$(enlightenment_info -topvwins 2>/dev/null) || return 2
  printf '%s\n' "$top" | awk -v wanted="$wanted" '
    NF > 9 && $1 ~ /^[0-9]+$/ && $10 == "O" {{
      if (index($0, wanted) > 0) target++; else other++
    }}
    END {{ exit !(target == 1 && other == 0) }}'
}}
wall_now() {{ date +%s.%N; }}
uptime_now() {{ cut -d' ' -f1 /proc/uptime; }}
status() {{ printf 'TRIAL_STATUS=%s\n' "$1"; exit 0; }}
command -v enlightenment_info >/dev/null || status missing_enlightenment_info
test -x /usr/bin/enlightenment_input_key || status missing_input_injector
command -v app_launcher >/dev/null || status missing_app_launcher
printf 'TRIAL_SCHEMA={SCHEMA}\nPOLL_MS=%s\nPOLL_LIMIT=%s\nSOURCE_SETTLE_SECONDS=%s\n' \
  "$poll_ms" "$poll_limit" "$source_settle"
app_launcher -s {shlex.quote(SOURCE_APP_ID)} -u 5001 >/dev/null 2>&1 || status source_launch_failed
i=0
source_ready=0
while test "$i" -le "$poll_limit"; do
  wall=$(wall_now) || status clock_failed
  uptime=$(uptime_now) || status uptime_failed
  if opaque_exact {shlex.quote(SOURCE_WINDOW_TOKEN)}; then
    printf 'RESET_POLL=%s|%s|%s|1\n' "$i" "$wall" "$uptime"
    printf 'SOURCE_READY_WALL=%s\nSOURCE_READY_UPTIME=%s\n' "$wall" "$uptime"
    source_ready=1
    break
  else
    rc=$?
    test "$rc" = 1 || status top_window_query_failed
    printf 'RESET_POLL=%s|%s|%s|0\n' "$i" "$wall" "$uptime"
  fi
  i=$((i + 1))
  sleep "$poll_seconds" || status poll_sleep_failed
done
test "$source_ready" = 1 || status source_opaque_timeout
opaque_exact {shlex.quote(SOURCE_WINDOW_TOKEN)} || status source_not_exclusively_opaque_before_home
printf '@@SOURCE_TOP_WINDOWS_BEGIN\n'
enlightenment_info -topvwins 2>/dev/null || status top_window_query_failed
printf '@@SOURCE_TOP_WINDOWS_END\n'
sleep "$source_settle" || status source_settle_failed
opaque_exact {shlex.quote(SOURCE_WINDOW_TOKEN)} || status source_lost_before_home_injection
key_uptime=$(uptime_now) || status uptime_failed
key_wall=$(wall_now) || status clock_failed
/usr/bin/enlightenment_input_key XF86Home >/dev/null 2>&1 || status home_injection_failed
printf 'HOME_KEY_WALL=%s\nHOME_KEY_UPTIME=%s\n' "$key_wall" "$key_uptime"
i=0
home_ready=0
while test "$i" -le "$poll_limit"; do
  if opaque_exact {shlex.quote(HOME_WINDOW_TOKEN)}; then
    wall=$(wall_now) || status clock_failed
    uptime=$(uptime_now) || status uptime_failed
    printf 'HOME_POLL=%s|%s|%s|1\n' "$i" "$wall" "$uptime"
    printf 'HOME_OPAQUE_WALL=%s\nHOME_OPAQUE_UPTIME=%s\n' "$wall" "$uptime"
    home_ready=1
    break
  else
    rc=$?
    test "$rc" = 1 || status top_window_query_failed
    wall=$(wall_now) || status clock_failed
    uptime=$(uptime_now) || status uptime_failed
    printf 'HOME_POLL=%s|%s|%s|0\n' "$i" "$wall" "$uptime"
  fi
  i=$((i + 1))
  sleep "$poll_seconds" || status poll_sleep_failed
done
test "$home_ready" = 1 || status home_opaque_timeout
opaque_exact {shlex.quote(HOME_WINDOW_TOKEN)} || status home_not_exclusively_opaque_after_transition
printf '@@HOME_TOP_WINDOWS_BEGIN\n'
enlightenment_info -topvwins 2>/dev/null || status top_window_query_failed
printf '@@HOME_TOP_WINDOWS_END\n'
status ok
'''


def cold_home_trial_command(poll_ms: int, timeout_s: Decimal) -> str:
    poll_seconds = Decimal(poll_ms) / Decimal(1000)
    poll_limit = math.ceil(timeout_s / poll_seconds)
    csfs_target = shlex.quote(PROCESS_TARGETS["csfs"])
    return f'''#!/bin/sh
set -u
poll_seconds={shlex.quote(decimal_text(poll_seconds))}
poll_ms={poll_ms}
poll_limit={poll_limit}
csfs_target={csfs_target}
home_media_target={shlex.quote(PROCESS_TARGETS["home_media"])}
wall_now() {{ date +%s.%N; }}
uptime_now() {{ cut -d' ' -f1 /proc/uptime; }}
status() {{
  printf 'BOOT_ID_END=%s\nTRIAL_STATUS=%s\n' \
    "$(cat /proc/sys/kernel/random/boot_id 2>/dev/null || printf unavailable)" "$1"
  exit 0
}}
matching_pids() {{
  target=$1
  attempt=1
  while :; do
    if matched=$(grep -lFzx "$target" /proc/[0-9]*/cmdline 2>/dev/null); then
      break
    else
      grep_rc=$?
      test "$grep_rc" = 1 && return 0
      test "$attempt" -ge 5 && return 2
      attempt=$((attempt + 1))
      sleep 0.01
    fi
  done
  for cmdline in $matched; do
    case "$cmdline" in /proc/*/cmdline) ;; *) return 2 ;; esac
    pid=${{cmdline#/proc/}}; pid=${{pid%/cmdline}}
    case "$pid" in ''|*[!0-9]*) return 2 ;; esac
    printf '%s\n' "$pid"
  done
}}
exact_pid() {{
  pids=$(matching_pids "$1") || return 2
  set -- $pids
  test "$#" = 1 || return 1
  printf '%s\n' "$1"
}}
target_absent() {{
  pids=$(matching_pids "$1") || return 2
  test -z "$pids"
}}
start_ticks() {{
  pid=$1
  test -r "/proc/$pid/stat" || return 1
  sed 's/^[0-9][0-9]* (.*) //' "/proc/$pid/stat" | awk '
    NF >= 20 && $20 ~ /^[0-9]+$/ {{ print $20; found=1 }}
    END {{ exit !found }}'
}}
process_uids() {{
  pid=$1
  test -r "/proc/$pid/status" || return 1
  awk '$1 == "Uid:" && NF == 5 {{
    for (field=2; field<=5; field++) if ($field !~ /^[0-9]+$/) exit 1
    printf "%s:%s:%s:%s\\n", $2, $3, $4, $5
    found=1
  }} END {{ exit !found }}' "/proc/$pid/status"
}}
stable_target_identity() {{
  target=$1
  first_pid=$(exact_pid "$target") || return 1
  first_start=$(start_ticks "$first_pid") || return 1
  first_uids=$(process_uids "$first_pid") || return 1
  test "$first_uids" = "5001:5001:5001:5001" || return 1
  second_pid=$(exact_pid "$target") || return 1
  second_start=$(start_ticks "$second_pid") || return 1
  second_uids=$(process_uids "$second_pid") || return 1
  test "$first_pid:$first_start:$first_uids" = "$second_pid:$second_start:$second_uids" || return 1
  printf '%s|%s|%s\n' "$first_pid" "$first_start" "$first_uids"
}}
stable_identity() {{ stable_target_identity "$csfs_target"; }}
memory_kb() {{
  pid=$1
  test -r "/proc/$pid/smaps_rollup" || return 1
  awk '
    $1 == "Pss:" && $3 == "kB" {{ pss=$2; pss_count++ }}
    $1 == "Rss:" && $3 == "kB" {{ rss=$2; rss_count++ }}
    $1 == "Swap:" && $3 == "kB" {{ swap=$2; swap_count++ }}
    END {{
      if (pss_count != 1 || rss_count != 1 || swap_count != 1 ||
          pss !~ /^[0-9]+$/ || rss !~ /^[0-9]+$/ || swap !~ /^[0-9]+$/) exit 1
      printf "%s|%s|%s\\n", pss, rss, swap
    }}' "/proc/$pid/smaps_rollup"
}}
system_memory_kb() {{
  awk '
    $1 == "MemAvailable:" && $3 == "kB" {{ available=$2; available_count++ }}
    $1 == "SwapTotal:" && $3 == "kB" {{ total=$2; total_count++ }}
    $1 == "SwapFree:" && $3 == "kB" {{ free=$2; free_count++ }}
    END {{
      if (available_count != 1 || total_count != 1 || free_count != 1 ||
          available !~ /^[0-9]+$/ || total !~ /^[0-9]+$/ || free !~ /^[0-9]+$/ || free > total) exit 1
      printf "%s|%s|%s\\n", available, total, free
    }}' /proc/meminfo
}}
{opaque_exact_shell()}
command -v app_launcher >/dev/null || status missing_app_launcher
command -v enlightenment_info >/dev/null || status missing_enlightenment_info
printf 'TRIAL_SCHEMA={SCHEMA}\nBOOT_ID_START=%s\nPOLL_MS=%s\nPOLL_LIMIT=%s\n' \
  "$(cat /proc/sys/kernel/random/boot_id)" "$poll_ms" "$poll_limit"
old_identity=$(stable_identity) || status initial_csfs_not_unique_or_stable
old_pid=${{old_identity%%|*}}
old_rest=${{old_identity#*|}}
old_start=${{old_rest%%|*}}
old_uids=${{old_rest#*|}}
printf 'OLD_CSFS_PID=%s\nOLD_CSFS_START_TICKS=%s\nOLD_CSFS_UIDS=%s\n' "$old_pid" "$old_start" "$old_uids"
app_launcher -k com.samsung.tv.csfs -u 5001 >/dev/null 2>&1 || status csfs_kill_failed
i=0
stopped=0
while test "$i" -le "$poll_limit"; do
  wall=$(wall_now) || status clock_failed
  uptime=$(uptime_now) || status uptime_failed
  if target_absent "$csfs_target"; then
    printf 'STOP_POLL=%s|%s|%s|1\n' "$i" "$wall" "$uptime"
    stopped=1
    break
  else
    rc=$?
    test "$rc" = 1 || status csfs_process_query_failed
    printf 'STOP_POLL=%s|%s|%s|0\n' "$i" "$wall" "$uptime"
  fi
  i=$((i + 1))
  sleep "$poll_seconds" || status poll_sleep_failed
done
test "$stopped" = 1 || status csfs_stop_timeout
cold_start_wall=$(wall_now) || status clock_failed
cold_start_uptime=$(uptime_now) || status uptime_failed
app_launcher -s com.samsung.tv.csfs -u 5001 entry_point cold_booting ICULoadDisable ICULoadDisable __K_BG_LAUNCH enable __K_EX_FORCE_BOOST enable >/dev/null 2>&1
start_rc=$?
return_uptime=$(uptime_now) || status uptime_failed
return_wall=$(wall_now) || status clock_failed
printf 'COLD_START_WALL=%s\nCOLD_START_UPTIME=%s\nCOLD_START_RETURN_WALL=%s\nCOLD_START_RETURN_UPTIME=%s\n' \
  "$cold_start_wall" "$cold_start_uptime" "$return_wall" "$return_uptime"
test "$start_rc" = 0 || status csfs_start_failed
i=0
opaque_ready=0
while test "$i" -le "$poll_limit"; do
  if opaque_exact "$csfs_target"; then
    opaque_uptime=$(uptime_now) || status uptime_failed
    opaque_wall=$(wall_now) || status clock_failed
    printf 'OPAQUE_POLL=%s|%s|%s|1\n' "$i" "$opaque_wall" "$opaque_uptime"
    printf 'SOLE_OPAQUE_WALL=%s\nSOLE_OPAQUE_UPTIME=%s\n' "$opaque_wall" "$opaque_uptime"
    opaque_ready=1
    break
  else
    rc=$?
    test "$rc" = 1 || status top_window_query_failed
    wall=$(wall_now) || status clock_failed
    uptime=$(uptime_now) || status uptime_failed
    printf 'OPAQUE_POLL=%s|%s|%s|0\n' "$i" "$wall" "$uptime"
  fi
  i=$((i + 1))
  sleep "$poll_seconds" || status poll_sleep_failed
done
test "$opaque_ready" = 1 || status sole_opaque_timeout
printf '@@SOLE_OPAQUE_TOP_WINDOWS_BEGIN\n'
enlightenment_info -topvwins 2>/dev/null || status top_window_query_failed
printf '@@SOLE_OPAQUE_TOP_WINDOWS_END\n'
i=0
fresh=0
while test "$i" -le "$poll_limit"; do
  identity=$(stable_identity 2>/dev/null) || identity=
  if test -n "$identity"; then
    new_pid=${{identity%%|*}}
    new_rest=${{identity#*|}}
    new_start=${{new_rest%%|*}}
    new_uids=${{new_rest#*|}}
    if test "$new_pid:$new_start" != "$old_pid:$old_start"; then
      fresh=1
      break
    fi
  fi
  i=$((i + 1))
  sleep "$poll_seconds" || status poll_sleep_failed
done
test "$fresh" = 1 || status fresh_csfs_identity_timeout
printf 'CSFS_PID=%s\nCSFS_START_TICKS=%s\nCSFS_UIDS=%s\n' "$new_pid" "$new_start" "$new_uids"
opaque_exact "$csfs_target" || status csfs_not_exclusively_opaque_during_identity_proof
test "$(stable_identity)" = "$new_pid|$new_start|$new_uids" || status csfs_identity_changed_during_trial
home_media_identity=$(stable_target_identity "$home_media_target") || status home_media_identity_not_unique_or_stable
home_media_pid=${{home_media_identity%%|*}}
home_media_rest=${{home_media_identity#*|}}
home_media_start=${{home_media_rest%%|*}}
home_media_uids=${{home_media_rest#*|}}
csfs_memory=$(memory_kb "$new_pid") || status csfs_endpoint_memory_failed
home_media_memory=$(memory_kb "$home_media_pid") || status home_media_endpoint_memory_failed
system_memory=$(system_memory_kb) || status system_endpoint_memory_failed
test "$(stable_identity)" = "$new_pid|$new_start|$new_uids" || status csfs_identity_changed_during_memory_capture
test "$(stable_target_identity "$home_media_target")" = "$home_media_identity" || status home_media_identity_changed_during_memory_capture
csfs_pss=${{csfs_memory%%|*}}; csfs_memory_rest=${{csfs_memory#*|}}
csfs_rss=${{csfs_memory_rest%%|*}}; csfs_swap=${{csfs_memory_rest#*|}}
home_media_pss=${{home_media_memory%%|*}}; home_media_memory_rest=${{home_media_memory#*|}}
home_media_rss=${{home_media_memory_rest%%|*}}; home_media_swap=${{home_media_memory_rest#*|}}
mem_available=${{system_memory%%|*}}; system_memory_rest=${{system_memory#*|}}
swap_total=${{system_memory_rest%%|*}}; swap_free=${{system_memory_rest#*|}}
printf 'HOME_MEDIA_PID=%s\nHOME_MEDIA_START_TICKS=%s\nHOME_MEDIA_UIDS=%s\n' \
  "$home_media_pid" "$home_media_start" "$home_media_uids"
printf 'ENDPOINT_CSFS_PSS_KB=%s\nENDPOINT_CSFS_RSS_KB=%s\nENDPOINT_CSFS_SWAP_KB=%s\n' \
  "$csfs_pss" "$csfs_rss" "$csfs_swap"
printf 'ENDPOINT_HOME_MEDIA_PSS_KB=%s\nENDPOINT_HOME_MEDIA_RSS_KB=%s\nENDPOINT_HOME_MEDIA_SWAP_KB=%s\n' \
  "$home_media_pss" "$home_media_rss" "$home_media_swap"
printf 'ENDPOINT_MEM_AVAILABLE_KB=%s\nENDPOINT_SWAP_TOTAL_KB=%s\nENDPOINT_SWAP_FREE_KB=%s\n' \
  "$mem_available" "$swap_total" "$swap_free"
status ok
'''


def cold_home_recovery_command(poll_ms: int, timeout_s: Decimal) -> str:
    poll_seconds = Decimal(poll_ms) / Decimal(1000)
    poll_limit = math.ceil(timeout_s / poll_seconds)
    return f'''#!/bin/sh
set -eu
target={shlex.quote(PROCESS_TARGETS["csfs"])}
matching_pids() {{
  attempt=1
  while :; do
    if matched=$(grep -lFzx "$target" /proc/[0-9]*/cmdline 2>/dev/null); then
      break
    else
      grep_rc=$?
      test "$grep_rc" = 1 && return 0
      test "$attempt" -ge 5 && return 2
      attempt=$((attempt + 1))
      sleep 0.01
    fi
  done
  for cmdline in $matched; do
    case "$cmdline" in /proc/*/cmdline) ;; *) return 2 ;; esac
    pid=${{cmdline#/proc/}}; pid=${{pid%/cmdline}}
    case "$pid" in ''|*[!0-9]*) return 2 ;; esac
    printf '%s\n' "$pid"
  done
}}
start_ticks() {{
  sed 's/^[0-9][0-9]* (.*) //' "/proc/$1/stat" | awk '
    NF >= 20 && $20 ~ /^[0-9]+$/ {{ print $20; found=1 }}
    END {{ exit !found }}'
}}
process_uids() {{
  awk '$1 == "Uid:" && NF == 5 {{
    for (field=2; field<=5; field++) if ($field !~ /^[0-9]+$/) exit 1
    printf "%s:%s:%s:%s\\n", $2, $3, $4, $5
    found=1
  }} END {{ exit !found }}' "/proc/$1/status"
}}
stable_identity() {{
  pids=$(matching_pids)
  set -- $pids
  test "$#" = 1
  first_pid=$1
  first_start=$(start_ticks "$first_pid")
  first_uids=$(process_uids "$first_pid")
  test "$first_uids" = "5001:5001:5001:5001"
  pids=$(matching_pids)
  set -- $pids
  test "$#" = 1 && test "$1" = "$first_pid"
  second_start=$(start_ticks "$1")
  second_uids=$(process_uids "$1")
  test "$first_start:$first_uids" = "$second_start:$second_uids"
  printf '%s|%s|%s\n' "$first_pid" "$first_start" "$first_uids"
}}
boot_start=$(cat /proc/sys/kernel/random/boot_id)
recovered=0
if identity=$(stable_identity 2>/dev/null); then
  :
else
  app_launcher -k com.samsung.tv.csfs -u 5001 >/dev/null 2>&1 || true
  i=0
  while test "$i" -le {poll_limit}; do
    pids=$(matching_pids)
    test -z "$pids" && break
    i=$((i + 1))
    sleep {shlex.quote(decimal_text(poll_seconds))}
  done
  test -z "$(matching_pids)"
  app_launcher -s com.samsung.tv.csfs -u 5001 entry_point cold_booting ICULoadDisable ICULoadDisable __K_BG_LAUNCH enable __K_EX_FORCE_BOOST enable >/dev/null 2>&1
  i=0
  identity=
  while test "$i" -le {poll_limit}; do
    identity=$(stable_identity 2>/dev/null) && break
    identity=
    i=$((i + 1))
    sleep {shlex.quote(decimal_text(poll_seconds))}
  done
  test -n "$identity"
  recovered=1
fi
pid=${{identity%%|*}}
identity_rest=${{identity#*|}}
start=${{identity_rest%%|*}}
uids=${{identity_rest#*|}}
boot_end=$(cat /proc/sys/kernel/random/boot_id)
test "$boot_start" = "$boot_end"
printf 'RECOVERY_BOOT_ID_START=%s\nRECOVERY_BOOT_ID_END=%s\nRECOVERY_STARTED_CSFS=%s\nRECOVERY_CSFS_PID=%s\nRECOVERY_CSFS_START_TICKS=%s\nRECOVERY_CSFS_UIDS=%s\n' \
  "$boot_start" "$boot_end" "$recovered" "$pid" "$start" "$uids"
'''


def trace_precondition_command() -> str:
    return f'''#!/bin/sh
set -eu
trace_root={TRACE_ROOT}
test -d "$trace_root" && test ! -L "$trace_root"
test -r "$trace_root/tracing_on" && test -w "$trace_root/tracing_on"
test -w "$trace_root/trace" && test -w "$trace_root/trace_marker"
original=$(cat "$trace_root/tracing_on")
case "$original" in 0|1) ;; *) exit 78 ;; esac
enlightenment_info -log key_input_ttrace_enable 0 >/dev/null
printf 'TRACE_ORIGINAL_TRACING_ON=%s\nTRACE_KEY_INPUT_PRECONDITION=disabled\n' "$original"
'''


def trace_restore_command(original_tracing_on: str) -> str:
    if original_tracing_on not in ("0", "1"):
        raise BenchmarkError("refusing to restore an invalid tracing_on value")
    return f'''#!/bin/sh
set -eu
trace_root={TRACE_ROOT}
enlightenment_info -log key_input_ttrace_enable 0 >/dev/null
printf '%s\n' {original_tracing_on} > "$trace_root/tracing_on"
test "$(cat "$trace_root/tracing_on")" = {original_tracing_on}
printf 'TRACE_RESTORED={original_tracing_on}\nTRACE_KEY_INPUT_RESTORED=disabled\n'
'''


def direction_trace_command(direction: str, trace_window_ms: int, expected_tracing_on: str = "0") -> str:
    if direction not in ("Left", "Right"):
        raise BenchmarkError(f"unsupported trace direction {direction}")
    if expected_tracing_on not in ("0", "1"):
        raise BenchmarkError("expected tracing_on must be 0 or 1")
    window_s = Decimal(trace_window_ms) / Decimal(1000)
    marker = f"FRAME_{direction.upper()}"
    return f'''#!/bin/sh
set -eu
trace_root={TRACE_ROOT}
opaque_home_only() {{
  top=$(enlightenment_info -topvwins 2>/dev/null) || return 2
  printf '%s\n' "$top" | awk -v wanted={shlex.quote(HOME_WINDOW_TOKEN)} '
    NF > 9 && $1 ~ /^[0-9]+$/ && $10 == "O" {{
      if (index($0, wanted) > 0) target++; else other++
    }}
    END {{ exit !(target == 1 && other == 0) }}'
}}
test -d "$trace_root" && test ! -L "$trace_root"
test -r "$trace_root/tracing_on" && test -w "$trace_root/tracing_on"
test -w "$trace_root/trace" && test -w "$trace_root/trace_marker"
saved=$(cat "$trace_root/tracing_on")
case "$saved" in 0|1) ;; *) exit 78 ;; esac
test "$saved" = {expected_tracing_on}
restore_trace() {{
  restore_rc=$?
  trap - EXIT HUP INT TERM
  set +e
  printf '0\n' > "$trace_root/tracing_on"
  trace_off_rc=$?
  enlightenment_info -log key_input_ttrace_enable 0 >/dev/null
  log_off_rc=$?
  printf '%s\n' "$saved" > "$trace_root/tracing_on"
  trace_restore_rc=$?
  restored=$(cat "$trace_root/tracing_on")
  trace_read_rc=$?
  if test "$trace_off_rc" -ne 0 || test "$log_off_rc" -ne 0 || \
     test "$trace_restore_rc" -ne 0 || test "$trace_read_rc" -ne 0 || \
     test "$restored" != "$saved"; then
    restore_rc=97
  fi
  printf 'TRACE_RESTORED=%s\nTRACE_KEY_INPUT_RESTORED=disabled\n' "$restored"
  exit "$restore_rc"
}}
trap restore_trace EXIT HUP INT TERM
printf '0\n' > "$trace_root/tracing_on"
enlightenment_info -log key_input_ttrace_enable 0 >/dev/null
: > "$trace_root/trace"
enlightenment_info -log key_input_ttrace_enable 1 >/dev/null
printf '1\n' > "$trace_root/tracing_on"
opaque_home_only
printf '{marker}_BEGIN\n' > "$trace_root/trace_marker"
/usr/bin/enlightenment_input_key {direction} >/dev/null 2>&1
sleep {decimal_text(window_s)}
printf '{marker}_END\n' > "$trace_root/trace_marker"
printf '0\n' > "$trace_root/tracing_on"
enlightenment_info -log key_input_ttrace_enable 0 >/dev/null
printf 'TRACE_SAVED=%s\n@@TRACE_BEGIN\n' "$saved"
cat "$trace_root/trace"
printf '@@TRACE_END\n'
'''


def retained_scripts(transport: TlsRootTransport) -> tuple[dict[str, Any], dict[str, bytes]]:
    profile = home._read_surface_manifest(transport)
    return profile, home._script_payloads(profile)


def existing_owner_status_command(manifest: dict[str, Any]) -> str:
    """Use the exact package schema and blocker modes of the migration TV."""

    canonical = cli.exact_status_command(manifest)
    owner_lines = canonical.splitlines()
    if not owner_lines or owner_lines[0] != "set -eu":
        raise BenchmarkError("canonical exact-status shell preamble changed unexpectedly")
    owner_blocker_modes = {
        "/opt/usr/share/systemd/system/bms": "600",
        "/opt/usr/share/systemd/system/slive-provider-daemon": "600",
    }
    for path, mode in owner_blocker_modes.items():
        canonical_check = (
            "test \"$(stat -c '%u:%g:%a:%s' "
            + shlex.quote(path)
            + ")\" = '0:0:644:0'"
        )
        owner_check = (
            "test \"$(stat -c '%u:%g:%a:%s' "
            + shlex.quote(path)
            + f")\" = '0:0:{mode}:0'"
        )
        if owner_lines.count(canonical_check) != 1 or owner_check in owner_lines:
            raise BenchmarkError(
                f"canonical exact-status blocker check changed unexpectedly: {path}"
            )
        owner_lines[owner_lines.index(canonical_check)] = owner_check

    schema_case = 'case "$pkg_current_match:$pkg_legacy_match" in'
    if owner_lines.count(schema_case) != 1:
        raise BenchmarkError("canonical exact-status package schema selection changed unexpectedly")
    schema_selection_start = owner_lines.index(schema_case)
    try:
        schema_selection_end = owner_lines.index("esac", schema_selection_start + 1)
    except ValueError as exc:
        raise BenchmarkError("canonical exact-status package schema selection is missing") from exc
    schema_selection = owner_lines[schema_selection_start : schema_selection_end + 1]
    if (
        len(schema_selection) != 5
        or schema_selection[1] != "  1:0) pkg_schema=current ;;"
        or schema_selection[2] != "  0:1) pkg_schema=legacy ;;"
    ):
        raise BenchmarkError("canonical exact-status package schema selection changed unexpectedly")
    owner_lines.insert(schema_selection_end + 1, 'test "$pkg_schema" = current')
    schema_query = (
        "SELECT COUNT(*) FROM sqlite_master "
        "WHERE name='package_app_info';"
    )
    owner_lines.insert(
        1,
        "test \"$(sqlite3 -readonly /opt/dbspace/.pkgmgr_parser.db "
        + shlex.quote(schema_query)
        + ")\" = '1'",
    )
    return "\n".join(owner_lines)


def benchmark_status_command(manifest: dict[str, Any], existing_owner_state: bool) -> str:
    if existing_owner_state:
        return existing_owner_status_command(manifest)
    return cli.exact_status_command(manifest)


def suspend_home_command(profile: dict[str, Any], scripts: dict[str, bytes]) -> str:
    rollback_hash = sha256_bytes(scripts["home-rollback.sh"])
    post_hash = sha256_bytes(scripts["home-postrollback.sh"])
    themes = home._surface_themes(profile["bundle"])
    theme_hashes = {
        theme: sha256_bytes((theme + "\n").encode()) for theme in themes
    }
    theme_cases = "|".join(
        f"{theme}:{theme_hashes[theme]}" for theme in themes
    )
    return (
        home._surface_header()
        + home._runtime_functions()
        + home._mutation_context()
        + home._parent_guard(profile)
        + home._validate_script_lines(profile)
        + f'''test -d "$p"; test ! -L "$p"
metadata_matches "$p" 0 0 755 User::Home
regular "$data/frame-home-theme"
retained_theme=$(cat "$data/frame-home-theme")
retained_theme_sha256=$(digest "$data/frame-home-theme")
case "$retained_theme:$retained_theme_sha256" in {theme_cases}) ;; *) exit 78 ;; esac
retained_theme_temporary="$p/.benchmark-theme.next"
absent "$retained_theme_temporary"
temporary=$retained_theme_temporary
(umask 077; printf '%s\\n' "$retained_theme" > "$temporary")
regular "$temporary"
chown 0:0 "$temporary"
chmod 600 "$temporary"
chsmack -a User::Home "$temporary"
metadata_matches "$temporary" 0 0 600 User::Home
test "$(digest "$temporary")" = "$retained_theme_sha256"
test ! -L "$p/theme"
if test -e "$p/theme"; then regular "$p/theme"; fi
mv -T "$temporary" "$p/theme"
temporary=
regular "$p/theme"
metadata_matches "$p/theme" 0 0 600 User::Home
test "$(digest "$p/theme")" = "$retained_theme_sha256"
test "$(cat "$p/theme")" = "$retained_theme"
run_checked "$p/home-rollback.sh" {rollback_hash} "$mutation_token"
run_checked "$p/home-postrollback.sh" {post_hash}
test -d "$p" && test ! -L "$p"
printf 'BENCHMARK_HOME_STATE=stock\n'
'''
    )


def resume_home_command(profile: dict[str, Any], scripts: dict[str, bytes]) -> str:
    apply_hash = sha256_bytes(scripts["home-apply.sh"])
    themes = home._surface_themes(profile["bundle"])
    theme_hashes = {
        theme: sha256_bytes((theme + "\n").encode()) for theme in themes
    }
    theme_cases = "|".join(
        f"{theme}:{theme_hashes[theme]}" for theme in themes
    )
    original_theme = profile["originals"]["frame-home-theme"]
    if original_theme is None:
        stock_theme_guard = 'absent "$data/frame-home-theme"'
    else:
        stock_theme_guard = (
            'regular "$data/frame-home-theme" &&\n'
            '    test "$(digest "$data/frame-home-theme")" = '
            f'{original_theme["sha256"]} &&\n'
            '    metadata_matches "$data/frame-home-theme" '
            f'{original_theme["uid"]} {original_theme["gid"]} '
            f'{original_theme["mode"]} {shlex.quote(original_theme["label"])}'
        )
    resumable_theme_guard = f'''resume_theme_matches() {{
  if {stock_theme_guard}; then
    return 0
  fi
  regular "$data/frame-home-theme" &&
  metadata_matches "$data/frame-home-theme" 5001 1051 660 {home.CSFS_LABEL} &&
  test "$(digest "$data/frame-home-theme")" = "$retained_theme_sha256" &&
  test "$(cat "$data/frame-home-theme")" = "$retained_theme"
}}
'''
    return (
        home._surface_header()
        + home._runtime_functions()
        + home._mutation_context()
        + home._parent_guard(profile)
        + home._validate_script_lines(profile)
        + f'''regular "$p/theme"
retained_theme=$(cat "$p/theme")
retained_theme_sha256=$(digest "$p/theme")
case "$retained_theme:$retained_theme_sha256" in {theme_cases}) ;; *) exit 78 ;; esac
metadata_matches "$p/theme" 0 0 600 User::Home
{resumable_theme_guard}resume_theme_matches
quiesce
resume_theme_matches
publish "$p/theme" "$data/frame-home-theme" 5001 1051 660 {home.CSFS_LABEL}
regular "$data/frame-home-theme"
test "$(digest "$data/frame-home-theme")" = "$retained_theme_sha256"
test "$(cat "$data/frame-home-theme")" = "$retained_theme"
run_checked "$p/home-apply.sh" {apply_hash} "$mutation_token"
'''
        + home._parent_guard(profile)
        + home._active_checks()
        + "printf 'BENCHMARK_HOME_STATE=managed\\n'\n"
    )


def stock_attestation_command(profile: dict[str, Any]) -> str:
    result = (
        home._surface_header()
        + 'absent "$mutation_lock"\n'
        + home._parent_guard(profile)
        + home._validate_script_lines(profile)
        + 'no_mount "$plugin"; absent "$plugin"\n'
    )
    for name, original in sorted(profile["originals"].items()):
        result += (
            f'absent "$data/{name}"\n'
            if original is None
            else home._metadata_check(f"$data/{name}", original)
        )
    return result + "printf 'BENCHMARK_STOCK_ATTESTED=1\\n'\n"


def managed_attestation_command(profile: dict[str, Any]) -> str:
    return (
        home._surface_header()
        + 'absent "$mutation_lock"\n'
        + home._parent_guard(profile)
        + home._validate_script_lines(profile)
        + home._active_checks()
        + "printf 'BENCHMARK_MANAGED_ATTESTED=1\\n'\n"
    )


def shell_syntax(command: str) -> tuple[int, str]:
    """Used only by focused offline tests."""
    import subprocess

    result = subprocess.run(
        ["/bin/sh", "-n"], input=command, text=True, capture_output=True, check=False
    )
    return result.returncode, result.stderr


class BenchmarkRun:
    def __init__(self, options: Options, journal: RawJournal, raw_path: Path, summary_path: Path):
        self.options = options
        self.journal = journal
        self.raw_path = raw_path
        self.summary_path = summary_path
        self.transport: PacedTransport | None = None
        self.directory: Path | None = None
        self.manifest: dict[str, Any] | None = None
        self.profile: dict[str, Any] | None = None
        self.scripts: dict[str, bytes] | None = None
        self.starting_theme: str | None = None
        self.managed_candidate: dict[str, Any] = {}
        self.candidate_verified = False
        self.boot_id: str | None = None
        self.trace_original: str | None = None
        self.local_evidence: dict[str, dict[str, Any]] = {}
        self.local_directories: dict[str, dict[str, Any]] = {}
        self.local_absences: list[str] = []
        self.target: dict[str, Any] = {}
        self.phases: list[dict[str, Any]] = []
        self.errors: list[dict[str, str]] = []
        self.restoration: dict[str, Any] = {"attempted": False, "verified": False}

    def record_error(self, stage: str, exc: BaseException) -> None:
        item = {"stage": stage, "type": type(exc).__name__, "message": str(exc)}
        self.errors.append(item)
        try:
            self.journal.append("error", **item)
        except BaseException:
            pass

    def require_boot(self, observed: str, context: str) -> None:
        if self.boot_id is None:
            self.boot_id = observed
        elif observed != self.boot_id:
            raise BenchmarkError(f"boot ID changed during {context}: {self.boot_id} -> {observed}")

    def read_only_transport(
        self, context: str, transport: PacedTransport | None = None
    ) -> ReadOnlyRetryTransport:
        selected = self.transport if transport is None else transport
        if selected is None:
            raise BenchmarkError("read-only transport requested before the root transport was established")
        return ReadOnlyRetryTransport(selected, self.journal, context)

    def debloat_status_command(self) -> str:
        if self.manifest is None:
            raise BenchmarkError("debloat status requested before the manifest was established")
        return benchmark_status_command(
            self.manifest, self.options.existing_owner_state
        )

    def boot_probe(self, context: str, allow_read_retry: bool = False) -> dict[str, str]:
        assert self.transport is not None
        transport = self.read_only_transport(context) if allow_read_retry else self.transport
        raw = transport.run(boot_probe_command())
        fields = parse_simple_fields(raw, {"BOOT_ID", "UPTIME", "UID", "ARCH", "WALL_UTC"})
        if fields["UID"] != "0":
            raise BenchmarkError("benchmark transport was not root")
        try:
            uuid.UUID(fields["BOOT_ID"])
            if Decimal(fields["UPTIME"]) < 0:
                raise InvalidOperation
        except (ValueError, InvalidOperation) as exc:
            raise BenchmarkError("benchmark boot identity or uptime was malformed") from exc
        self.require_boot(fields["BOOT_ID"], context)
        self.journal.append("boot_probe", context=context, fields=fields, raw_output=raw)
        return fields

    def process_identity_probe(
        self, context: str, allow_read_retry: bool = False
    ) -> dict[str, Any]:
        assert self.transport is not None
        transport = self.read_only_transport(context) if allow_read_retry else self.transport
        raw = transport.run(process_identity_command())
        identity = parse_process_identity(raw)
        self.journal.append(
            "process_identity_probe",
            context=context,
            read_retry_enabled=allow_read_retry,
            identity=identity,
            raw_output=raw,
        )
        return identity

    def capture_local_evidence(self, relative: Path, max_bytes: int = 1024 * 1024) -> bytes:
        if self.directory is None:
            raise BenchmarkError("cannot capture local evidence before the state directory is bound")
        name = relative.as_posix()
        if name in self.local_evidence:
            raise BenchmarkError(f"local evidence {name} was captured twice")
        data, record = read_local_evidence(self.directory / relative, self.directory, max_bytes)
        self.local_evidence[name] = record
        return data

    def setup(self) -> None:
        address = private_ipv4(self.options.tv)
        manifest = cli.load_manifest()
        local_surface_manifest: bytes | None = None
        baseline: dict[str, Any] | None = None
        state: dict[str, Any] | None = None
        if self.options.existing_owner_state:
            if self.options.state_root is None:
                raise BenchmarkError("--existing-owner-state requires an explicit --state-root")
            root, directory = validate_existing_owner_layout(address, self.options.state_root)
            self.directory = directory
            owner_directories = {
                "state_root": root,
                "tv_state": directory,
                "tls": directory / "tls",
            }
            migration = directory / "surface-migration-v1"
            if path_lexists(directory / OWNER_SURFACE_MANIFEST) or path_lexists(directory / OWNER_HOME_STAGE):
                owner_directories["surface_migration"] = migration
            if path_lexists(directory / OWNER_SURFACE_MANIFEST):
                owner_directories["surface_migration_home"] = migration / "home"
            for label, path in owner_directories.items():
                _, record = describe_private_real_directory(path, f"existing owner {label} directory")
                self.local_directories[label] = record
            for name in TLS_FILES:
                self.capture_local_evidence(Path("tls") / name)
            if path_lexists(directory / OWNER_SURFACE_MANIFEST):
                local_surface_manifest = self.capture_local_evidence(OWNER_SURFACE_MANIFEST)
            else:
                self.local_absences.append(OWNER_SURFACE_MANIFEST.as_posix())
            if path_lexists(directory / OWNER_HOME_STAGE):
                self.capture_local_evidence(OWNER_HOME_STAGE)
            else:
                self.local_absences.append(OWNER_HOME_STAGE.as_posix())
            self.local_absences.extend(["baseline.json", "install-state.json"])
        else:
            directory = state_directory(address, self.options.state_root)
            self.directory = directory
            try:
                baseline_bytes = self.capture_local_evidence(Path("baseline.json"))
                state_bytes = self.capture_local_evidence(Path("install-state.json"))
                baseline = json.loads(baseline_bytes)
                state = json.loads(state_bytes)
            except (OSError, json.JSONDecodeError) as exc:
                raise BenchmarkError(f"cannot read the installed transaction: {exc}") from exc
            cli.validate_baseline(baseline, manifest)
            cli.validate_install_state(state, address, directory, manifest)
            if state["phase"] != "debloat_verified_current_boot":
                raise BenchmarkError(
                    "benchmark requires the debloat_verified_current_boot journal phase; "
                    f"found {state['phase']!r}"
                )

        appeared = [name for name in self.local_absences if path_lexists(directory / name)]
        if appeared:
            raise BenchmarkError(f"required-absent local evidence appeared before setup: {appeared}")
        self.journal.append(
            "local_evidence_snapshot",
            state_mode=(
                "existing_owner_state" if self.options.existing_owner_state else "installer_journal"
            ),
            evidence=self.local_evidence,
            directories=self.local_directories,
            required_absences={name: True for name in self.local_absences},
        )

        identity = cli.fetch_identity(address, 10)
        require_power_on(identity)
        if self.options.existing_owner_state:
            validate_existing_owner_identity(identity, manifest)
        else:
            assert state is not None
            cli.require_runtime_compatible(identity, manifest["target"])
            cli.require_same_device(identity, state["identity"])
        raw_transport, transport_directory = cli.local_tls_transport(
            address, self.options.state_root, timeout=self.options.transport_timeout_s
        )
        if transport_directory != directory:
            raise BenchmarkError("root transport returned an unexpected transaction directory")
        transport = PacedTransport(raw_transport)
        proof = self.read_only_transport(
            "setup authenticated root preflight", transport
        ).run(cli.preflight_command(manifest["target"]))
        if "root preflight ok" not in proof:
            raise BenchmarkError("root preflight returned an unexpected result")

        self.transport = transport
        self.manifest = manifest
        evidence_hashes = {
            name: detail["sha256"] for name, detail in self.local_evidence.items()
        }
        target: dict[str, Any] = {
            "address": address,
            "live_identity": identity,
            "state_mode": "existing_owner_state" if self.options.existing_owner_state else "installer_journal",
            "local_evidence": self.local_evidence,
            "local_directory_evidence": self.local_directories,
            "local_evidence_sha256": evidence_hashes,
            "required_local_absences": self.local_absences,
        }
        if self.options.existing_owner_state:
            target.update(
                recorded_identity=None,
                journal_phase=None,
                baseline_boot_id=None,
                identity_gate="tested_reference_model_firmware_plus_authenticated_root_preflight",
                http_operating_system_reported=identity["operating_system"],
                authoritative_local_tv_version_file=None,
            )
        else:
            assert baseline is not None and state is not None
            target.update(
                recorded_identity=state["identity"],
                journal_phase=state["phase"],
                baseline_boot_id=baseline["boot_id"],
            )
        self.target = target
        boot = self.boot_probe("setup boot probe", allow_read_retry=True)
        self.target["benchmark_boot_id"] = boot["BOOT_ID"]
        self.target["baseline_matches_benchmark_boot"] = (
            baseline is not None and baseline["boot_id"] == boot["BOOT_ID"]
        )
        state_name = home.inspect_home(
            self.read_only_transport("setup managed Home inspection")
        )
        if state_name != "managed":
            raise BenchmarkError(f"benchmark must start from managed Home; found {state_name}")
        self.starting_theme = home.get_home_theme(
            self.read_only_transport("setup starting theme")
        )
        self.profile, self.scripts = retained_scripts(
            self.read_only_transport("setup retained Home manifest and scripts")
        )
        self.managed_candidate = managed_candidate_attestation(
            self.profile["bundle"],
            self.starting_theme,
            getattr(self.options, "expected_managed_dll_sha256", None),
            getattr(self.options, "expected_starting_theme", None),
        )
        self.target["managed_candidate"] = self.managed_candidate
        self.journal.append(
            "managed_candidate_attestation", **self.managed_candidate
        )
        if not self.managed_candidate["expectations_passed"]:
            mismatches = []
            if not self.managed_candidate["expectation_checks"][
                "managed_dll_sha256"
            ]:
                mismatches.append(
                    f"{MANAGED_PRIMARY_DLL} SHA-256 expected "
                    f"{self.managed_candidate['expectations']['primary_dll_sha256']} "
                    f"but observed {self.managed_candidate['primary_dll_sha256']}"
                )
            if not self.managed_candidate["expectation_checks"]["starting_theme"]:
                mismatches.append(
                    "starting theme expected "
                    f"{self.managed_candidate['expectations']['starting_theme']} "
                    f"but observed {self.managed_candidate['starting_theme']}"
                )
            raise BenchmarkError(
                "managed Home candidate expectation failed: " + ", ".join(mismatches)
            )
        self.candidate_verified = True
        remote_manifest_bytes = home._manifest_bytes(self.profile)
        self.target["remote_surface_manifest_sha256"] = sha256_bytes(remote_manifest_bytes)
        self.target["retained_script_sha256"] = {
            name: sha256_bytes(value) for name, value in sorted(self.scripts.items())
        }
        if local_surface_manifest is not None:
            validate_local_surface_manifest(local_surface_manifest, self.profile)
            self.target["local_surface_manifest_matches_remote"] = True
        elif self.options.existing_owner_state:
            self.target["local_surface_manifest_matches_remote"] = None
        status = self.read_only_transport("setup exact debloat postconditions").run(
            self.debloat_status_command()
        )
        if "debloat postconditions verified" not in status:
            raise BenchmarkError("managed cleanup attestation returned an unexpected result")
        managed = self.read_only_transport("setup managed Home attestation").run(
            managed_attestation_command(self.profile)
        )
        if "BENCHMARK_MANAGED_ATTESTED=1" not in managed:
            raise BenchmarkError("managed Home attestation returned an unexpected result")
        trace_raw: str | None = None
        if not self.options.cold_home:
            trace_raw = transport.run(trace_precondition_command())
            trace = parse_simple_fields(
                trace_raw, {"TRACE_ORIGINAL_TRACING_ON", "TRACE_KEY_INPUT_PRECONDITION"}
            )
            if trace["TRACE_KEY_INPUT_PRECONDITION"] != "disabled":
                raise BenchmarkError("key input trace logging was not placed in its disabled precondition")
            self.trace_original = trace["TRACE_ORIGINAL_TRACING_ON"]
        self.journal.append(
            "run_attestation",
            target=self.target,
            starting_theme=self.starting_theme,
            managed_candidate=self.managed_candidate,
            home_state=state_name,
            root_preflight_output=proof,
            debloat_attestation_output=status,
            managed_attestation_output=managed,
            trace_precondition_output=trace_raw,
        )

    def inspect_once(self, reason: str) -> str:
        assert self.transport is not None
        state = home.inspect_home(self.transport)
        if state not in ("managed", "recoverable"):
            raise BenchmarkError(f"unexpected Home state during inspection: {state}")
        self.journal.append("home_inspection", reason=reason, observed_state=state)
        return state

    def inspect_with_reconciliation(self, reason: str) -> str:
        assert self.transport is not None
        try:
            state = home.inspect_home(
                self.read_only_transport(f"Home reconciliation: {reason}")
            )
        except (home.HomeError, OSError, TimeoutError, TransportError) as exc:
            raise BenchmarkError(
                f"could not reconcile Home after {reason}: {type(exc).__name__}: {exc}"
            ) from exc
        if state not in ("managed", "recoverable"):
            raise BenchmarkError(f"unexpected Home state during reconciliation: {state}")
        self.journal.append(
            "home_reconciliation",
            reason=reason,
            observed_state=state,
            retry_scope="individual_transport_run",
            maximum_attempts_per_command=READ_ONLY_MAX_ATTEMPTS,
        )
        return state

    def transition(
        self,
        desired: str,
        reason: str,
        force_script: bool = False,
        allow_read_retry: bool = False,
        required_before_state: str | None = None,
    ) -> dict[str, Any]:
        assert self.transport is not None and self.profile is not None and self.scripts is not None
        expected_state = "managed" if desired == "managed" else "recoverable"
        before_reason = f"before {reason}"
        before = (
            self.inspect_with_reconciliation(before_reason)
            if allow_read_retry
            else self.inspect_once(before_reason)
        )
        if required_before_state is not None and before != required_before_state:
            raise BenchmarkError(
                f"{reason} must begin from {required_before_state} Home; found {before}"
            )
        raw: str | None = None
        ambiguous: str | None = None
        dispatch = force_script or before != expected_state
        process_identities_before: dict[str, Any] | None = None
        process_identities_after: dict[str, Any] | None = None
        restart_proven: bool | None = None
        restart_proof_semantics: str | None = None
        if dispatch:
            before_identity_context = f"before {reason} process identity"
            process_identities_before = self.process_identity_probe(
                before_identity_context,
                allow_read_retry=allow_read_retry,
            )
            self.require_boot(process_identities_before["boot_id"], before_identity_context)
            command = (
                resume_home_command(self.profile, self.scripts)
                if desired == "managed"
                else suspend_home_command(self.profile, self.scripts)
            )
            marker = f"BENCHMARK_HOME_STATE={desired}"
            marker_seen: bool | None = None
            try:
                raw = self.transport.run(command)
                marker_seen = marker in raw
            except AMBIGUOUS_ERRORS as exc:
                ambiguous = f"{type(exc).__name__}: {exc}"
                self.journal.append(
                    "home_transition_ambiguous",
                    desired=desired,
                    reason=reason,
                    error=ambiguous,
                )
                # Do not dispatch the transition again. Only inspect the guarded result.
            process_identities_after = self.process_identity_probe(
                f"after {reason} process identity",
                allow_read_retry=ambiguous is not None or allow_read_retry,
            )
            cold_home = getattr(self.options, "cold_home", False)
            restart_proof_semantics = (
                "same_boot_and_each_stable_pid_start_ticks_tuple_changed"
                if cold_home
                else "same_boot_and_each_stable_start_ticks_strictly_increased"
            )
            restart_failures = []
            if not (
                process_identities_before["boot_id"]
                == process_identities_after["boot_id"]
                == self.boot_id
            ):
                restart_failures.append(
                    "benchmark boot "
                    f"{process_identities_before['boot_id']}"
                    f"->{process_identities_after['boot_id']}"
                )
            for label in PROCESS_TARGETS:
                before_process = process_identities_before["processes"][label]
                after_process = process_identities_after["processes"][label]
                before_tuple = (before_process["pid"], before_process["start_ticks"])
                after_tuple = (after_process["pid"], after_process["start_ticks"])
                if cold_home and after_tuple == before_tuple:
                    restart_failures.append(
                        f"{label} stable identity tuple did not change: "
                        f"{before_tuple}->{after_tuple}"
                    )
                elif (
                    not cold_home
                    and after_process["start_ticks"] <= before_process["start_ticks"]
                ):
                    restart_failures.append(
                        f"{label} start ticks did not advance: {before_tuple}->{after_tuple}"
                    )
            restart_proven = not restart_failures
            self.journal.append(
                "home_transition_restart_proof",
                desired=desired,
                reason=reason,
                process_identities_before=process_identities_before,
                process_identities_after=process_identities_after,
                restart_proof_semantics=restart_proof_semantics,
                restart_proven=restart_proven,
                ambiguous_error=ambiguous,
            )
            if not restart_proven:
                raise BenchmarkError(
                    f"Home transition to {desired} process restart was not proven: "
                    + ", ".join(restart_failures)
                )
            after_reason = f"after {reason}"
            after = (
                self.inspect_with_reconciliation(after_reason)
                if allow_read_retry and ambiguous is None
                else self.inspect_once(after_reason)
            )
            if after != expected_state:
                raise BenchmarkError(
                    f"Home transition to {desired} was not proven after dispatch; observed {after}"
                )
            if marker_seen is False:
                raise BenchmarkError(f"Home transition did not return {marker}")
        else:
            after = before
        result = {
            "desired": desired,
            "reason": reason,
            "before": before,
            "after": after,
            "force_script": force_script,
            "required_before_state": required_before_state,
            "mutation_dispatched": dispatch,
            "reconciled_after_ambiguity": ambiguous is not None,
            "ambiguous_error": ambiguous,
            "process_identities_before": process_identities_before,
            "process_identities_after": process_identities_after,
            "restart_proof_semantics": restart_proof_semantics,
            "restart_proven": restart_proven,
            "raw_output": raw,
        }
        self.journal.append("home_transition", **result)
        return result

    def attest_condition(self, condition: str, context: str) -> dict[str, Any]:
        assert self.transport is not None and self.manifest is not None
        assert self.profile is not None and self.scripts is not None
        state = home.inspect_home(self.transport)
        expected = "managed" if condition == "managed" else "recoverable"
        if state != expected:
            raise BenchmarkError(f"{context} expected {expected} Home, found {state}")
        if condition == "managed":
            detail = self.transport.run(managed_attestation_command(self.profile))
            if "BENCHMARK_MANAGED_ATTESTED=1" not in detail:
                raise BenchmarkError("managed Home attestation returned an unexpected result")
            theme = home.get_home_theme(self.transport)
            if theme != self.starting_theme:
                raise BenchmarkError(
                    f"managed benchmark theme drifted from {self.starting_theme} to {theme}"
                )
        else:
            detail = self.transport.run(stock_attestation_command(self.profile))
            if "BENCHMARK_STOCK_ATTESTED=1" not in detail:
                raise BenchmarkError("stock Home attestation returned an unexpected result")
            theme = None
        debloat = self.transport.run(self.debloat_status_command())
        if "debloat postconditions verified" not in debloat:
            raise BenchmarkError("non-Home debloat state changed during benchmark")
        boot = self.boot_probe(context)
        result = {
            "condition": condition,
            "home_state": state,
            "theme": theme,
            "boot": boot,
            "home_attestation_output": detail,
            "debloat_attestation_output": debloat,
        }
        self.journal.append("condition_attestation", context=context, **result)
        return result

    def snapshot(self, context: str) -> dict[str, Any]:
        assert self.transport is not None
        raw = self.transport.run(snapshot_command())
        parsed = parse_snapshot(raw)
        self.require_boot(parsed["boot_id"], context)
        public = {key: value for key, value in parsed.items() if key != "sections"}
        self.journal.append("proc_snapshot", context=context, parsed=public, raw_output=raw)
        return parsed

    def home_trial(
        self, block: int, position: int, sample_index: int, condition: str, sample_class: str
    ) -> dict[str, Any]:
        assert self.transport is not None
        raw = self.transport.run(
            home_trial_command(
                self.options.poll_ms,
                self.options.opaque_timeout_s,
                self.options.source_settle_s,
            )
        )
        try:
            parsed = parse_home_trial(raw)
        except BaseException:
            self.journal.append(
                "home_to_opaque_trial",
                block=block,
                position=position,
                sample_index=sample_index,
                sample_class=sample_class,
                condition=condition,
                valid=False,
                raw_output=raw,
            )
            raise
        self.journal.append(
            "home_to_opaque_trial",
            block=block,
            position=position,
            sample_index=sample_index,
            sample_class=sample_class,
            condition=condition,
            valid=True,
            metrics=parsed,
            raw_output=raw,
        )
        return parsed

    def cold_home_trial(
        self, block: int, position: int, sample_index: int, condition: str, sample_class: str
    ) -> dict[str, Any]:
        assert self.transport is not None
        raw = self.transport.run(
            cold_home_trial_command(
                self.options.poll_ms,
                self.options.opaque_timeout_s,
            )
        )
        try:
            parsed = parse_cold_home_trial(raw)
            self.require_boot(parsed["boot_id_start"], "cold Home trial start")
            self.require_boot(parsed["boot_id_end"], "cold Home trial end")
        except BaseException:
            self.journal.append(
                "cold_renderer_restart_trial",
                block=block,
                position=position,
                sample_index=sample_index,
                sample_class=sample_class,
                condition=condition,
                valid=False,
                raw_output=raw,
            )
            raise
        self.journal.append(
            "cold_renderer_restart_trial",
            block=block,
            position=position,
            sample_index=sample_index,
            sample_class=sample_class,
            condition=condition,
            valid=True,
            metrics=parsed,
            raw_output=raw,
        )
        return parsed

    def direction_trial(
        self,
        block: int,
        position: int,
        sample_index: int,
        condition: str,
        direction: str,
        sample_class: str,
    ) -> dict[str, Any]:
        assert self.transport is not None
        if self.trace_original is None:
            raise BenchmarkError("trace precondition was not established")
        command = direction_trace_command(
            direction, self.options.trace_window_ms, self.trace_original
        )
        try:
            raw = self.transport.run(command)
        except AMBIGUOUS_ERRORS:
            # The remote trap is the primary restoration path. Reassert the explicit
            # disabled log precondition and original tracing_on value before failing.
            if self.trace_original is not None:
                self.transport.run(trace_restore_command(self.trace_original))
            raise
        try:
            parsed = parse_direction_trace(raw, direction)
        except BaseException:
            self.journal.append(
                "direction_trace_trial",
                block=block,
                position=position,
                sample_index=sample_index,
                sample_class=sample_class,
                condition=condition,
                direction=direction,
                valid=False,
                raw_output=raw,
            )
            raise
        self.journal.append(
            "direction_trace_trial",
            block=block,
            position=position,
            sample_index=sample_index,
            sample_class=sample_class,
            condition=condition,
            direction=direction,
            valid=True,
            metrics=parsed,
            raw_output=raw,
        )
        return parsed

    def run_phase(
        self,
        block: int,
        position: int,
        condition: str,
        required_before_state: str | None = None,
    ) -> None:
        expected_state = "managed" if condition == "managed" else "recoverable"
        transition_options: dict[str, Any] = {
            "force_script": (
                required_before_state is None
                or required_before_state != expected_state
            )
        }
        if required_before_state is not None:
            transition_options["required_before_state"] = required_before_state
        self.transition(
            condition,
            f"block {block} position {position}",
            **transition_options,
        )
        if self.options.settle_s:
            time.sleep(float(self.options.settle_s))
        start_attestation = self.attest_condition(condition, f"block-{block}-position-{position}-start")
        if getattr(self.options, "cold_home", False):
            warmup_result = self.cold_home_trial(
                block, position, 0, condition, "warmup"
            )
            self.journal.append(
                "warmup_complete",
                block=block,
                position=position,
                condition=condition,
                sample_index=0,
                home=warmup_result,
                direction_trace=None,
            )
            trials = [
                {
                    "trial": trial,
                    "home": self.cold_home_trial(
                        block, position, trial, condition, "measured"
                    ),
                }
                for trial in range(self.options.trials)
            ]
            end_attestation = self.attest_condition(
                condition, f"block-{block}-position-{position}-end"
            )
            phase = {
                "block": block,
                "position": position,
                "condition": condition,
                "start_attestation": start_attestation,
                "end_attestation": end_attestation,
                "process_interval": None,
                "warmup_count": 1,
                "trials": trials,
            }
            self.phases.append(phase)
            self.journal.append(
                "phase_complete",
                block=block,
                position=position,
                condition=condition,
                process_interval=None,
                warmup_count=1,
                trial_count=len(trials),
            )
            return
        for warmup in range(self.options.warmups):
            direction = "Left" if (block + position + warmup) % 2 == 0 else "Right"
            home_result = self.home_trial(block, position, warmup, condition, "warmup")
            trace_result = self.direction_trial(
                block, position, warmup, condition, direction, "warmup"
            )
            self.journal.append(
                "warmup_complete",
                block=block,
                position=position,
                condition=condition,
                sample_index=warmup,
                home=home_result,
                direction_trace=trace_result,
            )
        before = self.snapshot(f"block-{block}-position-{position}-before")
        trials: list[dict[str, Any]] = []
        for trial in range(self.options.trials):
            home_result = self.home_trial(block, position, trial, condition, "measured")
            ordinal = self.options.warmups + trial
            direction = "Left" if (block + position + ordinal) % 2 == 0 else "Right"
            trace_result = self.direction_trial(
                block, position, trial, condition, direction, "measured"
            )
            trials.append({"trial": trial, "home": home_result, "direction": trace_result})
        after = self.snapshot(f"block-{block}-position-{position}-after")
        interval = derive_interval(before, after)
        end_attestation = self.attest_condition(condition, f"block-{block}-position-{position}-end")
        phase = {
            "block": block,
            "position": position,
            "condition": condition,
            "start_attestation": start_attestation,
            "end_attestation": end_attestation,
            "process_interval": interval,
            "warmup_count": self.options.warmups,
            "trials": trials,
        }
        self.phases.append(phase)
        self.journal.append(
            "phase_complete",
            block=block,
            position=position,
            condition=condition,
            process_interval=interval,
            warmup_count=self.options.warmups,
            trial_count=len(trials),
        )

    def run_all(self) -> None:
        self.setup()
        orders = [
            condition_order_for_block(block, self.options.protocol)
            for block in range(self.options.blocks)
        ]
        self.journal.append(
            "schedule",
            trial_mode=(
                "cold_renderer_restart"
                if getattr(self.options, "cold_home", False)
                else "source_reset_full"
            ),
            protocol=self.options.protocol,
            order_by_block=[list(order) for order in orders],
            blocks=self.options.blocks,
            phases_per_block=len(orders[0]),
            phases_requested=sum(len(order) for order in orders),
            warmups_per_phase=self.options.warmups,
            trials_per_phase=self.options.trials,
            minimum_tls_command_gap_seconds=MINIMUM_TLS_COMMAND_GAP_S,
            read_only_maximum_attempts_per_command=READ_ONLY_MAX_ATTEMPTS,
            read_only_retry_delays_seconds=list(READ_ONLY_RETRY_DELAYS_S),
        )
        required_before_state = "managed"
        for block, order in enumerate(orders):
            for position, condition in enumerate(order):
                self.run_phase(
                    block,
                    position,
                    condition,
                    required_before_state=required_before_state,
                )
                required_before_state = (
                    "managed" if condition == "managed" else "recoverable"
                )

    def restore(self) -> None:
        self.restoration["attempted"] = True
        failures: list[str] = []
        tv_verified = False
        if self.transport is None:
            self.restoration["tv_reason"] = "transport was never established"
        elif self.trace_original is not None:
            try:
                raw = self.transport.run(trace_restore_command(self.trace_original))
                self.restoration["trace"] = raw.strip()
                self.journal.append("trace_restoration", raw_output=raw)
            except BaseException as exc:
                failures.append(f"trace restoration: {type(exc).__name__}: {exc}")
        if (
            self.transport is not None
            and getattr(self, "candidate_verified", True)
            and getattr(self.options, "cold_home", False)
        ):
            try:
                raw = self.transport.run(
                    cold_home_recovery_command(
                        self.options.poll_ms, self.options.opaque_timeout_s
                    )
                )
                fields = parse_simple_fields(
                    raw,
                    {
                        "RECOVERY_BOOT_ID_START",
                        "RECOVERY_BOOT_ID_END",
                        "RECOVERY_STARTED_CSFS",
                        "RECOVERY_CSFS_PID",
                        "RECOVERY_CSFS_START_TICKS",
                        "RECOVERY_CSFS_UIDS",
                    },
                )
                self.require_boot(
                    fields["RECOVERY_BOOT_ID_START"], "cold Home final recovery start"
                )
                self.require_boot(
                    fields["RECOVERY_BOOT_ID_END"], "cold Home final recovery end"
                )
                if fields["RECOVERY_CSFS_UIDS"] != "5001:5001:5001:5001":
                    raise BenchmarkError("cold Home final recovery did not prove CSFS UID 5001")
                self.restoration["cold_csfs_recovery"] = fields
                self.journal.append(
                    "cold_csfs_recovery", fields=fields, raw_output=raw
                )
            except BaseException as exc:
                failures.append(f"cold CSFS recovery: {type(exc).__name__}: {exc}")
        if (
            self.transport is not None
            and getattr(self, "candidate_verified", True)
            and self.starting_theme is not None
            and self.profile is not None
            and self.scripts is not None
        ):
            try:
                state = self.inspect_with_reconciliation("final restoration")
                if state == "recoverable":
                    self.transition("managed", "final restoration", allow_read_retry=True)
                current_theme = home.get_home_theme(
                    self.read_only_transport("final starting-theme query")
                )
                if current_theme != self.starting_theme:
                    try:
                        home.set_home_theme(self.transport, self.starting_theme)
                    except AMBIGUOUS_ERRORS as exc:
                        self.journal.append(
                            "theme_restoration_ambiguous",
                            desired=self.starting_theme,
                            error=f"{type(exc).__name__}: {exc}",
                        )
                    reconciled_theme = home.get_home_theme(
                        self.read_only_transport("final restored-theme query")
                    )
                    if reconciled_theme != self.starting_theme:
                        raise BenchmarkError(
                            f"starting theme {self.starting_theme} was not restored; found {reconciled_theme}"
                        )
                final_state = home.inspect_home(
                    self.read_only_transport("final managed Home inspection")
                )
                if final_state != "managed":
                    raise BenchmarkError(f"final Home state was {final_state}, not managed")
                managed = self.read_only_transport("final managed Home attestation").run(
                    managed_attestation_command(self.profile)
                )
                if "BENCHMARK_MANAGED_ATTESTED=1" not in managed:
                    raise BenchmarkError("final managed Home attestation returned an unexpected result")
                if self.manifest is not None:
                    debloat = self.read_only_transport(
                        "final exact debloat postconditions"
                    ).run(self.debloat_status_command())
                    if "debloat postconditions verified" not in debloat:
                        raise BenchmarkError("final non-Home debloat attestation failed")
                    self.restoration["debloat_attestation_output"] = debloat
                self.boot_probe("final restoration boot probe", allow_read_retry=True)
                self.restoration.update(
                    home_state=final_state,
                    theme=self.starting_theme,
                    managed_attestation_output=managed,
                )
                tv_verified = True
            except BaseException as exc:
                failures.append(f"Home restoration: {type(exc).__name__}: {exc}")
        elif self.transport is not None:
            self.restoration["tv_reason"] = "setup did not establish enough state for final Home attestation"

        local_verified = False
        if self.directory is not None and (self.local_evidence or self.local_absences):
            try:
                final_directories: dict[str, dict[str, Any]] = {}
                for label, expected in self.local_directories.items():
                    _, record = describe_private_real_directory(
                        Path(expected["path"]), f"final existing owner {label} directory"
                    )
                    final_directories[label] = record
                self.restoration["local_directories_final"] = final_directories
                if final_directories != self.local_directories:
                    raise BenchmarkError("a snapshotted local state directory changed during the benchmark")
                final_evidence: dict[str, dict[str, Any]] = {}
                for name in self.local_evidence:
                    _, record = read_local_evidence(self.directory / name, self.directory)
                    final_evidence[name] = record
                self.restoration["local_evidence_final"] = final_evidence
                if final_evidence != self.local_evidence:
                    raise BenchmarkError("a snapshotted local evidence file changed during the benchmark")
                present = [name for name in self.local_absences if path_lexists(self.directory / name)]
                self.restoration["required_local_absences_final"] = {
                    name: name not in present for name in self.local_absences
                }
                if present:
                    raise BenchmarkError(f"required-absent local evidence appeared: {present}")
                local_verified = True
            except BaseException as exc:
                failures.append(f"local evidence verification: {type(exc).__name__}: {exc}")
        elif self.directory is None:
            self.restoration["local_evidence_reason"] = "state directory was never established"
        self.restoration["tv_verified"] = tv_verified
        self.restoration["local_evidence_verified"] = local_verified
        self.restoration["failures"] = failures
        self.restoration["verified"] = tv_verified and local_verified and not failures
        self.journal.append("final_restoration", **self.restoration)
        if failures:
            raise BenchmarkError("; ".join(failures))

    def summary(self, status: str) -> dict[str, Any]:
        cold_home = getattr(self.options, "cold_home", False)

        def metric_median(values: Iterable[Any]) -> float | None:
            available = [
                value
                for value in values
                if isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
            ]
            return statistics.median(available) if available else None

        by_condition: dict[str, dict[str, list[float]]] = {
            condition: {
                "cold_start_to_opaque_wall_ms": [],
                "cold_start_to_opaque_uptime_ms": [],
                "cold_start_dispatch_to_return_wall_ms": [],
                "cold_start_dispatch_to_return_uptime_ms": [],
                "home_to_opaque_wall_ms": [],
                "home_to_opaque_uptime_ms": [],
                "client_key_up_to_first_hwc_commit_ms": [],
                "marker_to_first_post_key_up_hwc_commit_ms": [],
                "endpoint_csfs_home_media_pss_kb": [],
                "endpoint_csfs_home_media_rss_kb": [],
                "endpoint_csfs_home_media_swap_kb": [],
                "endpoint_system_mem_available_kb": [],
                "endpoint_system_swap_used_kb": [],
                "system_busy_percent": [],
                "csfs_cpu_one_core_percent": [],
                "home_media_cpu_one_core_percent": [],
                "end_csfs_home_media_pss_kb": [],
                "end_csfs_home_media_rss_kb": [],
                "end_csfs_home_media_swap_kb": [],
                "end_system_mem_available_kb": [],
                "end_system_swap_used_kb": [],
                **{
                    f"interval_{counter}_{suffix}": []
                    for counter in VMSTAT_INTERVAL_KEYS
                    for suffix in ("delta", "per_second")
                },
            }
            for condition in ("stock", "managed")
        }
        for phase in self.phases:
            bucket = by_condition[phase["condition"]]
            for trial in phase["trials"]:
                if "cold_start_to_opaque_uptime_ms" in trial["home"]:
                    for metric in (
                        "cold_start_to_opaque_wall_ms",
                        "cold_start_dispatch_to_return_wall_ms",
                    ):
                        value = trial["home"].get(metric)
                        if (
                            isinstance(value, (int, float))
                            and not isinstance(value, bool)
                            and math.isfinite(value)
                        ):
                            bucket[metric].append(value)
                    bucket["cold_start_to_opaque_uptime_ms"].append(
                        trial["home"]["cold_start_to_opaque_uptime_ms"]
                    )
                    bucket["cold_start_dispatch_to_return_uptime_ms"].append(
                        trial["home"]["cold_start_dispatch_to_return_uptime_ms"]
                    )
                    combined = trial["home"]["endpoint_combined_process_memory_kb"]
                    bucket["endpoint_csfs_home_media_pss_kb"].append(combined["Pss"])
                    bucket["endpoint_csfs_home_media_rss_kb"].append(combined["Rss"])
                    bucket["endpoint_csfs_home_media_swap_kb"].append(combined["Swap"])
                    endpoint_system = trial["home"]["endpoint_system_memory_kb"]
                    bucket["endpoint_system_mem_available_kb"].append(
                        endpoint_system["MemAvailable"]
                    )
                    bucket["endpoint_system_swap_used_kb"].append(
                        endpoint_system["SwapUsed"]
                    )
                else:
                    bucket["home_to_opaque_wall_ms"].append(
                        trial["home"]["home_to_opaque_wall_ms"]
                    )
                    bucket["home_to_opaque_uptime_ms"].append(
                        trial["home"]["home_to_opaque_uptime_ms"]
                    )
                if "direction" in trial:
                    bucket["client_key_up_to_first_hwc_commit_ms"].append(
                        trial["direction"]["client_key_up_to_first_hwc_commit_ms"]
                    )
                    bucket["marker_to_first_post_key_up_hwc_commit_ms"].append(
                        trial["direction"]["marker_to_first_post_key_up_hwc_commit_ms"]
                    )
            interval = phase["process_interval"]
            if interval is None:
                continue
            bucket["system_busy_percent"].append(interval["system_busy_percent"])
            bucket["csfs_cpu_one_core_percent"].append(
                interval["processes"]["csfs"]["cpu_one_core_percent"]
            )
            bucket["home_media_cpu_one_core_percent"].append(
                interval["processes"]["home_media"]["cpu_one_core_percent"]
            )
            combined = interval["end_combined_process_memory_kb"]
            bucket["end_csfs_home_media_pss_kb"].append(combined["Pss"])
            bucket["end_csfs_home_media_rss_kb"].append(combined["Rss"])
            bucket["end_csfs_home_media_swap_kb"].append(combined["Swap"])
            system_memory = interval["end_system_memory_kb"]
            bucket["end_system_mem_available_kb"].append(system_memory["MemAvailable"])
            bucket["end_system_swap_used_kb"].append(system_memory["SwapUsed"])
            for counter in VMSTAT_INTERVAL_KEYS:
                selected = interval["selected_vmstat"][counter]
                bucket[f"interval_{counter}_delta"].append(selected["delta"])
                bucket[f"interval_{counter}_per_second"].append(selected["per_second"])
        aggregate = {}
        for condition, metrics in by_condition.items():
            if cold_home:
                metrics = {
                    metric: values
                    for metric, values in metrics.items()
                    if metric not in ("home_to_opaque_wall_ms", "home_to_opaque_uptime_ms")
                }
            aggregate[condition] = {
                metric: distribution(values) for metric, values in metrics.items()
            }
        orders = [
            condition_order_for_block(block, self.options.protocol)
            for block in range(self.options.blocks)
        ]
        block_differences: list[dict[str, Any]] = []
        adjacent_phase_pair_differences: list[dict[str, Any]] = []
        for block, expected_order in enumerate(orders):
            block_phases = sorted(
                (phase for phase in self.phases if phase["block"] == block),
                key=lambda phase: phase["position"],
            )
            observed = [
                (phase["position"], phase["condition"]) for phase in block_phases
            ]
            if observed != list(enumerate(expected_order)):
                continue
            item: dict[str, Any] = {"block": block}
            if cold_home:
                compared_metrics = [
                    ("cold_start_to_opaque_uptime_ms", "home"),
                    ("cold_start_dispatch_to_return_uptime_ms", "home"),
                    ("cold_start_to_opaque_wall_ms", "home"),
                    ("cold_start_dispatch_to_return_wall_ms", "home"),
                ]
            else:
                compared_metrics = [("home_to_opaque_wall_ms", "home")]
                compared_metrics.append(
                    ("client_key_up_to_first_hwc_commit_ms", "direction")
                )
            for metric, source in compared_metrics:
                medians: dict[str, float | None] = {}
                for condition in ("stock", "managed"):
                    values = [
                        trial[source].get(metric)
                        for phase in block_phases
                        if phase["condition"] == condition
                        for trial in phase["trials"]
                    ]
                    medians[condition] = metric_median(values)
                stock_median = medians["stock"]
                managed_median = medians["managed"]
                item[f"{metric}_stock_minus_managed"] = (
                    stock_median - managed_median
                    if stock_median is not None and managed_median is not None
                    else None
                )
            block_differences.append(item)
            if cold_home and self.options.protocol == "mirrored":
                for first_position in (0, 2):
                    pair_phases = block_phases[first_position : first_position + 2]
                    pair_metrics = (
                        "cold_start_to_opaque_uptime_ms",
                        "cold_start_dispatch_to_return_uptime_ms",
                        "cold_start_to_opaque_wall_ms",
                        "cold_start_dispatch_to_return_wall_ms",
                    )
                    phase_medians = {
                        phase["condition"]: {
                            metric: metric_median(
                                trial["home"].get(metric)
                                for trial in phase["trials"]
                            )
                            for metric in pair_metrics
                        }
                        for phase in pair_phases
                    }
                    pair_item: dict[str, Any] = {
                        "block": block,
                        "positions": [first_position, first_position + 1],
                        "order": f"{pair_phases[0]['condition']}-first",
                        "phase_medians_ms": phase_medians,
                    }
                    for metric in pair_metrics:
                        stock_median = phase_medians["stock"][metric]
                        managed_median = phase_medians["managed"][metric]
                        pair_item[f"{metric}_stock_minus_managed"] = (
                            stock_median - managed_median
                            if stock_median is not None
                            and managed_median is not None
                            else None
                        )
                    adjacent_phase_pair_differences.append(pair_item)
        if cold_home:
            phase_process_identity = [
                {
                    "block": phase["block"],
                    "position": phase["position"],
                    "condition": phase["condition"],
                    "measured_csfs_processes": [
                        trial["home"]["csfs"] for trial in phase["trials"]
                    ],
                    "measured_home_media_processes": [
                        trial["home"]["home_media"] for trial in phase["trials"]
                    ],
                }
                for phase in self.phases
            ]
        else:
            phase_process_identity = [
                {
                    "block": phase["block"],
                    "position": phase["position"],
                    "condition": phase["condition"],
                    "processes": {
                        label: {
                            "pid": detail["pid"],
                            "start_ticks": detail["start_ticks"],
                        }
                        for label, detail in phase["process_interval"]["processes"].items()
                    },
                }
                for phase in self.phases
            ]
        endpoint_limit = (
            "Renderer restart timing ends at the first observed sole-opaque CSFS window, not when photons or all content are complete."
            if cold_home
            else "Home timing ends when CSFS is the sole opaque top window, not when photons or all content are complete."
        )
        interpretation_limits = [
            "Same boot and one television; no cross-device or cross-boot inference.",
            "Stock means only the Samsung Home surface was restored; all other managed debloat controls stayed fixed.",
            endpoint_limit,
            "The benchmark reports descriptive distributions and within-block stock-minus-managed differences, not statistical significance.",
        ]
        if cold_home:
            interpretation_limits.insert(
                3,
                "Cold mode uses monotonic TV uptime from renderer start dispatch to the first observed sole-opaque CSFS window as its primary timing; wall-clock timings remain diagnostics, and successful app_launcher return is secondary.",
            )
        else:
            interpretation_limits[3:3] = [
                "Directional timing ends at the first exact HWC commit after the CSFS key-up; it is a compositor response bound.",
                f"CPU and fault intervals include the enforced {MINIMUM_TLS_COMMAND_GAP_S:.2f}-second host gaps between TLS commands; TV-side latency metrics do not.",
            ]
        managed_candidate = getattr(
            self,
            "managed_candidate",
            self.target.get("managed_candidate", {}),
        )
        release_gate = release_gate_report(
            bool(getattr(self.options, "release_gate", False)),
            status,
            self.options,
            aggregate,
            self.phases,
            block_differences,
            adjacent_phase_pair_differences,
            managed_candidate,
            self.restoration,
            self.errors,
        )
        return {
            "schema": SCHEMA,
            "run_id": self.journal.run_id,
            "status": status,
            "finished_at_utc": utc_now(),
            "raw_jsonl": str(self.raw_path),
            "summary_json": str(self.summary_path),
            "target": self.target,
            "managed_candidate": managed_candidate,
            "design": {
                "trial_mode": "cold_renderer_restart" if cold_home else "source_reset_full",
                "primary_metric": (
                    "cold_start_to_opaque_uptime_ms"
                    if cold_home
                    else "home_to_opaque_wall_ms"
                ),
                "secondary_metric": (
                    "cold_start_dispatch_to_return_uptime_ms"
                    if cold_home
                    else "client_key_up_to_first_hwc_commit_ms"
                ),
                "wall_clock_diagnostic_metrics": (
                    [
                        "cold_start_to_opaque_wall_ms",
                        "cold_start_dispatch_to_return_wall_ms",
                    ]
                    if cold_home
                    else ["home_to_opaque_wall_ms"]
                ),
                "protocol": self.options.protocol,
                "condition_A": "stock Home surface with the managed bundle retained",
                "condition_B": "managed source Home surface",
                "order_by_block": [list(order) for order in orders],
                "blocks_requested": self.options.blocks,
                "phases_per_block": len(orders[0]),
                "phases_requested": sum(len(order) for order in orders),
                "warmups_per_phase_discarded": self.options.warmups,
                "trials_per_phase": self.options.trials,
                "poll_ms": self.options.poll_ms,
                "opaque_timeout_s": decimal_text(self.options.opaque_timeout_s),
                "source_opaque_settle_s": (
                    None if cold_home else decimal_text(self.options.source_settle_s)
                ),
                "trace_window_ms": None if cold_home else self.options.trace_window_ms,
                "phase_settle_s": decimal_text(self.options.settle_s),
                "minimum_tls_command_gap_s": MINIMUM_TLS_COMMAND_GAP_S,
                "read_only_maximum_attempts_per_command": READ_ONLY_MAX_ATTEMPTS,
                "read_only_retry_delays_s": list(READ_ONLY_RETRY_DELAYS_S),
            },
            "completed_phases": len(self.phases),
            "aggregate": aggregate,
            "within_block_median_differences_ms": block_differences,
            "within_block_difference_complete_blocks": [
                item["block"] for item in block_differences
            ],
            "adjacent_phase_pair_median_differences_ms": (
                adjacent_phase_pair_differences
            ),
            "phase_process_identity": phase_process_identity,
            "restoration": self.restoration,
            "errors": self.errors,
            "release_gate": release_gate,
            "interpretation_limits": interpretation_limits,
        }


def validate_output_directory(directory: Path) -> Path:
    expanded = directory.expanduser()
    if path_lexists(expanded) and expanded.is_symlink():
        raise BenchmarkError("benchmark output directory must not be a symlink")
    candidate = expanded.resolve(strict=False)
    default = DEFAULT_OUTPUT_DIRECTORY.resolve(strict=False)
    if candidate == default:
        ignore_path = DEFAULT_OUTPUT_DIRECTORY.parent / ".gitignore"
        try:
            ignored = {
                line.strip() for line in ignore_path.read_text(encoding="utf-8").splitlines()
            }
        except OSError as exc:
            raise BenchmarkError(f"cannot verify the default private-results ignore rule: {exc}") from exc
        if "results/" not in ignored:
            raise BenchmarkError("the default benchmark results directory is not protected by .gitignore")
        return candidate
    for ancestor in (candidate, *candidate.parents):
        if path_lexists(ancestor / ".git"):
            raise BenchmarkError(
                "a custom --output-directory must be outside every Git checkout; "
                "use the ignored benchmarks/results default or a separate private path"
            )
    return candidate


def prepare_output(directory: Path) -> tuple[str, Path, Path]:
    directory = validate_output_directory(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink() or not directory.is_dir():
        raise BenchmarkError("benchmark output directory must be a real directory")
    os.chmod(directory, 0o700)
    run_id = uuid.uuid4().hex
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = f"home-benchmark-{stamp}-{run_id[:8]}"
    return run_id, directory / f"{prefix}.jsonl", directory / f"{prefix}.summary.json"


def write_summary_exclusive(path: Path, summary: dict[str, Any]) -> None:
    encoded = (
        json.dumps(summary, indent=2, sort_keys=True, allow_nan=False) + "\n"
    ).encode("utf-8")
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd: int | None = None
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        view = memoryview(encoded)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("summary write made no progress")
            view = view[written:]
        os.fsync(fd)
        os.close(fd)
        fd = None
        os.link(temporary, path)
    finally:
        if fd is not None:
            os.close(fd)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    directory_fd = os.open(path.parent, directory_flags)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def validate_args(args: argparse.Namespace) -> Options:
    if args.protocol not in PROTOCOLS:
        raise BenchmarkError(f"--protocol must be one of: {', '.join(PROTOCOLS)}")
    expected_managed_dll_sha256 = args.expect_managed_dll_sha256
    if expected_managed_dll_sha256 is not None:
        expected_managed_dll_sha256 = expected_managed_dll_sha256.lower()
        if re.fullmatch(r"[0-9a-f]{64}", expected_managed_dll_sha256) is None:
            raise BenchmarkError(
                "--expect-managed-dll-sha256 must be exactly 64 hexadecimal characters"
            )
    expected_starting_theme = args.expect_starting_theme
    if (
        expected_starting_theme is not None
        and expected_starting_theme not in home.THEMES
    ):
        raise BenchmarkError(
            "--expect-starting-theme must be one of: " + ", ".join(home.THEMES)
        )
    if not 1 <= args.blocks <= 10:
        raise BenchmarkError("--blocks must be between 1 and 10")
    if args.cold_home:
        if args.protocol == "paired" and args.blocks != 1:
            raise BenchmarkError(
                "--cold-home with --protocol paired requires exactly one block"
            )
        if args.warmups != 1:
            raise BenchmarkError("--cold-home requires exactly one discarded warmup")
        if not 1 <= args.trials <= 20:
            raise BenchmarkError("--trials must be between 1 and 20 in --cold-home mode")
    elif not 2 <= args.trials <= 20 or args.trials % 2:
        raise BenchmarkError("--trials must be an even number between 2 and 20")
    if not 1 <= args.warmups <= 10:
        raise BenchmarkError("--warmups must be between 1 and 10")
    if args.release_gate:
        if not args.cold_home or args.protocol != "mirrored":
            raise BenchmarkError(
                "--release-gate requires --cold-home --protocol mirrored"
            )
        if args.blocks < RELEASE_GATE_MINIMUM_BLOCKS:
            raise BenchmarkError(
                f"--release-gate requires at least {RELEASE_GATE_MINIMUM_BLOCKS} blocks"
            )
        if args.trials < RELEASE_GATE_MINIMUM_TRIALS_PER_PHASE:
            raise BenchmarkError(
                "--release-gate requires at least "
                f"{RELEASE_GATE_MINIMUM_TRIALS_PER_PHASE} measured trials per phase"
            )
        if expected_managed_dll_sha256 is None or expected_starting_theme is None:
            raise BenchmarkError(
                "--release-gate requires --expect-managed-dll-sha256 and "
                "--expect-starting-theme"
            )
    if not 10 <= args.poll_ms <= 250:
        raise BenchmarkError("--poll-ms must be between 10 and 250")
    if not args.opaque_timeout.is_finite() or not Decimal("0.5") <= args.opaque_timeout <= Decimal("10"):
        raise BenchmarkError("--opaque-timeout must be between 0.5 and 10 seconds")
    if not args.source_settle.is_finite() or not Decimal("0.05") <= args.source_settle <= Decimal("2"):
        raise BenchmarkError("--source-settle must be between 0.05 and 2 seconds")
    if not 100 <= args.trace_window_ms <= 2000:
        raise BenchmarkError("--trace-window-ms must be between 100 and 2000")
    if not args.settle.is_finite() or not Decimal("0") <= args.settle <= Decimal("60"):
        raise BenchmarkError("--settle must be between 0 and 60 seconds")
    if not math.isfinite(args.timeout) or not 20 <= args.timeout <= 120:
        raise BenchmarkError("--timeout must be between 20 and 120 seconds")
    if args.cold_home:
        required_timeout = float(args.opaque_timeout * 3) + 5.0
        timeout_components = "three cold-trial poll windows and 5 seconds of command overhead"
    else:
        required_timeout = (
            float(args.opaque_timeout * 2 + args.source_settle)
            + args.trace_window_ms / 1000.0
            + 5.0
        )
        timeout_components = (
            "two opaque-poll windows, source settle, trace window, "
            "and 5 seconds of command overhead"
        )
    if args.timeout <= required_timeout:
        raise BenchmarkError(
            f"--timeout must exceed {timeout_components} "
            f"({required_timeout:.3f}s for these arguments)"
        )
    state_root = args.state_root
    if args.existing_owner_state:
        if state_root is None:
            raise BenchmarkError("--existing-owner-state requires an explicit --state-root")
        address = private_ipv4(args.tv)
        state_root, _ = validate_existing_owner_layout(address, state_root)
    output_directory = validate_output_directory(args.output_directory)
    return Options(
        tv=args.tv,
        state_root=state_root,
        existing_owner_state=args.existing_owner_state,
        output_directory=output_directory,
        protocol=args.protocol,
        blocks=args.blocks,
        trials=args.trials,
        warmups=args.warmups,
        poll_ms=args.poll_ms,
        opaque_timeout_s=args.opaque_timeout,
        source_settle_s=args.source_settle,
        trace_window_ms=args.trace_window_ms,
        settle_s=args.settle,
        transport_timeout_s=args.timeout,
        cold_home=args.cold_home,
        expected_managed_dll_sha256=expected_managed_dll_sha256,
        expected_starting_theme=expected_starting_theme,
        release_gate=args.release_gate,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tv", required=True, help="one literal private IPv4 address")
    parser.add_argument("--state-root", type=Path, help="existing private installer state parent")
    parser.add_argument(
        "--existing-owner-state",
        action="store_true",
        help="explicit migration mode for pinned owner state with no installer journals",
    )
    parser.add_argument(
        "--output-directory",
        type=Path,
        default=DEFAULT_OUTPUT_DIRECTORY,
        help="private destination for one raw JSONL and one summary JSON",
    )
    parser.add_argument(
        "--protocol",
        choices=PROTOCOLS,
        default="paired",
        help="paired low-churn blocks or advanced mirrored four-position blocks",
    )
    parser.add_argument("--blocks", type=int, default=1, help="number of protocol blocks")
    parser.add_argument(
        "--trials",
        type=int,
        default=4,
        help="measured trials per condition position; full mode requires an even count",
    )
    parser.add_argument("--warmups", type=int, default=1, help="discarded full warmup trials per condition position")
    parser.add_argument(
        "--cold-home",
        action="store_true",
        help="cold CSFS renderer restart trials; paired uses one block and mirrored supports multiple blocks",
    )
    parser.add_argument(
        "--expect-managed-dll-sha256",
        help=f"refuse before benchmarking unless the managed {MANAGED_PRIMARY_DLL} has this SHA-256",
    )
    parser.add_argument(
        "--expect-starting-theme",
        help="refuse before benchmarking unless managed Home starts with this exact theme",
    )
    parser.add_argument(
        "--release-gate",
        action="store_true",
        help="exit nonzero unless a publication-strength cold mirrored result passes",
    )
    parser.add_argument("--poll-ms", type=int, default=25, help="fixed opaque-predicate sleep between polls")
    parser.add_argument("--opaque-timeout", type=Decimal, default=Decimal("6"), help="endpoint timeout in seconds")
    parser.add_argument(
        "--source-settle",
        type=Decimal,
        default=Decimal("0.25"),
        help="TV-side sole-opaque source settle before each Home key",
    )
    parser.add_argument("--trace-window-ms", type=int, default=400, help="bounded directional ttrace window")
    parser.add_argument("--settle", type=Decimal, default=Decimal("2"), help="host-side settle delay after a condition transition")
    parser.add_argument("--timeout", type=float, default=60, help="pinned TLS command timeout")
    parser.add_argument("--execute", action="store_true", help="contact and temporarily mutate the owned TV")
    return parser


def print_plan(options: Options) -> None:
    cold_home = getattr(options, "cold_home", False)
    orders = [
        condition_order_for_block(block, options.protocol)
        for block in range(options.blocks)
    ]
    total_phases = sum(len(order) for order in orders)
    total_trials = total_phases * options.trials
    total_warmups = total_phases * options.warmups
    order_description = " / ".join(", ".join(order) for order in dict.fromkeys(orders))
    print("DRY RUN: the benchmark will:")
    state_description = (
        "explicit journal-free existing owner migration state"
        if options.existing_owner_state
        else "installer journal-backed state"
    )
    print(f"  1. Lock and validate {state_description}, target identity, root transport, boot ID and managed Home.")
    expected_dll = getattr(options, "expected_managed_dll_sha256", None)
    expected_theme = getattr(options, "expected_starting_theme", None)
    if expected_dll is not None or expected_theme is not None:
        print(
            "     Refuse before benchmarking unless the managed candidate matches "
            f"DLL SHA-256 {expected_dll or '(not constrained)'} and starting theme "
            f"{expected_theme or '(not constrained)'}."
        )
    if cold_home:
        print("  2. Require the public API PowerState to be on; directional tracing is not used.")
    else:
        print("  2. Force key_input_ttrace to its documented disabled precondition and preserve tracing_on.")
    print(
        f"  3. Run {options.blocks} {options.protocol} block(s) in {order_description} order, "
        f"{options.warmups} discarded warmups and {options.trials} measured trials per position "
        f"across {total_phases} phases ({total_warmups} warmups, {total_trials} measured)."
    )
    print("  4. Restore stock Home only through the retained hash-checked rollback and postrollback scripts; keep the managed bundle and local state evidence.")
    print("  5. Resume managed Home only through the retained hash-checked apply script.")
    if cold_home:
        print("  6. For every sample, kill CSFS, prove its exact cmdline absent, time cold-start dispatch to app_launcher return and first sole-opaque observation, prove a fresh stable PID/start time and UID 5001, and capture endpoint memory without input injection.")
    else:
        print("  6. Record TV-side Home-to-opaque timings, directional ttrace, raw /proc data and delta-derived CPU.")
    print("  7. Restore managed Home, the starting theme, tracing_on, and disabled key trace logging in a finalizer.")
    print(f"  8. Keep at least {MINIMUM_TLS_COMMAND_GAP_S:.2f}s between TLS commands without retrying mutations or measurements.")
    print(f"  9. Append private JSONL and write one summary JSON under {options.output_directory}.")
    if getattr(options, "release_gate", False):
        print(
            "     Enforce the opt-in release gate: complete cold mirrored evidence, "
            "verified restoration, zero errors, managed aggregate median and p95 below "
            "stock, and positive primary effects in every block and adjacent pair."
        )
    print("PRIVATE EVIDENCE: output contains device identity, process details, and raw system counters; keep it access-controlled.")
    print("--execute is required before any TV connection or output file is created.")


def execute(options: Options) -> int:
    run_id, raw_path, summary_path = prepare_output(options.output_directory)
    journal = RawJournal(raw_path, run_id)
    runner = BenchmarkRun(options, journal, raw_path, summary_path)
    primary_error: BaseException | None = None
    restoration_error: BaseException | None = None
    print(f"Raw evidence: {raw_path}")
    print("PRIVATE EVIDENCE: keep the raw JSONL and summary access-controlled.")
    try:
        journal.append("run_started", options={
            "tv": options.tv,
            "state_root": str(options.state_root) if options.state_root else None,
            "existing_owner_state": options.existing_owner_state,
            "protocol": options.protocol,
            "blocks": options.blocks,
            "trials": options.trials,
            "warmups": options.warmups,
            "poll_ms": options.poll_ms,
            "opaque_timeout_s": decimal_text(options.opaque_timeout_s),
            "source_settle_s": decimal_text(options.source_settle_s),
            "trace_window_ms": options.trace_window_ms,
            "settle_s": decimal_text(options.settle_s),
            "transport_timeout_s": options.transport_timeout_s,
            "cold_home": options.cold_home,
            "expected_managed_dll_sha256": getattr(
                options, "expected_managed_dll_sha256", None
            ),
            "expected_starting_theme": getattr(
                options, "expected_starting_theme", None
            ),
            "release_gate": bool(getattr(options, "release_gate", False)),
            "minimum_tls_command_gap_s": MINIMUM_TLS_COMMAND_GAP_S,
            "read_only_maximum_attempts_per_command": READ_ONLY_MAX_ATTEMPTS,
            "read_only_retry_delays_s": list(READ_ONLY_RETRY_DELAYS_S),
        })
        runner.run_all()
    except BaseException as exc:
        primary_error = exc
        runner.record_error("benchmark", exc)
    finally:
        try:
            runner.restore()
        except BaseException as exc:
            restoration_error = exc
            runner.record_error("restoration", exc)
    status = "complete" if primary_error is None and restoration_error is None else "failed"
    summary = runner.summary(status)
    release_gate_failed = (
        summary["release_gate"]["enabled"]
        and summary["release_gate"]["passed"] is not True
    )
    try:
        write_summary_exclusive(summary_path, summary)
        journal.append(
            "run_finished",
            status=status,
            summary_path=str(summary_path),
            release_gate=summary["release_gate"],
        )
    finally:
        journal.close()
    print(f"Summary: {summary_path}")
    if primary_error is not None:
        print(f"home-benchmark: {type(primary_error).__name__}: {primary_error}", file=sys.stderr)
    if restoration_error is not None:
        print(
            f"home-benchmark restoration: {type(restoration_error).__name__}: {restoration_error}",
            file=sys.stderr,
        )
    if release_gate_failed and primary_error is None and restoration_error is None:
        failed = ", ".join(summary["release_gate"]["failed_checks"])
        print(f"home-benchmark release gate: non-passing: {failed}", file=sys.stderr)
    return 0 if status == "complete" and not release_gate_failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        options = validate_args(args)
        if not args.execute:
            print_plan(options)
            return 0
        with cli.device_transaction_lock(options.tv, options.state_root):
            return execute(options)
    except (BenchmarkError, cli.DebloatError, BootstrapError, home.HomeError, TransportError, OSError, TimeoutError) as exc:
        print(f"home-benchmark: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("home-benchmark: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
