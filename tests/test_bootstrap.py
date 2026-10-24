import hashlib
import json
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from frame_debloat import bootstrap, certificates, sdb
from frame_debloat.transport import TlsRootTransport


class BootstrapTests(unittest.TestCase):
    def test_sdb_banner_is_dynamic_and_bound_to_public_model(self):
        self.assertEqual(
            sdb.banner_model(b"device::QN65LS03FAFXZA::0\0", "QN65LS03FAFXZA"),
            "QN65LS03FAFXZA",
        )
        with self.assertRaisesRegex(sdb.SdbError, "does not match"):
            sdb.banner_model(b"device::QN55LS03FAFXZA::0", "QN65LS03FAFXZA")
        with self.assertRaisesRegex(sdb.SdbError, "format"):
            sdb.banner_model(b"device::bad model::0", "bad model")

    def test_address_gate_accepts_only_literal_private_ipv4(self):
        self.assertEqual(bootstrap.private_ipv4("192.168.1.50"), "192.168.1.50")
        for value in ("frame.local", "8.8.8.8", "127.0.0.1", "::1", "http://192.168.1.50"):
            with self.subTest(value=value), self.assertRaises(bootstrap.BootstrapError):
                bootstrap.private_ipv4(value)

    def test_packaged_bootstrap_assets_match_release_hashes(self):
        assets = bootstrap.verify_assets()
        self.assertEqual(set(assets), set(bootstrap.EXPECTED_ASSET_HASHES))

    def test_credentials_are_private_pinned_and_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "tls"
            paths = certificates.ensure_credentials(directory, "192.168.1.50")
            before = {name: path.read_bytes() for name, path in paths.items()}
            for path in paths.values():
                self.assertEqual(path.stat().st_mode & 0o077, 0)
            cert = x509.load_pem_x509_certificate(paths["server.crt"].read_bytes())
            pin = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
            self.assertEqual(paths["server-pin.sha256"].read_text().strip(), pin)
            again = certificates.ensure_credentials(directory, "192.168.1.50")
            self.assertEqual(before, {name: path.read_bytes() for name, path in again.items()})

    def test_partial_credentials_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "tls"
            directory.mkdir()
            (directory / "client.key").write_text("partial", encoding="ascii")
            with self.assertRaisesRegex(RuntimeError, "partial"):
                certificates.ensure_credentials(directory, "192.168.1.50")

    def test_existing_credentials_are_cryptographically_validated(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "tls"
            paths = certificates.ensure_credentials(directory, "192.168.1.50")
            paths["server-pin.sha256"].write_text("00" * 32 + "\n", encoding="ascii")
            with self.assertRaisesRegex(RuntimeError, "pin"):
                certificates.ensure_credentials(directory, "192.168.1.50")

    def test_recovery_hashes_bind_packaged_assets_address_and_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            certificates.ensure_credentials(directory / "tls", "192.168.1.50")
            hashes = bootstrap.expected_recovery_asset_hashes("192.168.1.50", directory)
        self.assertEqual(
            set(hashes),
            {
                "ArchiveRoot.dll",
                "ArchiveRoot.runtimeconfig.json",
                "frame-root-shell.sh",
                "frame-debloat-root.service",
                "server.key",
                "server.crt",
                "client.crt",
            },
        )
        self.assertTrue(all(len(value) == 64 for value in hashes.values()))

    def test_state_root_inside_git_checkout_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            checkout = Path(temporary) / "checkout"
            (checkout / ".git").mkdir(parents=True)
            with self.assertRaisesRegex(bootstrap.BootstrapError, "Git checkout"):
                bootstrap.state_directory("192.168.1.50", checkout / "private-state")

    def test_root_install_action_is_atomic_idempotent_and_valid_shell(self):
        script = bootstrap._install_action(
            "/home/owner/share/tmp/sdk_tools/archive-root-0123456789abcdef",
            {"frame-root-shell.sh": "0" * 64},
        )
        self.assertIn(".stage-archive-root-0123456789abcdef", script)
        self.assertIn('mv "$tmp" /opt/frame-debloat-root', script)
        self.assertIn("if test -e /opt/frame-debloat-root", script)
        self.assertGreaterEqual(script.count("sha256sum -c -"), 2)
        checked = subprocess.run(
            ["/bin/sh", "-n"], input=script, text=True, capture_output=True, check=False
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_uninstall_finalizer_is_delayed_exact_and_valid_shell(self):
        token = "uninstall-0123456789abcdef"
        hashes = {
            "frame-root-shell.sh": "1" * 64,
            "frame-debloat-root.service": "2" * 64,
            "server.key": "3" * 64,
            "server.crt": "4" * 64,
            "client.crt": "5" * 64,
        }
        script = bootstrap.uninstall_finalizer_script(token, hashes).decode("ascii")
        checked = subprocess.run(
            ["/bin/sh", "-n"], input=script, text=True, capture_output=True, check=False
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertLess(script.index("rm -- /opt/frame-debloat-root/enabled"), script.index("systemctl stop frame-debloat-root.service"))
        self.assertLess(script.index("systemctl stop frame-debloat-root.service"), script.index("rm -- /run/systemd/system/frame-debloat-root.service"))
        self.assertLess(script.index("mv /opt/frame-debloat-root"), script.index("rm -- \"$tomb/client.crt\""))
        self.assertIn('write_receipt success x x x absent not-found inactive 0', script)
        self.assertLess(script.index("rm -f -- /run/systemd/system/frame-debloat-uninstall-0123456789abcdef.timer"), script.index("write_receipt success"))
        self.assertIn("receipt_tmp=/opt/.frame-debloat-uninstall-0123456789abcdef.receipt.json", script)
        self.assertNotIn('$receipt.tmp', script)
        self.assertIn("trap 'recover 143' TERM", script)
        service, timer = bootstrap.uninstall_finalizer_units(token)
        self.assertIn(b"Type=oneshot", service)
        self.assertIn(b"OnActiveSec=5s", timer)

    def test_uninstall_token_is_strict(self):
        hashes = {"frame-debloat-root.service": "2" * 64}
        for token in ("uninstall-short", "uninstall-0123456789abcdeg", "../../unsafe"):
            with self.subTest(token=token), self.assertRaises(bootstrap.BootstrapError):
                bootstrap.uninstall_finalizer_script(token, hashes)

    def test_uninstall_preflight_requires_every_root_hash_and_real_newlines(self):
        hashes = {
            "frame-root-shell.sh": "1" * 64,
            "frame-debloat-root.service": "2" * 64,
            "server.key": "3" * 64,
            "server.crt": "4" * 64,
            "client.crt": "5" * 64,
        }
        command = bootstrap.root_artifact_preflight_command(hashes)
        self.assertIn("client.crt\nenabled\nframe-debloat-root.service", command)
        self.assertNotIn("client.crt\\\\nenabled", command)
        incomplete = dict(hashes)
        incomplete.pop("server.key")
        with self.assertRaisesRegex(bootstrap.BootstrapError, "every exact"):
            bootstrap.root_artifact_preflight_command(incomplete)

    def test_failed_uninstall_cleanup_is_hash_bounded_and_valid_shell(self):
        token = "uninstall-0123456789abcdef"
        hashes = {
            "ArchiveRoot.dll": "0" * 64,
            "ArchiveRoot.runtimeconfig.json": "0" * 64,
            "frame-root-shell.sh": "1" * 64,
            "frame-debloat-root.service": "2" * 64,
            "server.key": "3" * 64,
            "server.crt": "4" * 64,
            "client.crt": "5" * 64,
        }
        command = bootstrap.cleanup_uninstall_attempt_command(token, hashes, "a" * 64)
        checked = subprocess.run(
            ["/bin/sh", "-n"], input=command, text=True, capture_output=True, check=False
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("sha256sum", command)
        self.assertNotIn("rm -rf", command)

    def test_uninstall_receipt_parser_checks_identity(self):
        token = "uninstall-0123456789abcdef"
        names = bootstrap._uninstall_names(token)

        class FakeSync:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, path, limit):
                self_path = path
                assert self_path == names["receipt"]
                return json.dumps({"schema": 1, "token": token, "status": "success"}).encode()

        import unittest.mock as mock
        with mock.patch.object(bootstrap, "Sync", FakeSync):
            receipt = bootstrap.wait_uninstall_receipt("192.168.1.50", token, "QN55LS03FAFXZA", timeout=1)
        self.assertEqual(receipt["token"], token)

    def test_present_wrong_token_receipt_is_an_integrity_error(self):
        token = "uninstall-0123456789abcdef"

        class FakeSync:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, path, limit):
                return json.dumps({"schema": 1, "token": "uninstall-fedcba9876543210"}).encode()

        import unittest.mock as mock
        with mock.patch.object(bootstrap, "Sync", FakeSync), self.assertRaises(
            bootstrap.ReceiptIntegrityError
        ):
            bootstrap.wait_uninstall_receipt("192.168.1.50", token, "QN55LS03FAFXZA", timeout=1)

    def test_sdb_upload_can_stage_private_keys_as_mode_0600(self):
        sync = object.__new__(sdb.Sync)
        sent = []
        sync._send = sent.append
        sync._read = lambda count: b"OKAY\0\0\0\0"
        sync.put(
            "/home/owner/share/tmp/sdk_tools/archive-root-0123456789abcdef/server.key",
            b"private",
            0o600,
        )
        self.assertTrue(sent[0].startswith(b"SEND"))
        self.assertTrue(sent[0].endswith(b",33152"))

    def test_root_service_template_has_no_owner_address_or_private_key(self):
        script = bootstrap._root_shell_script().decode("ascii")
        self.assertNotIn("10.87.", script)
        self.assertNotIn("PRIVATE KEY", script)
        self.assertIn("-Verify 0", script)
        self.assertIn("-naccept 1", script)

    def test_root_service_template_disables_restart_rate_limit(self):
        unit = bootstrap._root_unit("192.168.1.50").decode("ascii")
        self.assertIn("\nStartLimitIntervalSec=0\n\n[Service]\n", unit)

    def test_injection_stays_below_proven_filename_bound(self):
        # The helper raises before the network call if the bound is exceeded.
        import unittest.mock as mock
        with mock.patch.object(bootstrap, "request", return_value={}):
            bootstrap._inject("192.168.1.50", "true", "QN55LS03FAFXZA")
        with self.assertRaises(bootstrap.BootstrapError):
            bootstrap._inject("192.168.1.50", "x" * 1000, "QN55LS03FAFXZA")

    def test_generated_tls_service_and_client_complete_a_command(self):
        openssl = shutil.which("openssl")
        if openssl is None:
            self.skipTest("openssl is unavailable")
        help_text = subprocess.run(
            [openssl, "s_server", "-help"], capture_output=True, text=True, check=False
        ).stdout + subprocess.run(
            [openssl, "s_server", "-help"], capture_output=True, text=True, check=False
        ).stderr
        if "-naccept" not in help_text or "-verifyCAfile" not in help_text:
            self.skipTest("openssl lacks the options used by the TV")
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            tls = directory / "tls"
            certificates.ensure_credentials(tls, "127.0.0.1")
            probe = socket.socket()
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            probe.close()
            script_text = (
                bootstrap._root_shell_script()
                .decode("ascii")
                .replace("/usr/bin/openssl", openssl)
                .replace("/opt/frame-debloat-root", str(tls))
                .replace("/run/frame-debloat-root.", str(directory / "fifo."))
                .replace('"$1:26446"', f'"127.0.0.1:{port}"')
            )
            script = directory / "server.sh"
            script.write_text(script_text, encoding="ascii")
            script.chmod(0o700)
            server = subprocess.Popen(
                [str(script), "127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            try:
                deadline = time.monotonic() + 5
                while True:
                    try:
                        output = TlsRootTransport("127.0.0.1", tls, timeout=2, port=port).run(
                            "printf 'transport-e2e-ok\\n'"
                        )
                        break
                    except (OSError, TimeoutError):
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.05)
                self.assertIn("transport-e2e-ok", output)
                self.assertEqual(server.wait(timeout=3), 0)
            finally:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()


if __name__ == "__main__":
    unittest.main()
