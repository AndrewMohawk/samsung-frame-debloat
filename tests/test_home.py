import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from frame_debloat import home


def metadata(path, label=home.CSFS_LABEL, **changes):
    value = path.stat()
    result = {"identity": f"{value.st_dev}:{value.st_ino}", "uid": value.st_uid,
              "gid": value.st_gid, "mode": f"{stat.S_IMODE(value.st_mode):o}", "label": label}
    result.update(changes)
    return result


def sample_profile():
    parent = {"identity": "1:2", "uid": 5001, "gid": 1051, "mode": "2775", "label": home.CSFS_LABEL}
    return home._profile(dict.fromkeys(home.SURFACE_FILES), parent)


def previous_profile():
    profile = sample_profile()
    profile["bundle"] = dict(home.PREVIOUS_SURFACE_HASHES)
    return home._validate_profile(profile, home.PREVIOUS_SURFACE_HASHES)


def former_profile():
    return home._rebundle_profile(previous_profile(), home.FORMER_PREVIOUS_SURFACE_HASHES)


def exact_manifest_bytes(profile):
    return (json.dumps(profile, sort_keys=True) + "\n").encode()


class SurfaceTransport:
    def __init__(self, profile=None, state="managed", format="surface"):
        self.profile = profile or sample_profile()
        self.state = state
        self.format = format
        self.calls = []
        self.live_theme = "gallery"

    def run(self, command):
        self.calls.append(command)
        if "HOME_MUTATION=" in command:
            token = command.split("HOME_MUTATION=", 1)[1].split("\\n", 1)[0]
            return f"HOME_MUTATION={token}\n"
        if "HOME_FORMAT=surface" in command:
            return f"HOME_FORMAT={self.format}\n"
        if "base64 " + home.PERSISTENT + "/manifest.json" in command:
            return base64.b64encode(home._manifest_bytes(self.profile)).decode()
        if "HOME_STATE=managed" in command:
            return f"HOME_STATE={self.state}\n"
        if "HOME_THEME=%s" in command:
            return f"HOME_THEME={self.live_theme}\n"
        if "HOME_THEME=cinema" in command:
            return "HOME_THEME=cinema\n"
        if "HOME_THEME=gallery" in command:
            return "HOME_THEME=gallery\n"
        if "HOME_THEME=launcher" in command:
            return "HOME_THEME=launcher\n"
        if "Home surface postconditions verified" in command:
            return "Home surface postconditions verified\n"
        if "Home upgrade reconciliation verified" in command:
            return "Home upgrade reconciliation verified\n"
        if "Home surface rolled back" in command:
            return "Home surface rolled back\n"
        if "Home surface preflight verified" in command:
            def fields(meta):
                return "|".join(str(meta[key]) for key in ("identity", "uid", "gid", "mode", "label"))
            output = f"HOME_PARENT={fields(self.profile['data_parent'])}\n"
            for name, original in self.profile["originals"].items():
                output += f"HOME_ORIGINAL={name}|" + ("absent" if original is None else original["sha256"] + "|" + fields(original)) + "\n"
            return output + "Home surface preflight verified\n"
        return ""


# Commands run only against a TemporaryDirectory. The shim models Linux stat,
# SMACK/ownership, and bind mounts on macOS; ordinary file bytes/inodes are real.
TOOL_SHIM = r'''import base64, json, os, stat, sys
from pathlib import Path
name = Path(sys.argv[0]).name
args = sys.argv[1:]
state_path = Path(os.environ["HOME_TEST_STATE"])
state = json.loads(state_path.read_text())
def ident(path):
    s = os.stat(path)
    return f"{s.st_dev}:{s.st_ino}"
def meta(path):
    s = os.stat(path)
    return {"uid":s.st_uid,"gid":s.st_gid,"mode":f"{stat.S_IMODE(s.st_mode):o}","label":"_", **state["metadata"].get(ident(path),{})}
def save():
    state_path.write_text(json.dumps(state))
def fail(variable, path):
    match = os.environ.get(variable)
    if match and match in str(path): sys.exit(71)
if name == "stat":
    fmt, path = args[1:]
    s = os.stat(path); m = meta(path)
    vals = {"%d":s.st_dev,"%i":s.st_ino,"%u":m["uid"],"%g":m["gid"],"%a":m["mode"],"%s":s.st_size}
    for key, value in vals.items(): fmt = fmt.replace(key,str(value))
    print(fmt)
elif name == "ls":
    path = args[-1]
    print(meta(path)["label"], path)
elif name in ("chown","chmod","chsmack"):
    paths = args[2:] if name == "chsmack" else args[1:]
    value = args[1] if name == "chsmack" else args[0]
    for path in paths:
        fail("FAIL_" + name.upper() + "_MATCH", path)
        m = meta(path)
        if name == "chown": m["uid"],m["gid"] = map(int,value.split(":"))
        elif name == "chmod": m["mode"] = f"{int(value,8):o}"; os.chmod(path,int(value,8))
        else: m["label"] = value
        state["metadata"][ident(path)] = m
    save()
elif name == "mv":
    source,target = args[-2:]
    fail("FAIL_MV_MATCH",target)
    if Path(target).is_dir(): sys.exit(72)
    os.replace(source,target)
elif name == "mount":
    if args[0] == "--bind":
        source,target=args[1:]
        under=meta(target)
        os.unlink(target); os.link(source,target)
        state["mounts"][target]={"source":source,"flags":"rw","under":under}
    else:
        if os.environ.get("FAIL_REMOUNT"): sys.exit(73)
        target=args[-1]; state["mounts"][target]["flags"]="ro,nosuid,nodev"
    save()
elif name == "umount":
    if os.environ.get("FAIL_UMOUNT"): sys.exit(74)
    target=args[0]; mount=state["mounts"].pop(target)
    os.unlink(target); Path(target).write_bytes(b"")
    state["metadata"][ident(target)]=mount["under"]
    save()
else:
    raise RuntimeError(name)
mounts=Path(os.environ["HOME_TEST_MOUNTS"])
mounts.write_text("".join(f'{v["source"]} {k} none {v["flags"]} 0 0\n' for k,v in state["mounts"].items()))
'''


class ShellSandbox:
    def __init__(self, root, originals=None, bundle=None):
        self.root = root
        self.managed, self.data, self.plugin = root / "managed", root / "data", root / "plugin.dll"
        self.managed.mkdir(); self.data.mkdir(); (self.managed / "originals").mkdir()
        self.shims = root / "shims"; self.shims.mkdir()
        self.state_path = root / "state.json"; self.mounts = root / "mounts"
        self.apps = root / "apps"; self.apps.write_text("running")
        self.events = root / "events"; self.events.write_text("")
        self.quiesce_count = root / "quiesce-count"; self.quiesce_count.write_text("0")
        self.mounts.write_text("")
        self.state = {"metadata": {}, "mounts": {}}
        self.parent = metadata(self.data)
        self.set_metadata(self.data, self.parent)
        self.set_metadata(self.managed, {"uid": 0, "gid": 0, "mode": "755", "label": "User::Home"})
        self.originals = dict.fromkeys(home.SURFACE_FILES)
        for name, content in (originals or {}).items():
            path = self.data / name; path.write_bytes(content); path.chmod(0o640)
            original = metadata(path, label="Original::Label", uid=1234, gid=2345)
            original["sha256"] = home._sha(content)
            self.originals[name] = original
            self.set_metadata(path, original)
            backup = self.managed / "originals" / name; backup.write_bytes(content); backup.chmod(0o640)
            self.set_metadata(backup, original)
        self.profile = home._profile(self.originals, self.parent)
        if bundle is not None:
            self.profile["bundle"] = dict(bundle)
            home._validate_profile(self.profile, bundle)
        self.bundle_hashes = {}
        if self.profile["bundle"] == home.PREVIOUS_SURFACE_HASHES:
            self.bundle_hashes = {
                digest: home.SURFACE_HASHES[name]
                for name, digest in home.PREVIOUS_SURFACE_HASHES.items()
            }
        for name, data in home.surface_assets().items():
            path = self.managed / name; path.write_bytes(data)
            self.set_metadata(path, {"uid": 0, "gid": 0, "mode": "644", "label": "User::Home"})
        (self.managed / "theme").write_bytes(b"gallery\n")
        manifest = self.managed / "manifest.json"; manifest.write_bytes(home._manifest_bytes(self.profile))
        manifest.chmod(0o600)
        self.set_metadata(manifest, {"uid": 0, "gid": 0, "mode": "600", "label": "_"})
        self.state_path.write_text(json.dumps(self.state))
        for name in ("stat", "ls", "chown", "chmod", "chsmack", "mv", "mount", "umount"):
            executable = self.shims / name
            executable.write_text(f"#!{sys.executable}\n" + TOOL_SHIM)
            executable.chmod(0o755)
        self.hashes = {}
        for name, script in home._script_payloads(self.profile).items():
            rewritten = self.rewrite(script.decode())
            path = self.managed / name; path.write_text(rewritten); path.chmod(0o700)
            self.hashes[home._sha(script)] = home._sha(rewritten.encode())
            self.set_metadata(path, {"uid": 0, "gid": 0, "mode": "700", "label": "_"})
        self.save_metadata()

    def set_metadata(self, path, values):
        s = path.stat()
        self.state["metadata"][f"{s.st_dev}:{s.st_ino}"] = values

    def save_metadata(self):
        self.state_path.write_text(json.dumps(self.state))

    def rewrite(self, script):
        script = script.replace(home._legacy_clean_guards(), ":\n")
        runtime = '''stop_started=0
quiesce() {
  stop_started=1
  printf stopped > "$HOME_TEST_APPS"
  number=$(cat "$HOME_TEST_QUIESCE_COUNT"); number=$((number + 1))
  printf '%s' "$number" > "$HOME_TEST_QUIESCE_COUNT"
  if test "${STEAL_THEME_AT:-}" = "$number"; then printf '%s\\n' "${STEAL_THEME_VALUE:-gallery}" > "$data/frame-home-theme"; fi
  test "${FAIL_QUIESCE:-}" != 1
}
restart() {
  printf 'restart\\n' >> "$HOME_TEST_EVENTS"
  test "${FAIL_RESTART:-}" != 1 || return 1
  printf running > "$HOME_TEST_APPS"
  stop_started=0
}
'''
        script = script.replace(home._runtime_functions(), runtime)
        script = script.replace(home._previous_runtime_functions(), runtime)
        script = script.replace(home.PERSISTENT, str(self.managed)).replace(home.SURFACE_DLL, str(self.plugin)).replace(home.CSFS_DATA, str(self.data))
        script = script.replace(home.MUTATION_LOCK, str(self.root / "mutation.lock"))
        script = script.replace("/proc/mounts", str(self.mounts))
        for original, rewritten in self.bundle_hashes.items():
            script = script.replace(original, rewritten)
        for original, rewritten in getattr(self, "hashes", {}).items():
            script = script.replace(original, rewritten)
        return script

    def run(self, script, **environment):
        env = {**os.environ, "PATH": str(self.shims) + os.pathsep + os.environ["PATH"],
               "HOME_TEST_STATE": str(self.state_path), "HOME_TEST_MOUNTS": str(self.mounts),
               "HOME_TEST_APPS": str(self.apps), "HOME_TEST_EVENTS": str(self.events),
               "HOME_TEST_QUIESCE_COUNT": str(self.quiesce_count), **environment}
        return subprocess.run(["/bin/sh"], input=self.rewrite(script), text=True, capture_output=True, env=env)

    def live_metadata(self, path):
        s = path.stat()
        return json.loads(self.state_path.read_text())["metadata"][f"{s.st_dev}:{s.st_ino}"]

    def acquire_from(self, transport):
        command = next(command for command in reversed(transport.calls) if "HOME_MUTATION=" in command)
        result = self.run(command)
        if result.returncode:
            raise AssertionError(result.stderr)

    def theme_action(self, requested="cinema"):
        transport = SurfaceTransport(self.profile)
        with mock.patch.object(home, "write_remote_file") as write:
            home.set_home_theme(transport, requested)
        original = write.call_args.args[2]
        rewritten = self.rewrite(original.decode())
        path = self.managed / "theme-restore.sh"; path.write_text(rewritten)
        self.hashes[home._sha(original)] = home._sha(rewritten.encode())
        return transport, transport.calls[-1]


def prepare_upgrade_stage(box, root, name="upgrade-stage"):
    profile = home._current_profile(box.profile)
    payloads = {
        **home.surface_assets(),
        "manifest.json": home._manifest_bytes(profile),
        "theme": b"gallery\n",
        **home._script_payloads(profile),
    }
    box.state = json.loads(box.state_path.read_text())
    stage = root / name
    stage.mkdir()
    box.set_metadata(stage, {"uid": 0, "gid": 0, "mode": "700", "label": "_"})
    (stage / ".mutation-running").write_text("pending\n")
    for filename, data in payloads.items():
        path = stage / filename
        if filename.endswith(".sh"):
            rewritten = box.rewrite(data.decode()).encode()
            box.hashes[home._sha(data)] = home._sha(rewritten)
            data = rewritten
        path.write_bytes(data)
        path.chmod(0o700 if filename.endswith(".sh") else 0o600)
        box.set_metadata(path, {"uid": 0, "gid": 0,
                                "mode": "700" if filename.endswith(".sh") else "600",
                                "label": "_"})
    box.save_metadata()
    return profile, payloads, stage


class HomeSurfaceTests(unittest.TestCase):
    def test_bundle_release_hash_and_no_dotnet(self):
        self.assertEqual(set(home.surface_assets()), set(home.SURFACE_HASHES))
        self.assertEqual(home.SURFACE_HASHES["ViewPluginPageFrameSurface.dll"], "e1febec073c31faa71626ac75b2875a9ce83aea7edef337ebd9e274af422cbc2")
        with mock.patch("subprocess.run", side_effect=AssertionError("no host runtime needed")):
            self.assertEqual(home.preflight_host("/missing/dotnet"), "")

    def test_bundle_tampering_is_rejected(self):
        resource = mock.Mock(); resource.joinpath.return_value = resource
        resource.read_bytes.return_value = b"tampered"
        with mock.patch.object(home.resources, "files", return_value=resource), self.assertRaisesRegex(home.HomeError, "hash check"):
            home.surface_assets()

    def test_only_exact_predecessor_bundle_and_scripts_are_allowlisted(self):
        profile = previous_profile()
        scripts = home._script_payloads(profile)
        self.assertEqual(home._sha(scripts["home-apply.sh"]),
                         "8e2ffa7e993ea3ed412f14ec88198070c0c835f02fd2827fbd0ef9949ce39f17")
        self.assertEqual(home._sha(scripts["home-rollback.sh"]),
                         "5dc305a6ad7b5b2883b18f486ffe3fa9225f2215a59f3e4c13c92b70de3ce347")
        self.assertEqual(home._sha(scripts["home-postrollback.sh"]),
                         "def0959ab5860b7977a510148bf33e0c7314fca3b1ee82dfaf958e1bf4801b18")
        drifted = json.loads(json.dumps(profile))
        drifted["bundle"]["live-tv.png"] = "0" * 64
        with self.assertRaisesRegex(home.HomeError, "does not match this release"):
            home._parse_manifest(json.dumps(drifted).encode())

        self.assertEqual(home.PREVIOUS_SURFACE_THEMES, ("gallery", "cinema"))
        self.assertEqual(home.THEMES, ("gallery", "cinema", "launcher"))
        for data in scripts.values():
            self.assertNotIn("gallery|cinema|launcher", data.decode())
            self.assertNotIn(home._sha(b"launcher\n"), data.decode())
        for name, digest in home.FORMER_PREVIOUS_SURFACE_HASHES.items():
            if name != "ViewPluginPageFrameSurface.dll":
                self.assertIn(digest, scripts["home-apply.sh"].decode())
                self.assertIn(digest, scripts["home-rollback.sh"].decode())

        former_scripts = home._former_script_payloads(former_profile())
        self.assertEqual(home._sha(former_scripts["home-apply.sh"]),
                         "ec3851e4a6ecda2257515a1660088c4a33b7bbea88de83c540db70a78703c8fd")
        self.assertEqual(home._sha(former_scripts["home-rollback.sh"]),
                         "e10104e29d3ebf5859ebe48310b58ac9ee6d5d17d57d9e51f052ca78c7dbf3bb")

    def test_predecessor_inspect_theme_and_rollback_pin_its_retained_scripts(self):
        profile = previous_profile()
        scripts = home._script_payloads(profile)
        transport = SurfaceTransport(profile)
        self.assertEqual(home.inspect_home(transport), "managed")
        inspection = transport.calls[-1]
        self.assertIn(home.PREVIOUS_SURFACE_HASHES["ViewPluginPageFrameSurface.dll"], inspection)
        for data in scripts.values():
            self.assertIn(home._sha(data), inspection)

        with mock.patch.object(home, "write_remote_file"):
            home.set_home_theme(transport, "cinema")
        theme_action = transport.calls[-1]
        self.assertIn(f'run_checked "$p/home-apply.sh" {home._sha(scripts["home-apply.sh"])}', theme_action)
        self.assertIn(home.PREVIOUS_SURFACE_HASHES["live-tv.png"], theme_action)

        home.rollback_home(transport)
        rollback = transport.calls[-1]
        self.assertIn(f'run_checked "$p/home-rollback.sh" {home._sha(scripts["home-rollback.sh"])}', rollback)
        self.assertIn(f'run_checked "$p/home-postrollback.sh" {home._sha(scripts["home-postrollback.sh"])}', rollback)

        with mock.patch.object(home, "write_remote_file") as write, self.assertRaisesRegex(
                home.HomeError, "not supported by the installed bundle"):
            home.set_home_theme(transport, "launcher")
        write.assert_not_called()
        self.assertFalse(any("mutation_acquire " in call for call in transport.calls[-3:]))

    def test_predecessor_preparation_builds_guarded_current_upgrade(self):
        predecessor = previous_profile()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = home._prepared_surface_manifest(directory)
            manifest.parent.mkdir()
            manifest.write_bytes(home._manifest_bytes(predecessor))
            transport = SurfaceTransport(predecessor)
            with mock.patch.object(home, "write_remote_file") as upload:
                home.install_prepared_home(transport, directory)

            setup = next(call for call in transport.calls if ".mutation-running" in call and "mkdir -m 700" in call)
            self.assertIn("p=" + home.PERSISTENT, setup)
            self.assertIn('test -d "$p"', setup)
            action = next(call for call in transport.calls if "old_moved=0" in call)
            self.assertIn(home._sha(home._manifest_bytes(predecessor)), action)
            self.assertIn(home.PREVIOUS_SURFACE_HASHES["ViewPluginPageFrameSurface.dll"], action)
            self.assertIn(home.SURFACE_HASHES["ViewPluginPageFrameSurface.dll"], action)
            self.assertIn("upgrade_committed=1", action)
            self.assertIn("mv -T \"$p\"", action)
            self.assertIn("run_checked \"$p/home-apply.sh\"", action)
            self.assertEqual(subprocess.run(["/bin/sh", "-n"], input=action, text=True,
                                            capture_output=True).returncode, 0)

            uploaded_manifest = next(
                call.args[2] for call in upload.call_args_list if call.args[1].endswith("/manifest.json")
            )
            self.assertEqual(home._parse_manifest(uploaded_manifest)["bundle"], home.SURFACE_HASHES)
            self.assertEqual(
                home._parse_manifest(home._prepared_surface_manifest(directory).read_bytes()),
                home._current_profile(predecessor),
            )
            self.assertTrue(json.loads((directory / "home-stage.json").read_text())["committed"])

    def test_predecessor_local_current_remote_reconciles_manifest_then_journal(self):
        predecessor = previous_profile()
        current = home._current_profile(predecessor)
        stage = "/opt/frame-debloat-home-stage-0123456789ab"
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = home._prepared_surface_manifest(directory)
            manifest.parent.mkdir()
            manifest.write_bytes(home._manifest_bytes(predecessor))
            home._home_stage_journal(directory, stage, False)
            transport = SurfaceTransport(current)
            order = []
            replace_manifest = home._replace_prepared_surface_manifest
            write_journal = home._home_stage_journal

            def replace(*args):
                order.append("manifest")
                return replace_manifest(*args)

            def journal(*args):
                if args[2]:
                    order.append("journal")
                return write_journal(*args)

            with mock.patch.object(home, "_replace_prepared_surface_manifest", side_effect=replace), \
                    mock.patch.object(home, "_home_stage_journal", side_effect=journal), \
                    mock.patch.object(home, "write_remote_file") as upload:
                home.install_prepared_home(transport, directory)

            self.assertEqual(order, ["manifest", "journal"])
            self.assertEqual(home._parse_manifest(manifest.read_bytes()), current)
            self.assertTrue(json.loads((directory / "home-stage.json").read_text())["committed"])
            upload.assert_not_called()
            self.assertTrue(any("HOME_STATE=managed" in call for call in transport.calls))
            self.assertTrue(any("HOME_MUTATION=" in call for call in transport.calls))
            reconciliation = next(
                call for call in transport.calls if "Home upgrade reconciliation verified" in call
            )
            self.assertIn(stage + ".previous", reconciliation)
            self.assertIn(home._sha(home._manifest_bytes(predecessor)), reconciliation)

    def test_former_upgrade_local_state_reconciles_only_exact_remote_predecessor(self):
        former = former_profile()
        predecessor = home._rebundle_profile(former, home.PREVIOUS_SURFACE_HASHES)
        stage = "/opt/frame-debloat-home-stage-0123456789ab"
        raw = exact_manifest_bytes(former)
        with self.assertRaisesRegex(home.HomeError, "does not match this release"):
            home._parse_manifest(raw)
        self.assertEqual(home._parse_prepared_manifest(raw), former)

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = home._prepared_surface_manifest(directory)
            manifest.parent.mkdir()
            manifest.write_bytes(raw)
            home._home_stage_journal(directory, stage, True)
            transport = SurfaceTransport(predecessor)

            with mock.patch.object(home, "write_remote_file") as upload:
                home.install_prepared_home(transport, directory)

            self.assertEqual(home._parse_manifest(manifest.read_bytes()), predecessor)
            self.assertTrue(json.loads((directory / "home-stage.json").read_text())["committed"])
            upload.assert_not_called()
            self.assertFalse(any("old_moved=0" in call for call in transport.calls))
            reconciliation = next(
                call for call in transport.calls if "Home upgrade reconciliation verified" in call
            )
            self.assertIn(stage + ".previous", reconciliation)
            self.assertIn(home.FORMER_PREVIOUS_SURFACE_HASHES["ViewPluginPageFrameSurface.dll"],
                          reconciliation)
            for data in home._former_script_payloads(former).values():
                self.assertIn(home._sha(data), reconciliation)

        drifted = json.loads(json.dumps(former))
        drifted["bundle"]["live-tv.png"] = "0" * 64
        with self.assertRaisesRegex(home.HomeError, "does not match this release"):
            home._parse_prepared_manifest(exact_manifest_bytes(drifted))

        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = home._prepared_surface_manifest(directory)
            manifest.parent.mkdir()
            manifest.write_bytes(raw)
            transport = SurfaceTransport(sample_profile())
            with self.assertRaisesRegex(home.HomeError, "exact managed predecessor"):
                home.install_prepared_home(transport, directory)
            self.assertEqual(manifest.read_bytes(), raw)
            self.assertFalse(any("HOME_MUTATION=" in call for call in transport.calls))

    def test_current_local_current_remote_is_idempotent_and_finishes_journal(self):
        current = sample_profile()
        stage = "/opt/frame-debloat-home-stage-0123456789ab"
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = home._prepared_surface_manifest(directory)
            manifest.parent.mkdir()
            manifest.write_bytes(home._manifest_bytes(current))
            home._home_stage_journal(directory, stage, False)
            transport = SurfaceTransport(current)

            with mock.patch.object(home, "_replace_prepared_surface_manifest") as replace, \
                    mock.patch.object(home, "write_remote_file") as upload:
                home.install_prepared_home(transport, directory)

            replace.assert_not_called()
            upload.assert_not_called()
            self.assertEqual(home._parse_manifest(manifest.read_bytes()), current)
            self.assertTrue(json.loads((directory / "home-stage.json").read_text())["committed"])
            self.assertTrue(any("HOME_MUTATION=" in call for call in transport.calls))

    def test_reconciliation_rejects_different_or_recoverable_remote_profile(self):
        current = sample_profile()
        different = json.loads(json.dumps(current))
        different["data_parent"]["identity"] = "9:9"
        for transport, message in (
                (SurfaceTransport(different), "does not match"),
                (SurfaceTransport(current, state="recoverable"), "not fully managed")):
            with self.subTest(message=message), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                manifest = home._prepared_surface_manifest(directory)
                manifest.parent.mkdir()
                manifest.write_bytes(home._manifest_bytes(current))
                stage = "/opt/frame-debloat-home-stage-0123456789ab"
                home._home_stage_journal(directory, stage, False)
                with mock.patch.object(home, "write_remote_file") as upload, \
                        self.assertRaisesRegex(home.HomeError, message):
                    home.install_prepared_home(transport, directory)
                upload.assert_not_called()
                self.assertFalse(json.loads((directory / "home-stage.json").read_text())["committed"])

    def test_current_and_legacy_scripts_parse(self):
        profile = sample_profile()
        predecessor = previous_profile()
        former = former_profile()
        for script in (home.home_apply_script(profile), home.home_rollback_script(profile),
                       home._previous_home_apply_script(predecessor),
                       home._previous_home_rollback_script(predecessor),
                       home._former_home_apply_script(former),
                       home._former_home_rollback_script(former),
                       home._rollback_postconditions(profile), home._surface_preflight(),
                       home.legacy_home_rollback_script(), home.legacy_themed_home_rollback_script()):
            result = subprocess.run(["/bin/sh", "-n"], input=script, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("| /bin/sh", script)

    def test_prepare_pins_parent_original_metadata_and_commit_quiesces_before_final_guards(self):
        profile = sample_profile()
        profile["originals"]["frame-home-theme"] = {**profile["data_parent"], "identity": "1:3", "sha256": home._sha(b"original")}
        transport = SurfaceTransport(profile, format="absent")
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            home.prepare_home(transport, directory)
            self.assertEqual(len(transport.calls), 1)
            # Function definitions include lock acquisition; preflight calls none.
            preflight_body = transport.calls[0][len(home._surface_header()):]
            self.assertNotIn("mkdir", preflight_body)
            self.assertNotIn("\nmutation_acquire ", preflight_body)
            self.assertEqual(home._parse_manifest(home._prepared_surface_manifest(directory).read_bytes()), profile)
            with mock.patch.object(home, "write_remote_file") as upload:
                home.install_prepared_home(transport, directory)
            commit = next(call for call in transport.calls if "installed=0" in call)
            self.assertIn("chown 0:0", commit)
            self.assertIn('run_checked "$p/home-postrollback.sh"', commit)
            self.assertNotIn("| /bin/sh", commit)
            self.assertLess(commit.index("quiesce\n", commit.index("installed=0")), commit.rindex("test ! -e " + home.LEGACY_PERSISTENT))
            self.assertIn('test "$(identity "$data/frame-home-theme")" = 1:3', commit)
            self.assertEqual(len(upload.call_args_list), 8)
            self.assertTrue(json.loads((directory / "home-stage.json").read_text())["committed"])
            self.assertEqual(subprocess.run(["/bin/sh", "-n"], input=commit, text=True, capture_output=True).returncode, 0)

    def test_prepare_retains_launcher_original_and_current_scripts_validate_launcher(self):
        profile = sample_profile()
        profile["originals"]["frame-home-theme"] = {
            **profile["data_parent"], "identity": "1:3", "sha256": home._sha(b"launcher\n")
        }
        transport = SurfaceTransport(profile)
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            home.prepare_home(transport, directory)
            prepared = home._parse_manifest(home._prepared_surface_manifest(directory).read_bytes())

        self.assertEqual(prepared["originals"]["frame-home-theme"]["sha256"],
                         home._sha(b"launcher\n"))
        scripts = home._script_payloads(prepared)
        self.assertIn("gallery|cinema|launcher", scripts["home-apply.sh"].decode())
        self.assertIn(home._sha(b"launcher\n"), scripts["home-rollback.sh"].decode())

    def test_manifest_rejects_bad_metadata_and_old_schema(self):
        good = sample_profile()
        for change in ({"schema": 2}, {"bundle": {}}, {"data_parent": {**good["data_parent"], "label": "$(bad)"}},
                       {"data_parent": {**good["data_parent"], "uid": True}}, {"originals": {"../bad": None}}):
            with self.subTest(change=change), self.assertRaises(home.HomeError):
                home._parse_manifest(json.dumps({**good, **change}).encode())

    def test_preflight_and_absent_state_require_legacy_stock_and_no_overlays(self):
        script = home._surface_preflight()
        for target in (home.HOME_DLL, home.TERRA_DLL, home.TERRA_NATIVE, home.LEGACY_RUNTIME, home.LEGACY_PERSISTENT):
            self.assertIn(target, script)
        self.assertIn(home.STOCK_HASHES["CompHome.dll"], script)
        self.assertIn("no_mount " + home.HOME_DLL, script)
        self.assertIn('absent "$plugin"', script)

    def test_unknown_theme_rejected_before_transport(self):
        transport = mock.Mock()
        with self.assertRaises(home.HomeError): home.set_home_theme(transport, "unknown")
        transport.run.assert_not_called()

    def test_same_theme_request_reapplies_a_recoverable_surface(self):
        transport = SurfaceTransport(state="recoverable")
        with mock.patch.object(home, "write_remote_file"):
            home.set_home_theme(transport, "gallery")
        action = transport.calls[-1]
        self.assertIn('run_checked "$p/home-apply.sh"', action)
        self.assertIn("HOME_THEME=gallery", action)
        self.assertIn('changed_identity=$published_identity', action)
        self.assertNotIn("| /bin/sh", action)

    def test_theme_query_reads_live_file_and_restore_checks_exact_owned_value_and_inode(self):
        transport = SurfaceTransport(); transport.live_theme = "cinema"
        self.assertEqual(home.get_home_theme(transport), "cinema")
        transport.live_theme = "gallery"
        with mock.patch.object(home, "write_remote_file") as write:
            home.set_home_theme(transport, "cinema")
        restore = write.call_args.args[2].decode()
        self.assertIn('test "$(cat "$data/frame-home-theme")" = cinema', restore)
        self.assertIn('test "$(identity "$data/frame-home-theme")" = "$1"', restore)
        self.assertIn('test -n "$1"', restore)

    def test_real_shell_launcher_apply_persists_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary), {"frame-home-theme": b"owner theme\n"})
            (box.managed / "theme").write_bytes(b"launcher\n")

            applied = box.run(home.home_apply_script(box.profile))
            self.assertEqual(applied.returncode, 0, applied.stderr)
            self.assertEqual((box.managed / "theme").read_bytes(), b"launcher\n")
            self.assertEqual((box.data / "frame-home-theme").read_bytes(), b"launcher\n")

            rolled_back = box.run(home.home_rollback_script(box.profile))
            self.assertEqual(rolled_back.returncode, 0, rolled_back.stderr)
            self.assertEqual(box.run(home._rollback_postconditions(box.profile)).returncode, 0)
            self.assertEqual((box.data / "frame-home-theme").read_bytes(), b"owner theme\n")

    def test_real_shell_launcher_switch_inspect_and_integrated_rollback(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary), {"frame-home-theme": b"owner theme\n"})
            self.assertEqual(box.run(home.home_apply_script(box.profile)).returncode, 0)

            transport, action = box.theme_action("launcher")
            box.acquire_from(transport)
            switched = box.run(action)
            self.assertEqual(switched.returncode, 0, switched.stderr)
            self.assertEqual((box.managed / "theme").read_bytes(), b"launcher\n")
            self.assertEqual((box.data / "frame-home-theme").read_bytes(), b"launcher\n")

            class InspectTransport(SurfaceTransport):
                def run(self, command):
                    if "HOME_STATE=managed" in command:
                        checked = box.run(command)
                        if checked.returncode:
                            raise home.HomeError(checked.stderr)
                        return checked.stdout
                    return super().run(command)

            self.assertEqual(home.inspect_home(InspectTransport(box.profile)), "managed")

            rollback_transport = SurfaceTransport(box.profile)
            home.rollback_home(rollback_transport)
            box.acquire_from(rollback_transport)
            rolled_back = box.run(rollback_transport.calls[-1])
            self.assertEqual(rolled_back.returncode, 0, rolled_back.stderr)
            self.assertFalse(box.managed.exists())
            self.assertEqual((box.data / "frame-home-theme").read_bytes(), b"owner theme\n")

    def test_stage_journal_private_and_cleanup_preserves_either_managed_format(self):
        transport = mock.Mock()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            home._home_stage_journal(directory, "/opt/frame-debloat-home-stage-0123456789ab", False)
            home.cleanup_home_stage(transport, directory)
            self.assertEqual((directory / "home-stage.json").stat().st_mode & 0o077, 0)
            self.assertIn(home.PERSISTENT, transport.run.call_args.args[0])
            self.assertIn(home.LEGACY_PERSISTENT, transport.run.call_args.args[0])
            self.assertIn("/.mutation-running", transport.run.call_args.args[0])
            self.assertIn("/opt/frame-debloat-home-stage-0123456789ab.previous",
                          transport.run.call_args.args[0])

    def test_local_state_replacement_is_durable_private_and_collision_safe(self):
        predecessor = previous_profile()
        stage = "/opt/frame-debloat-home-stage-0123456789ab"
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = home._prepared_surface_manifest(directory)
            manifest.parent.mkdir()
            manifest.write_bytes(home._manifest_bytes(predecessor))
            manifest.chmod(0o644)
            sync_order = []
            replace_file = os.replace

            def record_fsync(fd):
                kind = "directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"
                sync_order.append(kind)

            def record_replace(*args, **kwargs):
                sync_order.append("replace")
                return replace_file(*args, **kwargs)

            with mock.patch.object(home.os, "fsync", side_effect=record_fsync), \
                    mock.patch.object(home.os, "replace", side_effect=record_replace):
                home._home_stage_journal(directory, stage, False)
                home._replace_prepared_surface_manifest(directory, home._current_profile(predecessor))

            journal = directory / "home-stage.json"
            self.assertEqual(sync_order, ["file", "replace", "directory",
                                          "file", "replace", "directory"])
            self.assertEqual(stat.S_IMODE(journal.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(manifest.stat().st_mode), 0o600)

            victim = directory / "victim"
            victim.write_bytes(b"do not touch")
            token = "a" * 24
            collision = directory / f".home-stage.json.{token}.tmp"
            collision.symlink_to(victim)
            previous_journal = journal.read_bytes()
            with mock.patch.object(home.secrets, "token_hex", return_value=token), \
                    self.assertRaises(OSError):
                home._home_stage_journal(directory, stage, True)
            self.assertTrue(collision.is_symlink())
            self.assertEqual(victim.read_bytes(), b"do not touch")
            self.assertEqual(journal.read_bytes(), previous_journal)

            manifest.unlink()
            manifest.symlink_to(victim)
            with self.assertRaisesRegex(home.HomeError, "non-regular local state"):
                home._replace_prepared_surface_manifest(directory, home._current_profile(predecessor))
            self.assertTrue(manifest.is_symlink())
            self.assertEqual(victim.read_bytes(), b"do not touch")

            manifest.unlink()
            old_manifest = home._manifest_bytes(predecessor)
            manifest.write_bytes(old_manifest)
            token = "b" * 24
            owned_temporary = manifest.parent / f".{manifest.name}.{token}.tmp"
            with mock.patch.object(home.secrets, "token_hex", return_value=token), \
                    mock.patch.object(home.os, "replace", side_effect=OSError("replace failed")), \
                    self.assertRaisesRegex(OSError, "replace failed"):
                home._replace_prepared_surface_manifest(directory, home._current_profile(predecessor))
            self.assertFalse(owned_temporary.exists())
            self.assertEqual(manifest.read_bytes(), old_manifest)

    def test_upgrade_local_manifest_write_failure_keeps_predecessor_and_uncommitted_journal(self):
        predecessor = previous_profile()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = home._prepared_surface_manifest(directory)
            manifest.parent.mkdir()
            manifest.write_bytes(home._manifest_bytes(predecessor))
            transport = SurfaceTransport(predecessor)

            with mock.patch.object(home, "write_remote_file"), \
                    mock.patch.object(home, "_replace_prepared_surface_manifest",
                                      side_effect=OSError("local disk failure")), \
                    self.assertRaisesRegex(OSError, "local disk failure"):
                home.install_prepared_home(transport, directory)

            self.assertTrue(any("old_moved=0" in call for call in transport.calls))
            self.assertEqual(home._parse_manifest(manifest.read_bytes()), predecessor)
            self.assertFalse(json.loads((directory / "home-stage.json").read_text())["committed"])

    def test_local_journal_refusal_happens_before_remote_mutation_lock(self):
        predecessor = previous_profile()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            manifest = home._prepared_surface_manifest(directory)
            manifest.parent.mkdir()
            manifest.write_bytes(home._manifest_bytes(predecessor))
            victim = directory / "victim"
            victim.write_bytes(b"do not touch")
            (directory / "home-stage.json").symlink_to(victim)
            transport = SurfaceTransport(predecessor)

            with mock.patch.object(home, "write_remote_file") as upload, \
                    self.assertRaisesRegex(home.HomeError, "non-regular local state"):
                home.install_prepared_home(transport, directory)

            upload.assert_not_called()
            self.assertEqual(victim.read_bytes(), b"do not touch")
            self.assertFalse(any("HOME_MUTATION=" in call for call in transport.calls))
            self.assertFalse(any("mkdir -m 700 /opt/frame-debloat-home-stage-" in call
                                 for call in transport.calls))

    def test_transport_loss_preserves_staging_and_records_unproven_commit(self):
        class LostTransport(SurfaceTransport):
            def run(self, command):
                if "installed=0" in command:
                    self.calls.append(command)
                    raise TimeoutError("remote completion unknown")
                return super().run(command)

        transport = LostTransport(format="absent")
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            home.prepare_home(transport, directory)
            with mock.patch.object(home, "write_remote_file"), self.assertRaises(TimeoutError):
                home.install_prepared_home(transport, directory)
            self.assertIn("installed=0", transport.calls[-1])
            self.assertIn(".mutation-running", transport.calls[-1])
            journal = json.loads((directory / "home-stage.json").read_text())
            self.assertFalse(journal["committed"])
            self.assertFalse(any("rm -rf -- " + journal["stage"] in call for call in transport.calls))

    def test_real_shell_apply_uses_root_owned_source_and_asset_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary))
            result = box.run(home.home_apply_script(box.profile))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(box.plugin.stat().st_ino, (box.managed / "ViewPluginPageFrameSurface.dll").stat().st_ino)
            self.assertEqual(box.live_metadata(box.plugin)["uid"], 0)
            for name in home.SURFACE_FILES:
                metadata = box.live_metadata(box.data / name)
                self.assertEqual({key: metadata[key] for key in ("uid", "gid", "mode", "label")},
                                 {"uid": 5001, "gid": 1051, "mode": "660", "label": home.CSFS_LABEL})

    def test_real_shell_predecessor_upgrade_preserves_originals_and_can_rollback(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            box = ShellSandbox(root, {"frame-home-theme": b"owner theme\n"},
                               bundle=home.PREVIOUS_SURFACE_HASHES)
            applied = box.run(home._previous_home_apply_script(box.profile))
            self.assertEqual(applied.returncode, 0, applied.stderr)

            profile, payloads, stage = prepare_upgrade_stage(box, root)

            token = "0123456789abcdef0123456789abcdef"
            acquired = box.run(home._surface_header() + f"mutation_acquire {token}\n")
            self.assertEqual(acquired.returncode, 0, acquired.stderr)
            action = home._upgrade_install_action(box.profile, profile, payloads, token, str(stage))
            upgraded = box.run(action)
            self.assertEqual(upgraded.returncode, 0, upgraded.stderr)
            self.assertFalse(Path(str(stage) + ".previous").exists())
            self.assertEqual(home._parse_manifest((box.managed / "manifest.json").read_bytes())["bundle"],
                             home.SURFACE_HASHES)
            self.assertEqual((box.managed / "originals" / "frame-home-theme").read_bytes(),
                             b"owner theme\n")
            self.assertEqual(box.plugin.stat().st_ino,
                             (box.managed / "ViewPluginPageFrameSurface.dll").stat().st_ino)

            transport = SurfaceTransport(profile)
            home.rollback_home(transport)
            box.acquire_from(transport)
            rolled_back = box.run(transport.calls[-1])
            self.assertEqual(rolled_back.returncode, 0, rolled_back.stderr)
            self.assertFalse(box.managed.exists())
            self.assertFalse(box.plugin.exists())
            self.assertEqual((box.data / "frame-home-theme").read_bytes(), b"owner theme\n")

    def test_real_shell_reconciles_exact_interrupted_previous_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            box = ShellSandbox(root, bundle=home.PREVIOUS_SURFACE_HASHES)
            applied = box.run(home._previous_home_apply_script(box.profile))
            self.assertEqual(applied.returncode, 0, applied.stderr)
            profile, payloads, stage = prepare_upgrade_stage(box, root)
            token = "0123456789abcdef0123456789abcdef"
            acquired = box.run(home._surface_header() + f"mutation_acquire {token}\n")
            self.assertEqual(acquired.returncode, 0, acquired.stderr)

            action = home._upgrade_install_action(box.profile, profile, payloads, token, str(stage))
            previous = Path(str(stage) + ".previous")
            cleanup = (f"rm -rf -- {previous}\n"
                       f"test ! -e {previous}; test ! -L {previous}\n"
                       "upgrade_committed=1\n")
            self.assertIn(cleanup, action)
            historical_interruption = action.replace(cleanup, "upgrade_committed=1\n", 1)
            upgraded = box.run(historical_interruption)
            self.assertEqual(upgraded.returncode, 0, upgraded.stderr)
            self.assertTrue(previous.is_dir())

            body = home._upgrade_reconciliation_body(profile, str(stage))
            token = "fedcba9876543210fedcba9876543210"
            acquired = box.run(home._surface_header() + f"mutation_acquire {token}\n")
            self.assertEqual(acquired.returncode, 0, acquired.stderr)
            reconciled = box.run(home._surface_header() + home._mutation_context(token, owns=True) + body)
            self.assertEqual(reconciled.returncode, 0, reconciled.stderr)
            self.assertIn("Home upgrade reconciliation verified", reconciled.stdout)
            self.assertFalse(previous.exists())
            self.assertFalse((root / "mutation.lock").exists())
            checked = box.run(home._surface_header() + home._parent_guard(profile)
                              + home._active_checks(home.SURFACE_HASHES))
            self.assertEqual(checked.returncode, 0, checked.stderr)

            # A directory at the same path with the wrong bundle is retained.
            shutil.copytree(box.managed, previous)
            token = "00112233445566778899aabbccddeeff"
            acquired = box.run(home._surface_header() + f"mutation_acquire {token}\n")
            self.assertEqual(acquired.returncode, 0, acquired.stderr)
            refused = box.run(home._surface_header() + home._mutation_context(token, owns=True) + body)
            self.assertNotEqual(refused.returncode, 0)
            self.assertTrue(previous.is_dir())
            self.assertFalse((root / "mutation.lock").exists())

    def test_real_shell_failed_upgrade_restores_exact_predecessor(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            box = ShellSandbox(root, {"frame-home-theme": b"owner theme\n"},
                               bundle=home.PREVIOUS_SURFACE_HASHES)
            applied = box.run(home._previous_home_apply_script(box.profile))
            self.assertEqual(applied.returncode, 0, applied.stderr)
            profile, payloads, stage = prepare_upgrade_stage(box, root)
            token = "fedcba9876543210fedcba9876543210"
            acquired = box.run(home._surface_header() + f"mutation_acquire {token}\n")
            self.assertEqual(acquired.returncode, 0, acquired.stderr)

            action = home._upgrade_install_action(box.profile, profile, payloads, token, str(stage))
            apply_hash = home._sha(payloads["home-apply.sh"])
            needle = f'run_checked "$p/home-apply.sh" {apply_hash} "$mutation_token"\n'
            self.assertEqual(action.count(needle), 1)
            action = action.replace(needle, needle + "false\n", 1)
            failed = box.run(action)
            self.assertNotEqual(failed.returncode, 0)
            self.assertFalse((root / "mutation.lock").exists())
            self.assertFalse(Path(str(stage) + ".previous").exists())
            self.assertFalse(stage.exists())
            restored = home._parse_manifest((box.managed / "manifest.json").read_bytes())
            self.assertEqual(restored["bundle"], home.PREVIOUS_SURFACE_HASHES)
            self.assertEqual((box.managed / "originals" / "frame-home-theme").read_bytes(),
                             b"owner theme\n")
            self.assertEqual(box.plugin.stat().st_ino,
                             (box.managed / "ViewPluginPageFrameSurface.dll").stat().st_ino)
            checked = box.run(home._surface_header() + home._parent_guard(box.profile)
                              + home._active_checks(home.PREVIOUS_SURFACE_HASHES))
            self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_real_shell_rollback_restores_exact_metadata_and_checks_independently(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary), {"frame-home-theme": b"owner theme\n"})
            applied = box.run(home.home_apply_script(box.profile))
            self.assertEqual(applied.returncode, 0, applied.stderr)
            rollback = box.run(home.home_rollback_script(box.profile))
            self.assertEqual(rollback.returncode, 0, rollback.stderr)
            checked = box.run(home._rollback_postconditions(box.profile))
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertEqual((box.data / "frame-home-theme").read_bytes(), b"owner theme\n")
            expected = box.originals["frame-home-theme"]
            restored = box.live_metadata(box.data / "frame-home-theme")
            for key in ("uid", "gid", "mode", "label"): self.assertEqual(restored[key], expected[key])
            self.assertFalse(box.plugin.exists())

    def test_real_shell_unreadable_script_cannot_succeed_as_empty_program(self):
        for name in ("home-apply.sh", "home-rollback.sh"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                box = ShellSandbox(Path(temporary))
                script = box.managed / name; script.chmod(0)
                expected = home._sha(home._script_payloads(box.profile)[name])
                result = box.run(home._surface_header() + f'run_checked "$p/{name}" {expected}\nrm -rf -- "$p"\n')
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(box.managed.exists())
                self.assertTrue(script.exists())

    def test_real_shell_checked_script_runs_from_stdin_and_preserves_arguments(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary))
            script = box.managed / "argument-probe.sh"
            payload = b'test "$1" = expected-token\nprintf "CHECKED_STDIN_OK\\n"\n'
            script.write_bytes(payload)
            script.chmod(0o700)
            result = box.run(
                home._surface_header()
                + f'run_checked "$p/{script.name}" {home._sha(payload)} expected-token\n'
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("CHECKED_STDIN_OK", result.stdout)
            self.assertIn('/bin/sh -s -- "$@" < "$checked_script"', home._surface_header())

    def test_real_shell_foreign_plugin_and_directory_destination_refused(self):
        for directory_destination in (False, True):
            with self.subTest(directory_destination=directory_destination), tempfile.TemporaryDirectory() as temporary:
                box = ShellSandbox(Path(temporary))
                if directory_destination: (box.data / "live-tv.png").mkdir()
                else: box.plugin.write_bytes(b"foreign plugin")
                result = box.run(home.home_apply_script(box.profile))
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((box.data / "gallery-artwork.jpg").exists())
                self.assertTrue(box.managed.exists())

    def test_real_shell_parent_replacement_blocks_apply(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary))
            old = box.data.with_name("previous-data")
            box.data.rename(old); box.data.mkdir()
            result = box.run(home.home_apply_script(box.profile))
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(box.plugin.exists())
            self.assertFalse((box.data / "gallery-artwork.jpg").exists())

    def test_real_shell_parent_is_revalidated_after_quiescing(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary))
            script = home.home_apply_script(box.profile).replace(home._runtime_functions(),
                'quiesce() { mv "$data" "$data.before"; mkdir "$data"; }\nrestart() { :; }\n')
            result = box.run(script)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(box.plugin.exists())
            self.assertFalse((box.data / "gallery-artwork.jpg").exists())

    def test_real_shell_partial_apply_can_be_rolled_back_but_failed_restore_retains_backups(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary), {"frame-home-theme": b"original\n"})
            partial = box.run(home.home_apply_script(box.profile), FAIL_REMOUNT="1")
            self.assertNotEqual(partial.returncode, 0)
            self.assertTrue(box.plugin.exists())
            transport = SurfaceTransport(box.profile, state="recoverable")
            home.rollback_home(transport)
            action = transport.calls[-1]
            box.acquire_from(transport)
            failed_rollback = box.run(action, FAIL_CHSMACK_MATCH="frame-home-theme")
            self.assertNotEqual(failed_rollback.returncode, 0)
            unproven = box.run(home._rollback_postconditions(box.profile))
            self.assertNotEqual(unproven.returncode, 0)
            self.assertEqual((box.managed / "originals" / "frame-home-theme").read_bytes(), b"original\n")
            self.assertTrue(box.managed.exists())
            # A failed operation releases its token; a retry needs a fresh lease.
            home.rollback_home(transport)
            action = transport.calls[-1]
            box.acquire_from(transport)
            recovered = box.run(action)
            self.assertEqual(recovered.returncode, 0, recovered.stderr)
            self.assertFalse(box.managed.exists())
            self.assertEqual(box.run(home._rollback_postconditions(box.profile)).returncode, 0)

    def test_real_commit_failure_trap_deletes_only_after_independent_restoration_proof(self):
        for fail_rollback in (False, True):
            with self.subTest(fail_rollback=fail_rollback), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                box = ShellSandbox(root, {"frame-home-theme": b"original theme\n"})
                state = root / "client-state"; state.mkdir()
                transport = SurfaceTransport(box.profile, format="absent")
                home.prepare_home(transport, state)
                with mock.patch.object(home, "write_remote_file"):
                    home.install_prepared_home(transport, state)
                action = next(call for call in transport.calls if "installed=0" in call)
                remote_stage = json.loads((state / "home-stage.json").read_text())["stage"]
                (box.managed / "manifest.json").write_bytes(home._manifest_bytes(box.profile))
                shutil.rmtree(box.managed / "originals")
                stage = root / "stage"
                box.managed.rename(stage)
                (stage / ".mutation-running").write_text("pending\n")
                action = action.replace(remote_stage, str(stage))
                box.acquire_from(transport)
                env = {"FAIL_REMOUNT": "1"}
                if fail_rollback: env["FAIL_UMOUNT"] = "1"
                result = box.run(action, **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(stage.exists())
                if fail_rollback:
                    self.assertTrue(box.managed.exists())
                    self.assertEqual((box.managed / "originals" / "frame-home-theme").read_bytes(), b"original theme\n")
                    self.assertIn("retained managed backups", result.stderr)
                    self.assertFalse((box.managed / ".mutation-running").exists())
                else:
                    self.assertFalse(box.managed.exists())
                    self.assertFalse(box.plugin.exists())
                    self.assertEqual((box.data / "frame-home-theme").read_bytes(), b"original theme\n")

    def test_real_shell_inode_failures_and_stacked_mounts_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary))
            missing = box.run(home._surface_header() + 'same_inode /nonexistent-frame-a /nonexistent-frame-b\n')
            self.assertNotEqual(missing.returncode, 0)
            box.mounts.write_text(f"x {box.plugin} none ro,nosuid,nodev 0 0\nx {box.plugin} none ro,nosuid,nodev 0 0\n")
            stacked = box.run(home._surface_header() + 'readonly_mount "$plugin"\n')
            self.assertNotEqual(stacked.returncode, 0)

    def test_runtime_exact_proc_matcher_retries_transient_errors(self):
        runtime = home._runtime_functions()
        self.assertIn('grep -lFzx "$app_target" /proc/[0-9]*/cmdline', runtime)
        with tempfile.TemporaryDirectory() as temporary:
            counter = Path(temporary) / "grep-count"; counter.write_text("0")
            script = runtime + r'''
sleep() { :; }
grep() {
  count=$(cat "$RUNTIME_COUNTER"); count=$((count + 1))
  printf '%s' "$count" > "$RUNTIME_COUNTER"
  test "$1" = -lFzx
  test "$2" = "$csfs_app"
  if test "$count" = 1; then return 2; fi
  printf '/proc/431/cmdline\n'
}
test "$(app_pids "$csfs_app")" = 431
test "$(cat "$RUNTIME_COUNTER")" = 2
'''
            result = subprocess.run(["/bin/sh"], input=script, text=True, capture_output=True,
                                    env={**os.environ, "RUNTIME_COUNTER": str(counter)})
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_runtime_quiesce_refuses_multiple_exact_matches(self):
        with tempfile.TemporaryDirectory() as temporary:
            kills = Path(temporary) / "kills"; kills.write_text("")
            script = home._runtime_functions() + r'''
grep() {
  if test "$2" = "$csfs_app"; then
    printf '/proc/431/cmdline\n/proc/432/cmdline\n'
    return 0
  fi
  return 1
}
app_launcher() { :; }
sleep() { :; }
kill() { printf '%s\n' "$*" >> "$RUNTIME_KILLS"; }
if quiesce; then exit 79; fi
test ! -s "$RUNTIME_KILLS"
'''
            result = subprocess.run(["/bin/sh"], input=script, text=True, capture_output=True,
                                    env={**os.environ, "RUNTIME_KILLS": str(kills)})
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_runtime_quiesce_escalates_and_restart_recovery_is_bounded(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "process-state"; state.write_text("running")
            signals = Path(temporary) / "signals"; signals.write_text("")
            quiesce = home._runtime_functions() + r'''
grep() {
  if test "$2" = "$csfs_app" && test "$(cat "$RUNTIME_STATE")" = running; then
    printf '/proc/431/cmdline\n'
    return 0
  fi
  return 1
}
app_launcher() { :; }
sleep() { :; }
kill() {
  printf '%s\n' "$*" >> "$RUNTIME_SIGNALS"
  if test "$1" = -KILL; then printf stopped > "$RUNTIME_STATE"; fi
}
quiesce
'''
            environment = {**os.environ, "RUNTIME_STATE": str(state),
                           "RUNTIME_SIGNALS": str(signals)}
            result = subprocess.run(["/bin/sh"], input=quiesce, text=True, capture_output=True,
                                    env=environment)
            self.assertEqual(result.returncode, 0, result.stderr)
            signal_lines = signals.read_text().splitlines()
            self.assertIn("-TERM 431", signal_lines)
            self.assertIn("-KILL 431", signal_lines)

            restart = home._runtime_functions() + r'''
grep() {
  if test "$2" = "$csfs_app"; then printf '/proc/431/cmdline\n'
  elif test "$2" = "$home_app"; then printf '/proc/532/cmdline\n'
  else return 1
  fi
}
app_launcher() { exit 81; }
sleep() { :; }
if restart normal; then exit 80; fi
restart recovery
'''
            result = subprocess.run(["/bin/sh"], input=restart, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_partial_quiesce_failure_resumes_apps_and_releases_owned_lock(self):
        runtime = home._runtime_functions()
        self.assertLess(runtime.index("stop_started=1"), runtime.index("app_launcher -k"))
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary))
            result = box.run(home.home_apply_script(box.profile), FAIL_QUIESCE="1")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(box.apps.read_text(), "running")
            self.assertIn("restart", box.events.read_text())
            self.assertFalse((box.root / "mutation.lock").exists())
            self.assertFalse((box.data / "gallery-artwork.jpg").exists())

    def test_pre_change_theme_failure_resumes_apps_without_overwriting_new_selection(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary))
            applied = box.run(home.home_apply_script(box.profile))
            self.assertEqual(applied.returncode, 0, applied.stderr)
            transport, action = box.theme_action()
            (box.data / "frame-home-theme").write_bytes(b"cinema\n")
            box.events.write_text("")
            box.acquire_from(transport)
            result = box.run(action)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((box.data / "frame-home-theme").read_bytes(), b"cinema\n")
            self.assertEqual(box.apps.read_text(), "running")
            self.assertIn("restart", box.events.read_text())
            self.assertFalse((box.root / "mutation.lock").exists())

    def test_theme_recovery_ownership_refusal_still_resumes_apps(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary))
            applied = box.run(home.home_apply_script(box.profile))
            self.assertEqual(applied.returncode, 0, applied.stderr)
            transport, action = box.theme_action()
            box.events.write_text(""); box.quiesce_count.write_text("0")
            box.acquire_from(transport)
            result = box.run(action, STEAL_THEME_AT="2", STEAL_THEME_VALUE="gallery")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Theme recovery is unproven", result.stderr)
            self.assertEqual((box.data / "frame-home-theme").read_bytes(), b"gallery\n")
            self.assertEqual(box.apps.read_text(), "running")
            self.assertIn("restart", box.events.read_text())
            self.assertTrue(box.managed.exists())
            self.assertFalse((box.root / "mutation.lock").exists())

    def test_standalone_rollback_guard_failure_resumes_apps_and_preserves_backups(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary), {"frame-home-theme": b"original\n"})
            applied = box.run(home.home_apply_script(box.profile))
            self.assertEqual(applied.returncode, 0, applied.stderr)
            (box.data / "live-tv.png").write_bytes(b"foreign image")
            box.events.write_text("")
            result = box.run(home.home_rollback_script(box.profile))
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(box.apps.read_text(), "running")
            self.assertIn("restart", box.events.read_text())
            self.assertEqual((box.data / "live-tv.png").read_bytes(), b"foreign image")
            self.assertEqual((box.managed / "originals" / "frame-home-theme").read_bytes(), b"original\n")
            self.assertFalse((box.root / "mutation.lock").exists())

    def test_unknown_theme_upload_theme_action_and_rollback_completion_retain_atomic_lock(self):
        for operation in ("theme-upload", "theme-action", "rollback"):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as temporary:
                box = ShellSandbox(Path(temporary))

                class LostTransport(SurfaceTransport):
                    def run(self, command):
                        if "HOME_MUTATION=" in command:
                            self.calls.append(command)
                            acquired = box.run(command)
                            if acquired.returncode: raise home.HomeError(acquired.stderr)
                            return acquired.stdout
                        if "changed=0" in command or "Home surface rolled back" in command:
                            self.calls.append(command)
                            raise TimeoutError("completion unknown")
                        return super().run(command)

                transport = LostTransport(box.profile)
                upload_error = TimeoutError("upload completion unknown") if operation == "theme-upload" else None
                with mock.patch.object(home, "write_remote_file", side_effect=upload_error), self.assertRaises(TimeoutError):
                    if operation == "rollback": home.rollback_home(transport)
                    else: home.set_home_theme(transport, "cinema")
                lock = box.root / "mutation.lock"
                self.assertTrue(lock.is_dir())
                token = (lock / "token").read_text()
                concurrent = box.run(home._surface_header() + 'mutation_acquire 0123456789abcdef0123456789abcdef\n')
                self.assertNotEqual(concurrent.returncode, 0)
                self.assertEqual((lock / "token").read_text(), token)

                class InspectTransport:
                    def run(self, command):
                        checked = box.run(command)
                        if checked.returncode: raise home.HomeError("mutation in progress")
                        return checked.stdout

                with self.assertRaisesRegex(home.HomeError, "mutation in progress"):
                    home.inspect_home(InspectTransport())
                self.assertEqual(box.apps.read_text(), "running")

    def test_real_shell_reboot_placeholder_is_recoverable_and_reapply_restores_mount(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary))
            self.assertEqual(box.run(home.home_apply_script(box.profile)).returncode, 0)
            self.assertEqual(box.run(home._surface_header() + 'umount "$plugin"\n').returncode, 0)
            # Use the actual inspection command, not a synthetic state response.
            commands = []
            class CaptureTransport(SurfaceTransport):
                def run(self, command):
                    if "HOME_STATE=managed" in command:
                        commands.append(command)
                        result = box.run(command)
                        if result.returncode: raise home.HomeError(result.stderr)
                        return result.stdout
                    return super().run(command)
            self.assertEqual(home.inspect_home(CaptureTransport(box.profile)), "recoverable")
            self.assertTrue(box.plugin.exists())
            self.assertEqual(box.plugin.read_bytes(), b"")
            self.assertEqual(box.run(home.home_apply_script(box.profile)).returncode, 0)
            self.assertEqual(home.inspect_home(CaptureTransport(box.profile)), "managed")

    def test_legacy_disappearing_after_lock_acquisition_releases_no_op_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            box = ShellSandbox(Path(temporary))

            class VanishedLegacyTransport:
                checks = 0

                def run(self, command):
                    if "HOME_FORMAT=surface" in command:
                        return "HOME_FORMAT=legacy\n"
                    if "HOME_STATE=managed" in command:
                        self.checks += 1
                        return "HOME_STATE=legacy\n" if self.checks == 1 else "HOME_STATE=absent\n"
                    result = box.run(command)
                    if result.returncode:
                        raise home.HomeError(result.stderr)
                    return result.stdout

            home.rollback_home(VanishedLegacyTransport())
            self.assertFalse((box.root / "mutation.lock").exists())
            self.assertEqual(box.apps.read_text(), "running")
            self.assertEqual(box.events.read_text(), "")

    def test_legacy_formats_use_direct_validated_execution_and_independent_stock_checks(self):
        for state in ("legacy", "managed"):
            calls = []
            class LegacyTransport:
                def run(self, command):
                    calls.append(command)
                    if "HOME_MUTATION=" in command:
                        token = command.split("HOME_MUTATION=", 1)[1].split("\\n", 1)[0]
                        return f"HOME_MUTATION={token}\n"
                    if "HOME_FORMAT=surface" in command: return "HOME_FORMAT=legacy\n"
                    if "HOME_STATE=managed" in command: return f"HOME_STATE={state}\n"
                    return "Home overlay rolled back\n"
            transport = LegacyTransport()
            with mock.patch.object(home, "write_remote_file"):
                self.assertEqual(home.inspect_home(transport), "legacy")
                home.rollback_home(transport)
            self.assertNotIn("| /bin/sh", calls[-1])
            self.assertIn("run_checked " + home.LEGACY_PERSISTENT, calls[-1])
            self.assertLess(calls[-1].index("\nquiesce\n"), calls[-1].index("\nrun_checked "))
            self.assertIn("no_mount " + home.HOME_DLL, calls[-1])
            self.assertIn(home.STOCK_HASHES["CompTerra.ni.dll"], calls[-1])
            with self.assertRaisesRegex(home.HomeError, "rolled back and reinstalled"):
                home.set_home_theme(transport, "cinema")


if __name__ == "__main__":
    unittest.main()
