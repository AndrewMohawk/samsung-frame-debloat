"""Patch the owner's exact Home assemblies and install reversible overlays."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import shlex
import shutil
import subprocess
from pathlib import Path

from .transport import TlsRootTransport


PATCHER = Path(__file__).resolve().parent / "home_patcher"
PERSISTENT = "/opt/frame-managed-home-2025"
RUNTIME = "/run/frame-owner-home-2025"
HOME_DLL = "/usr/apps/com.samsung.tv.coba.newhome/shared/res/CompHome.dll"
TERRA_DLL = "/opt/usr/apps/com.samsung.tv.ContentsBrowser/shared/res/CompTerra.dll"
TERRA_NATIVE = "/opt/usr/apps/com.samsung.tv.ContentsBrowser/shared/res/CompTerra.ni.dll"
STOCK_HASHES = {
    "CompHome.dll": "ec4541301a818efd308461c900efde0524f2243226c2db951b1f63674fcff35f",
    "CompTerra.dll": "b05655edcc7de8557e306cb980d4098ae2a1f79db69b0b215b2dfafc7b7fe9f1",
    "CompTerra.ni.dll": "9f53a6e099af96b7f69413fd7e2413c70bb9eaaef5222a4c035f68187d8987ec",
}
PATCHED_HASHES = {
    "CompHome.dll": "b7f37e47da6058fbc80ad763de99518db7bda0a27814043a9f92fce11dbd073d",
    "CompTerra.dll": "ae9d9b5c3e7d0da0a933a9764aead1f80ba0e37a982752493cf3dc11b2ce9bc4",
}
PATCHER_HASHES = {
    "Mono.Cecil.Mdb.dll": "28cb367972bdc1cd43e4006306af2fd96d37f4ed4b239ee90e1dc7237a93af7f",
    "Mono.Cecil.Pdb.dll": "a332332633fbcb20e8d50e49b4db7bd1557721417122cf0c5f4c42f2332391d0",
    "Mono.Cecil.Rocks.dll": "bf992f3dce364ebcc3200fa7832ef07e20b4e2dbc3a8a6213ce44e3d239db984",
    "Mono.Cecil.dll": "831dca77470d85cb6ffbea3072daa7a3df5b7c9fcfd9c3f43674a9be99d4bfcf",
    "OwnerBanner.dll": "647f1b87040252c2173ba6b298115c1ef886139d0f801cfcccff0325566ffc45",
    "Patcher.deps.json": "80b2607b5589dd1db84bce20f810581da2a957065e370573b857a5fb29a58a1d",
    "Patcher.dll": "bdb8361da572fdf24dd2484b49d580585aea5df787a2dcad6c3474909ba12fb2",
    "Patcher.runtimeconfig.json": "97c9700542b659150b230c3578b29530fd76ab01ec66a92cd16945e0245713df",
    "banner.png": "b76aa0941ca6f3ef2d62607331edb44d02c68f3999e8fec13104b8b09c3e20f8",
}
REFERENCE_PATHS = {
    "Tizen.TV.Service.CoBA.Common.dll": "/usr/share/dotnet.tizen/tvappapi/Tizen.TV.Service.CoBA.Common.dll",
    "Tizen.TV.Service.CoBA.Core.dll": "/usr/share/dotnet.tizen/tvappapi/Tizen.TV.Service.CoBA.Core.dll",
}


class HomeError(RuntimeError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _home_stage_journal(state_directory: Path, stage: str, committed: bool) -> None:
    path = state_directory / "home-stage.json"
    temporary = path.with_suffix(".json.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump({"schema": 1, "stage": stage, "committed": committed}, stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _read_home_stage(state_directory: Path) -> str | None:
    path = state_directory / "home-stage.json"
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HomeError(f"cannot read Home staging journal: {exc}") from exc
    stage = value.get("stage") if isinstance(value, dict) else None
    if (
        not isinstance(value, dict)
        or value.get("schema") != 1
        or not isinstance(value.get("committed"), bool)
        or not isinstance(stage, str)
        or not stage.startswith("/opt/frame-debloat-home-stage-")
        or len(stage) != len("/opt/frame-debloat-home-stage-") + 12
        or any(ch not in "0123456789abcdef" for ch in stage.rsplit("-", 1)[-1])
    ):
        raise HomeError("Home staging journal contains an unsafe path")
    return stage


def cleanup_home_stage(transport: TlsRootTransport, state_directory: Path) -> None:
    stage = _read_home_stage(state_directory)
    if stage is None:
        return
    quoted = shlex.quote(stage)
    transport.run(
        f"set -eu; if test -e {shlex.quote(PERSISTENT)}; then test ! -e {quoted}; "
        f"else rm -rf -- {quoted}; fi"
    )


def verify_patcher() -> None:
    for name, expected in PATCHER_HASHES.items():
        if _sha((PATCHER / name).read_bytes()) != expected:
            raise HomeError(f"Home patcher asset failed its hash check: {name}")


def preflight_host(dotnet: str = "dotnet") -> str:
    verify_patcher()
    executable = shutil.which(dotnet) or (dotnet if Path(dotnet).is_file() else None)
    if executable is None:
        raise HomeError(".NET 8 is required on the computer for the exact Home patch")
    try:
        runtimes = subprocess.run(
            [executable, "--list-runtimes"], capture_output=True, text=True, check=True
        ).stdout
    except subprocess.CalledProcessError as exc:
        raise HomeError("could not inspect the local .NET runtime") from exc
    if not any(f"Microsoft.NETCore.App {version}." in runtimes for version in (8, 9, 10)):
        raise HomeError("the computer does not have a compatible .NET runtime")
    return executable


def read_remote_file(transport: TlsRootTransport, path: str, limit: int = 8 * 1024 * 1024) -> bytes:
    command = (
        "set -eu; size=$(stat -c %s " + shlex.quote(path) + "); "
        + f"test \"$size\" -le {limit}; base64 " + shlex.quote(path)
    )
    encoded = "".join(transport.run(command).split())
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise HomeError(f"invalid base64 while reading {path}") from exc
    if len(data) > limit:
        raise HomeError(f"remote file exceeded limit: {path}")
    return data


def write_remote_file(transport: TlsRootTransport, path: str, data: bytes) -> None:
    temporary = path + ".part"
    transport.run(f"set -eu; test ! -e {shlex.quote(temporary)}; umask 077; : > {shlex.quote(temporary)}")
    encoded = base64.b64encode(data).decode("ascii")
    try:
        for offset in range(0, len(encoded), 32768):
            chunk = encoded[offset : offset + 32768]
            transport.run(
                "printf '%s' " + shlex.quote(chunk) + " | base64 -d >> " + shlex.quote(temporary)
            )
        transport.run(
            "set -eu; test \"$(sha256sum "
            + shlex.quote(temporary)
            + " | cut -d' ' -f1)\" = "
            + shlex.quote(_sha(data))
            + "; mv "
            + shlex.quote(temporary)
            + " "
            + shlex.quote(path)
        )
    except BaseException:
        try:
            transport.run("rm -f -- " + shlex.quote(temporary))
        except BaseException:
            pass
        raise


def _restart_home() -> str:
    return """app_launcher -k com.samsung.tv.home.media -u 5001 >/dev/null 2>&1 || true
app_launcher -k com.samsung.tv.csfs -u 5001 >/dev/null 2>&1 || true
sleep 2
app_launcher -s com.samsung.tv.csfs -u 5001 entry_point cold_booting ICULoadDisable ICULoadDisable __K_BG_LAUNCH enable __K_EX_FORCE_BOOST enable
sleep 3
app_launcher -s com.samsung.tv.home.media -u 5001
"""


def home_apply_script() -> str:
    return f"""#!/bin/sh
set -eu
p={PERSISTENT}
r={RUNTIME}
test \"$(sha256sum $p/CompHome.dll | cut -d' ' -f1)\" = {PATCHED_HASHES['CompHome.dll']}
test \"$(sha256sum $p/CompTerra.dll | cut -d' ' -f1)\" = {PATCHED_HASHES['CompTerra.dll']}
test \"$(sha256sum $p/banner.png | cut -d' ' -f1)\" = {PATCHER_HASHES['banner.png']}
mkdir -p "$r"
cp "$p/banner.png" "$r/banner.png"
chmod 644 "$r/banner.png"
chsmack -a _ "$r" "$r/banner.png"
for pair in "$p/CompHome.dll:{HOME_DLL}" "$p/CompTerra.dll:{TERRA_DLL}"; do
  source=${{pair%%:*}}
  target=${{pair#*:}}
  if ! awk -v p="$target" '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then
    mount --bind "$source" "$target"
    mount -o remount,bind,ro "$target"
  fi
done
{_restart_home()}printf 'home overlay active\\n'
"""


def home_rollback_script() -> str:
    return f"""#!/bin/sh
set -eu
backup={PERSISTENT}/CompTerra.ni.dll.stock
for row in \"{HOME_DLL}:{PATCHED_HASHES['CompHome.dll']}:{STOCK_HASHES['CompHome.dll']}\" \"{TERRA_DLL}:{PATCHED_HASHES['CompTerra.dll']}:{STOCK_HASHES['CompTerra.dll']}\"; do
  target=${{row%%:*}}; rest=${{row#*:}}; patched=${{rest%%:*}}; stock=${{rest#*:}}
  if awk -v p="$target" '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then
    test \"$(sha256sum "$target" | cut -d' ' -f1)\" = "$patched"
    awk -v p="$target" '$2==p && $4 ~ /(^|,)ro(,|$)/{{f=1}}END{{exit !f}}' /proc/mounts
  else
    test \"$(sha256sum "$target" | cut -d' ' -f1)\" = "$stock"
  fi
done
if test -e "$backup"; then
  test ! -e {TERRA_NATIVE}
  test \"$(sha256sum "$backup" | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
else
  test \"$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
fi
for target in {shlex.quote(TERRA_DLL)} {shlex.quote(HOME_DLL)}; do
  if awk -v p="$target" '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then umount "$target"; fi
done
if test -e "$backup"; then mv "$backup" {TERRA_NATIVE}; fi
{_restart_home()}printf 'home overlay rolled back\\n'
"""


def _prepared_home_paths(state_directory: Path) -> tuple[Path, Path]:
    return state_directory / "home" / "source", state_directory / "home" / "patched"


def prepare_home(transport: TlsRootTransport, state_directory: Path, dotnet: str = "dotnet") -> None:
    """Fetch and patch a recognized Home profile without changing TV state."""
    executable = preflight_host(dotnet)

    source, patched = _prepared_home_paths(state_directory)
    source.mkdir(parents=True, exist_ok=True, mode=0o700)
    source.chmod(0o700)
    if patched.exists():
        raise HomeError(f"refusing to replace existing patch output: {patched}")
    files = {"CompHome.dll": HOME_DLL, "CompTerra.dll": TERRA_DLL, **REFERENCE_PATHS}
    for name, remote in files.items():
        data = read_remote_file(transport, remote)
        if name in STOCK_HASHES and _sha(data) != STOCK_HASHES[name]:
            raise HomeError(f"stock Home assembly hash mismatch: {name}")
        target = source / name
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)

    try:
        subprocess.run(
            [executable, str(PATCHER / "Patcher.dll"), str(source), str(patched)],
            cwd=PATCHER,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        raise HomeError("the exact Home patcher failed") from exc
    for name, expected in PATCHED_HASHES.items():
        if _sha((patched / name).read_bytes()) != expected:
            raise HomeError(f"patched Home assembly hash mismatch: {name}")

    target_check = f"""set -eu
test ! -e {shlex.quote(PERSISTENT)}
for target in {shlex.quote(HOME_DLL)} {shlex.quote(TERRA_DLL)}; do
  ! awk -v p="$target" '$2==p{{found=1}} END{{exit found ? 0 : 1}}' /proc/mounts
done
test "$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)" = {STOCK_HASHES['CompTerra.ni.dll']}
printf 'Home target preflight verified\n'
"""
    if "Home target preflight verified" not in transport.run(target_check):
        raise HomeError("Home target preflight returned an unexpected result")


def install_prepared_home(transport: TlsRootTransport, state_directory: Path) -> None:
    """Commit a previously validated Home profile as reversible overlays."""
    source, patched = _prepared_home_paths(state_directory)
    for name in ("CompHome.dll", "CompTerra.dll"):
        if not (source / name).is_file() or _sha((source / name).read_bytes()) != STOCK_HASHES[name]:
            raise HomeError(f"prepared stock Home assembly hash mismatch: {name}")
        if not (patched / name).is_file() or _sha((patched / name).read_bytes()) != PATCHED_HASHES[name]:
            raise HomeError(f"prepared patched Home assembly hash mismatch: {name}")

    stage = f"/opt/frame-debloat-home-stage-{secrets.token_hex(6)}"
    _home_stage_journal(state_directory, stage, False)
    transport.run(f"set -eu; test ! -e {shlex.quote(PERSISTENT)}; mkdir -m 700 {shlex.quote(stage)}")
    payloads = {
        "CompHome.dll": (patched / "CompHome.dll").read_bytes(),
        "CompTerra.dll": (patched / "CompTerra.dll").read_bytes(),
        "banner.png": (PATCHER / "banner.png").read_bytes(),
        "home-apply.sh": home_apply_script().encode("utf-8"),
        "home-rollback.sh": home_rollback_script().encode("utf-8"),
    }
    try:
        for name, data in payloads.items():
            write_remote_file(transport, f"{stage}/{name}", data)
        checks = "\n".join(
            f"test \"$(sha256sum {shlex.quote(stage + '/' + name)} | cut -d' ' -f1)\" = {shlex.quote(_sha(data))}"
            for name, data in payloads.items()
        )
        action = f"""set -eu
{checks}
test \"$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
installed=0
native_moved=0
cleanup() {{
  rc=$?
  trap - EXIT
  if test "$rc" -ne 0; then
    for target in {shlex.quote(TERRA_DLL)} {shlex.quote(HOME_DLL)}; do
      if awk -v p="$target" '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then umount "$target" || true; fi
    done
    if test "$native_moved" = 1 && test -e {PERSISTENT}/CompTerra.ni.dll.stock && test ! -e {TERRA_NATIVE}; then
      mv {PERSISTENT}/CompTerra.ni.dll.stock {TERRA_NATIVE} || true
    fi
    rm -rf -- {RUNTIME}
    if test "$installed" = 1; then rm -rf -- {PERSISTENT}; fi
{_restart_home()}  fi
  exit "$rc"
}}
trap cleanup EXIT
mv {shlex.quote(stage)} {shlex.quote(PERSISTENT)}
installed=1
chmod 700 {PERSISTENT}/home-apply.sh {PERSISTENT}/home-rollback.sh
chmod 644 {PERSISTENT}/CompHome.dll {PERSISTENT}/CompTerra.dll {PERSISTENT}/banner.png
chsmack -a _ {PERSISTENT} {PERSISTENT}/CompHome.dll {PERSISTENT}/CompTerra.dll {PERSISTENT}/banner.png
mv {TERRA_NATIVE} {PERSISTENT}/CompTerra.ni.dll.stock
native_moved=1
{PERSISTENT}/home-apply.sh
test \"$(sha256sum {HOME_DLL} | cut -d' ' -f1)\" = {PATCHED_HASHES['CompHome.dll']}
test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {PATCHED_HASHES['CompTerra.dll']}
test ! -e {TERRA_NATIVE}
trap - EXIT
printf 'Home overlay postconditions verified\\n'
"""
        output = transport.run(action)
        if "Home overlay postconditions verified" not in output:
            raise HomeError("Home overlay returned an unexpected result")
        _home_stage_journal(state_directory, stage, True)
    except BaseException:
        try:
            transport.run(f"test -e {shlex.quote(PERSISTENT)} || rm -rf -- {shlex.quote(stage)}")
        except BaseException:
            pass
        raise


def install_home(transport: TlsRootTransport, state_directory: Path, dotnet: str = "dotnet") -> None:
    """Prepare and commit Home; retained as a compatibility wrapper."""
    prepare_home(transport, state_directory, dotnet)
    install_prepared_home(transport, state_directory)


def inspect_home(transport: TlsRootTransport) -> str:
    expected_rollback = _sha(home_rollback_script().encode("utf-8"))
    command = f"""set -eu
if test ! -e {PERSISTENT}; then
  for target in {shlex.quote(HOME_DLL)} {shlex.quote(TERRA_DLL)}; do
    ! awk -v p="$target" '$2==p{{found=1}} END{{exit found ? 0 : 1}}' /proc/mounts
  done
  test ! -e {RUNTIME}
  test \"$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
  test \"$(sha256sum {HOME_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompHome.dll']}
  test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.dll']}
  printf 'HOME_STATE=absent\\n'
  exit 0
fi
test \"$(sha256sum {PERSISTENT}/home-rollback.sh | cut -d' ' -f1)\" = {expected_rollback}
test \"$(sha256sum {PERSISTENT}/CompHome.dll | cut -d' ' -f1)\" = {PATCHED_HASHES['CompHome.dll']}
test \"$(sha256sum {PERSISTENT}/CompTerra.dll | cut -d' ' -f1)\" = {PATCHED_HASHES['CompTerra.dll']}
test \"$(sha256sum {PERSISTENT}/banner.png | cut -d' ' -f1)\" = {PATCHER_HASHES['banner.png']}
for row in \"{HOME_DLL}:{PATCHED_HASHES['CompHome.dll']}:{STOCK_HASHES['CompHome.dll']}\" \"{TERRA_DLL}:{PATCHED_HASHES['CompTerra.dll']}:{STOCK_HASHES['CompTerra.dll']}\"; do
  target=${{row%%:*}}; rest=${{row#*:}}; patched=${{rest%%:*}}; stock=${{rest#*:}}
  if awk -v p="$target" '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then
    test \"$(sha256sum "$target" | cut -d' ' -f1)\" = "$patched"
    awk -v p="$target" '$2==p && $4 ~ /(^|,)ro(,|$)/{{f=1}}END{{exit !f}}' /proc/mounts
  else
    test \"$(sha256sum "$target" | cut -d' ' -f1)\" = "$stock"
  fi
done
backup={PERSISTENT}/CompTerra.ni.dll.stock
if test -e "$backup"; then
  test ! -e {TERRA_NATIVE}
  test \"$(sha256sum "$backup" | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
else
  test \"$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
fi
printf 'HOME_STATE=managed\\n'
"""
    output = transport.run(command)
    if "HOME_STATE=managed" in output:
        return "managed"
    if "HOME_STATE=absent" in output:
        return "absent"
    raise HomeError("Home state inspection returned an unexpected result")


def rollback_home(transport: TlsRootTransport) -> None:
    state = inspect_home(transport)
    if state == "absent":
        return
    expected = _sha(home_rollback_script().encode("utf-8"))
    command = f"""set -eu
test \"$(sha256sum {PERSISTENT}/home-rollback.sh | cut -d' ' -f1)\" = {expected}
{PERSISTENT}/home-rollback.sh
test \"$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
test \"$(sha256sum {HOME_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompHome.dll']}
test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.dll']}
rm -rf -- {PERSISTENT} {RUNTIME}
printf 'Home overlay rolled back\\n'
"""
    output = transport.run(command)
    if "Home overlay rolled back" not in output:
        raise HomeError("Home rollback returned an unexpected result")
