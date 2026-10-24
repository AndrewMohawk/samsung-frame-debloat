import base64
import contextlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import types
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from frame_debloat import cli, home

from benchmarks import home_benchmark as benchmark


TEST_BOOT_ID = "11111111-1111-1111-1111-111111111111"


def process_stat_record(pid, start_ticks, comm):
    fields = ["S"] + ["0"] * 18 + [str(start_ticks)] + ["0"] * 8
    return f"{pid} ({comm}) " + " ".join(fields) + "\n"


def process_identity_output(
    csfs_pid=10,
    csfs_start=100,
    home_media_pid=11,
    home_media_start=200,
    csfs_after_start=None,
    home_media_after_start=None,
):
    csfs_after = csfs_start if csfs_after_start is None else csfs_after_start
    home_media_after = (
        home_media_start if home_media_after_start is None else home_media_after_start
    )
    sections = {
        "csfs_stat": process_stat_record(csfs_pid, csfs_start, "Home worker) name"),
        "home_media_stat": process_stat_record(home_media_pid, home_media_start, "HomeMedia"),
        "csfs_stat_after": process_stat_record(csfs_pid, csfs_after, "Home worker) name"),
        "home_media_stat_after": process_stat_record(
            home_media_pid, home_media_after, "HomeMedia"
        ),
    }
    raw = (
        f"PROCESS_IDENTITY_SCHEMA={benchmark.SCHEMA}\n"
        f"BOOT_ID={TEST_BOOT_ID}\n"
        f"CSFS_PID={csfs_pid}\n"
        f"HOME_MEDIA_PID={home_media_pid}\n"
    )
    for name, value in sections.items():
        raw += f"@@BEGIN {name}\n{value}@@END {name}\n"
    return raw


def cold_home_trial_output(
    *,
    wall_start="100.500000000",
    wall_return="100.800000000",
    wall_opaque="101.050000000",
    uptime_start="20.50",
    uptime_return="20.80",
    uptime_opaque="21.05",
):
    return f'''\
TRIAL_SCHEMA={benchmark.SCHEMA}
BOOT_ID_START={TEST_BOOT_ID}
BOOT_ID_END={TEST_BOOT_ID}
POLL_MS=25
POLL_LIMIT=240
OLD_CSFS_PID=10
OLD_CSFS_START_TICKS=100
OLD_CSFS_UIDS=5001:5001:5001:5001
STOP_POLL=0|100.000000000|20.00|0
STOP_POLL=1|100.025000000|20.02|1
CSFS_PID=12
CSFS_START_TICKS=300
CSFS_UIDS=5001:5001:5001:5001
HOME_MEDIA_PID=11
HOME_MEDIA_START_TICKS=200
HOME_MEDIA_UIDS=5001:5001:5001:5001
COLD_START_WALL={wall_start}
COLD_START_UPTIME={uptime_start}
COLD_START_RETURN_WALL={wall_return}
COLD_START_RETURN_UPTIME={uptime_return}
OPAQUE_POLL=0|100.820000000|20.82|0
OPAQUE_POLL=1|{wall_opaque}|{uptime_opaque}|1
SOLE_OPAQUE_WALL={wall_opaque}
SOLE_OPAQUE_UPTIME={uptime_opaque}
ENDPOINT_CSFS_PSS_KB=40
ENDPOINT_CSFS_RSS_KB=60
ENDPOINT_CSFS_SWAP_KB=2
ENDPOINT_HOME_MEDIA_PSS_KB=10
ENDPOINT_HOME_MEDIA_RSS_KB=20
ENDPOINT_HOME_MEDIA_SWAP_KB=1
ENDPOINT_MEM_AVAILABLE_KB=900
ENDPOINT_SWAP_TOTAL_KB=300
ENDPOINT_SWAP_FREE_KB=250
TRIAL_STATUS=ok
'''


class ProcParserTests(unittest.TestCase):
    def test_process_stat_handles_spaces_and_closing_parenthesis_in_comm(self):
        fields = ["S"] + ["0"] * 18 + ["4321"] + ["0"] * 8
        fields[11] = "17"
        fields[12] = "5"
        parsed = benchmark.parse_process_stat("77 (Home worker) name) " + " ".join(fields) + "\n")
        self.assertEqual(parsed["pid"], 77)
        self.assertEqual(parsed["comm"], "Home worker) name")
        self.assertEqual(parsed["utime_ticks"], 17)
        self.assertEqual(parsed["stime_ticks"], 5)
        self.assertEqual(parsed["start_ticks"], 4321)

    def test_process_identity_parser_requires_stable_double_reads(self):
        parsed = benchmark.parse_process_identity(process_identity_output())
        self.assertEqual(parsed["boot_id"], TEST_BOOT_ID)
        self.assertEqual(parsed["processes"]["csfs"], {"pid": 10, "start_ticks": 100})
        self.assertEqual(
            parsed["processes"]["home_media"], {"pid": 11, "start_ticks": 200}
        )
        with self.assertRaisesRegex(benchmark.BenchmarkError, "start ticks changed"):
            benchmark.parse_process_identity(
                process_identity_output(csfs_after_start=101)
            )

    def test_cpu_derivation_requires_same_process_identity(self):
        before = {
            "boot_id": "11111111-1111-1111-1111-111111111111",
            "uptime_seconds": "10.00",
            "system_cpu": {"total_ticks": 1000, "idle_ticks": 400, "cpu_count": 4},
            "meminfo_kb": {"MemAvailable": 900, "SwapTotal": 300, "SwapFree": 250},
            "vmstat": {"pgfault": 100, "pgmajfault": 5, "pswpin": 2, "pswpout": 3},
            "processes": {
                "csfs": {"pid": 10, "start_ticks": 5, "utime_ticks": 10, "stime_ticks": 2, "status_kb": {}, "smaps_rollup_kb": {"Pss": 40, "Rss": 60, "Swap": 2}},
                "home_media": {"pid": 11, "start_ticks": 6, "utime_ticks": 2, "stime_ticks": 1, "status_kb": {}, "smaps_rollup_kb": {"Pss": 10, "Rss": 20, "Swap": 1}},
            },
        }
        after = {
            **before,
            "uptime_seconds": "12.00",
            "system_cpu": {"total_ticks": 1400, "idle_ticks": 500, "cpu_count": 4},
            "meminfo_kb": {"MemAvailable": 800, "SwapTotal": 300, "SwapFree": 225},
            "vmstat": {"pgfault": 125, "pgmajfault": 7, "pswpin": 6, "pswpout": 9},
            "processes": {
                "csfs": {**before["processes"]["csfs"], "utime_ticks": 20, "smaps_rollup_kb": {"Pss": 45, "Rss": 65, "Swap": 3}},
                "home_media": {**before["processes"]["home_media"], "stime_ticks": 5, "smaps_rollup_kb": {"Pss": 15, "Rss": 25, "Swap": 2}},
            },
        }
        result = benchmark.derive_interval(before, after)
        self.assertEqual(result["system_busy_percent"], 75.0)
        self.assertEqual(result["processes"]["csfs"]["cpu_ticks_delta"], 10)
        self.assertEqual(result["processes"]["csfs"]["cpu_one_core_percent"], 10.0)
        self.assertEqual(result["vmstat_delta"]["pgfault"], 25)
        self.assertEqual(result["selected_vmstat"]["pgfault"], {"delta": 25, "per_second": 12.5})
        self.assertEqual(result["end_combined_process_memory_kb"], {"Pss": 60, "Rss": 90, "Swap": 5})
        self.assertEqual(result["end_system_memory_kb"], {"MemAvailable": 800, "SwapUsed": 75})
        after["processes"]["csfs"]["start_ticks"] = 7
        with self.assertRaisesRegex(benchmark.BenchmarkError, "identity changed"):
            benchmark.derive_interval(before, after)

    def test_kb_parser_excludes_unitless_rows(self):
        raw = "MemAvailable: 1234 kB\nHugePages_Total: 0\nThreads: 19\n"
        self.assertEqual(benchmark.parse_key_value_counters(raw, "kB"), {"MemAvailable": 1234})
        self.assertEqual(
            benchmark.parse_unitless_counters("pgfault 7\nMemAvailable: 1234 kB\n"),
            {"pgfault": 7},
        )


class TraceParserTests(unittest.TestCase):
    SAMPLE = """\
sh-22500 ( 22500) ... 276268.421084: 0xc00ece00: FRAME_RIGHT_BEGIN
DN_sung.tv.csfs-23821 ... 276268.465357: 0xc00ece00: B| 23821|INPUT:PROFILER: key down: name: Right
enlightenment-209 ... 276268.480000: 0xc00ece00: DS:e_hwc_windows_commit_handler
input-thread-543 ... 276268.504928: 0xc00ece00: INPUT:SERVER:wl_keyboard_send_key:RELEASE:Right
DN_sung.tv.csfs-23821 ... 276268.505649: 0xc00ece00: B| 23821|INPUT:PROFILER: key up: name: Right
enlightenment-209 ... 276268.507317: 0xc00ece00: DS:e_hwc_windows_commit
sh-22500 ( 22500) ... 276268.815033: 0xc00ece00: FRAME_RIGHT_END
"""

    def test_direction_trace_uses_csfs_key_up_and_exact_commit(self):
        result = benchmark.parse_direction_trace(self.SAMPLE, "Right")
        self.assertAlmostEqual(result["client_key_up_to_first_hwc_commit_ms"], 1.668, places=6)
        self.assertAlmostEqual(result["marker_to_client_key_down_ms"], 44.273, places=6)
        self.assertNotIn("server_press_to_first_hwc_commit_ms", result)

    def test_direction_trace_rejects_missing_exact_commit(self):
        with self.assertRaisesRegex(benchmark.BenchmarkError, "no exact HWC commit"):
            benchmark.parse_direction_trace(
                self.SAMPLE.replace("DS:e_hwc_windows_commit\n", "DS:e_hwc_windows_commit_handler\n"),
                "Right",
            )


class HomeTrialParserTests(unittest.TestCase):
    def test_home_trial_retains_wall_and_uptime_detection_bounds(self):
        raw = """\
TRIAL_SCHEMA=1
POLL_MS=25
POLL_LIMIT=240
SOURCE_SETTLE_SECONDS=0.25
RESET_POLL=0|100.000000000|20.00|0
RESET_POLL=1|100.030000000|20.03|1
SOURCE_READY_WALL=100.030000000
SOURCE_READY_UPTIME=20.03
HOME_KEY_WALL=101.000000000
HOME_KEY_UPTIME=21.00
HOME_POLL=0|101.020000000|21.02|0
HOME_POLL=1|101.050000000|21.05|1
HOME_OPAQUE_WALL=101.050000000
HOME_OPAQUE_UPTIME=21.05
TRIAL_STATUS=ok
"""
        result = benchmark.parse_home_trial(raw)
        self.assertEqual(result["home_to_opaque_wall_ms"], 50.0)
        self.assertEqual(result["home_to_opaque_uptime_ms"], 50.0)
        self.assertEqual(result["source_settle_seconds"], "0.25")
        self.assertEqual(len(result["home_polls"]), 2)

    def test_cold_home_trial_requires_fresh_identity_and_start_return_bounds(self):
        raw = cold_home_trial_output()
        result = benchmark.parse_cold_home_trial(raw)
        self.assertEqual(
            result["old_csfs"],
            {"pid": 10, "start_ticks": 100, "uids": [5001] * 4},
        )
        self.assertEqual(
            result["csfs"],
            {"pid": 12, "start_ticks": 300, "uids": [5001] * 4},
        )
        self.assertEqual(result["cold_start_to_opaque_wall_ms"], 550.0)
        self.assertEqual(result["cold_start_dispatch_to_return_wall_ms"], 300.0)
        self.assertTrue(result["wall_clock_order_valid"])
        self.assertNotIn("home_to_opaque_wall_ms", result)
        self.assertEqual(len(result["opaque_polls"]), 2)
        self.assertEqual(
            result["endpoint_combined_process_memory_kb"],
            {"Pss": 50, "Rss": 80, "Swap": 3},
        )
        self.assertEqual(
            result["endpoint_system_memory_kb"],
            {"MemAvailable": 900, "SwapUsed": 50, "SwapTotal": 300, "SwapFree": 250},
        )
        with self.assertRaisesRegex(benchmark.BenchmarkError, "fresh CSFS"):
            benchmark.parse_cold_home_trial(
                raw.replace("CSFS_PID=12", "CSFS_PID=10").replace(
                    "CSFS_START_TICKS=300", "CSFS_START_TICKS=100"
                )
            )
        with self.assertRaisesRegex(benchmark.BenchmarkError, "UID 5001"):
            benchmark.parse_cold_home_trial(
                raw.replace("CSFS_UIDS=5001:5001:5001:5001", "CSFS_UIDS=0:0:0:0")
            )
        with self.assertRaisesRegex(benchmark.BenchmarkError, "SwapFree exceeded"):
            benchmark.parse_cold_home_trial(
                raw.replace("ENDPOINT_SWAP_FREE_KB=250", "ENDPOINT_SWAP_FREE_KB=301")
            )

    def test_cold_home_trial_enforces_monotonic_timestamp_order(self):
        result = benchmark.parse_cold_home_trial(cold_home_trial_output())
        self.assertEqual(result["cold_start_to_opaque_uptime_ms"], 550.0)
        self.assertEqual(result["cold_start_dispatch_to_return_uptime_ms"], 300.0)

        with self.assertRaisesRegex(
            benchmark.BenchmarkError, "launcher return preceded its dispatch"
        ):
            benchmark.parse_cold_home_trial(
                cold_home_trial_output(uptime_return="20.49")
            )
        with self.assertRaisesRegex(
            benchmark.BenchmarkError, "endpoint preceded launcher return"
        ):
            benchmark.parse_cold_home_trial(
                cold_home_trial_output(uptime_opaque="20.79")
            )

    def test_cold_home_trial_nulls_backward_wall_clock_diagnostics(self):
        result = benchmark.parse_cold_home_trial(
            cold_home_trial_output(wall_opaque="100.700000000")
        )
        self.assertFalse(result["wall_clock_order_valid"])
        self.assertIsNone(result["cold_start_to_opaque_wall_ms"])
        self.assertIsNone(result["cold_start_dispatch_to_return_wall_ms"])
        self.assertEqual(result["cold_start_to_opaque_uptime_ms"], 550.0)
        self.assertEqual(result["cold_start_dispatch_to_return_uptime_ms"], 300.0)

    def test_cold_home_trial_nulls_every_nonfinite_wall_clock_diagnostic(self):
        for field in ("wall_start", "wall_return", "wall_opaque"):
            for value in ("NaN", "+Infinity", "-Infinity"):
                with self.subTest(field=field, value=value):
                    result = benchmark.parse_cold_home_trial(
                        cold_home_trial_output(**{field: value})
                    )
                    self.assertFalse(result["wall_clock_order_valid"])
                    self.assertIsNone(result["cold_start_to_opaque_wall_ms"])
                    self.assertIsNone(
                        result["cold_start_dispatch_to_return_wall_ms"]
                    )
                    self.assertEqual(
                        result["cold_start_to_opaque_uptime_ms"], 550.0
                    )
                    self.assertEqual(
                        result["cold_start_dispatch_to_return_uptime_ms"], 300.0
                    )
                    raw_event = {"kind": "cold_home_trial", "metrics": result}
                    self.assertEqual(
                        json.loads(json.dumps(raw_event, allow_nan=False)),
                        raw_event,
                    )


class GeneratedShellTests(unittest.TestCase):
    def test_generated_probe_shell_is_posix_syntax(self):
        profile = home._profile(
            dict.fromkeys(home.SURFACE_FILES),
            {"identity": "1:2", "uid": 5001, "gid": 1051, "mode": "755", "label": home.CSFS_LABEL},
        )
        scripts = home._script_payloads(profile)
        manifest = cli.load_manifest()
        commands = [
            benchmark.process_identity_command(),
            benchmark.snapshot_command(),
            benchmark.boot_probe_command(),
            benchmark.home_trial_command(25, Decimal("6"), Decimal("0.25")),
            benchmark.cold_home_trial_command(25, Decimal("6")),
            benchmark.cold_home_recovery_command(25, Decimal("6")),
            benchmark.trace_precondition_command(),
            benchmark.trace_restore_command("0"),
            benchmark.direction_trace_command("Right", 400),
            benchmark.suspend_home_command(profile, scripts),
            benchmark.resume_home_command(profile, scripts),
            benchmark.stock_attestation_command(profile),
            benchmark.managed_attestation_command(profile),
            benchmark.existing_owner_status_command(manifest),
        ]
        for command in commands:
            with self.subTest(prefix=command[:40]):
                self.assertNotIn("\0", command)
                result = subprocess.run(
                    ["/bin/sh", "-n"], input=command, text=True, capture_output=True, check=False
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_suspend_retains_exact_live_theme_before_rollback_and_resume_uses_it(self):
        originals = dict.fromkeys(home.SURFACE_FILES)
        originals["frame-home-theme"] = {
            "identity": "1:2",
            "uid": 1234,
            "gid": 2345,
            "mode": "640",
            "label": "Original::Theme",
            "sha256": home._sha(b"cinema\n"),
        }
        profile = home._profile(
            originals,
            {
                "identity": "1:3",
                "uid": 5001,
                "gid": 1051,
                "mode": "755",
                "label": home.CSFS_LABEL,
            },
        )
        scripts = home._script_payloads(profile)
        suspend = benchmark.suspend_home_command(profile, scripts)
        resume = benchmark.resume_home_command(profile, scripts)
        rollback = f'run_checked "$p/home-rollback.sh" {home._sha(scripts["home-rollback.sh"])} "$mutation_token"'
        apply = f'run_checked "$p/home-apply.sh" {home._sha(scripts["home-apply.sh"])} "$mutation_token"'

        retained = 'retained_theme=$(cat "$data/frame-home-theme")'
        temporary = 'retained_theme_temporary="$p/.benchmark-theme.next"'
        reject_stale = 'absent "$retained_theme_temporary"'
        write_temporary = "(umask 077; printf '%s\\n' \"$retained_theme\" > \"$temporary\")"
        replace_theme = 'mv -T "$temporary" "$p/theme"'
        verify_theme = 'test "$(cat "$p/theme")" = "$retained_theme"'
        for line in (
            retained,
            temporary,
            reject_stale,
            write_temporary,
            'metadata_matches "$temporary" 0 0 600 User::Home',
            replace_theme,
            'metadata_matches "$p/theme" 0 0 600 User::Home',
            verify_theme,
        ):
            self.assertIn(line, suspend)
        self.assertLess(suspend.index(retained), suspend.index(rollback))
        self.assertLess(suspend.index(temporary), suspend.index(reject_stale))
        self.assertLess(suspend.index(reject_stale), suspend.index(write_temporary))
        self.assertLess(suspend.index(write_temporary), suspend.index(replace_theme))
        self.assertLess(suspend.index(replace_theme), suspend.index(verify_theme))
        self.assertLess(suspend.index(verify_theme), suspend.index(rollback))

        resume_retained = 'retained_theme=$(cat "$p/theme")'
        resume_publish = (
            'publish "$p/theme" "$data/frame-home-theme" 5001 1051 660 '
            + home.CSFS_LABEL
        )
        self.assertIn(resume_publish, resume)
        self.assertLess(resume.index(resume_retained), resume.index("quiesce\n"))
        self.assertLess(resume.index("quiesce\n"), resume.index(resume_publish))
        self.assertLess(resume.index(resume_publish), resume.index(apply))

    def test_real_shell_suspend_stock_resume_cycle_preserves_gallery_and_launcher(self):
        originals = dict.fromkeys(home.SURFACE_FILES)
        originals["frame-home-theme"] = {
            "identity": "1:2",
            "uid": 1234,
            "gid": 2345,
            "mode": "640",
            "label": "Original::Theme",
            "sha256": home._sha(b"cinema\n"),
        }
        profile = home._profile(
            originals,
            {
                "identity": "1:3",
                "uid": 5001,
                "gid": 1051,
                "mode": "755",
                "label": home.CSFS_LABEL,
            },
        )
        scripts = home._script_payloads(profile)
        suspend = benchmark.suspend_home_command(profile, scripts)
        resume = benchmark.resume_home_command(profile, scripts)
        suspend_start = suspend.index('test -d "$p"; test ! -L "$p"\n')
        suspend_fragment = suspend[suspend_start:]
        resume_start = resume.index('regular "$p/theme"\nretained_theme=')
        apply_line = (
            f'run_checked "$p/home-apply.sh" '
            f'{home._sha(scripts["home-apply.sh"])} "$mutation_token"\n'
        )
        resume_end = resume.index(apply_line, resume_start) + len(apply_line)
        resume_fragment = resume[resume_start:resume_end]
        python = shlex.quote(sys.executable)

        for selected in ("gallery", "launcher"):
            with self.subTest(selected=selected), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                managed = root / "managed"
                data = root / "data"
                managed.mkdir()
                data.mkdir()
                events = root / "events"
                events.write_text("", encoding="utf-8")
                (managed / "theme").write_text("cinema\n", encoding="utf-8")
                (data / "frame-home-theme").write_text(
                    selected + "\n", encoding="utf-8"
                )
                (managed / "home-rollback.sh").write_text(
                    "#!/bin/sh\nset -eu\n"
                    + f"printf '%s\\n' cinema > {shlex.quote(str(data / 'frame-home-theme'))}\n"
                    + f"printf '%s\\n' stock >> {shlex.quote(str(events))}\n",
                    encoding="utf-8",
                )
                (managed / "home-postrollback.sh").write_text(
                    "#!/bin/sh\nset -eu\n", encoding="utf-8"
                )
                (managed / "home-apply.sh").write_text(
                    "#!/bin/sh\nset -eu\n"
                    + f"p={shlex.quote(str(managed))}\n"
                    + f"data={shlex.quote(str(data))}\n"
                    + 'theme=$(cat "$p/theme")\n'
                    + 'if test -f "$data/frame-home-theme"; then\n'
                    + '  live_theme=$(cat "$data/frame-home-theme")\n'
                    + '  case "$live_theme" in gallery|cinema|launcher) theme=$live_theme ;; esac\n'
                    + "fi\n"
                    + "printf '%s\\n' \"$theme\" > \"$p/theme.next\"\n"
                    + 'mv "$p/theme.next" "$p/theme"\n'
                    + "printf '%s\\n' \"$theme\" > \"$data/frame-home-theme\"\n"
                    + f"printf 'managed:%s\\n' \"$theme\" >> {shlex.quote(str(events))}\n",
                    encoding="utf-8",
                )

                prefix = f'''set -eu
p={shlex.quote(str(managed))}
data={shlex.quote(str(data))}
mutation_token=test-token
temporary=
regular() {{ test -f "$1" && test ! -L "$1"; }}
absent() {{ test ! -e "$1" && test ! -L "$1"; }}
digest() {{ {python} -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$1"; }}
metadata_matches() {{ test -e "$1" && test ! -L "$1"; }}
chown() {{ :; }}
chsmack() {{ :; }}
mv() {{ test "$1" = -T; command mv "$2" "$3"; }}
quiesce() {{ printf '%s\n' quiesced >> {shlex.quote(str(events))}; }}
publish() {{
  cp "$1" "$2.benchmark-publish"
  chmod "$5" "$2.benchmark-publish"
  mv -T "$2.benchmark-publish" "$2"
}}
run_checked() {{ /bin/sh "$1"; }}
'''
                suspended = subprocess.run(
                    ["/bin/sh"],
                    input=prefix + suspend_fragment,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(suspended.returncode, 0, suspended.stderr)
                self.assertIn("BENCHMARK_HOME_STATE=stock", suspended.stdout)
                self.assertEqual(
                    (managed / "theme").read_text(encoding="utf-8"),
                    selected + "\n",
                )
                self.assertEqual(
                    (data / "frame-home-theme").read_text(encoding="utf-8"),
                    "cinema\n",
                )

                resumed = subprocess.run(
                    ["/bin/sh"],
                    input=prefix + resume_fragment,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(resumed.returncode, 0, resumed.stderr)
                self.assertEqual(
                    (managed / "theme").read_text(encoding="utf-8"),
                    selected + "\n",
                )
                self.assertEqual(
                    (data / "frame-home-theme").read_text(encoding="utf-8"),
                    selected + "\n",
                )
                self.assertEqual(
                    events.read_text(encoding="utf-8").splitlines(),
                    ["stock", "quiesced", f"managed:{selected}"],
                )

    def test_real_shell_resume_retries_after_theme_publish_and_apply_failure(self):
        originals = dict.fromkeys(home.SURFACE_FILES)
        originals["frame-home-theme"] = {
            "identity": "1:2",
            "uid": 1234,
            "gid": 2345,
            "mode": "640",
            "label": "Original::Theme",
            "sha256": home._sha(b"cinema\n"),
        }
        profile = home._profile(
            originals,
            {
                "identity": "1:3",
                "uid": 5001,
                "gid": 1051,
                "mode": "755",
                "label": home.CSFS_LABEL,
            },
        )
        scripts = home._script_payloads(profile)
        resume = benchmark.resume_home_command(profile, scripts)
        resume_start = resume.index('regular "$p/theme"\nretained_theme=')
        apply_line = (
            f'run_checked "$p/home-apply.sh" '
            f'{home._sha(scripts["home-apply.sh"])} "$mutation_token"\n'
        )
        resume_end = resume.index(apply_line, resume_start) + len(apply_line)
        resume_fragment = resume[resume_start:resume_end]
        python = shlex.quote(sys.executable)

        for selected in ("gallery", "launcher"):
            with self.subTest(selected=selected), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                managed = root / "managed"
                data = root / "data"
                managed.mkdir()
                data.mkdir()
                events = root / "events"
                events.write_text("", encoding="utf-8")
                fail_once = root / "fail-once"
                fail_once.write_text("1\n", encoding="utf-8")
                (managed / "theme").write_text(selected + "\n", encoding="utf-8")
                (data / "frame-home-theme").write_text("cinema\n", encoding="utf-8")
                (managed / "home-apply.sh").write_text(
                    "#!/bin/sh\nset -eu\n"
                    + f"cp {shlex.quote(str(managed / 'theme'))} "
                    + f"{shlex.quote(str(data / 'frame-home-theme'))}\n"
                    + f"printf '%s\\n' applied >> {shlex.quote(str(events))}\n",
                    encoding="utf-8",
                )
                prefix = f'''set -eu
p={shlex.quote(str(managed))}
data={shlex.quote(str(data))}
mutation_token=test-token
fail_once={shlex.quote(str(fail_once))}
regular() {{ test -f "$1" && test ! -L "$1"; }}
absent() {{ test ! -e "$1" && test ! -L "$1"; }}
digest() {{ {python} -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$1"; }}
metadata_matches() {{ test -e "$1" && test ! -L "$1"; }}
mv() {{ test "$1" = -T; command mv "$2" "$3"; }}
quiesce() {{ printf '%s\n' quiesced >> {shlex.quote(str(events))}; }}
publish() {{
  cp "$1" "$2.benchmark-publish"
  chmod "$5" "$2.benchmark-publish"
  mv -T "$2.benchmark-publish" "$2"
}}
run_checked() {{
  if test -e "$fail_once"; then
    rm "$fail_once"
    return 73
  fi
  /bin/sh "$1"
}}
'''
                failed = subprocess.run(
                    ["/bin/sh"],
                    input=prefix + resume_fragment,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(failed.returncode, 73, failed.stderr)
                self.assertEqual(
                    (data / "frame-home-theme").read_text(encoding="utf-8"),
                    selected + "\n",
                )

                retried = subprocess.run(
                    ["/bin/sh"],
                    input=prefix + resume_fragment,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(retried.returncode, 0, retried.stderr)
                self.assertEqual(
                    (data / "frame-home-theme").read_text(encoding="utf-8"),
                    selected + "\n",
                )
                self.assertEqual(
                    events.read_text(encoding="utf-8").splitlines(),
                    ["quiesced", "quiesced", "applied"],
                )
                (data / "frame-home-theme").write_text(
                    "unexpected\n", encoding="utf-8"
                )
                rejected = subprocess.run(
                    ["/bin/sh"],
                    input=prefix + resume_fragment,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertNotEqual(rejected.returncode, 0)
                self.assertEqual(
                    events.read_text(encoding="utf-8").splitlines(),
                    ["quiesced", "quiesced", "applied"],
                )

    def test_direction_probe_gates_on_sole_opaque_home(self):
        command = benchmark.direction_trace_command("Right", 400)
        self.assertIn("opaque_home_only", command)
        self.assertLess(command.index("opaque_home_only\n", command.index("printf '1")), command.index("FRAME_RIGHT_BEGIN"))

    def test_cold_probe_times_renderer_start_and_dynamic_opaque_column(self):
        command = benchmark.cold_home_trial_command(25, Decimal("6"))
        self.assertIn("app_launcher -k com.samsung.tv.csfs -u 5001", command)
        self.assertIn(
            "app_launcher -s com.samsung.tv.csfs -u 5001 entry_point cold_booting "
            "ICULoadDisable ICULoadDisable __K_BG_LAUNCH enable __K_EX_FORCE_BOOST enable",
            command,
        )
        self.assertIn('opaque_start=index($0, "Opaq")', command)
        self.assertIn('opaque_value=substr($0, opaque_start, 4)', command)
        self.assertIn('opaque_value == "1"', command)
        self.assertIn('opaque_value != "-1" && opaque_value != "1"', command)
        self.assertIn(benchmark.PROCESS_TARGETS["csfs"], command)
        self.assertIn('test "$first_uids" = "5001:5001:5001:5001"', command)
        self.assertIn("COLD_START_RETURN_WALL", command)
        self.assertIn("OPAQUE_POLL", command)
        self.assertIn("SOLE_OPAQUE_WALL", command)
        dispatch = command.index(
            "app_launcher -s com.samsung.tv.csfs -u 5001 entry_point cold_booting"
        )
        self.assertLess(command.index("cold_start_wall=$(wall_now)"), dispatch)
        self.assertLess(command.index("cold_start_uptime=$(uptime_now)"), dispatch)
        self.assertIn(
            "cold_start_wall=$(wall_now) || status clock_failed\n"
            "cold_start_uptime=$(uptime_now) || status uptime_failed\n"
            "app_launcher -s com.samsung.tv.csfs",
            command,
        )
        self.assertLess(
            dispatch,
            command.index("return_uptime=$(uptime_now)"),
        )
        self.assertIn(
            'if opaque_exact "$csfs_target"; then\n'
            "    opaque_uptime=$(uptime_now) || status uptime_failed\n"
            "    opaque_wall=$(wall_now) || status clock_failed\n",
            command,
        )
        self.assertNotIn("PRE_KEY_OPAQUE", command)
        self.assertNotIn("HOME_KEY_UP", command)
        self.assertNotIn("home_endpoint_matched_poll_zero", command)
        self.assertNotIn("enlightenment_input_key", command)
        self.assertNotIn("/usr/bin/input_keyevent", command)

    def test_generated_cold_awk_printf_formats_keep_backslash_n(self):
        trial = benchmark.cold_home_trial_command(25, Decimal("6"))
        recovery = benchmark.cold_home_recovery_command(25, Decimal("6"))
        expected_trial_formats = (
            'printf "%s:%s:%s:%s\\n", $2, $3, $4, $5',
            'printf "%s|%s|%s\\n", pss, rss, swap',
            'printf "%s|%s|%s\\n", available, total, free',
        )
        for expected in expected_trial_formats:
            self.assertIn(expected, trial)
        self.assertIn(expected_trial_formats[0], recovery)
        for command in (trial, recovery):
            self.assertIsNone(
                re.search(r'printf "[^"]*\n[^"]*"', command),
                "generated awk printf contains a literal newline inside its format string",
            )

    def test_cold_pid_matching_uses_one_bounded_batch_grep_per_attempt(self):
        batch = 'grep -lFzx "$target" /proc/[0-9]*/cmdline 2>/dev/null'
        for command in (
            benchmark.cold_home_trial_command(25, Decimal("6")),
            benchmark.cold_home_recovery_command(25, Decimal("6")),
        ):
            with self.subTest(command=command.splitlines()[0:3]):
                self.assertEqual(command.count(batch), 1)
                self.assertNotIn("for cmdline in /proc/[0-9]*/cmdline", command)
                self.assertIn('test "$grep_rc" = 1 && return 0', command)
                self.assertIn('test "$attempt" -ge 5 && return 2', command)
                self.assertIn("sleep 0.01", command)
                self.assertIn('case "$cmdline" in /proc/*/cmdline)', command)
                self.assertIn("case \"$pid\" in ''|*[!0-9]*) return 2", command)

    def test_cold_pid_matching_batch_shell_behavior(self):
        def matching_pids_function(command):
            match = re.search(r"(?ms)^matching_pids\(\) \{\n.*?^\}\n", command)
            self.assertIsNotNone(match)
            return (
                match.group(0)
                .replace("/proc/[0-9]*/cmdline", "/fixture/[0-9]*/cmdline")
                .replace("/proc/*/cmdline", "/fixture/*/cmdline")
                .replace("${cmdline#/proc/}", "${cmdline#/fixture/}")
            )

        fake_grep = r'''grep() {
  count=0
  test ! -f "$GREP_STATE" || count=$(cat "$GREP_STATE")
  count=$((count + 1))
  printf '%s\n' "$count" > "$GREP_STATE"
  case "$GREP_FIXTURE" in
    none) return 1 ;;
    one) printf '%s\n' /fixture/12/cmdline; return 0 ;;
    multiple) printf '%s\n' /fixture/12/cmdline /fixture/34/cmdline; return 0 ;;
    malformed) printf '%s\n' /fixture/not-a-pid/cmdline; return 0 ;;
    transient_one)
      test "$count" -gt 1 || return 2
      printf '%s\n' /fixture/56/cmdline
      return 0
      ;;
    transient_none)
      test "$count" -gt 1 || return 2
      return 1
      ;;
    error) return 2 ;;
  esac
}
'''
        cases = {
            "none": (0, "", 1),
            "one": (0, "12\n", 1),
            "multiple": (0, "12\n34\n", 1),
            "malformed": (2, "", 1),
            "transient_one": (0, "56\n", 2),
            "transient_none": (0, "", 2),
            "error": (2, "", 5),
        }
        commands = (
            (benchmark.cold_home_trial_command(25, Decimal("6")), True),
            (benchmark.cold_home_recovery_command(25, Decimal("6")), False),
        )
        for command, takes_argument in commands:
            function = matching_pids_function(command)
            for fixture, expected in cases.items():
                with tempfile.TemporaryDirectory() as temp_dir:
                    state = Path(temp_dir) / "grep-attempts"
                    script = (
                        function
                        + fake_grep
                        + "target=/fixture/target\n"
                        + (
                            "matching_pids \"$target\"\n"
                            if takes_argument
                            else "matching_pids\n"
                        )
                    )
                    with self.subTest(takes_argument=takes_argument, fixture=fixture):
                        result = subprocess.run(
                            ["/bin/sh"],
                            input=script,
                            text=True,
                            capture_output=True,
                            check=False,
                            env={
                                **os.environ,
                                "GREP_FIXTURE": fixture,
                                "GREP_STATE": str(state),
                            },
                        )
                        self.assertEqual(result.returncode, expected[0], result.stderr)
                        self.assertEqual(result.stdout, expected[1])
                        self.assertEqual(int(state.read_text()), expected[2])

    def test_opaque_parser_uses_first_block_and_header_character_offset(self):
        target = benchmark.PROCESS_TARGETS["csfs"]

        def run_fixture(raw):
            encoded = base64.b64encode(raw.encode()).decode("ascii")
            script = (
                benchmark.opaque_exact_shell()
                + "enlightenment_info() { printf '%s' "
                + encoded
                + " | base64 -d; }\n"
                + "opaque_exact "
                + target
                + "\n"
            )
            return subprocess.run(
                ["/bin/sh"], input=script, text=True, capture_output=True, check=False
            ).returncode

        header = "Window Id             Layer       Opaq Command"

        def row(index, opaque, command):
            prefix = str(index) + " " * (header.index("Opaq") - len(str(index)))
            return prefix + opaque + "    " + command

        first_clear_row = row(1, "-1", "/opt/usr/apps/first/bin/first.dll")
        second_clear_row = row(2, "-1", "/opt/usr/apps/second/bin/second.dll")
        target_row = row(3, "1", target)
        late_clear_row = row(4, "-1", "/opt/usr/apps/later/bin/later.dll")
        other_opaque = row(7, "1", "/opt/usr/apps/other/bin/other.dll")
        delimiter = "-" * len(header)
        second_block = "Top level windows (EC)\n" + header + "\n" + row(
            1, "-1", "/opt/usr/apps/ec/bin/ec.dll"
        ) + "\n"
        first = (
            "Top level windows\n"
            + header
            + "\n"
            + delimiter
            + "\n"
            + first_clear_row
            + "\n"
            + "Layer group: video\n"
            + delimiter
            + "\n"
            + second_clear_row
            + "\n"
            + "Layer group: application\n"
            + delimiter
            + "\n"
            + target_row
            + "\n"
            + late_clear_row
            + "\n"
            + delimiter
            + "\n"
            + second_block
        )
        self.assertEqual(run_fixture(first), 0)
        captured_with_late_second_opaque = first.replace(
            late_clear_row + "\n" + delimiter,
            late_clear_row + "\n" + other_opaque + "\n" + delimiter,
        )
        self.assertEqual(run_fixture(captured_with_late_second_opaque), 1)
        unsupported_zero = first.replace(
            first_clear_row, row(1, "0", "/opt/usr/apps/first/bin/first.dll")
        )
        self.assertEqual(run_fixture(unsupported_zero), 2)

        first_without_target = first.replace(target_row, row(3, "-1", target))
        self.assertEqual(run_fixture(first_without_target), 1)
        malformed = "Top level windows\nWindow Id Layer Command\n1 x y\n\n"
        self.assertEqual(run_fixture(malformed), 2)


class StatusCommandTests(unittest.TestCase):
    def test_existing_owner_schema_and_mode_guards_preserve_canonical_checks(self):
        manifest = cli.load_manifest()
        canonical = cli.exact_status_command(manifest)
        owner = benchmark.existing_owner_status_command(manifest)

        self.assertEqual(benchmark.benchmark_status_command(manifest, False), canonical)
        self.assertEqual(benchmark.benchmark_status_command(manifest, True), owner)
        owner_lines = owner.splitlines()
        self.assertIn("sqlite_master", owner_lines[1])
        self.assertIn("package_app_info", owner_lines[1])
        self.assertTrue(owner_lines[1].endswith("= '1'"))
        schema_guard = 'test "$pkg_schema" = current'
        self.assertEqual(owner_lines.count(schema_guard), 1)
        self.assertEqual(owner_lines[owner_lines.index("esac") + 1], schema_guard)

        blocker_modes = {
            "/opt/usr/share/systemd/system/pisa-service": "644",
            "/opt/usr/share/systemd/system/bms": "600",
            "/opt/usr/share/systemd/system/slive-provider-daemon": "600",
        }
        for path, mode in blocker_modes.items():
            owner_check = (
                "test \"$(stat -c '%u:%g:%a:%s' " + path + f")\" = '0:0:{mode}:0'"
            )
            canonical_check = (
                "test \"$(stat -c '%u:%g:%a:%s' " + path + ")\" = '0:0:644:0'"
            )
            with self.subTest(path=path):
                self.assertEqual(owner_lines.count(owner_check), 1)
                self.assertEqual(canonical.splitlines().count(canonical_check), 1)
                if mode != "644":
                    owner_lines[owner_lines.index(owner_check)] = canonical_check

        owner_lines.remove(schema_guard)
        without_owner_guards = "\n".join([owner_lines[0], *owner_lines[2:]])
        self.assertEqual(without_owner_guards, canonical)

        bms_check = (
            "test \"$(stat -c '%u:%g:%a:%s' /opt/usr/share/systemd/system/bms)\" "
            "= '0:0:644:0'"
        )
        with mock.patch.object(
            cli,
            "exact_status_command",
            return_value=canonical.replace(bms_check, bms_check + " "),
        ):
            with self.assertRaisesRegex(benchmark.BenchmarkError, "blocker check changed"):
                benchmark.existing_owner_status_command(manifest)


class DesignTests(unittest.TestCase):
    def test_power_state_gate_requires_api_on(self):
        benchmark.require_power_on({"power_state": "on"})
        for state in ("off", None, "On"):
            with self.subTest(state=state), self.assertRaisesRegex(
                benchmark.BenchmarkError, "PowerState"
            ):
                benchmark.require_power_on({"power_state": state})

    def test_managed_candidate_attestation_records_exact_bundle_and_expectations(self):
        expected = home.SURFACE_HASHES[benchmark.MANAGED_PRIMARY_DLL]
        candidate = benchmark.managed_candidate_attestation(
            home.SURFACE_HASHES,
            "gallery",
            expected,
            "gallery",
        )
        self.assertEqual(candidate["bundle_sha256"], home.SURFACE_HASHES)
        self.assertEqual(candidate["primary_dll"], benchmark.MANAGED_PRIMARY_DLL)
        self.assertEqual(candidate["primary_dll_sha256"], expected)
        self.assertEqual(candidate["starting_theme"], "gallery")
        self.assertTrue(candidate["expectations_passed"])

        stale = benchmark.managed_candidate_attestation(
            home.SURFACE_HASHES,
            "cinema",
            "0" * 64,
            "gallery",
        )
        self.assertFalse(stale["expectations_passed"])
        self.assertEqual(
            stale["expectation_checks"],
            {"managed_dll_sha256": False, "starting_theme": False},
        )

    def test_release_gate_arguments_require_publication_strength_provenance(self):
        parser = benchmark.build_parser()
        digest = home.SURFACE_HASHES[benchmark.MANAGED_PRIMARY_DLL]
        valid = benchmark.validate_args(
            parser.parse_args(
                [
                    "--tv",
                    "10.0.0.2",
                    "--cold-home",
                    "--protocol",
                    "mirrored",
                    "--blocks",
                    "2",
                    "--trials",
                    "4",
                    "--expect-managed-dll-sha256",
                    digest.upper(),
                    "--expect-starting-theme",
                    "gallery",
                    "--release-gate",
                ]
            )
        )
        self.assertTrue(valid.release_gate)
        self.assertEqual(valid.expected_managed_dll_sha256, digest)
        self.assertEqual(valid.expected_starting_theme, "gallery")

        invalid_cases = (
            ([], "cold-home"),
            (["--cold-home", "--protocol", "mirrored"], "at least 2 blocks"),
            (
                [
                    "--cold-home",
                    "--protocol",
                    "mirrored",
                    "--blocks",
                    "2",
                    "--trials",
                    "3",
                ],
                "at least 4 measured trials",
            ),
            (
                [
                    "--cold-home",
                    "--protocol",
                    "mirrored",
                    "--blocks",
                    "2",
                    "--trials",
                    "4",
                ],
                "requires --expect-managed-dll-sha256",
            ),
        )
        for extra, message in invalid_cases:
            with self.subTest(extra=extra), self.assertRaisesRegex(
                benchmark.BenchmarkError, message
            ):
                benchmark.validate_args(
                    parser.parse_args(["--tv", "10.0.0.2", "--release-gate", *extra])
                )

    def test_cold_mode_preserves_one_paired_block_and_allows_mirrored_blocks(self):
        parser = benchmark.build_parser()
        args = parser.parse_args(["--tv", "10.0.0.2", "--cold-home", "--trials", "3"])
        options = benchmark.validate_args(args)
        self.assertTrue(options.cold_home)
        self.assertEqual(options.protocol, "paired")
        self.assertEqual(options.blocks, 1)
        self.assertEqual(options.warmups, 1)
        self.assertEqual(options.trials, 3)
        for extra in (["--blocks", "2"], ["--warmups", "2"]):
            with self.subTest(extra=extra), self.assertRaises(benchmark.BenchmarkError):
                benchmark.validate_args(
                    parser.parse_args(["--tv", "10.0.0.2", "--cold-home", *extra])
                )

        mirrored = benchmark.validate_args(
            parser.parse_args(
                [
                    "--tv",
                    "10.0.0.2",
                    "--cold-home",
                    "--protocol",
                    "mirrored",
                    "--blocks",
                    "2",
                    "--trials",
                    "3",
                ]
            )
        )
        self.assertTrue(mirrored.cold_home)
        self.assertEqual(mirrored.protocol, "mirrored")
        self.assertEqual(mirrored.blocks, 2)
        self.assertEqual(mirrored.warmups, 1)
        self.assertEqual(mirrored.trials, 3)
        with self.assertRaisesRegex(benchmark.BenchmarkError, "one discarded warmup"):
            benchmark.validate_args(
                parser.parse_args(
                    [
                        "--tv",
                        "10.0.0.2",
                        "--cold-home",
                        "--protocol",
                        "mirrored",
                        "--blocks",
                        "2",
                        "--warmups",
                        "2",
                    ]
                )
            )

    def test_protocol_orders_default_to_paired_and_preserve_mirrored(self):
        self.assertEqual(
            benchmark.condition_order_for_block(0),
            ("stock", "managed"),
        )
        self.assertEqual(
            benchmark.condition_order_for_block(1, "paired"),
            ("stock", "managed"),
        )
        self.assertEqual(
            benchmark.condition_order_for_block(0, "mirrored"),
            ("managed", "stock", "stock", "managed"),
        )
        self.assertEqual(
            benchmark.condition_order_for_block(1, "mirrored"),
            ("stock", "managed", "managed", "stock"),
        )
        args = benchmark.build_parser().parse_args(["--tv", "10.0.0.2"])
        self.assertEqual(args.protocol, "paired")
        mirrored = benchmark.build_parser().parse_args(
            ["--tv", "10.0.0.2", "--protocol", "mirrored"]
        )
        self.assertEqual(mirrored.protocol, "mirrored")

    def test_plan_reports_protocol_orders_and_phase_counts(self):
        options = types.SimpleNamespace(
            protocol="paired",
            blocks=2,
            warmups=1,
            trials=2,
            existing_owner_state=False,
            output_directory=Path("evidence"),
        )
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            benchmark.print_plan(options)
        paired = stdout.getvalue()
        self.assertIn("2 paired block(s) in stock, managed order", paired)
        self.assertIn("across 4 phases (4 warmups, 8 measured)", paired)

        options.protocol = "mirrored"
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            benchmark.print_plan(options)
        mirrored = stdout.getvalue()
        self.assertIn("2 mirrored block(s)", mirrored)
        self.assertIn("across 8 phases (8 warmups, 16 measured)", mirrored)

    def test_transport_timeout_covers_endpoint_bounds(self):
        args = benchmark.build_parser().parse_args(
            ["--tv", "10.0.0.2", "--opaque-timeout", "10", "--timeout", "20"]
        )
        with self.assertRaisesRegex(benchmark.BenchmarkError, "must exceed two opaque-poll windows"):
            benchmark.validate_args(args)

    def test_custom_output_inside_checkout_is_rejected(self):
        path = Path(__file__).resolve().parent / "unignored-private-output"
        with self.assertRaisesRegex(benchmark.BenchmarkError, "outside every Git checkout"):
            benchmark.validate_output_directory(path)

    def test_summary_exposes_end_memory_and_vmstat_rates(self):
        runner = object.__new__(benchmark.BenchmarkRun)
        runner.options = types.SimpleNamespace(
            protocol="paired",
            blocks=1,
            warmups=2,
            trials=2,
            poll_ms=25,
            opaque_timeout_s=Decimal("6"),
            source_settle_s=Decimal("0.25"),
            trace_window_ms=400,
            settle_s=Decimal("2"),
        )
        runner.journal = types.SimpleNamespace(run_id="run")
        runner.raw_path = Path("raw.jsonl")
        runner.summary_path = Path("summary.json")
        runner.target = {}
        runner.restoration = {}
        runner.errors = []
        selected = {
            key: {"delta": index + 1, "per_second": (index + 1) / 2}
            for index, key in enumerate(benchmark.VMSTAT_INTERVAL_KEYS)
        }
        runner.phases = [
            {
                "block": 0,
                "position": 0,
                "condition": "stock",
                "trials": [
                    {
                        "home": {"home_to_opaque_wall_ms": 10.0, "home_to_opaque_uptime_ms": 10.0},
                        "direction": {
                            "client_key_up_to_first_hwc_commit_ms": 2.0,
                            "marker_to_first_post_key_up_hwc_commit_ms": 3.0,
                        },
                    }
                ],
                "process_interval": {
                    "system_busy_percent": 20.0,
                    "processes": {
                        "csfs": {"pid": 1, "start_ticks": 10, "cpu_one_core_percent": 1.0},
                        "home_media": {"pid": 2, "start_ticks": 11, "cpu_one_core_percent": 2.0},
                    },
                    "end_combined_process_memory_kb": {"Pss": 100, "Rss": 200, "Swap": 3},
                    "end_system_memory_kb": {"MemAvailable": 400, "SwapUsed": 50},
                    "selected_vmstat": selected,
                },
            }
        ]
        runner.phases.append(
            {
                **runner.phases[0],
                "position": 1,
                "condition": "managed",
            }
        )
        summary = runner.summary("complete")
        managed = summary["aggregate"]["managed"]
        self.assertEqual(summary["design"]["protocol"], "paired")
        self.assertEqual(summary["design"]["phases_per_block"], 2)
        self.assertEqual(summary["design"]["phases_requested"], 2)
        self.assertEqual(summary["within_block_difference_complete_blocks"], [0])
        self.assertEqual(len(summary["within_block_median_differences_ms"]), 1)
        self.assertEqual(summary["adjacent_phase_pair_median_differences_ms"], [])
        self.assertEqual(summary["design"]["minimum_tls_command_gap_s"], 0.75)
        self.assertEqual(managed["end_csfs_home_media_pss_kb"]["median"], 100)
        self.assertEqual(managed["end_system_swap_used_kb"]["median"], 50)
        self.assertEqual(managed["interval_pgmajfault_per_second"]["median"], 1.0)

        runner.options.protocol = "mirrored"
        incomplete = runner.summary("failed")
        self.assertEqual(incomplete["within_block_difference_complete_blocks"], [])
        self.assertEqual(incomplete["within_block_median_differences_ms"], [])

    def test_cold_summary_exposes_endpoint_memory_distributions(self):
        runner = object.__new__(benchmark.BenchmarkRun)
        runner.options = types.SimpleNamespace(
            cold_home=True,
            protocol="mirrored",
            blocks=2,
            warmups=1,
            trials=2,
            poll_ms=25,
            opaque_timeout_s=Decimal("6"),
            source_settle_s=Decimal("0.25"),
            trace_window_ms=400,
            settle_s=Decimal("2"),
        )
        runner.journal = types.SimpleNamespace(run_id="run")
        runner.raw_path = Path("raw.jsonl")
        runner.summary_path = Path("summary.json")
        runner.target = {}
        runner.restoration = {}
        runner.errors = []
        timings = {
            0: (
                ((90.0, 110.0), (50.0, 70.0)),
                ((190.0, 210.0), (110.0, 130.0)),
                ((280.0, 320.0), (170.0, 190.0)),
                ((140.0, 160.0), (80.0, 100.0)),
            ),
            1: (
                ((140.0, 160.0), (80.0, 100.0)),
                ((70.0, 80.0), (40.0, 50.0)),
                ((120.0, 130.0), (70.0, 80.0)),
                ((220.0, 230.0), (130.0, 140.0)),
            ),
        }

        def home_result(block, position, trial):
            opaque_values, return_values = timings[block][position]
            opaque_ms = opaque_values[trial]
            return_ms = return_values[trial]
            return {
                "cold_start_to_opaque_wall_ms": opaque_ms,
                "cold_start_to_opaque_uptime_ms": opaque_ms,
                "cold_start_dispatch_to_return_wall_ms": return_ms,
                "cold_start_dispatch_to_return_uptime_ms": return_ms,
                "csfs": {"pid": 12, "start_ticks": 300, "uids": [5001] * 4},
                "home_media": {"pid": 11, "start_ticks": 200, "uids": [5001] * 4},
                "endpoint_combined_process_memory_kb": {
                    "Pss": 50,
                    "Rss": 80,
                    "Swap": 3,
                },
                "endpoint_system_memory_kb": {
                    "MemAvailable": 900,
                    "SwapUsed": 50,
                    "SwapTotal": 300,
                    "SwapFree": 250,
                },
            }

        runner.phases = [
            {
                "block": block,
                "position": position,
                "condition": condition,
                "trials": [
                    {"trial": trial, "home": home_result(block, position, trial)}
                    for trial in range(runner.options.trials)
                ],
                "process_interval": None,
            }
            for block in range(runner.options.blocks)
            for position, condition in enumerate(
                benchmark.condition_order_for_block(block, runner.options.protocol)
            )
        ]
        summary = runner.summary("complete")
        managed = summary["aggregate"]["managed"]
        stock = summary["aggregate"]["stock"]
        self.assertEqual(summary["design"]["protocol"], "mirrored")
        self.assertEqual(
            summary["design"]["order_by_block"],
            [
                ["managed", "stock", "stock", "managed"],
                ["stock", "managed", "managed", "stock"],
            ],
        )
        self.assertEqual(summary["design"]["phases_per_block"], 4)
        self.assertEqual(summary["design"]["phases_requested"], 8)
        self.assertEqual(summary["completed_phases"], 8)
        self.assertEqual(
            summary["design"]["primary_metric"],
            "cold_start_to_opaque_uptime_ms",
        )
        self.assertEqual(
            summary["design"]["secondary_metric"],
            "cold_start_dispatch_to_return_uptime_ms",
        )
        self.assertEqual(
            summary["design"]["wall_clock_diagnostic_metrics"],
            [
                "cold_start_to_opaque_wall_ms",
                "cold_start_dispatch_to_return_wall_ms",
            ],
        )
        self.assertNotIn("home_to_opaque_wall_ms", managed)
        self.assertEqual(managed["cold_start_to_opaque_wall_ms"]["count"], 8)
        self.assertEqual(stock["cold_start_to_opaque_wall_ms"]["count"], 8)
        self.assertEqual(managed["cold_start_to_opaque_wall_ms"]["median"], 115.0)
        self.assertEqual(stock["cold_start_to_opaque_wall_ms"]["median"], 215.0)
        self.assertEqual(managed["endpoint_csfs_home_media_pss_kb"]["median"], 50)
        self.assertEqual(managed["endpoint_system_swap_used_kb"]["median"], 50)
        self.assertEqual(summary["within_block_difference_complete_blocks"], [0, 1])
        self.assertEqual(
            summary["within_block_median_differences_ms"],
            [
                {
                    "block": 0,
                    "cold_start_to_opaque_uptime_ms_stock_minus_managed": 120.0,
                    "cold_start_dispatch_to_return_uptime_ms_stock_minus_managed": 75.0,
                    "cold_start_to_opaque_wall_ms_stock_minus_managed": 120.0,
                    "cold_start_dispatch_to_return_wall_ms_stock_minus_managed": 75.0,
                },
                {
                    "block": 1,
                    "cold_start_to_opaque_uptime_ms_stock_minus_managed": 90.0,
                    "cold_start_dispatch_to_return_uptime_ms_stock_minus_managed": 55.0,
                    "cold_start_to_opaque_wall_ms_stock_minus_managed": 90.0,
                    "cold_start_dispatch_to_return_wall_ms_stock_minus_managed": 55.0,
                },
            ],
        )
        self.assertEqual(
            summary["adjacent_phase_pair_median_differences_ms"],
            [
                {
                    "block": 0,
                    "positions": [0, 1],
                    "order": "managed-first",
                    "phase_medians_ms": {
                        "managed": {
                            "cold_start_to_opaque_uptime_ms": 100.0,
                            "cold_start_dispatch_to_return_uptime_ms": 60.0,
                            "cold_start_to_opaque_wall_ms": 100.0,
                            "cold_start_dispatch_to_return_wall_ms": 60.0,
                        },
                        "stock": {
                            "cold_start_to_opaque_uptime_ms": 200.0,
                            "cold_start_dispatch_to_return_uptime_ms": 120.0,
                            "cold_start_to_opaque_wall_ms": 200.0,
                            "cold_start_dispatch_to_return_wall_ms": 120.0,
                        },
                    },
                    "cold_start_to_opaque_uptime_ms_stock_minus_managed": 100.0,
                    "cold_start_dispatch_to_return_uptime_ms_stock_minus_managed": 60.0,
                    "cold_start_to_opaque_wall_ms_stock_minus_managed": 100.0,
                    "cold_start_dispatch_to_return_wall_ms_stock_minus_managed": 60.0,
                },
                {
                    "block": 0,
                    "positions": [2, 3],
                    "order": "stock-first",
                    "phase_medians_ms": {
                        "stock": {
                            "cold_start_to_opaque_uptime_ms": 300.0,
                            "cold_start_dispatch_to_return_uptime_ms": 180.0,
                            "cold_start_to_opaque_wall_ms": 300.0,
                            "cold_start_dispatch_to_return_wall_ms": 180.0,
                        },
                        "managed": {
                            "cold_start_to_opaque_uptime_ms": 150.0,
                            "cold_start_dispatch_to_return_uptime_ms": 90.0,
                            "cold_start_to_opaque_wall_ms": 150.0,
                            "cold_start_dispatch_to_return_wall_ms": 90.0,
                        },
                    },
                    "cold_start_to_opaque_uptime_ms_stock_minus_managed": 150.0,
                    "cold_start_dispatch_to_return_uptime_ms_stock_minus_managed": 90.0,
                    "cold_start_to_opaque_wall_ms_stock_minus_managed": 150.0,
                    "cold_start_dispatch_to_return_wall_ms_stock_minus_managed": 90.0,
                },
                {
                    "block": 1,
                    "positions": [0, 1],
                    "order": "stock-first",
                    "phase_medians_ms": {
                        "stock": {
                            "cold_start_to_opaque_uptime_ms": 150.0,
                            "cold_start_dispatch_to_return_uptime_ms": 90.0,
                            "cold_start_to_opaque_wall_ms": 150.0,
                            "cold_start_dispatch_to_return_wall_ms": 90.0,
                        },
                        "managed": {
                            "cold_start_to_opaque_uptime_ms": 75.0,
                            "cold_start_dispatch_to_return_uptime_ms": 45.0,
                            "cold_start_to_opaque_wall_ms": 75.0,
                            "cold_start_dispatch_to_return_wall_ms": 45.0,
                        },
                    },
                    "cold_start_to_opaque_uptime_ms_stock_minus_managed": 75.0,
                    "cold_start_dispatch_to_return_uptime_ms_stock_minus_managed": 45.0,
                    "cold_start_to_opaque_wall_ms_stock_minus_managed": 75.0,
                    "cold_start_dispatch_to_return_wall_ms_stock_minus_managed": 45.0,
                },
                {
                    "block": 1,
                    "positions": [2, 3],
                    "order": "managed-first",
                    "phase_medians_ms": {
                        "managed": {
                            "cold_start_to_opaque_uptime_ms": 125.0,
                            "cold_start_dispatch_to_return_uptime_ms": 75.0,
                            "cold_start_to_opaque_wall_ms": 125.0,
                            "cold_start_dispatch_to_return_wall_ms": 75.0,
                        },
                        "stock": {
                            "cold_start_to_opaque_uptime_ms": 225.0,
                            "cold_start_dispatch_to_return_uptime_ms": 135.0,
                            "cold_start_to_opaque_wall_ms": 225.0,
                            "cold_start_dispatch_to_return_wall_ms": 135.0,
                        },
                    },
                    "cold_start_to_opaque_uptime_ms_stock_minus_managed": 100.0,
                    "cold_start_dispatch_to_return_uptime_ms_stock_minus_managed": 60.0,
                    "cold_start_to_opaque_wall_ms_stock_minus_managed": 100.0,
                    "cold_start_dispatch_to_return_wall_ms_stock_minus_managed": 60.0,
                },
            ],
        )
        self.assertEqual(len(summary["phase_process_identity"]), 8)

        runner.phases.pop()
        partial = runner.summary("failed")
        self.assertEqual(partial["within_block_difference_complete_blocks"], [0])
        self.assertEqual(
            [
                item["block"]
                for item in partial["adjacent_phase_pair_median_differences_ms"]
            ],
            [0, 0],
        )

    def test_release_gate_requires_complete_positive_primary_cold_evidence(self):
        digest = home.SURFACE_HASHES[benchmark.MANAGED_PRIMARY_DLL]
        candidate = benchmark.managed_candidate_attestation(
            home.SURFACE_HASHES,
            "gallery",
            digest,
            "gallery",
        )
        runner = object.__new__(benchmark.BenchmarkRun)
        runner.options = types.SimpleNamespace(
            cold_home=True,
            protocol="mirrored",
            blocks=2,
            warmups=1,
            trials=4,
            poll_ms=25,
            opaque_timeout_s=Decimal("6"),
            source_settle_s=Decimal("0.25"),
            trace_window_ms=400,
            settle_s=Decimal("2"),
            release_gate=True,
            expected_managed_dll_sha256=digest,
            expected_starting_theme="gallery",
        )
        runner.journal = types.SimpleNamespace(run_id="release-run")
        runner.raw_path = Path("raw.jsonl")
        runner.summary_path = Path("summary.json")
        runner.target = {"managed_candidate": candidate}
        runner.managed_candidate = candidate
        runner.restoration = {"attempted": True, "verified": True}
        runner.errors = []

        def home_result(condition, trial):
            uptime_opaque_ms = (100 if condition == "managed" else 200) + trial
            # Hostile wall-clock adjustments favour stock. The gate must use
            # monotonic TV uptime and retain these values only as diagnostics.
            wall_opaque_ms = (300 if condition == "managed" else 200) + trial
            # Deliberately favour stock for dispatch-to-return. The strict gate
            # evaluates the primary sole-opaque endpoint only.
            return_ms = (500 if condition == "managed" else 100) + trial
            return {
                "cold_start_to_opaque_wall_ms": wall_opaque_ms,
                "cold_start_to_opaque_uptime_ms": uptime_opaque_ms,
                "cold_start_dispatch_to_return_wall_ms": return_ms,
                "cold_start_dispatch_to_return_uptime_ms": return_ms,
                "csfs": {"pid": 12, "start_ticks": 300, "uids": [5001] * 4},
                "home_media": {"pid": 11, "start_ticks": 200, "uids": [5001] * 4},
                "endpoint_combined_process_memory_kb": {
                    "Pss": 50,
                    "Rss": 80,
                    "Swap": 3,
                },
                "endpoint_system_memory_kb": {
                    "MemAvailable": 900,
                    "SwapUsed": 50,
                },
            }

        runner.phases = [
            {
                "block": block,
                "position": position,
                "condition": condition,
                "trials": [
                    {"trial": trial, "home": home_result(condition, trial)}
                    for trial in range(runner.options.trials)
                ],
                "process_interval": None,
            }
            for block in range(runner.options.blocks)
            for position, condition in enumerate(
                benchmark.condition_order_for_block(block, runner.options.protocol)
            )
        ]
        summary = runner.summary("complete")
        gate = summary["release_gate"]
        self.assertEqual(gate["status"], "passing")
        self.assertTrue(gate["passed"])
        self.assertEqual(gate["observed"]["managed_primary_count"], 16)
        self.assertEqual(
            gate["requirements"]["primary_metric"],
            "cold_start_to_opaque_uptime_ms",
        )
        self.assertTrue(
            all(
                item["cold_start_to_opaque_wall_ms_stock_minus_managed"] < 0
                for item in summary["adjacent_phase_pair_median_differences_ms"]
            )
        )
        self.assertTrue(
            all(
                item["cold_start_dispatch_to_return_wall_ms_stock_minus_managed"] < 0
                for item in summary["adjacent_phase_pair_median_differences_ms"]
            )
        )

        for phase in runner.phases:
            for trial in phase["trials"]:
                trial["home"]["cold_start_to_opaque_wall_ms"] = None
                trial["home"]["cold_start_dispatch_to_return_wall_ms"] = None
        unavailable_wall = runner.summary("complete")
        json.dumps(unavailable_wall, allow_nan=False)
        self.assertTrue(unavailable_wall["release_gate"]["passed"])
        self.assertEqual(
            unavailable_wall["aggregate"]["managed"][
                "cold_start_to_opaque_wall_ms"
            ]["count"],
            0,
        )
        self.assertTrue(
            all(
                item["cold_start_to_opaque_wall_ms_stock_minus_managed"] is None
                and item[
                    "cold_start_dispatch_to_return_wall_ms_stock_minus_managed"
                ]
                is None
                for item in unavailable_wall[
                    "adjacent_phase_pair_median_differences_ms"
                ]
            )
        )

        for trial in runner.phases[0]["trials"]:
            trial["home"]["cold_start_to_opaque_uptime_ms"] += 100
        zero_pair = runner.summary("complete")["release_gate"]
        self.assertEqual(zero_pair["status"], "non_passing")
        self.assertIn(
            "all_adjacent_pair_primary_effects_positive",
            zero_pair["failed_checks"],
        )

        runner.phases.pop()
        partial = runner.summary("failed")["release_gate"]
        self.assertEqual(partial["status"], "non_passing")
        self.assertIn("benchmark_complete", partial["failed_checks"])
        self.assertIn("all_requested_phases_complete", partial["failed_checks"])
        self.assertIn("all_requested_blocks_complete", partial["failed_checks"])
        self.assertIn("all_adjacent_pairs_complete", partial["failed_checks"])

    def test_non_passing_release_gate_returns_nonzero_after_complete_run(self):
        digest = home.SURFACE_HASHES[benchmark.MANAGED_PRIMARY_DLL]
        options = types.SimpleNamespace(
            tv="10.0.0.2",
            state_root=None,
            existing_owner_state=False,
            output_directory=Path("evidence"),
            protocol="mirrored",
            blocks=2,
            trials=4,
            warmups=1,
            poll_ms=25,
            opaque_timeout_s=Decimal("6"),
            source_settle_s=Decimal("0.25"),
            trace_window_ms=400,
            settle_s=Decimal("2"),
            transport_timeout_s=60,
            cold_home=True,
            expected_managed_dll_sha256=digest,
            expected_starting_theme="gallery",
            release_gate=True,
        )
        events = []
        journal = types.SimpleNamespace(
            append=mock.Mock(side_effect=lambda kind, **payload: events.append(kind)),
            close=mock.Mock(),
        )
        runner = types.SimpleNamespace(
            run_all=mock.Mock(),
            restore=mock.Mock(),
            record_error=mock.Mock(),
            summary=mock.Mock(
                return_value={
                    "release_gate": {
                        "enabled": True,
                        "passed": False,
                        "status": "non_passing",
                        "failed_checks": ["managed_primary_p95_below_stock"],
                    }
                }
            ),
        )
        with (
            mock.patch.object(
                benchmark,
                "prepare_output",
                return_value=("run", Path("raw.jsonl"), Path("summary.json")),
            ),
            mock.patch.object(benchmark, "RawJournal", return_value=journal),
            mock.patch.object(benchmark, "BenchmarkRun", return_value=runner),
            mock.patch.object(
                benchmark,
                "write_summary_exclusive",
                side_effect=lambda path, summary: events.append("summary_written"),
            ) as write_summary,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            result = benchmark.execute(options)

        self.assertEqual(result, 1)
        runner.run_all.assert_called_once_with()
        runner.restore.assert_called_once_with()
        runner.summary.assert_called_once_with("complete")
        write_summary.assert_called_once()
        journal.append.assert_any_call(
            "run_finished",
            status="complete",
            summary_path="summary.json",
            release_gate=runner.summary.return_value["release_gate"],
        )
        self.assertLess(events.index("summary_written"), events.index("run_finished"))
        journal.close.assert_called_once_with()

        failing_journal = types.SimpleNamespace(append=mock.Mock(), close=mock.Mock())
        with (
            mock.patch.object(
                benchmark,
                "prepare_output",
                return_value=("run", Path("raw.jsonl"), Path("summary.json")),
            ),
            mock.patch.object(
                benchmark, "RawJournal", return_value=failing_journal
            ),
            mock.patch.object(benchmark, "BenchmarkRun", return_value=runner),
            mock.patch.object(
                benchmark,
                "write_summary_exclusive",
                side_effect=OSError("summary commit failed"),
            ),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            with self.assertRaisesRegex(OSError, "summary commit failed"):
                benchmark.execute(options)
        self.assertNotIn(
            "run_finished",
            [call.args[0] for call in failing_journal.append.call_args_list],
        )
        failing_journal.close.assert_called_once_with()

    def test_summary_is_strictly_serialized_before_atomic_exclusive_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            path = directory / "summary.json"
            with self.assertRaises(ValueError):
                benchmark.write_summary_exclusive(path, {"bad": float("nan")})
            self.assertFalse(path.exists())
            self.assertEqual(list(directory.glob(f".{path.name}.*.tmp")), [])

            fsync_path = directory / "fsync-failure.json"
            with (
                mock.patch.object(
                    benchmark.os,
                    "fsync",
                    side_effect=OSError("fsync failed"),
                ),
                self.assertRaisesRegex(OSError, "fsync failed"),
            ):
                benchmark.write_summary_exclusive(fsync_path, {"status": "pending"})
            self.assertFalse(fsync_path.exists())
            self.assertEqual(
                list(directory.glob(f".{fsync_path.name}.*.tmp")), []
            )

            summary = {"status": "complete", "value": 1}
            benchmark.write_summary_exclusive(path, summary)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), summary)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(list(directory.glob(f".{path.name}.*.tmp")), [])
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                benchmark.write_summary_exclusive(path, {"status": "replacement"})
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(directory.glob(f".{path.name}.*.tmp")), [])

    def test_paired_run_schedule_guards_cross_state_entries_and_ends_managed(self):
        class Journal:
            def __init__(self):
                self.events = []

            def append(self, kind, **payload):
                self.events.append((kind, payload))

        runner = object.__new__(benchmark.BenchmarkRun)
        runner.options = types.SimpleNamespace(
            protocol="paired", blocks=2, warmups=1, trials=2
        )
        runner.journal = Journal()
        runner.setup = mock.Mock()
        runner.run_phase = mock.Mock()
        runner.run_all()
        self.assertEqual(
            runner.run_phase.call_args_list,
            [
                mock.call(0, 0, "stock", required_before_state="managed"),
                mock.call(0, 1, "managed", required_before_state="recoverable"),
                mock.call(1, 0, "stock", required_before_state="managed"),
                mock.call(1, 1, "managed", required_before_state="recoverable"),
            ],
        )
        schedule = [payload for kind, payload in runner.journal.events if kind == "schedule"]
        self.assertEqual(schedule[0]["protocol"], "paired")
        self.assertEqual(schedule[0]["phases_requested"], 4)
        self.assertEqual(schedule[0]["order_by_block"], [["stock", "managed"]] * 2)

    def test_mirrored_cold_run_schedule_preserves_every_counterbalanced_position(self):
        class Journal:
            def __init__(self):
                self.events = []

            def append(self, kind, **payload):
                self.events.append((kind, payload))

        runner = object.__new__(benchmark.BenchmarkRun)
        runner.options = types.SimpleNamespace(
            cold_home=True,
            protocol="mirrored",
            blocks=2,
            warmups=1,
            trials=2,
        )
        runner.journal = Journal()
        runner.setup = mock.Mock()
        runner.run_phase = mock.Mock()
        runner.run_all()
        self.assertEqual(
            runner.run_phase.call_args_list,
            [
                mock.call(0, 0, "managed", required_before_state="managed"),
                mock.call(0, 1, "stock", required_before_state="managed"),
                mock.call(0, 2, "stock", required_before_state="recoverable"),
                mock.call(0, 3, "managed", required_before_state="recoverable"),
                mock.call(1, 0, "stock", required_before_state="managed"),
                mock.call(1, 1, "managed", required_before_state="recoverable"),
                mock.call(1, 2, "managed", required_before_state="managed"),
                mock.call(1, 3, "stock", required_before_state="managed"),
            ],
        )
        schedule = [payload for kind, payload in runner.journal.events if kind == "schedule"]
        self.assertEqual(schedule[0]["trial_mode"], "cold_renderer_restart")
        self.assertEqual(schedule[0]["protocol"], "mirrored")
        self.assertEqual(schedule[0]["phases_per_block"], 4)
        self.assertEqual(schedule[0]["phases_requested"], 8)
        self.assertEqual(schedule[0]["warmups_per_phase"], 1)
        self.assertEqual(schedule[0]["trials_per_phase"], 2)
        self.assertEqual(
            schedule[0]["order_by_block"],
            [
                ["managed", "stock", "stock", "managed"],
                ["stock", "managed", "managed", "stock"],
            ],
        )

    def test_cold_restore_recovers_renderer_before_reconciling_terminal_home_state(self):
        recovery_raw = (
            f"RECOVERY_BOOT_ID_START={TEST_BOOT_ID}\n"
            f"RECOVERY_BOOT_ID_END={TEST_BOOT_ID}\n"
            "RECOVERY_STARTED_CSFS=0\n"
            "RECOVERY_CSFS_PID=12\n"
            "RECOVERY_CSFS_START_TICKS=300\n"
            "RECOVERY_CSFS_UIDS=5001:5001:5001:5001\n"
        )

        for terminal_state, transition_expected in (
            ("managed", False),
            ("recoverable", True),
        ):
            with self.subTest(terminal_state=terminal_state):
                events = []

                class Transport:
                    def run(self, command):
                        if "RECOVERY_BOOT_ID_START" in command:
                            events.append("cold-recovery")
                            return recovery_raw
                        events.append("managed-attestation")
                        return "BENCHMARK_MANAGED_ATTESTED=1\n"

                runner = object.__new__(benchmark.BenchmarkRun)
                runner.options = types.SimpleNamespace(
                    cold_home=True,
                    poll_ms=25,
                    opaque_timeout_s=Decimal("6"),
                )
                runner.transport = Transport()
                runner.trace_original = None
                runner.starting_theme = "cinema"
                runner.profile = {}
                runner.scripts = {}
                runner.manifest = None
                runner.directory = None
                runner.local_evidence = {}
                runner.local_absences = []
                runner.local_directories = {}
                runner.restoration = {"attempted": False, "verified": False}
                runner.journal = types.SimpleNamespace(append=mock.Mock())
                runner.require_boot = mock.Mock()
                runner.read_only_transport = mock.Mock(return_value=runner.transport)
                runner.boot_probe = mock.Mock()

                def inspect(reason):
                    events.append("inspect")
                    return terminal_state

                runner.inspect_with_reconciliation = mock.Mock(side_effect=inspect)

                def transition(*args, **kwargs):
                    events.append("transition")

                runner.transition = mock.Mock(side_effect=transition)
                with (
                    mock.patch.object(home, "get_home_theme", return_value="cinema"),
                    mock.patch.object(home, "inspect_home", return_value="managed"),
                    mock.patch.object(
                        benchmark,
                        "managed_attestation_command",
                        return_value="managed-attestation-command",
                    ),
                ):
                    runner.restore()

                self.assertEqual(events[:2], ["cold-recovery", "inspect"])
                if transition_expected:
                    runner.transition.assert_called_once_with(
                        "managed", "final restoration", allow_read_retry=True
                    )
                    self.assertEqual(events[2], "transition")
                else:
                    runner.transition.assert_not_called()

    def test_failed_candidate_expectation_does_not_enter_tv_finalizer(self):
        runner = object.__new__(benchmark.BenchmarkRun)
        runner.options = types.SimpleNamespace(
            cold_home=True,
            poll_ms=25,
            opaque_timeout_s=Decimal("6"),
        )
        runner.transport = types.SimpleNamespace(run=mock.Mock())
        runner.candidate_verified = False
        runner.trace_original = None
        runner.starting_theme = "gallery"
        runner.profile = {"bundle": home.SURFACE_HASHES}
        runner.scripts = {}
        runner.directory = None
        runner.local_evidence = {}
        runner.local_absences = []
        runner.local_directories = {}
        runner.restoration = {"attempted": False, "verified": False}
        runner.journal = types.SimpleNamespace(append=mock.Mock())

        runner.restore()

        runner.transport.run.assert_not_called()
        self.assertFalse(runner.restoration["tv_verified"])
        self.assertIn("setup did not establish", runner.restoration["tv_reason"])

    def test_run_phase_journals_warmups_but_stores_only_measured_trials(self):
        class Journal:
            def __init__(self):
                self.events = []

            def append(self, kind, **payload):
                self.events.append((kind, payload))

        runner = object.__new__(benchmark.BenchmarkRun)
        runner.options = types.SimpleNamespace(warmups=2, trials=2, settle_s=Decimal("0"))
        runner.journal = Journal()
        runner.phases = []
        runner.transition = mock.Mock()
        runner.attest_condition = mock.Mock(return_value={})
        runner.snapshot = mock.Mock(side_effect=[{"sample": "before"}, {"sample": "after"}])
        runner.home_trial = mock.Mock(return_value={"home_to_opaque_wall_ms": 1.0})
        runner.direction_trial = mock.Mock(
            return_value={"client_key_up_to_first_hwc_commit_ms": 1.0}
        )
        with mock.patch.object(benchmark, "derive_interval", return_value={"interval": True}):
            runner.run_phase(0, 0, "managed")
        classes = [call.args[-1] for call in runner.home_trial.call_args_list]
        self.assertEqual(classes, ["warmup", "warmup", "measured", "measured"])
        self.assertEqual(runner.phases[0]["warmup_count"], 2)
        self.assertEqual(len(runner.phases[0]["trials"]), 2)
        runner.transition.assert_called_once_with(
            "managed", "block 0 position 0", force_script=True
        )

    def test_cold_run_phase_discards_exactly_one_warmup(self):
        class Journal:
            def __init__(self):
                self.events = []

            def append(self, kind, **payload):
                self.events.append((kind, payload))

        runner = object.__new__(benchmark.BenchmarkRun)
        runner.options = types.SimpleNamespace(
            cold_home=True, warmups=1, trials=3, settle_s=Decimal("0")
        )
        runner.journal = Journal()
        runner.phases = []
        runner.transition = mock.Mock()
        runner.attest_condition = mock.Mock(return_value={})
        runner.cold_home_trial = mock.Mock(
            side_effect=lambda block, position, sample, condition, sample_class: {
                "sample": sample,
                "sample_class": sample_class,
            }
        )
        runner.run_phase(0, 0, "stock", required_before_state="managed")
        classes = [call.args[-1] for call in runner.cold_home_trial.call_args_list]
        self.assertEqual(classes, ["warmup", "measured", "measured", "measured"])
        self.assertEqual(runner.phases[0]["warmup_count"], 1)
        self.assertIsNone(runner.phases[0]["process_interval"])
        self.assertEqual(len(runner.phases[0]["trials"]), 3)
        runner.transition.assert_called_once_with(
            "stock",
            "block 0 position 0",
            force_script=True,
            required_before_state="managed",
        )

    def test_cold_same_state_phase_does_not_replay_cross_state_script(self):
        for condition, state in (
            ("managed", "managed"),
            ("stock", "recoverable"),
        ):
            with self.subTest(condition=condition):
                runner = object.__new__(benchmark.BenchmarkRun)
                runner.options = types.SimpleNamespace(
                    cold_home=True,
                    warmups=1,
                    trials=1,
                    settle_s=Decimal("0"),
                )
                runner.journal = types.SimpleNamespace(append=mock.Mock())
                runner.phases = []
                runner.transition = mock.Mock()
                runner.attest_condition = mock.Mock(return_value={})
                runner.cold_home_trial = mock.Mock(return_value={})

                runner.run_phase(
                    0,
                    0,
                    condition,
                    required_before_state=state,
                )

                runner.transition.assert_called_once_with(
                    condition,
                    "block 0 position 0",
                    force_script=False,
                    required_before_state=state,
                )


class ExistingOwnerStateTests(unittest.TestCase):
    ADDRESS = "10.0.0.2"

    def make_layout(self, root: Path) -> Path:
        owner = root / "owner"
        tv = owner / self.ADDRESS
        tls = tv / "tls"
        for directory in (owner, tv, tls):
            directory.mkdir(mode=0o700)
            os.chmod(directory, 0o700)
        files = {
            "client.crt": b"certificate\n",
            "client.key": b"private-key\n",
            "server-pin.sha256": b"a" * 64 + b"\n",
        }
        for name, data in files.items():
            path = tls / name
            path.write_bytes(data)
            os.chmod(path, 0o600)
        return owner

    def test_mode_requires_explicit_state_root(self):
        args = benchmark.build_parser().parse_args(
            ["--tv", self.ADDRESS, "--existing-owner-state"]
        )
        with self.assertRaisesRegex(benchmark.BenchmarkError, "explicit --state-root"):
            benchmark.validate_args(args)

    def test_layout_requires_both_journals_absent(self):
        for name in ("baseline.json", "install-state.json"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                root = self.make_layout(Path(temporary))
                journal = root / self.ADDRESS / name
                journal.write_text("{}", encoding="utf-8")
                os.chmod(journal, 0o600)
                with self.assertRaisesRegex(benchmark.BenchmarkError, "both be absent"):
                    benchmark.validate_existing_owner_layout(self.ADDRESS, root)

    def test_local_surface_manifest_must_canonically_match_remote(self):
        originals = dict.fromkeys(home.SURFACE_FILES)
        profile = home._profile(
            originals,
            {"identity": "1:2", "uid": 5001, "gid": 1051, "mode": "755", "label": home.CSFS_LABEL},
        )
        data = home._manifest_bytes(profile)
        self.assertEqual(benchmark.validate_local_surface_manifest(data, profile), profile)
        other = home._profile(
            originals,
            {"identity": "1:3", "uid": 5001, "gid": 1051, "mode": "755", "label": home.CSFS_LABEL},
        )
        with self.assertRaisesRegex(benchmark.BenchmarkError, "does not match"):
            benchmark.validate_local_surface_manifest(data, other)
        noncanonical = (json.dumps(profile, indent=2, sort_keys=True) + "\n").encode()
        with self.assertRaisesRegex(benchmark.BenchmarkError, "canonical"):
            benchmark.validate_local_surface_manifest(noncanonical, profile)

    def test_existing_owner_dry_run_is_local_and_creates_no_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = self.make_layout(base)
            output = base / "evidence"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                result = benchmark.main(
                    [
                        "--tv",
                        self.ADDRESS,
                        "--state-root",
                        str(root),
                        "--existing-owner-state",
                        "--output-directory",
                        str(output),
                    ]
                )
            self.assertEqual(result, 0)
            self.assertFalse(output.exists())
            self.assertIn("journal-free existing owner migration state", stdout.getvalue())

    def test_local_evidence_snapshot_detects_replacement(self):
        class Journal:
            def append(self, kind, **payload):
                return None

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            evidence = directory / "evidence.json"
            evidence.write_text("one\n", encoding="utf-8")
            os.chmod(evidence, 0o600)
            _, initial = benchmark.read_local_evidence(evidence, directory)

            runner = object.__new__(benchmark.BenchmarkRun)
            runner.restoration = {"attempted": False, "verified": False}
            runner.transport = None
            runner.directory = directory
            runner.local_evidence = {"evidence.json": initial}
            runner.local_directories = {}
            runner.local_absences = ["baseline.json", "install-state.json"]
            runner.journal = Journal()
            runner.restore()
            self.assertTrue(runner.restoration["local_evidence_verified"])

            replacement = directory / "replacement"
            replacement.write_text("one\n", encoding="utf-8")
            os.chmod(replacement, 0o600)
            replacement.replace(evidence)
            runner.restoration = {"attempted": False, "verified": False}
            with self.assertRaisesRegex(benchmark.BenchmarkError, "local evidence file changed"):
                runner.restore()


class ForcedTransitionTests(unittest.TestCase):
    @staticmethod
    def identity(
        csfs_start,
        home_media_start,
        csfs_pid=10,
        home_media_pid=11,
        boot_id=TEST_BOOT_ID,
    ):
        return {
            "boot_id": boot_id,
            "processes": {
                "csfs": {"pid": csfs_pid, "start_ticks": csfs_start},
                "home_media": {"pid": home_media_pid, "start_ticks": home_media_start},
            },
        }

    def make_runner(
        self,
        outcome,
        before_state="managed",
        after_state="managed",
        before_ticks=(100, 200),
        after_ticks=(101, 201),
        before_pids=(10, 11),
        after_pids=(10, 11),
        before_boot_id=TEST_BOOT_ID,
        after_boot_id=TEST_BOOT_ID,
        cold_home=False,
    ):
        class Journal:
            def __init__(self):
                self.events = []

            def append(self, kind, **payload):
                self.events.append((kind, payload))

        class Transport:
            def __init__(self, result):
                self.result = result
                self.calls = []

            def run(self, command):
                self.calls.append(command)
                if isinstance(self.result, BaseException):
                    raise self.result
                return self.result

        profile = home._profile(
            dict.fromkeys(home.SURFACE_FILES),
            {"identity": "1:2", "uid": 5001, "gid": 1051, "mode": "755", "label": home.CSFS_LABEL},
        )
        runner = object.__new__(benchmark.BenchmarkRun)
        runner.transport = Transport(outcome)
        runner.profile = profile
        runner.scripts = home._script_payloads(profile)
        runner.journal = Journal()
        runner.boot_id = TEST_BOOT_ID
        runner.options = types.SimpleNamespace(cold_home=cold_home)
        runner.inspect_once = mock.Mock(side_effect=[before_state, after_state])
        runner.inspect_with_reconciliation = mock.Mock(return_value=after_state)
        runner.process_identity_probe = mock.Mock(
            side_effect=[
                self.identity(
                    before_ticks[0],
                    before_ticks[1],
                    before_pids[0],
                    before_pids[1],
                    before_boot_id,
                ),
                self.identity(
                    after_ticks[0],
                    after_ticks[1],
                    after_pids[0],
                    after_pids[1],
                    after_boot_id,
                ),
            ]
        )
        return runner

    def test_same_pid_with_different_start_tick_is_accepted(self):
        runner = self.make_runner("BENCHMARK_HOME_STATE=managed\n")
        result = runner.transition("managed", "test", force_script=True)
        self.assertTrue(result["mutation_dispatched"])
        self.assertTrue(result["restart_proven"])
        self.assertEqual(len(runner.transport.calls), 1)
        proof = [
            payload
            for kind, payload in runner.journal.events
            if kind == "home_transition_restart_proof"
        ]
        self.assertEqual(len(proof), 1)
        self.assertTrue(proof[0]["restart_proven"])
        self.assertEqual(
            proof[0]["restart_proof_semantics"],
            "same_boot_and_each_stable_start_ticks_strictly_increased",
        )

    def test_legacy_different_pid_with_nonadvancing_start_tick_is_rejected(self):
        for after_start in (71561279, 67882126):
            with self.subTest(after_start=after_start):
                runner = self.make_runner(
                    "BENCHMARK_HOME_STATE=managed\n",
                    before_ticks=(71561279, 800),
                    after_ticks=(after_start, 900),
                    before_pids=(15261, 20),
                    after_pids=(14048, 21),
                )
                with self.assertRaisesRegex(
                    benchmark.BenchmarkError, "start ticks did not advance"
                ):
                    runner.transition("managed", "test", force_script=True)

    def test_cold_mode_accepts_older_or_equal_pool_worker_start_ticks(self):
        for after_ticks in ((67882126, 700), (71561279, 800)):
            with self.subTest(after_ticks=after_ticks):
                runner = self.make_runner(
                    "BENCHMARK_HOME_STATE=managed\n",
                    before_ticks=(71561279, 800),
                    after_ticks=after_ticks,
                    before_pids=(15261, 20),
                    after_pids=(14048, 21),
                    cold_home=True,
                )
                result = runner.transition("managed", "test", force_script=True)
                self.assertTrue(result["restart_proven"])
                self.assertEqual(
                    result["restart_proof_semantics"],
                    "same_boot_and_each_stable_pid_start_ticks_tuple_changed",
                )

    def test_forced_cross_state_clean_return_requires_restart(self):
        runner = self.make_runner(
            "BENCHMARK_HOME_STATE=stock\n",
            before_state="managed",
            after_state="recoverable",
        )
        result = runner.transition("stock", "test", force_script=True)
        self.assertEqual(result["before"], "managed")
        self.assertEqual(result["after"], "recoverable")
        self.assertTrue(result["restart_proven"])
        self.assertEqual(len(runner.transport.calls), 1)

    def test_identical_process_identity_tuple_is_rejected(self):
        runner = self.make_runner(
            "BENCHMARK_HOME_STATE=managed\n",
            after_ticks=(100, 200),
            cold_home=True,
        )
        with self.assertRaisesRegex(
            benchmark.BenchmarkError, "stable identity tuple did not change"
        ):
            runner.transition("managed", "test", force_script=True)
        self.assertEqual(len(runner.transport.calls), 1)
        proof = [
            payload
            for kind, payload in runner.journal.events
            if kind == "home_transition_restart_proof"
        ]
        self.assertFalse(proof[0]["restart_proven"])
        self.assertEqual(
            proof[0]["restart_proof_semantics"],
            "same_boot_and_each_stable_pid_start_ticks_tuple_changed",
        )

    def test_boot_change_is_rejected(self):
        runner = self.make_runner(
            "BENCHMARK_HOME_STATE=managed\n",
            after_boot_id="22222222-2222-2222-2222-222222222222",
            cold_home=True,
        )
        with self.assertRaisesRegex(benchmark.BenchmarkError, "benchmark boot"):
            runner.transition("managed", "test", force_script=True)
        proof = [
            payload
            for kind, payload in runner.journal.events
            if kind == "home_transition_restart_proof"
        ]
        self.assertFalse(proof[0]["restart_proven"])

    def test_required_paired_start_state_rejects_before_dispatch(self):
        runner = self.make_runner(
            "BENCHMARK_HOME_STATE=stock\n",
            before_state="recoverable",
            after_state="recoverable",
        )
        with self.assertRaisesRegex(benchmark.BenchmarkError, "must begin from managed Home"):
            runner.transition(
                "stock",
                "paired block 0",
                force_script=True,
                required_before_state="managed",
            )
        self.assertEqual(runner.transport.calls, [])
        runner.process_identity_probe.assert_not_called()

    def test_ambiguous_mutation_retries_only_after_probe_and_never_replays(self):
        runner = self.make_runner(ConnectionResetError("unused"))
        del runner.process_identity_probe
        before_raw = process_identity_output(csfs_start=100, home_media_start=200)
        after_raw = process_identity_output(csfs_start=101, home_media_start=201)
        identity_command = benchmark.process_identity_command()
        mutation_command = benchmark.resume_home_command(runner.profile, runner.scripts)

        class Transport:
            def __init__(self):
                self.commands = []
                self.identity_attempts = 0
                self.mutation_attempts = 0

            def run(self, command):
                self.commands.append(command)
                if command == identity_command:
                    self.identity_attempts += 1
                    if self.identity_attempts == 1:
                        return before_raw
                    if self.identity_attempts == 2:
                        raise ConnectionResetError("listener restarting")
                    if self.identity_attempts == 3:
                        return after_raw
                    raise AssertionError("unexpected identity probe")
                if command == mutation_command:
                    self.mutation_attempts += 1
                    raise ConnectionResetError("ambiguous mutation")
                raise AssertionError("unexpected command")

        runner.transport = Transport()
        runner.inspect_once = mock.Mock(return_value="managed")
        runner.inspect_with_reconciliation = mock.Mock(return_value="managed")
        with mock.patch.object(benchmark.time, "sleep"):
            result = runner.transition("managed", "test", force_script=True)
        self.assertTrue(result["reconciled_after_ambiguity"])
        self.assertTrue(result["restart_proven"])
        self.assertEqual(runner.transport.mutation_attempts, 1)
        self.assertEqual(runner.transport.identity_attempts, 3)
        self.assertEqual(runner.transport.commands.count(mutation_command), 1)
        self.assertEqual(runner.inspect_once.call_count, 2)
        runner.inspect_with_reconciliation.assert_not_called()
        retries = [
            payload for kind, payload in runner.journal.events if kind == "read_only_retry"
        ]
        self.assertEqual(len(retries), 1)
        self.assertIn("after test process identity", retries[0]["context"])


class PacedTransportTests(unittest.TestCase):
    def test_gap_is_measured_from_completion_to_next_start(self):
        class Clock:
            def __init__(self):
                self.now = 10.0
                self.sleeps = []

            def monotonic(self):
                return self.now

            def sleep(self, delay):
                self.sleeps.append(delay)
                self.now += delay

        class Transport:
            def __init__(self, clock):
                self.clock = clock
                self.starts = []

            def run(self, command):
                self.starts.append(self.clock.now)
                self.clock.now += 0.2
                return command

        clock = Clock()
        transport = Transport(clock)
        paced = benchmark.PacedTransport(
            transport, minimum_gap_s=0.75, clock=clock.monotonic, sleeper=clock.sleep
        )
        self.assertEqual(paced.run("first"), "first")
        clock.now += 0.25
        self.assertEqual(paced.run("second"), "second")
        self.assertEqual(len(clock.sleeps), 1)
        self.assertAlmostEqual(clock.sleeps[0], 0.5)
        self.assertAlmostEqual(transport.starts[1] - 10.2, 0.75)

    def test_raw_non_read_command_is_never_retried(self):
        class Transport:
            def __init__(self):
                self.calls = []

            def run(self, command):
                self.calls.append(command)
                raise ConnectionResetError("ambiguous raw dispatch")

        transport = Transport()
        paced = benchmark.PacedTransport(transport)
        with self.assertRaisesRegex(ConnectionResetError, "ambiguous raw dispatch"):
            paced.run("MUTATION_OR_TIMED_COMMAND")
        self.assertEqual(transport.calls, ["MUTATION_OR_TIMED_COMMAND"])


class ReadOnlyRetryTests(unittest.TestCase):
    def test_proxy_retries_only_failed_inner_inspection_command(self):
        class Journal:
            def __init__(self):
                self.events = []

            def append(self, kind, **payload):
                self.events.append((kind, payload))

        profile = home._profile(
            dict.fromkeys(home.SURFACE_FILES),
            {"identity": "1:2", "uid": 5001, "gid": 1051, "mode": "755", "label": home.CSFS_LABEL},
        )
        encoded_manifest = base64.b64encode(home._manifest_bytes(profile)).decode("ascii")

        class Transport:
            def __init__(self):
                self.commands = []

            def run(self, command):
                self.commands.append(command)
                call = len(self.commands)
                if call == 1:
                    return "HOME_FORMAT=surface\n"
                if call == 2:
                    raise ConnectionResetError("listener restarting")
                if call == 3:
                    return encoded_manifest
                if call == 4:
                    return "HOME_STATE=managed\n"
                raise AssertionError("unexpected transport call")

        journal = Journal()
        transport = Transport()
        paced = benchmark.PacedTransport(transport, minimum_gap_s=0)
        proxy = benchmark.ReadOnlyRetryTransport(paced, journal, "test Home inspection")
        with mock.patch.object(benchmark.time, "sleep"):
            self.assertEqual(home.inspect_home(proxy), "managed")
            benchmark.time.sleep.assert_called_once_with(0.75)
        self.assertEqual(len(transport.commands), 4)
        self.assertNotEqual(transport.commands[0], transport.commands[1])
        self.assertEqual(transport.commands[1], transport.commands[2])
        self.assertNotEqual(transport.commands[2], transport.commands[3])
        self.assertEqual(len(journal.events), 1)
        kind, event = journal.events[0]
        self.assertEqual(kind, "read_only_retry")
        self.assertEqual(event["context"], "test Home inspection")
        self.assertEqual(event["retry_scope"], "individual_transport_run")
        self.assertEqual(event["command_ordinal"], 2)
        self.assertEqual(event["failed_attempt"], 1)
        self.assertEqual(event["next_attempt"], 2)
        self.assertEqual(event["maximum_attempts"], 5)
        self.assertEqual(event["listener_restart_delay_seconds"], 0.75)


if __name__ == "__main__":
    unittest.main()
