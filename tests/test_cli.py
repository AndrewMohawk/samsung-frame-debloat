import contextlib
import io
import json
import sqlite3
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

    def test_manifest_separates_runtime_profile_from_tested_reference(self):
        self.assertEqual(self.manifest["tested_reference"]["model"], "QN55LS03FAFXZA")
        self.assertEqual(self.manifest["tested_reference"]["firmware"], "T-PTMFAKUC-0090-1301.0")
        self.assertNotIn("model", self.manifest["target"])
        self.assertNotIn("firmware", self.manifest["target"])
        self.assertEqual(self.manifest["target"]["operating_system"], "Tizen 9.0")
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

    def test_package_queries_support_current_and_intended_legacy_schemas(self):
        schemas = (
            ("current", "package_app_info", "app_id"),
            ("legacy", "app_info", "appid"),
        )
        for expected_schema, table, id_column in schemas:
            with self.subTest(schema=expected_schema), tempfile.TemporaryDirectory() as temporary:
                database = Path(temporary) / "packages.db"
                with sqlite3.connect(database) as connection:
                    connection.execute(
                        f'CREATE TABLE "{table}" ("{id_column}" TEXT, "app_disable" TEXT)'
                    )
                    connection.execute(
                        f'INSERT INTO "{table}" ("{id_column}", "app_disable") VALUES (?, ?)',
                        ("example.app", "false"),
                    )
                command = "\n".join(
                    [
                        "set -eu",
                        *cli._package_schema_lines(str(database)),
                        "printf 'SCHEMA=%s\\n' \"$pkg_schema\"",
                        cli._package_query(
                            'SELECT {id_column}||\'=\'||"app_disable" FROM {table};'
                        ),
                    ]
                )
                checked = subprocess.run(
                    ["/bin/sh"], input=command, text=True, capture_output=True, check=False
                )
                self.assertEqual(checked.returncode, 0, checked.stderr)
                self.assertEqual(
                    checked.stdout, f"SCHEMA={expected_schema}\nexample.app=false\n"
                )

    def test_package_schema_selection_rejects_missing_malformed_and_ambiguous(self):
        cases = {
            "missing": (),
            "malformed": (("package_app_info", "app_id", False),),
            "ambiguous": (
                ("package_app_info", "app_id", True),
                ("app_info", "appid", True),
            ),
        }
        for name, tables in cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temporary:
                database = Path(temporary) / "packages.db"
                with sqlite3.connect(database) as connection:
                    for table, id_column, complete in tables:
                        columns = f'"{id_column}" TEXT'
                        if complete:
                            columns += ', "app_disable" TEXT'
                        connection.execute(f'CREATE TABLE "{table}" ({columns})')
                command = "\n".join(
                    [
                        "set -eu",
                        *cli._package_schema_lines(str(database)),
                        "printf 'unexpected success\\n'",
                    ]
                )
                checked = subprocess.run(
                    ["/bin/sh"], input=command, text=True, capture_output=True, check=False
                )
                self.assertEqual(checked.returncode, 78)
                self.assertEqual(checked.stdout, "")
                self.assertIn("unsupported or ambiguous", checked.stderr)

    def test_all_package_commands_validate_and_use_selected_schema(self):
        baseline = valid_baseline(self.manifest)
        commands = (
            cli.baseline_command(self.manifest),
            cli.status_command(self.manifest),
            cli.exact_status_command(self.manifest),
            cli.baseline_rollback_preflight_command(self.manifest, baseline),
            cli.baseline_rollback_command(self.manifest, baseline),
            cli.strict_baseline_postcondition_command(self.manifest, baseline),
        )
        for command in commands:
            with self.subTest(command=command.splitlines()[-1]):
                self.assertIn("sqlite_master", command)
                self.assertIn("pragma_table_info", command)
                self.assertIn("pkg_schema=current", command)
                self.assertIn("pkg_schema=legacy", command)
                self.assertIn('FROM "package_app_info"', command)
                self.assertIn('FROM "app_info"', command)
                self.assertIn('"app_id"', command)
                self.assertIn('"appid"', command)

    def test_generated_remote_commands_are_posix_shell_syntax(self):
        baseline = valid_baseline(self.manifest)
        commands = [command for _, command in cli.apply_plan(self.manifest)]
        commands.extend([
            cli.preflight_command(self.manifest["target"]),
            cli.status_command(self.manifest),
            cli.exact_status_command(self.manifest),
            cli.baseline_command(self.manifest),
            cli.baseline_rollback_preflight_command(self.manifest, baseline),
            cli.baseline_rollback_command(self.manifest, baseline),
            cli.strict_baseline_postcondition_command(self.manifest, baseline),
            cli.bootstrap_stage_absent_command(valid_state(self.manifest, {
                "model": self.manifest["tested_reference"]["model"],
                "firmware": self.manifest["tested_reference"]["firmware"],
                "operating_system": self.manifest["target"]["operating_system"],
            })),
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

    def test_install_dry_run_describes_packaged_home_surface(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["install", "--tv", "192.168.1.50"]), 0)
        plan = output.getvalue()
        self.assertIn("packaged source-owned Home plugin and artwork", plan)
        self.assertIn("guarded read-only mount", plan)
        self.assertIn("current boot", plan)
        for obsolete_claim in ("locally patch", "CompHome", "Terra", "banner"):
            self.assertNotIn(obsolete_claim, plan)

    def test_theme_help_and_dry_run_describe_home_layouts(self):
        help_output = io.StringIO()
        with contextlib.redirect_stdout(help_output), self.assertRaises(SystemExit) as exited:
            cli.main(["theme", "--help"])
        self.assertEqual(exited.exception.code, 0)
        self.assertIn("Gallery, Cinema, and Launcher layouts", help_output.getvalue())
        self.assertNotIn("icon theme", help_output.getvalue())
        output = io.StringIO()
        with mock.patch.object(cli, "execute_home_theme") as apply, contextlib.redirect_stdout(output):
            result = cli.main(["theme", "--tv", "192.168.1.50", "--set", "cinema"])
        self.assertEqual(result, 0)
        apply.assert_not_called()
        self.assertIn("Home layout and artwork to cinema", output.getvalue())

    def test_uninstall_is_offline_dry_run_by_default(self):
        output = io.StringIO()
        with mock.patch.object(cli, "fetch_identity") as identity, mock.patch.object(
            cli, "wait_uninstall_receipt"
        ) as receipt, contextlib.redirect_stdout(output):
            result = cli.main(["uninstall", "--tv", "192.168.1.50"])
        self.assertEqual(result, 0)
        identity.assert_not_called()
        receipt.assert_not_called()
        self.assertIn("DRY RUN", output.getvalue())

    def test_model_and_firmware_do_not_restrict_fresh_install(self):
        target = cli.load_manifest()["target"]
        cli.require_runtime_compatible(
            {
                "model": "QN65LS03FAFXZA",
                "firmware": "a-different-firmware",
                "operating_system": target["operating_system"],
            },
            target,
        )

    def test_runtime_platform_and_malformed_identity_are_rejected(self):
        target = cli.load_manifest()["target"]
        with self.assertRaisesRegex(cli.DebloatError, "operating_system"):
            cli.require_runtime_compatible(
                {"model": "Frame", "firmware": "1", "operating_system": "Tizen 8.0"},
                target,
            )
        with self.assertRaisesRegex(cli.DebloatError, "model"):
            cli.require_runtime_compatible(
                {"model": "bad\nmodel", "firmware": "1", "operating_system": "Tizen 9.0"},
                target,
            )

    def test_existing_transaction_remains_bound_to_recorded_identity(self):
        with self.assertRaisesRegex(cli.DebloatError, "firmware"):
            cli.require_same_device(
                {"model": "Frame", "firmware": "2", "operating_system": "Tizen 9.0"},
                {"model": "Frame", "firmware": "1", "operating_system": "Tizen 9.0"},
            )

    def test_combined_install_records_baseline_and_verifies_home(self):
        manifest = cli.load_manifest()
        identity = {
            "model": "QN65LS03FAFXZA",
            "firmware": "T-PTMFAKUC-0099-9999.9",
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
            ) as sdb_gate, mock.patch.object(
                cli, "bootstrap_current_boot", return_value=(FakeTransport(), directory)
            ) as bootstrap, mock.patch.object(cli, "home_preflight_host", return_value="dotnet"), mock.patch.object(
                cli, "prepare_home"
            ) as home_prepare, mock.patch.object(
                cli, "install_prepared_home"
            ) as home_install, contextlib.redirect_stdout(io.StringIO()):
                cli.execute_install("192.168.1.50", Path(temporary) / "state", manifest)
            sdb_gate.assert_called_once_with("192.168.1.50", manifest["target"], identity["model"])
            self.assertEqual(bootstrap.call_args.args[2], identity["model"])
            home_prepare.assert_called_once()
            home_install.assert_called_once()
            state = json.loads((directory / "install-state.json").read_text())
            baseline = json.loads((directory / "baseline.json").read_text())
        self.assertEqual(state["phase"], "debloat_verified_current_boot")
        self.assertTrue(state["home_overlay"])
        self.assertEqual(set(baseline["applications"]), EXPECTED_APPS)
        self.assertTrue(any("pkgcmd -D" in command for command in calls))
        self.assertTrue(any("debloat postconditions verified" in command for command in calls))

    def test_home_profile_failure_precedes_cleanup_mutation(self):
        manifest = cli.load_manifest()
        identity = {
            "model": "QN65LS03FAFXZA",
            "firmware": "unrecognized-firmware",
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
                return ""

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "state" / "192.168.1.50"
            directory.mkdir(parents=True)
            (directory / "bootstrap-state.json").write_text(
                json.dumps(valid_state(manifest, identity, "baseline_saved")) + "\n"
            )
            with mock.patch.object(cli, "fetch_identity", return_value=identity), mock.patch.object(
                cli, "sdb_preflight"
            ), mock.patch.object(
                cli, "bootstrap_current_boot", return_value=(FakeTransport(), directory)
            ), mock.patch.object(cli, "home_preflight_host", return_value="dotnet"), mock.patch.object(
                cli, "prepare_home", side_effect=cli.HomeError("unknown Home profile")
            ), mock.patch.object(cli, "install_prepared_home") as commit:
                with self.assertRaisesRegex(cli.HomeError, "unknown Home profile"):
                    cli.execute_install("192.168.1.50", Path(temporary) / "state", manifest)
            state = json.loads((directory / "install-state.json").read_text())
        commit.assert_not_called()
        self.assertEqual(state["phase"], "failed_during_home_prepare")
        self.assertFalse(any("pkgcmd -D" in command for command in calls))

    def test_root_recovery_preserves_install_journal(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["tested_reference"]["model"],
            "firmware": manifest["tested_reference"]["firmware"],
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
            "model": manifest["tested_reference"]["model"],
            "firmware": manifest["tested_reference"]["firmware"],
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
            "model": manifest["tested_reference"]["model"],
            "firmware": manifest["tested_reference"]["firmware"],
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
            "model": manifest["tested_reference"]["model"],
            "firmware": manifest["tested_reference"]["firmware"],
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
            "model": manifest["tested_reference"]["model"],
            "firmware": manifest["tested_reference"]["firmware"],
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
                cli, "local_tls_transport", return_value=(FakeTransport(), directory.resolve())
            ), mock.patch.object(
                cli, "expected_recovery_asset_hashes", return_value=valid_state(manifest, identity)["asset_hashes"]
            ), mock.patch.object(cli, "inspect_home", side_effect=lambda *_: events.append("inspect") or "managed"), mock.patch.object(
                cli, "rollback_home", side_effect=lambda *_: events.append("home")
            ), contextlib.redirect_stdout(io.StringIO()):
                cli.execute_local_rollback("192.168.1.50", Path(temporary) / "state", manifest)
            state = json.loads(state_path.read_text())
        self.assertEqual(events[:3], ["preflight", "inspect", "home"])
        self.assertEqual(state["phase"], "rolled_back_current_boot")

    def test_rollback_uses_inspected_home_state_when_journal_has_no_overlay(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["tested_reference"]["model"],
            "firmware": manifest["tested_reference"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }
        for home_state in ("managed", "recoverable", "legacy", "absent"):
            with self.subTest(home_state=home_state), tempfile.TemporaryDirectory() as temporary:
                state_root = Path(temporary) / "state"
                directory = state_root.resolve() / "192.168.1.50"
                directory.mkdir(parents=True)
                (directory / "baseline.json").write_text(json.dumps(valid_baseline(manifest)))
                state = valid_state(manifest, identity, "failed_during_home_install")
                state["home_overlay"] = False
                state_path = directory / "install-state.json"
                state_path.write_text(json.dumps(state))
                transport = mock.Mock()
                transport.run.side_effect = [
                    "baseline rollback preflight ok\n",
                    "baseline rollback completed\n",
                ]
                with mock.patch.object(cli, "fetch_identity", return_value=identity), mock.patch.object(
                    cli, "local_tls_transport", return_value=(transport, directory)
                ), mock.patch.object(
                    cli, "expected_recovery_asset_hashes", return_value=state["asset_hashes"]
                ), mock.patch.object(cli, "cleanup_home_stage"), mock.patch.object(
                    cli, "inspect_home", return_value=home_state
                ), mock.patch.object(cli, "rollback_home") as rollback, contextlib.redirect_stdout(io.StringIO()):
                    cli.execute_local_rollback("192.168.1.50", state_root, manifest)
                if home_state == "absent":
                    rollback.assert_not_called()
                else:
                    rollback.assert_called_once_with(transport)
                final = json.loads(state_path.read_text())
                self.assertEqual(final["phase"], "rolled_back_current_boot")
                self.assertFalse(final["home_overlay"])

    def test_full_uninstall_requires_completed_rollback_before_network(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["tested_reference"]["model"],
            "firmware": manifest["tested_reference"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / "state"
            directory = state_root / "192.168.1.50"
            directory.mkdir(parents=True)
            (directory / "baseline.json").write_text(json.dumps(valid_baseline(manifest)))
            state = valid_state(manifest, identity, "debloat_verified_current_boot")
            (directory / "install-state.json").write_text(json.dumps(state))
            with mock.patch.object(cli, "expected_recovery_asset_hashes", return_value=state["asset_hashes"]), mock.patch.object(
                cli, "fetch_identity"
            ) as fetch:
                with self.assertRaisesRegex(cli.DebloatError, "completed guarded rollback"):
                    cli.execute_full_uninstall("192.168.1.50", state_root, manifest)
            fetch.assert_not_called()

    def test_full_uninstall_verifies_receipt_and_retains_local_evidence(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["tested_reference"]["model"],
            "firmware": manifest["tested_reference"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }

        class FakeTransport:
            def run(self, command):
                if "root preflight ok" in command:
                    return "root preflight ok: armv7l / System::Privileged\n"
                if "strict rollback postconditions verified" in command:
                    return "strict rollback postconditions verified\n"
                if "bootstrap staging absent" in command:
                    return "bootstrap staging absent\n"
                return ""

        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / "state"
            directory = state_root / "192.168.1.50"
            directory.mkdir(parents=True)
            (directory / "baseline.json").write_text(json.dumps(valid_baseline(manifest)))
            state = valid_state(manifest, identity, "rolled_back_current_boot")
            state["home_overlay"] = False
            state_path = directory / "install-state.json"
            state_path.write_text(json.dumps(state))
            receipt = {
                "schema": 1,
                "token": "uninstall-0123456789abcdef",
                "status": "success",
                "phase": "complete",
                "boot_id": "11111111-1111-1111-1111-111111111111",
                "asset_digest": cli._uninstall_asset_digest(state),
                "root_directory": "absent",
                "root_unit_load_state": "not-found",
                "root_unit_active_state": "inactive",
                "root_unit_main_pid": "0",
            }
            with mock.patch.object(cli, "expected_recovery_asset_hashes", return_value=state["asset_hashes"]), mock.patch.object(
                cli, "fetch_identity", return_value=identity
            ), mock.patch.object(
                cli, "local_tls_transport", return_value=(FakeTransport(), directory.resolve())
            ), mock.patch.object(
                cli, "cleanup_home_stage"
            ), mock.patch.object(
                cli, "inspect_home", return_value="absent"
            ), mock.patch.object(
                cli.secrets, "token_hex", return_value="0123456789abcdef"
            ), mock.patch.object(
                cli, "arm_root_uninstall"
            ) as arm, mock.patch.object(
                cli, "wait_uninstall_receipt", return_value=receipt
            ), contextlib.redirect_stdout(io.StringIO()):
                cli.execute_full_uninstall("192.168.1.50", state_root, manifest)
            final = json.loads(state_path.read_text())
            saved_receipt = json.loads((directory / "uninstall-receipt.json").read_text())
        self.assertEqual(final["phase"], "uninstalled_verified")
        self.assertEqual(saved_receipt, receipt)
        arm.assert_called_once()

    def test_failed_uninstall_receipt_keeps_dispatched_journal(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["tested_reference"]["model"],
            "firmware": manifest["tested_reference"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }
        state = valid_state(manifest, identity, "rolled_back_current_boot")
        token = "uninstall-0123456789abcdef"
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / "state"
            directory = state_root / "192.168.1.50"
            directory.mkdir(parents=True)
            (directory / "baseline.json").write_text(json.dumps(valid_baseline(manifest)))
            state_path = directory / "install-state.json"
            state_path.write_text(json.dumps(state))
            bad_receipt = {
                "schema": 1,
                "token": token,
                "status": "failure",
                "phase": "stop-root",
                "boot_id": "11111111-1111-1111-1111-111111111111",
                "asset_digest": cli._uninstall_asset_digest(state),
                "root_directory": "unknown",
                "root_unit_load_state": "unknown",
                "root_unit_active_state": "unknown",
                "root_unit_main_pid": "unknown",
            }
            fake = mock.Mock()
            fake.run.side_effect = [
                "root preflight ok: armv7l / System::Privileged\n",
                "strict rollback postconditions verified\n",
                "bootstrap staging absent\n",
            ]
            with mock.patch.object(cli, "expected_recovery_asset_hashes", return_value=state["asset_hashes"]), mock.patch.object(
                cli, "fetch_identity", return_value=identity
            ), mock.patch.object(cli, "local_tls_transport", return_value=(fake, directory.resolve())), mock.patch.object(
                cli, "cleanup_home_stage"
            ), mock.patch.object(cli, "inspect_home", return_value="absent"), mock.patch.object(
                cli.secrets, "token_hex", return_value="0123456789abcdef"
            ), mock.patch.object(cli, "arm_root_uninstall"), mock.patch.object(
                cli, "wait_uninstall_receipt", return_value=bad_receipt
            ):
                with self.assertRaisesRegex(cli.DebloatError, "failed safely"):
                    cli.execute_full_uninstall("192.168.1.50", state_root, manifest)
            final = json.loads(state_path.read_text())
        self.assertEqual(final["phase"], "uninstall_failed_recoverable")
        self.assertEqual(final["uninstall_token"], token)

    def test_failed_uninstall_retry_reuses_token_and_reaches_verified(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["tested_reference"]["model"],
            "firmware": manifest["tested_reference"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }
        token = "uninstall-0123456789abcdef"
        state = valid_state(manifest, identity, "uninstall_armed")
        state["home_overlay"] = False
        state["uninstall_token"] = token
        failure = {
            "schema": 1,
            "token": token,
            "status": "failure",
            "phase": "delete-root",
            "boot_id": "11111111-1111-1111-1111-111111111111",
            "asset_digest": cli._uninstall_asset_digest(state),
            "root_directory": "unknown",
            "root_unit_load_state": "unknown",
            "root_unit_active_state": "unknown",
            "root_unit_main_pid": "unknown",
        }
        success = dict(failure)
        success.update({
            "status": "success",
            "phase": "complete",
            "root_directory": "absent",
            "root_unit_load_state": "not-found",
            "root_unit_active_state": "inactive",
            "root_unit_main_pid": "0",
        })

        class FakeTransport:
            def run(self, command):
                if "root preflight ok" in command:
                    return "root preflight ok: armv7l / System::Privileged\n"
                if "failed uninstall attempt cleaned" in command:
                    return "failed uninstall attempt cleaned\n"
                if "strict rollback postconditions verified" in command:
                    return "strict rollback postconditions verified\n"
                if "bootstrap staging absent" in command:
                    return "bootstrap staging absent\n"
                return ""

        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / "state"
            directory = state_root / "192.168.1.50"
            directory.mkdir(parents=True)
            (directory / "baseline.json").write_text(json.dumps(valid_baseline(manifest)))
            state_path = directory / "install-state.json"
            state_path.write_text(json.dumps(state))
            cli._record_failed_uninstall(failure, token, state, state_path, directory)
            with mock.patch.object(cli, "expected_recovery_asset_hashes", return_value=state["asset_hashes"]), mock.patch.object(
                cli, "fetch_identity", return_value=identity
            ), mock.patch.object(cli, "local_tls_transport", return_value=(FakeTransport(), directory.resolve())), mock.patch.object(
                cli, "cleanup_home_stage"
            ), mock.patch.object(cli, "inspect_home", return_value="absent"), mock.patch.object(
                cli, "arm_root_uninstall"
            ) as arm, mock.patch.object(cli, "wait_uninstall_receipt", return_value=success), contextlib.redirect_stdout(io.StringIO()):
                cli.execute_full_uninstall("192.168.1.50", state_root, manifest)
            final = json.loads(state_path.read_text())
        self.assertEqual(final["phase"], "uninstalled_verified")
        self.assertEqual(arm.call_args.args[3], token)

    def test_terminal_uninstall_corrupt_receipt_fails_without_network(self):
        manifest = cli.load_manifest()
        identity = {
            "model": manifest["tested_reference"]["model"],
            "firmware": manifest["tested_reference"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }
        state = valid_state(manifest, identity, "uninstalled_verified")
        state.update({
            "uninstall_token": "uninstall-0123456789abcdef",
            "uninstall_receipt_sha256": "0" * 64,
            "uninstall_verified_at": 1,
        })
        with tempfile.TemporaryDirectory() as temporary:
            state_root = Path(temporary) / "state"
            directory = state_root / "192.168.1.50"
            directory.mkdir(parents=True)
            (directory / "baseline.json").write_text(json.dumps(valid_baseline(manifest)))
            (directory / "install-state.json").write_text(json.dumps(state))
            (directory / "uninstall-receipt.json").write_text("{}\n")
            with mock.patch.object(cli, "expected_recovery_asset_hashes", return_value=state["asset_hashes"]), mock.patch.object(
                cli, "fetch_identity"
            ) as fetch:
                with self.assertRaisesRegex(cli.DebloatError, "hash"):
                    cli.execute_full_uninstall("192.168.1.50", state_root, manifest)
            fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
