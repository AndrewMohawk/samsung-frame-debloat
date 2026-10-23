import subprocess
import tempfile
import unittest
from pathlib import Path

from frame_debloat import home


class HomePatchTests(unittest.TestCase):
    def test_patcher_bundle_matches_release_hashes(self):
        home.verify_patcher()

    def test_home_scripts_are_posix_shell_syntax(self):
        for script in (home.home_apply_script(), home.home_rollback_script()):
            checked = subprocess.run(
                ["/bin/sh", "-n"], input=script, text=True, capture_output=True, check=False
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_home_inspector_and_rollback_accept_resumable_managed_states(self):
        rollback = home.home_rollback_script()
        self.assertIn('if test -e "$backup"', rollback)
        self.assertIn('if awk -v p="$target"', rollback)
        self.assertIn('if test -e "$backup"; then mv', rollback)

    def test_random_home_stage_is_journaled_and_cleanable(self):
        calls = []

        class FakeTransport:
            def run(self, command):
                calls.append(command)
                return ""

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            stage = "/opt/frame-debloat-home-stage-0123456789ab"
            home._home_stage_journal(directory, stage, False)
            home.cleanup_home_stage(FakeTransport(), directory)
            self.assertEqual((directory / "home-stage.json").stat().st_mode & 0o077, 0)
        self.assertIn(stage, calls[0])
        self.assertIn("rm -rf --", calls[0])

    def test_home_patch_is_hard_gated_to_recognized_binary_hashes(self):
        self.assertEqual(
            home.STOCK_HASHES["CompHome.dll"],
            "ec4541301a818efd308461c900efde0524f2243226c2db951b1f63674fcff35f",
        )
        self.assertEqual(
            home.STOCK_HASHES["CompTerra.ni.dll"],
            "9f53a6e099af96b7f69413fd7e2413c70bb9eaaef5222a4c035f68187d8987ec",
        )

    def test_theme_archive_has_both_complete_icon_sets(self):
        assets = home.theme_assets()
        self.assertEqual(len(assets), 22)
        for theme in home.THEMES:
            for store_id in home.THEME_STORE_IDS:
                for size in ("152x152", "104x104"):
                    self.assertIn(f"{theme}/{store_id}/{size}.png", assets)
            self.assertIn(f"{theme}/{home.LIVE_TV_THEME_ASSET}", assets)

    def test_theme_switch_is_exact_and_restarts_home(self):
        calls = []

        class FakeTransport:
            def run(self, command):
                calls.append(command)
                if "HOME_STATE=managed" in command:
                    return "HOME_STATE=managed\n"
                return "HOME_THEME=cinema\n"

        home.set_home_theme(FakeTransport(), "cinema")
        action = calls[-1]
        self.assertIn('printf \'%s\\n\' cinema > "$p/theme.next"', action)
        self.assertIn('"$p/home-apply.sh"', action)
        self.assertIn("/opt/share/webappservice/apps_icon/all/3201907018807/152x152.png", action)
        self.assertIn("/usr/apps/com.samsung.tv.theme-resource/shared/res/VD_ICONS/i_icon_device_m_tv.svg", action)
        self.assertIn("app_launcher -k com.samsung.tv.home.media", action)
        self.assertIn("HOME_THEME=cinema", action)
        self.assertNotIn("find ", action)

    def test_unknown_theme_is_rejected_before_transport(self):
        class UnusedTransport:
            def run(self, command):
                self.fail("transport should not be used")

        with self.assertRaises(home.HomeError):
            home.set_home_theme(UnusedTransport(), "unknown")


if __name__ == "__main__":
    unittest.main()
