import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from frame_debloat import cli


EXPECTED_APPS = {
    "com.samsung.tizen.samsung-analytics",
    "com.samsung.tv.acr",
    "com.samsung.tv.adagent-service",
    "com.samsung.tv.targeted-ad-service",
    "org.tizen.bms-service",
    "com.samsung.tv.slive-daemon",
    "org.tizen.remotepc",
    "com.samsung.tv.coba.pconscreen",
    "com.samsung.tv.workspace-plugin",
}


def valid_baseline(manifest):
    return {
        "boot_id": "11111111-1111-1111-1111-111111111111",
        "applications": {item["id"]: "false" for item in manifest["applications"]},
        "paths": {item["path"]: "absent" for item in manifest["condition_blockers"]},
        "masks": {
            f"/run/systemd/system/{unit}": "absent" for unit in manifest["runtime_masks"]
        },
    }


def valid_state(manifest, identity, phase="debloat_verified_current_boot"):
    hashes = {
        "ArchiveRoot.dll": manifest["bootstrap"]["archive_root_sha256"],
        "ArchiveRoot.runtimeconfig.json": manifest["bootstrap"]["runtime_config_sha256"],
        "frame-root-shell.sh": "1" * 64,
        "frame-debloat-root.service": "2" * 64,
        "server.key": "3" * 64,
        "server.crt": "4" * 64,
        "client.crt": "5" * 64,
    }
    return {
        "schema": 1,
        "tv_address": "192.168.1.50",
        "package": "archive-root-0123456789abcdef",
        "stage": "/home/owner/share/tmp/sdk_tools/archive-root-0123456789abcdef",
        "phase": phase,
        "identity": identity,
        "asset_hashes": hashes,
        "home_overlay": True,
    }


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.manifest = cli.load_manifest()

    def test_manifest_is_exactly_the_verified_target(self):
        self.assertEqual(self.manifest["target"]["model"], "QN55LS03FAFXZA")
        self.assertEqual(self.manifest["target"]["firmware"], "T-PTMFAKUC-0090-1301.0")
        self.assertEqual({item["id"] for item in self.manifest["applications"]}, EXPECTED_APPS)

    def test_manifest_has_only_verified_service_controls(self):
        blockers = {item["path"] for item in self.manifest["condition_blockers"]}
        self.assertEqual(
            blockers,
            {
                "/opt/usr/share/systemd/system/pisa-service",
                "/opt/usr/share/systemd/system/bms",
                "/opt/usr/share/systemd/system/slive-provider-daemon",
            },
        )
        self.assertEqual(
            self.manifest["runtime_masks"],
            ["org.tizen.remotepc.service", "org.tizen.remotepc.busname"],
        )

    def test_apply_plan_covers_every_manifest_entry(self):
        apply = cli.apply_plan(self.manifest)
        expected = len(EXPECTED_APPS) + len(self.manifest["condition_blockers"]) + 1
        self.assertEqual(len(apply), expected)
        for app_id in EXPECTED_APPS:
            self.assertTrue(any(app_id in command and "pkgcmd -D" in command for _, command in apply))

    def test_recorded_baseline_drives_two_pass_rollback(self):
        lines = ["BOOT_ID=11111111-1111-1111-1111-111111111111"]
        for app in self.manifest["applications"]:
            lines.append(f"APP:{app['id']}=false")
        for blocker in self.manifest["condition_blockers"]:
            lines.append(f"PATH:{blocker['path']}=absent")
        for unit in self.manifest["runtime_masks"]:
            lines.append(f"MASK:/run/systemd/system/{unit}=absent")
        baseline = cli.parse_baseline("\n".join(lines), self.manifest)
        command = cli.baseline_rollback_command(self.manifest, baseline)
        first_mutation = command.index("pkgcmd -A")
        self.assertLess(command.index("stat -c"), first_mutation)
        self.assertLess(command.index("readlink"), first_mutation)
        self.assertIn("baseline rollback completed", command)

    def test_ambiguous_baseline_values_are_rejected(self):
        lines = ["BOOT_ID=11111111-1111-1111-1111-111111111111"]
        lines.extend(f"APP:{app['id']}=false" for app in self.manifest["applications"])
        lines.extend(f"PATH:{item['path']}=absent" for item in self.manifest["condition_blockers"])
        lines.extend(
            f"MASK:/run/systemd/system/{unit}=/foreign" for unit in self.manifest["runtime_masks"]
        )
        with self.assertRaisesRegex(cli.DebloatError, "ambiguous"):
            cli.parse_baseline("\n".join(lines), self.manifest)

    def test_preexisting_runtime_masks_are_rejected_for_changed_boot_safety(self):
        baseline = valid_baseline(self.manifest)
        key = next(iter(baseline["masks"]))
        baseline["masks"][key] = "/dev/null"
        with self.assertRaisesRegex(cli.DebloatError, "ambiguous"):
            cli.validate_baseline(baseline, self.manifest)

    def test_exact_status_checks_conditions_and_mask_load_state(self):
        command = cli.exact_status_command(self.manifest)
        self.assertIn("ConditionResult --value", command)
        self.assertIn("LoadState --value", command)
        self.assertIn("= masked", command)

    def test_generated_remote_commands_are_posix_shell_syntax(self):
        commands = [command for _, command in cli.apply_plan(self.manifest)]
        commands.extend([
            cli.preflight_command(self.manifest["target"]),
            cli.status_command(self.manifest),
            cli.exact_status_command(self.manifest),
            cli.baseline_command(self.manifest),
        ])
        for command in commands:
            checked = subprocess.run(
                ["/bin/sh", "-n"], input=command, text=True, capture_output=True, check=False
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)


class CliTests(unittest.TestCase):
    def test_legacy_unjournaled_apply_is_not_exposed(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["apply"])

    def test_install_is_offline_dry_run_by_default(self):
        output = io.StringIO()
        with mock.patch.object(cli, "fetch_identity") as identity, mock.patch.object(
            cli, "bootstrap_current_boot"
        ) as bootstrap, contextlib.redirect_stdout(output):
            result = cli.main(["install", "--tv", "192.168.1.50"])
        self.assertEqual(result, 0)
        identity.assert_not_called()
        bootstrap.assert_not_called()
        self.assertIn("DRY RUN", output.getvalue())

    def test_compatibility_mismatch_is_rejected(self):
        target = cli.load_manifest()["target"]
        with self.assertRaisesRegex(cli.DebloatError, "firmware"):
            cli.require_compatible(
                {
                    "model": target["model"],
                    "firmware": "different",
                    "operating_system": target["operating_system"],
                },
                target,
            )

    def test_combined_install_records_baseline_and_verifies_home(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["target"]["model"],
            "firmware": manifest["target"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }
        baseline_lines = ["BOOT_ID=11111111-1111-1111-1111-111111111111"]
        baseline_lines.extend(f"APP:{item['id']}=false" for item in manifest["applications"])
        baseline_lines.extend(f"PATH:{item['path']}=absent" for item in manifest["condition_blockers"])
        baseline_lines.extend(
            f"MASK:/run/systemd/system/{unit}=absent" for unit in manifest["runtime_masks"]
        )
        calls = []

        class FakeTransport:
            def run(self, command):
                calls.append(command)
                if "root preflight ok" in command:
                    return "root preflight ok: armv7l / System::Privileged\n"
                if "BOOT_ID=" in command:
                    return "\n".join(baseline_lines) + "\n"
                if "debloat postconditions verified" in command:
                    return "debloat postconditions verified\n"
                return ""

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "state" / "192.168.1.50"
            directory.mkdir(parents=True)
            bootstrap_state = valid_state(manifest, identity, "baseline_saved")
            (directory / "bootstrap-state.json").write_text(json.dumps(bootstrap_state) + "\n")
            with mock.patch.object(cli, "fetch_identity", return_value=identity), mock.patch.object(
                cli, "sdb_preflight"
            ), mock.patch.object(
                cli, "bootstrap_current_boot", return_value=(FakeTransport(), directory)
            ), mock.patch.object(cli, "home_preflight_host", return_value="dotnet"), mock.patch.object(
                cli, "install_home"
            ) as home_install, contextlib.redirect_stdout(io.StringIO()):
                cli.execute_install("192.168.1.50", Path(temporary) / "state", manifest)
            home_install.assert_called_once()
            state = json.loads((directory / "install-state.json").read_text())
            baseline = json.loads((directory / "baseline.json").read_text())
        self.assertEqual(state["phase"], "debloat_verified_current_boot")
        self.assertTrue(state["home_overlay"])
        self.assertEqual(set(baseline["applications"]), EXPECTED_APPS)
        self.assertTrue(any("pkgcmd -D" in command for command in calls))
        self.assertTrue(any("debloat postconditions verified" in command for command in calls))

    def test_root_recovery_preserves_install_journal(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["target"]["model"],
            "firmware": manifest["target"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }

        class FakeTransport:
            def run(self, command):
                return "root preflight ok: armv7l / System::Privileged\n"

        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / "state"
            directory = state_root.resolve() / "192.168.1.50"
            directory.mkdir(parents=True)
            (directory / "baseline.json").write_text(json.dumps(valid_baseline(manifest)) + "\n", encoding="utf-8")
            journal = json.dumps(valid_state(manifest, identity, "rollback_dispatched")) + "\n"
            (directory / "install-state.json").write_text(journal, encoding="utf-8")
            with mock.patch.object(cli, "fetch_identity", return_value=identity), mock.patch.object(
                cli, "sdb_preflight"
            ), mock.patch.object(
                cli, "bootstrap_current_boot", return_value=(FakeTransport(), directory)
            ), mock.patch.object(
                cli, "expected_recovery_asset_hashes", return_value=valid_state(manifest, identity)["asset_hashes"]
            ), contextlib.redirect_stdout(io.StringIO()):
                cli.execute_root_recovery("192.168.1.50", state_root, manifest)
            after = (directory / "install-state.json").read_text(encoding="utf-8")
        self.assertEqual(after, journal)

    def test_root_recovery_rejects_malformed_transaction_before_sdb(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["target"]["model"],
            "firmware": manifest["target"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / "state"
            directory = state_root.resolve() / "192.168.1.50"
            directory.mkdir(parents=True)
            (directory / "baseline.json").write_text("{}\n", encoding="utf-8")
            (directory / "install-state.json").write_text(
                json.dumps(valid_state(manifest, identity)) + "\n", encoding="utf-8"
            )
            with mock.patch.object(cli, "fetch_identity", return_value=identity), mock.patch.object(
                cli, "sdb_preflight"
            ) as sdb:
                with self.assertRaisesRegex(cli.DebloatError, "baseline"):
                    cli.execute_root_recovery("192.168.1.50", state_root, manifest)
            sdb.assert_not_called()

    def test_root_recovery_rejects_journal_hash_drift_before_sdb(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["target"]["model"],
            "firmware": manifest["target"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / "state"
            directory = state_root.resolve() / "192.168.1.50"
            directory.mkdir(parents=True)
            (directory / "baseline.json").write_text(
                json.dumps(valid_baseline(manifest)) + "\n", encoding="utf-8"
            )
            journal = valid_state(manifest, identity)
            (directory / "install-state.json").write_text(json.dumps(journal) + "\n", encoding="utf-8")
            expected = dict(journal["asset_hashes"])
            expected["server.crt"] = "f" * 64
            with mock.patch.object(cli, "fetch_identity", return_value=identity), mock.patch.object(
                cli, "expected_recovery_asset_hashes", return_value=expected
            ), mock.patch.object(cli, "sdb_preflight") as sdb:
                with self.assertRaisesRegex(cli.DebloatError, "asset hashes"):
                    cli.execute_root_recovery("192.168.1.50", state_root, manifest)
            sdb.assert_not_called()

    def test_existing_immutable_baseline_refuses_reinstall(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["target"]["model"],
            "firmware": manifest["target"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }

        class FakeTransport:
            def run(self, command):
                if "root preflight ok" in command:
                    return "root preflight ok: armv7l / System::Privileged\n"
                raise AssertionError("baseline must not be recaptured")

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "state" / "192.168.1.50"
            directory.mkdir(parents=True)
            (directory / "baseline.json").write_text("{}\n", encoding="utf-8")
            (directory / "install-state.json").write_text('{"phase":"manifest_applied"}\n')
            with mock.patch.object(cli, "fetch_identity", return_value=identity), mock.patch.object(
                cli, "sdb_preflight"
            ), mock.patch.object(
                cli, "bootstrap_current_boot", return_value=(FakeTransport(), directory)
            ), mock.patch.object(cli, "home_preflight_host", return_value="dotnet"):
                with self.assertRaisesRegex(cli.DebloatError, "immutable"):
                    cli.execute_install("192.168.1.50", Path(temporary) / "state", manifest)

    def test_rollback_preflights_before_home_mutation_and_journals_dispatch(self):
        manifest = cli.load_manifest()
        baseline = valid_baseline(manifest)
        identity = {
            "model": manifest["target"]["model"],
            "firmware": manifest["target"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }
        events = []

        class FakeTransport:
            def run(self, command):
                events.append("preflight" if "baseline rollback preflight ok" in command else "rollback")
                return "baseline rollback preflight ok\n" if events[-1] == "preflight" else "baseline rollback completed\n"

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "state" / "192.168.1.50"
            directory.mkdir(parents=True)
            (directory / "baseline.json").write_text(json.dumps(baseline), encoding="utf-8")
            state_path = directory / "install-state.json"
            state_path.write_text(json.dumps(valid_state(manifest, identity, "home_overlay_applied")) + "\n")
            with mock.patch.object(cli, "fetch_identity", return_value=identity), mock.patch.object(
                cli, "local_tls_transport", return_value=(FakeTransport(), directory)
            ), mock.patch.object(
                cli, "expected_recovery_asset_hashes", return_value=valid_state(manifest, identity)["asset_hashes"]
            ), mock.patch.object(cli, "inspect_home", side_effect=lambda *_: events.append("inspect") or "active"), mock.patch.object(
                cli, "rollback_home", side_effect=lambda *_: events.append("home")
            ), contextlib.redirect_stdout(io.StringIO()):
                cli.execute_local_rollback("192.168.1.50", Path(temporary) / "state", manifest)
            state = json.loads(state_path.read_text())
        self.assertEqual(events[:3], ["preflight", "inspect", "home"])
        self.assertEqual(state["phase"], "rolled_back_current_boot")


if __name__ == "__main__":
    unittest.main()
