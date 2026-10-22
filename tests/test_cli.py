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

    def test_apply_and_rollback_cover_every_manifest_entry(self):
        apply = cli.apply_plan(self.manifest)
        rollback = cli.rollback_plan(self.manifest)
        expected = len(EXPECTED_APPS) + len(self.manifest["condition_blockers"]) + 1
        self.assertEqual(len(apply), expected)
        self.assertEqual(len(rollback), expected)
        for app_id in EXPECTED_APPS:
            self.assertTrue(any(app_id in command and "pkgcmd -D" in command for _, command in apply))
            self.assertTrue(any(app_id in command and "pkgcmd -A" in command for _, command in rollback))

    def test_rollback_refuses_changed_files_and_masks(self):
        blocker_commands = "\n".join(command for _, command in cli.rollback_plan(self.manifest))
        self.assertIn("0:0:644:0", blocker_commands)
        self.assertIn('test "$(readlink', blocker_commands)
        self.assertIn('= /dev/null', blocker_commands)

    def test_generated_remote_commands_are_posix_shell_syntax(self):
        commands = [command for _, command in cli.apply_plan(self.manifest)]
        commands.extend(command for _, command in cli.rollback_plan(self.manifest))
        commands.extend([cli.preflight_command(self.manifest["target"]), cli.status_command(self.manifest)])
        for command in commands:
            checked = subprocess.run(
                ["/bin/sh", "-n"], input=command, text=True, capture_output=True, check=False
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)


class CliTests(unittest.TestCase):
    def config_file(self, directory: str) -> Path:
        path = Path(directory) / "config.json"
        path.write_text(
            json.dumps(
                {
                    "tv_address": "192.0.2.10",
                    "root_command": ["root-client", "--command"],
                    "timeout_seconds": 10,
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_apply_is_offline_dry_run_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            config = self.config_file(directory)
            output = io.StringIO()
            with mock.patch.object(cli, "fetch_identity") as identity, mock.patch.object(
                subprocess, "run"
            ) as run, contextlib.redirect_stdout(output):
                result = cli.main(["--config", str(config), "apply"])
        self.assertEqual(result, 0)
        identity.assert_not_called()
        run.assert_not_called()
        self.assertIn("DRY RUN", output.getvalue())

    def test_config_rejects_a_url_instead_of_one_address(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(
                json.dumps({"tv_address": "http://192.0.2.10", "root_command": ["client"]}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(cli.DebloatError, "tv_address"):
                cli.load_config(path)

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

    def test_execute_runs_root_preflight_before_mutations(self):
        manifest = cli.load_manifest()
        calls = []

        class FakeTransport:
            def __init__(self, argv, timeout):
                self.argv = argv
                self.timeout = timeout

            def run(self, command):
                calls.append(command)
                return "ok\n"

        config = {
            "tv_address": "192.0.2.10",
            "root_command": ["root-client", "--command"],
            "timeout_seconds": 10,
        }
        identity = {
            "model": manifest["target"]["model"],
            "firmware": manifest["target"]["firmware"],
            "operating_system": manifest["target"]["operating_system"],
        }
        with mock.patch.object(cli, "RootTransport", FakeTransport), contextlib.redirect_stdout(io.StringIO()):
            cli.execute_change("apply", config, manifest, identity_fetcher=lambda *_: identity)
        self.assertIn('test "$(id -u)" = 0', calls[0])
        self.assertNotIn("pkgcmd", calls[0])
        self.assertTrue(any("pkgcmd -D" in command for command in calls[1:]))

    def test_root_transport_appends_command_as_one_argument(self):
        completed = subprocess.CompletedProcess([], 0, stdout="ok\n", stderr="")
        with mock.patch.object(subprocess, "run", return_value=completed) as run:
            output = cli.RootTransport(["client", "--command"], 5).run("printf '%s' '$HOME'")
        self.assertEqual(output, "ok\n")
        self.assertEqual(run.call_args.args[0], ["client", "--command", "printf '%s' '$HOME'"])
        self.assertFalse(run.call_args.kwargs.get("shell", False))


if __name__ == "__main__":
    unittest.main()
