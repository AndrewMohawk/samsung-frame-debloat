"""Patch the owner's exact Home assemblies and install reversible overlays."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import secrets
import shlex
import shutil
import subprocess
import tarfile
from pathlib import Path

from .transport import TlsRootTransport


PATCHER = Path(__file__).resolve().parent / "home_patcher"
THEME_ARCHIVE = Path(__file__).resolve().parent / "home_themes.tar.gz"
PERSISTENT = "/opt/frame-managed-home-2025"
RUNTIME = "/run/frame-owner-home-2025"
HOME_DLL = "/opt/usr/apps/com.samsung.tv.coba.newhome/shared/res/CompHome.dll"
LEGACY_HOME_DLL = "/usr/apps/com.samsung.tv.coba.newhome/shared/res/CompHome.dll"
TERRA_DLL = "/opt/usr/apps/com.samsung.tv.ContentsBrowser/shared/res/CompTerra.dll"
TERRA_NATIVE = "/opt/usr/apps/com.samsung.tv.ContentsBrowser/shared/res/CompTerra.ni.dll"
STOCK_HASHES = {
    "CompHome.dll": "ec4541301a818efd308461c900efde0524f2243226c2db951b1f63674fcff35f",
    "CompTerra.dll": "b05655edcc7de8557e306cb980d4098ae2a1f79db69b0b215b2dfafc7b7fe9f1",
    "CompTerra.ni.dll": "9f53a6e099af96b7f69413fd7e2413c70bb9eaaef5222a4c035f68187d8987ec",
}
THEME_PATCHED_HASHES = {
    "gallery": {
        "CompHome.dll": "b7f37e47da6058fbc80ad763de99518db7bda0a27814043a9f92fce11dbd073d",
        "CompTerra.dll": "ae9d9b5c3e7d0da0a933a9764aead1f80ba0e37a982752493cf3dc11b2ce9bc4",
    },
    "cinema": {
        "CompHome.dll": "848c56476023dd1c586b74280e2c0b5ee2deae65f0e3f692c43fbbfc5f2f45df",
        "CompTerra.dll": "ea0fcd7679275bb329e1163d3143140f3230fc565f88b1e0c39652a342ea69eb",
    },
}
LEGACY_PATCHED_HASHES = {
    "CompHome.dll": "113515e6cb671a3421abe07d00ea0ac4ab03ea8be493db04f634756ea6076ce6",
    "CompTerra.dll": "ae9d9b5c3e7d0da0a933a9764aead1f80ba0e37a982752493cf3dc11b2ce9bc4",
}
LEGACY_ROLLBACK_SHA256 = "8887ef63866631eec82aabd654fe20110eb3091fe24a6ebf0cb29ca1029782e2"
PATCHER_HASHES = {
    "Mono.Cecil.Mdb.dll": "28cb367972bdc1cd43e4006306af2fd96d37f4ed4b239ee90e1dc7237a93af7f",
    "Mono.Cecil.Pdb.dll": "a332332633fbcb20e8d50e49b4db7bd1557721417122cf0c5f4c42f2332391d0",
    "Mono.Cecil.Rocks.dll": "bf992f3dce364ebcc3200fa7832ef07e20b4e2dbc3a8a6213ce44e3d239db984",
    "Mono.Cecil.dll": "831dca77470d85cb6ffbea3072daa7a3df5b7c9fcfd9c3f43674a9be99d4bfcf",
    "OwnerBanner.dll": "647f1b87040252c2173ba6b298115c1ef886139d0f801cfcccff0325566ffc45",
    "Patcher.deps.json": "80b2607b5589dd1db84bce20f810581da2a957065e370573b857a5fb29a58a1d",
    "Patcher.dll": "2462cde916347c6cb723fe1a5cc37151eddf43da14ad3b58fb737b0444f5e515",
    "Patcher.runtimeconfig.json": "97c9700542b659150b230c3578b29530fd76ab01ec66a92cd16945e0245713df",
    "banner.png": "b76aa0941ca6f3ef2d62607331edb44d02c68f3999e8fec13104b8b09c3e20f8",
}
THEMES = ("gallery", "cinema")
THEME_STORE_IDS = (
    "3202301029760",
    "3201910019365",
    "3201907018807",
    "3201901017640",
    "3201601007625",
)
LIVE_TV_THEME_ASSET = "livetv/i_icon_device_m_tv.svg"
LIVE_TV_ICON = "/usr/apps/com.samsung.tv.theme-resource/shared/res/VD_ICONS/i_icon_device_m_tv.svg"
LIVE_TV_STOCK_HASH = "5faec37f2df3c0d42be213d8004066036b6d8cb4d5b807a44f0f5b8b1a71b387"
THEME_ARCHIVE_SHA256 = "d911df337cf8330d3586da30f010955ec74491167d040674303e208ee39c9bbc"
ICON_BASE = "/opt/share/webappservice/apps_icon/all"
STOCK_ICON_HASHES = {
    "3202301029760/152x152.png": "1adfd7059da88061465b81988ec802f633a584c70ce56b9a8c390bf5e42e7e3c",
    "3202301029760/104x104.png": "b50448c22bcbbb1be229d46ba00f99999a6b2c84b4652b11d5d4cb33d44e5b29",
    "3201910019365/152x152.png": "9b1653a6071f3cab4ce727f0ad0c51d85f5b5e7b11d025caa17c030747b8f1cd",
    "3201910019365/104x104.png": "48b0791f64ad93349bab7c50cd6df789c921fd648173bd0ae2b4c2e3b06eead6",
    "3201907018807/152x152.png": "8a1761dbf07c95c7a58b64632263e365a07d41f16a9b30ddc885cba018432ea6",
    "3201907018807/104x104.png": "f542abdadfc5892911ac44050b96b51aa83c61c7d4bd5e68313f5843729fca3b",
    "3201901017640/152x152.png": "445b6a889bb872001bc7d17b1ee598db2eca9dad7af0321fd0c3399419d17da9",
    "3201901017640/104x104.png": "a8bdb7b9c5357873f18756ff716ea60e4283b497d53a349f6ccf5a1c3726a7e5",
    "3201601007625/152x152.png": "a4bea374b3e2ded04546f9cfbf920ef22ff7d658060ed0278a37ee60c8c3870f",
    "3201601007625/104x104.png": "b79874e71360c1a44e799722abe071970f52183c6bc7fa525f30a09f659365ca",
}
REFERENCE_PATHS = {
    "Tizen.TV.Service.CoBA.Common.dll": "/usr/share/dotnet.tizen/tvappapi/Tizen.TV.Service.CoBA.Common.dll",
    "Tizen.TV.Service.CoBA.Core.dll": "/usr/share/dotnet.tizen/tvappapi/Tizen.TV.Service.CoBA.Core.dll",
}


class HomeError(RuntimeError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def theme_assets() -> dict[str, bytes]:
    """Return the exact icon theme archive after validating its complete shape."""
    raw = THEME_ARCHIVE.read_bytes()
    if _sha(raw) != THEME_ARCHIVE_SHA256:
        raise HomeError("Home theme archive hash mismatch")
    expected = {
        f"{theme}/{store_id}/{size}.png"
        for theme in THEMES
        for store_id in THEME_STORE_IDS
        for size in ("152x152", "104x104")
    }
    expected.update(f"{theme}/{LIVE_TV_THEME_ASSET}" for theme in THEMES)
    result: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        for member in archive.getmembers():
            if not member.isfile() or member.name not in expected or member.name in result:
                raise HomeError("Home theme archive contains an unexpected entry")
            extracted = archive.extractfile(member)
            if extracted is None:
                raise HomeError("Home theme archive entry could not be read")
            data = extracted.read()
            if member.name.endswith(".png"):
                size = int(member.name.rsplit("/", 1)[1].split("x", 1)[0])
                if (
                    len(data) < 24
                    or data[:8] != b"\x89PNG\r\n\x1a\n"
                    or int.from_bytes(data[16:20], "big") != size
                    or int.from_bytes(data[20:24], "big") != size
                ):
                    raise HomeError(f"Home theme icon has invalid PNG dimensions: {member.name}")
            elif (
                len(data) > 4096
                or not data.startswith(b'<svg width="64" height="64" viewBox="0 0 64 64"')
                or not data.rstrip().endswith(b"</svg>")
            ):
                raise HomeError(f"Home theme Live TV icon is invalid: {member.name}")
            result[member.name] = data
    if set(result) != expected:
        raise HomeError("Home theme archive is incomplete")
    return result


def _theme_overlays():
    for relative, stock_hash in STOCK_ICON_HASHES.items():
        yield relative, f"{ICON_BASE}/{relative}", stock_hash
    yield LIVE_TV_THEME_ASSET, LIVE_TV_ICON, LIVE_TV_STOCK_HASH


def _theme_hash_checks(prefix: str, theme: str) -> str:
    assets = theme_assets()
    lines = []
    for name, data in sorted(assets.items()):
        if not name.startswith(theme + "/"):
            continue
        raw = prefix + "/themes/" + name
        target = f'"{raw}"' if prefix.startswith("$") else shlex.quote(raw)
        lines.append(
            f'test "$(sha256sum {target} | cut -d\' \' -f1)" = {_sha(data)}'
        )
    return "\n".join(lines)


def _assembly_hash_checks(prefix: str, theme: str) -> str:
    return "\n".join(
        f'test "$(sha256sum {prefix}/assemblies/{theme}/{name} | cut -d\' \' -f1)" = {expected}'
        for name, expected in THEME_PATCHED_HASHES[theme].items()
    )


def _assembly_overlay_lines() -> str:
    targets = {"CompHome.dll": HOME_DLL, "CompTerra.dll": TERRA_DLL}
    lines = []
    for name, target in targets.items():
        lines.extend(
            [
                'case "$theme" in',
                f"  gallery) expected={THEME_PATCHED_HASHES['gallery'][name]} ;;",
                f"  cinema) expected={THEME_PATCHED_HASHES['cinema'][name]} ;;",
                "esac",
                f'source="$p/assemblies/$theme/{name}"',
                f'target={shlex.quote(target)}',
                'if awk -v p="$target" \'$2==p {f=1} END {exit !f}\' /proc/mounts; then',
                '  test "$(sha256sum "$target" | cut -d\' \' -f1)" = "$expected"',
                '  awk -v p="$target" \'$2==p && $4 ~ /(^|,)ro(,|$)/ {f=1} END {exit !f}\' /proc/mounts',
                '  same_inode "$source" "$target"',
                "else",
                f'  test "$(sha256sum "$target" | cut -d\' \' -f1)" = {STOCK_HASHES[name]}',
                '  mount --bind "$source" "$target"',
                '  mount -o remount,bind,ro,nosuid,nodev "$target"',
                '  test "$(sha256sum "$target" | cut -d\' \' -f1)" = "$expected"',
                '  same_inode "$source" "$target"',
                "fi",
            ]
        )
    return "\n".join(lines)


def _assembly_unmount_lines() -> str:
    return "\n".join(
        f'target={shlex.quote(target)}; if awk -v p="$target" \'$2==p {{f=1}} END {{exit !f}}\' /proc/mounts; then umount "$target"; fi'
        for target in (TERRA_DLL, HOME_DLL)
    )


def _icon_overlay_lines() -> str:
    assets = theme_assets()
    lines = ["same_inode() { test \"$(stat -c '%d:%i' \"$1\")\" = \"$(stat -c '%d:%i' \"$2\")\"; }"]
    for relative, target, stock_hash in _theme_overlays():
        gallery_hash = _sha(assets[f"gallery/{relative}"])
        cinema_hash = _sha(assets[f"cinema/{relative}"])
        lines.extend(
            [
                'case "$theme" in',
                f"  gallery) expected={gallery_hash} ;;",
                f"  cinema) expected={cinema_hash} ;;",
                "esac",
                f'source="$r/theme/$theme/{relative}"',
                f'target={shlex.quote(target)}',
                'if awk -v p="$target" \'$2==p {f=1} END {exit !f}\' /proc/mounts; then',
                '  test "$(sha256sum "$target" | cut -d\' \' -f1)" = "$expected"',
                '  same_inode "$source" "$target"',
                "else",
                f'  test "$(sha256sum "$target" | cut -d\' \' -f1)" = {stock_hash}',
                '  mount --bind "$source" "$target"',
                '  mount -o remount,bind,ro,nosuid,nodev "$target"',
                '  test "$(sha256sum "$target" | cut -d\' \' -f1)" = "$expected"',
                "fi",
            ]
        )
    return "\n".join(lines)


def _icon_unmount_lines() -> str:
    lines = []
    for relative, target, _ in _theme_overlays():
        lines.append(
            f"target={shlex.quote(target)}; "
            "if awk -v p=\"$target\" '$2==p {f=1} END {exit !f}' /proc/mounts; then umount \"$target\"; fi"
        )
    return "\n".join(lines)


def _icon_inspect_lines() -> str:
    assets = theme_assets()
    lines = []
    for relative, target, stock_hash in _theme_overlays():
        gallery_hash = _sha(assets[f"gallery/{relative}"])
        cinema_hash = _sha(assets[f"cinema/{relative}"])
        lines.extend(
            [
                'case "$theme" in',
                f"  gallery) expected={gallery_hash} ;;",
                f"  cinema) expected={cinema_hash} ;;",
                "esac",
                f'target={shlex.quote(target)}',
                'if awk -v p="$target" \'$2==p {f=1} END {exit !f}\' /proc/mounts; then',
                '  test "$(sha256sum "$target" | cut -d\' \' -f1)" = "$expected"',
                "else",
                f'  test "$(sha256sum "$target" | cut -d\' \' -f1)" = {stock_hash}',
                "fi",
            ]
        )
    return "\n".join(lines)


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
    theme_cases = "\n".join(
        f"  {theme})\n{_theme_hash_checks('$p', theme)}\n{_assembly_hash_checks('$p', theme)}\n    ;;"
        for theme in THEMES
    )
    icon_overlays = _icon_overlay_lines()
    assembly_overlays = _assembly_overlay_lines()
    return f"""#!/bin/sh
set -eu
p={PERSISTENT}
r={RUNTIME}
test \"$(sha256sum $p/banner.png | cut -d' ' -f1)\" = {PATCHER_HASHES['banner.png']}
theme=$(cat "$p/theme")
case "$theme" in
{theme_cases}
  *) exit 78 ;;
esac
mkdir -p "$r"
cp "$p/banner.png" "$r/banner.png"
chmod 644 "$r/banner.png"
chsmack -a _ "$r" "$r/banner.png"
if test -e "$r/theme"; then
  test "$(readlink "$r/theme/current")" = "$theme"
else
  mkdir -p "$r/theme"
  cp -R "$p/themes/$theme" "$r/theme/$theme"
  ln -s "$theme" "$r/theme/current"
  chmod 755 "$r/theme" "$r/theme/$theme"
  chsmack -a User::Home "$r/theme" "$r/theme/$theme" "$r/theme/current"
  for store in "$r/theme/$theme"/*; do
    chmod 755 "$store"
    chsmack -a User::Home "$store"
    for icon in "$store"/*; do chmod 644 "$icon"; chsmack -a User::Home "$icon"; done
  done
fi
{icon_overlays}
{assembly_overlays}
{_restart_home()}printf 'home overlay active\\n'
"""


def home_rollback_script() -> str:
    icon_unmounts = _icon_unmount_lines()
    assembly_unmounts = _assembly_unmount_lines()
    theme_cases = "\n".join(
        f"  {theme}) home_hash={hashes['CompHome.dll']}; terra_hash={hashes['CompTerra.dll']} ;;"
        for theme, hashes in THEME_PATCHED_HASHES.items()
    )
    return f"""#!/bin/sh
set -eu
backup={PERSISTENT}/CompTerra.ni.dll.stock
theme=$(cat {PERSISTENT}/theme)
case "$theme" in
{theme_cases}
  *) exit 78 ;;
esac
for row in \"{HOME_DLL}:$home_hash:{STOCK_HASHES['CompHome.dll']}\" \"{TERRA_DLL}:$terra_hash:{STOCK_HASHES['CompTerra.dll']}\"; do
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
{icon_unmounts}
{assembly_unmounts}
if test -e "$backup"; then mv "$backup" {TERRA_NATIVE}; fi
{_restart_home()}printf 'home overlay rolled back\\n'
"""


def legacy_home_rollback_script() -> str:
    """Return a guarded rollback for the previous managed directory format."""
    icon_unmounts = _icon_unmount_lines()
    return f"""#!/bin/sh
set -eu
backup={PERSISTENT}/CompTerra.ni.dll.stock
test \"$(sha256sum {PERSISTENT}/CompHome.dll | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompHome.dll']}
test \"$(sha256sum {PERSISTENT}/CompTerra.dll | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompTerra.dll']}
mounted=
for candidate in {shlex.quote(HOME_DLL)} {shlex.quote(LEGACY_HOME_DLL)}; do
  if awk -v p=\"$candidate\" '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then
    test -z \"$mounted\"
    mounted=$candidate
  fi
done
if test -n \"$mounted\"; then
  test \"$(sha256sum \"$mounted\" | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompHome.dll']}
  awk -v p=\"$mounted\" '$2==p && $4 ~ /(^|,)ro(,|$)/{{f=1}}END{{exit !f}}' /proc/mounts
else
  test \"$(sha256sum {HOME_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompHome.dll']}
fi
if awk -v p={shlex.quote(TERRA_DLL)} '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then
  test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompTerra.dll']}
  awk -v p={shlex.quote(TERRA_DLL)} '$2==p && $4 ~ /(^|,)ro(,|$)/{{f=1}}END{{exit !f}}' /proc/mounts
else
  test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.dll']}
fi
if test -e \"$backup\"; then
  test ! -e {TERRA_NATIVE}
  test \"$(sha256sum \"$backup\" | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
else
  test \"$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
fi
{icon_unmounts}
if awk -v p={shlex.quote(TERRA_DLL)} '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then umount {shlex.quote(TERRA_DLL)}; fi
if test -n \"$mounted\"; then umount \"$mounted\"; fi
if test -e \"$backup\"; then mv \"$backup\" {TERRA_NATIVE}; fi
{_restart_home()}printf 'legacy home overlay rolled back\\n'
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
        patcher_environment = os.environ.copy()
        patcher_environment["DOTNET_ROLL_FORWARD"] = "Major"
        for theme in THEMES:
            subprocess.run(
                [executable, str(PATCHER / "Patcher.dll"), str(source), str(patched / theme), theme],
                cwd=PATCHER,
                env=patcher_environment,
                check=True,
            )
    except subprocess.CalledProcessError as exc:
        raise HomeError("the exact Home patcher failed") from exc
    for theme, hashes in THEME_PATCHED_HASHES.items():
        for name, expected in hashes.items():
            if _sha((patched / theme / name).read_bytes()) != expected:
                raise HomeError(f"patched {theme} Home assembly hash mismatch: {name}")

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
        for theme in THEMES:
            if not (patched / theme / name).is_file() or _sha((patched / theme / name).read_bytes()) != THEME_PATCHED_HASHES[theme][name]:
                raise HomeError(f"prepared {theme} Home assembly hash mismatch: {name}")

    stage = f"/opt/frame-debloat-home-stage-{secrets.token_hex(6)}"
    _home_stage_journal(state_directory, stage, False)
    transport.run(f"set -eu; test ! -e {shlex.quote(PERSISTENT)}; mkdir -m 700 {shlex.quote(stage)}")
    payloads = {
        "banner.png": (PATCHER / "banner.png").read_bytes(),
        "theme": b"gallery\n",
        "home-apply.sh": home_apply_script().encode("utf-8"),
        "home-rollback.sh": home_rollback_script().encode("utf-8"),
    }
    payloads.update(
        {
            f"assemblies/{theme}/{name}": (patched / theme / name).read_bytes()
            for theme in THEMES
            for name in ("CompHome.dll", "CompTerra.dll")
        }
    )
    payloads.update({f"themes/{name}": data for name, data in theme_assets().items()})
    try:
        for name, data in payloads.items():
            parent = (stage + "/" + name).rsplit("/", 1)[0]
            transport.run(f"mkdir -p {shlex.quote(parent)}")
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
    set +e
{_icon_unmount_lines()}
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
chmod 644 {PERSISTENT}/banner.png {PERSISTENT}/theme {PERSISTENT}/assemblies/*/*.dll
chsmack -a _ {PERSISTENT} {PERSISTENT}/banner.png {PERSISTENT}/theme {PERSISTENT}/assemblies {PERSISTENT}/assemblies/* {PERSISTENT}/assemblies/*/*.dll
chsmack -a User::Home {PERSISTENT}/themes
for theme_dir in {PERSISTENT}/themes/*; do
  chmod 755 "$theme_dir"; chsmack -a User::Home "$theme_dir"
  for store in "$theme_dir"/*; do
    chmod 755 "$store"; chsmack -a User::Home "$store"
    for icon in "$store"/*.png; do chmod 644 "$icon"; chsmack -a User::Home "$icon"; done
  done
done
mv {TERRA_NATIVE} {PERSISTENT}/CompTerra.ni.dll.stock
native_moved=1
/bin/cat {PERSISTENT}/home-apply.sh | /bin/sh
test \"$(sha256sum {HOME_DLL} | cut -d' ' -f1)\" = {THEME_PATCHED_HASHES['gallery']['CompHome.dll']}
test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {THEME_PATCHED_HASHES['gallery']['CompTerra.dll']}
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
    theme_cases = "\n".join(
        f"  {theme})\n{_theme_hash_checks(PERSISTENT, theme)}\n{_assembly_hash_checks(PERSISTENT, theme)}\n"
        f"    home_hash={THEME_PATCHED_HASHES[theme]['CompHome.dll']}; terra_hash={THEME_PATCHED_HASHES[theme]['CompTerra.dll']}\n    ;;"
        for theme in THEMES
    )
    legacy_theme_cases = "\n".join(
        f"  {theme})\n{_theme_hash_checks(PERSISTENT, theme)}\n    ;;"
        for theme in THEMES
    )
    icon_inspection = _icon_inspect_lines()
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
if test ! -d {PERSISTENT}/assemblies; then
  test \"$(sha256sum {PERSISTENT}/home-rollback.sh | cut -d' ' -f1)\" = {LEGACY_ROLLBACK_SHA256}
  test \"$(sha256sum {PERSISTENT}/CompHome.dll | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompHome.dll']}
  test \"$(sha256sum {PERSISTENT}/CompTerra.dll | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompTerra.dll']}
  test \"$(sha256sum {PERSISTENT}/banner.png | cut -d' ' -f1)\" = {PATCHER_HASHES['banner.png']}
  theme=$(cat {PERSISTENT}/theme)
  case \"$theme\" in
{legacy_theme_cases}
    *) exit 78 ;;
  esac
{icon_inspection}
  mounted=
  for candidate in {shlex.quote(HOME_DLL)} {shlex.quote(LEGACY_HOME_DLL)}; do
    if awk -v p=\"$candidate\" '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then
      test -z \"$mounted\"
      mounted=$candidate
    fi
  done
  if test -n \"$mounted\"; then
    test \"$(sha256sum \"$mounted\" | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompHome.dll']}
    awk -v p=\"$mounted\" '$2==p && $4 ~ /(^|,)ro(,|$)/{{f=1}}END{{exit !f}}' /proc/mounts
  else
    test \"$(sha256sum {HOME_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompHome.dll']}
  fi
  if awk -v p={shlex.quote(TERRA_DLL)} '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then
    test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompTerra.dll']}
    awk -v p={shlex.quote(TERRA_DLL)} '$2==p && $4 ~ /(^|,)ro(,|$)/{{f=1}}END{{exit !f}}' /proc/mounts
  else
    test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.dll']}
  fi
  backup={PERSISTENT}/CompTerra.ni.dll.stock
  if test -e \"$backup\"; then
    test ! -e {TERRA_NATIVE}
    test \"$(sha256sum \"$backup\" | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
  else
    test \"$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
  fi
  printf 'HOME_STATE=legacy\\n'
  exit 0
fi
test \"$(sha256sum {PERSISTENT}/home-rollback.sh | cut -d' ' -f1)\" = {expected_rollback}
test \"$(sha256sum {PERSISTENT}/banner.png | cut -d' ' -f1)\" = {PATCHER_HASHES['banner.png']}
theme=$(cat {PERSISTENT}/theme)
case "$theme" in
{theme_cases}
  *) exit 78 ;;
esac
{icon_inspection}
for row in \"{HOME_DLL}:$home_hash:{STOCK_HASHES['CompHome.dll']}:{PERSISTENT}/assemblies/$theme/CompHome.dll\" \"{TERRA_DLL}:$terra_hash:{STOCK_HASHES['CompTerra.dll']}:{PERSISTENT}/assemblies/$theme/CompTerra.dll\"; do
  target=${{row%%:*}}; rest=${{row#*:}}; patched=${{rest%%:*}}; stock=${{rest#*:}}
  stock=${{stock%%:*}}; source=${{row##*:}}
  if awk -v p="$target" '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then
    test \"$(sha256sum "$target" | cut -d' ' -f1)\" = "$patched"
    awk -v p="$target" '$2==p && $4 ~ /(^|,)ro(,|$)/{{f=1}}END{{exit !f}}' /proc/mounts
    test "$(stat -c '%d:%i' "$source")" = "$(stat -c '%d:%i' "$target")"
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
    if "HOME_STATE=legacy" in output:
        return "legacy"
    raise HomeError("Home state inspection returned an unexpected result")


def get_home_theme(transport: TlsRootTransport) -> str:
    state = inspect_home(transport)
    if state == "legacy":
        raise HomeError("legacy Home overlay must be rolled back and reinstalled before theme switching")
    if state != "managed":
        raise HomeError("Home themes require an installed managed Home overlay")
    output = transport.run(
        f"set -eu; theme=$(cat {PERSISTENT}/theme); "
        f"case \"$theme\" in {'|'.join(THEMES)}) printf '%s\\n' \"$theme\";; *) exit 78;; esac"
    ).strip()
    if output not in THEMES:
        raise HomeError("Home theme query returned an unexpected result")
    return output


def set_home_theme(transport: TlsRootTransport, theme: str) -> None:
    if theme not in THEMES:
        raise HomeError(f"unknown Home theme: {theme}")
    state = inspect_home(transport)
    if state == "legacy":
        raise HomeError("legacy Home overlay must be rolled back and reinstalled before theme switching")
    if state != "managed":
        raise HomeError("Home themes require an installed managed Home overlay")
    checks = _theme_hash_checks(PERSISTENT, theme)
    assembly_checks = _assembly_hash_checks(PERSISTENT, theme)
    icon_unmounts = _icon_unmount_lines()
    assembly_unmounts = _assembly_unmount_lines()
    expected_home = THEME_PATCHED_HASHES[theme]["CompHome.dll"]
    expected_terra = THEME_PATCHED_HASHES[theme]["CompTerra.dll"]
    command = f"""set -eu
p={PERSISTENT}
r={RUNTIME}
{checks}
{assembly_checks}
previous=$(cat "$p/theme")
case "$previous" in {'|'.join(THEMES)}) ;; *) exit 78 ;; esac
restore() {{
  rc=$?
  trap - EXIT
  if test "$rc" -ne 0; then
    set +e
    {icon_unmounts}
    {assembly_unmounts}
    rm -rf -- "$r/theme"
    printf '%s\\n' "$previous" > "$p/theme.restore"
    chmod 644 "$p/theme.restore"; chsmack -a _ "$p/theme.restore"
    mv "$p/theme.restore" "$p/theme"
    /bin/cat "$p/home-apply.sh" | /bin/sh
    restored=$?
    set -e
    test "$restored" -eq 0 || exit 97
  fi
  exit "$rc"
}}
trap restore EXIT
app_launcher -k com.samsung.tv.home.media -u 5001 >/dev/null 2>&1 || true
app_launcher -k com.samsung.tv.csfs -u 5001 >/dev/null 2>&1 || true
{icon_unmounts}
{assembly_unmounts}
rm -rf -- "$r/theme"
printf '%s\\n' {shlex.quote(theme)} > "$p/theme.next"
chmod 644 "$p/theme.next"; chsmack -a _ "$p/theme.next"
mv "$p/theme.next" "$p/theme"
/bin/cat "$p/home-apply.sh" | /bin/sh
test "$(cat "$p/theme")" = {shlex.quote(theme)}
test "$(readlink "$r/theme/current")" = {shlex.quote(theme)}
test "$(sha256sum {HOME_DLL} | cut -d' ' -f1)" = {expected_home}
test "$(sha256sum {TERRA_DLL} | cut -d' ' -f1)" = {expected_terra}
trap - EXIT
printf 'HOME_THEME={theme}\\n'
"""
    output = transport.run(command)
    if f"HOME_THEME={theme}" not in output:
        raise HomeError("Home theme switch returned an unexpected result")


def rollback_home(transport: TlsRootTransport) -> None:
    state = inspect_home(transport)
    if state == "absent":
        return
    expected = (
        LEGACY_ROLLBACK_SHA256
        if state == "legacy"
        else _sha(home_rollback_script().encode("utf-8"))
    )
    if state == "legacy":
        encoded_rollback = base64.b64encode(
            legacy_home_rollback_script().encode("utf-8")
        ).decode("ascii")
        rollback_action = f"printf '%s' {shlex.quote(encoded_rollback)} | base64 -d | /bin/sh"
    else:
        rollback_action = f"/bin/cat {PERSISTENT}/home-rollback.sh | /bin/sh"
    command = f"""set -eu
test \"$(sha256sum {PERSISTENT}/home-rollback.sh | cut -d' ' -f1)\" = {expected}
{rollback_action}
test \"$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
test \"$(sha256sum {HOME_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompHome.dll']}
test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.dll']}
rm -rf -- {PERSISTENT} {RUNTIME}
printf 'Home overlay rolled back\\n'
"""
    output = transport.run(command)
    if "Home overlay rolled back" not in output:
        raise HomeError("Home rollback returned an unexpected result")
