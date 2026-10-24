"""Install the source-owned Frame Home surface; recognize legacy overlays for rollback."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import secrets
import shlex
import stat
import tarfile
from pathlib import Path
from importlib import resources

from .transport import TlsRootTransport


THEME_ARCHIVE = Path(__file__).resolve().parent / "home_themes.tar.gz"
LEGACY_PERSISTENT = "/opt/frame-managed-home-2025"
LEGACY_RUNTIME = "/run/frame-owner-home-2025"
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
LEGACY_BANNER_SHA256 = "b76aa0941ca6f3ef2d62607331edb44d02c68f3999e8fec13104b8b09c3e20f8"
LEGACY_ROLLBACK_SHA256 = "8887ef63866631eec82aabd654fe20110eb3091fe24a6ebf0cb29ca1029782e2"
PREVIOUS_SURFACE_THEMES = ("gallery", "cinema")
THEMES = (*PREVIOUS_SURFACE_THEMES, "launcher")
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
        for theme in PREVIOUS_SURFACE_THEMES
        for store_id in THEME_STORE_IDS
        for size in ("152x152", "104x104")
    }
    expected.update(f"{theme}/{LIVE_TV_THEME_ASSET}" for theme in PREVIOUS_SURFACE_THEMES)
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




def _assembly_unmount_lines() -> str:
    return "\n".join(
        f'target={shlex.quote(target)}; if awk -v p="$target" \'$2==p {{f=1}} END {{exit !f}}\' /proc/mounts; then umount "$target"; fi'
        for target in (TERRA_DLL, HOME_DLL)
    )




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
                '  one_mount "$target"',
                '  awk -v p="$target" \'$2==p && $4 ~ /(^|,)ro(,|$)/ {n++} END {exit n!=1}\' /proc/mounts',
                f'  same_inode "{LEGACY_RUNTIME}/theme/$theme/{relative}" "$target"',
                "else",
                f'  test "$(sha256sum "$target" | cut -d\' \' -f1)" = {stock_hash}',
                "fi",
            ]
        )
    return "\n".join(lines)


def _replace_private_file(path: Path, data: bytes) -> None:
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    directory_fd = os.open(path.parent, directory_flags)
    temporary = f".{path.name}.{secrets.token_hex(12)}.tmp"
    created = False
    try:
        try:
            current = os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(current.st_mode):
                raise HomeError(f"refusing to replace non-regular local state: {path}")

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(temporary, flags, 0o600, dir_fd=directory_fd)
        created = True
        try:
            stream = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path.name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        created = False
        os.fsync(directory_fd)
    finally:
        try:
            if created:
                try:
                    os.unlink(temporary, dir_fd=directory_fd)
                except FileNotFoundError:
                    pass
        finally:
            os.close(directory_fd)


def _home_stage_journal(state_directory: Path, stage: str, committed: bool) -> None:
    data = (json.dumps({"schema": 1, "stage": stage, "committed": committed}, sort_keys=True) + "\n").encode()
    _replace_private_file(state_directory / "home-stage.json", data)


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
    previous = shlex.quote(stage + ".previous")
    transport.run(
        f"set -eu; test ! -e {shlex.quote(MUTATION_LOCK)}; test ! -L {shlex.quote(MUTATION_LOCK)}; "
        f"test ! -e {quoted}/.mutation-running; test ! -L {quoted}/.mutation-running; "
        f"test ! -e {previous}/.mutation-running; test ! -L {previous}/.mutation-running; "
        f"test ! -e {previous}; test ! -L {previous}; "
        f"if test -e {shlex.quote(PERSISTENT)} || test -e {shlex.quote(LEGACY_PERSISTENT)}; then "
        f"test ! -e {quoted}; test ! -L {quoted}; "
        f"else rm -rf -- {quoted}; fi"
    )






def read_remote_file(transport: TlsRootTransport, path: str, limit: int = 8 * 1024 * 1024) -> bytes:
    command = (
        "set -eu; test -f " + shlex.quote(path) + "; test ! -L " + shlex.quote(path) + "; size=$(stat -c %s " + shlex.quote(path) + "); "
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
    transport.run(f"set -eu; test ! -e {shlex.quote(temporary)}; test ! -L {shlex.quote(temporary)}; "
                  f"test ! -L {shlex.quote(path)}; if test -e {shlex.quote(path)}; then test -f {shlex.quote(path)}; fi; "
                  f"umask 077; : > {shlex.quote(temporary)}")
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
            + "; test ! -L " + shlex.quote(path)
            + "; if test -e " + shlex.quote(path) + "; then test -f " + shlex.quote(path) + "; fi; mv -T "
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




def legacy_themed_home_rollback_script() -> str:
    icon_unmounts = _icon_unmount_lines()
    assembly_unmounts = _assembly_unmount_lines()
    theme_cases = "\n".join(
        f"  {theme}) home_hash={hashes['CompHome.dll']}; terra_hash={hashes['CompTerra.dll']} ;;"
        for theme, hashes in THEME_PATCHED_HASHES.items()
    )
    return f"""#!/bin/sh
set -eu
backup={LEGACY_PERSISTENT}/CompTerra.ni.dll.stock
theme=$(cat {LEGACY_PERSISTENT}/theme)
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
backup={LEGACY_PERSISTENT}/CompTerra.ni.dll.stock
test \"$(sha256sum {LEGACY_PERSISTENT}/CompHome.dll | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompHome.dll']}
test \"$(sha256sum {LEGACY_PERSISTENT}/CompTerra.dll | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompTerra.dll']}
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










def _inspect_legacy_home(transport: TlsRootTransport) -> str:
    expected_rollback = _sha(legacy_themed_home_rollback_script().encode("utf-8"))
    theme_cases = "\n".join(
        f"  {theme})\n{_theme_hash_checks(LEGACY_PERSISTENT, theme)}\n{_assembly_hash_checks(LEGACY_PERSISTENT, theme)}\n"
        f"    home_hash={THEME_PATCHED_HASHES[theme]['CompHome.dll']}; terra_hash={THEME_PATCHED_HASHES[theme]['CompTerra.dll']}\n    ;;"
        for theme in PREVIOUS_SURFACE_THEMES
    )
    legacy_theme_cases = "\n".join(
        f"  {theme})\n{_theme_hash_checks(LEGACY_PERSISTENT, theme)}\n    ;;"
        for theme in PREVIOUS_SURFACE_THEMES
    )
    icon_inspection = _icon_inspect_lines()
    command = _surface_header() + _legacy_mount_guards() + f"""set -eu
if test ! -e {LEGACY_PERSISTENT}; then
  for target in {shlex.quote(HOME_DLL)} {shlex.quote(TERRA_DLL)}; do
    ! awk -v p="$target" '$2==p{{found=1}} END{{exit found ? 0 : 1}}' /proc/mounts
  done
  test ! -e {LEGACY_RUNTIME}
  test \"$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
  test \"$(sha256sum {HOME_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompHome.dll']}
  test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.dll']}
  printf 'HOME_STATE=absent\\n'
  exit 0
fi
if test ! -d {LEGACY_PERSISTENT}/assemblies; then
  test \"$(sha256sum {LEGACY_PERSISTENT}/home-rollback.sh | cut -d' ' -f1)\" = {LEGACY_ROLLBACK_SHA256}
  test \"$(sha256sum {LEGACY_PERSISTENT}/CompHome.dll | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompHome.dll']}
  test \"$(sha256sum {LEGACY_PERSISTENT}/CompTerra.dll | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompTerra.dll']}
  test \"$(sha256sum {LEGACY_PERSISTENT}/banner.png | cut -d' ' -f1)\" = {LEGACY_BANNER_SHA256}
  theme=$(cat {LEGACY_PERSISTENT}/theme)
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
    same_inode {LEGACY_PERSISTENT}/CompHome.dll "$mounted"
    awk -v p=\"$mounted\" '$2==p && $4 ~ /(^|,)ro(,|$)/{{f=1}}END{{exit !f}}' /proc/mounts
  else
    test \"$(sha256sum {HOME_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompHome.dll']}
  fi
  if awk -v p={shlex.quote(TERRA_DLL)} '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then
    test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {LEGACY_PATCHED_HASHES['CompTerra.dll']}
    same_inode {LEGACY_PERSISTENT}/CompTerra.dll {TERRA_DLL}
    awk -v p={shlex.quote(TERRA_DLL)} '$2==p && $4 ~ /(^|,)ro(,|$)/{{f=1}}END{{exit !f}}' /proc/mounts
  else
    test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.dll']}
  fi
  backup={LEGACY_PERSISTENT}/CompTerra.ni.dll.stock
  if test -e \"$backup\"; then
    test ! -e {TERRA_NATIVE}
    test \"$(sha256sum \"$backup\" | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
  else
    test \"$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
  fi
  printf 'HOME_STATE=legacy\\n'
  exit 0
fi
test \"$(sha256sum {LEGACY_PERSISTENT}/home-rollback.sh | cut -d' ' -f1)\" = {expected_rollback}
test \"$(sha256sum {LEGACY_PERSISTENT}/banner.png | cut -d' ' -f1)\" = {LEGACY_BANNER_SHA256}
theme=$(cat {LEGACY_PERSISTENT}/theme)
case "$theme" in
{theme_cases}
  *) exit 78 ;;
esac
{icon_inspection}
for row in \"{HOME_DLL}:$home_hash:{STOCK_HASHES['CompHome.dll']}:{LEGACY_PERSISTENT}/assemblies/$theme/CompHome.dll\" \"{TERRA_DLL}:$terra_hash:{STOCK_HASHES['CompTerra.dll']}:{LEGACY_PERSISTENT}/assemblies/$theme/CompTerra.dll\"; do
  target=${{row%%:*}}; rest=${{row#*:}}; patched=${{rest%%:*}}; stock=${{rest#*:}}
  stock=${{stock%%:*}}; source=${{row##*:}}
  if awk -v p="$target" '$2==p{{f=1}}END{{exit !f}}' /proc/mounts; then
    test \"$(sha256sum "$target" | cut -d' ' -f1)\" = "$patched"
    awk -v p="$target" '$2==p && $4 ~ /(^|,)ro(,|$)/{{f=1}}END{{exit !f}}' /proc/mounts
    same_inode "$source" "$target"
  else
    test \"$(sha256sum "$target" | cut -d' ' -f1)\" = "$stock"
  fi
done
backup={LEGACY_PERSISTENT}/CompTerra.ni.dll.stock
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






def _rollback_legacy_home(transport: TlsRootTransport, token: str) -> None:
    state = _inspect_legacy_home(transport)
    if state == "absent":
        output = transport.run(
            _surface_header()
            + f"mutation_join {shlex.quote(token)}\nmutation_release\n"
            + "printf 'Legacy Home rollback already absent\\n'\n"
        )
        if output.strip() != "Legacy Home rollback already absent":
            raise HomeError("legacy Home no-op lock release returned an unexpected result")
        return
    expected = (
        LEGACY_ROLLBACK_SHA256
        if state == "legacy"
        else _sha(legacy_themed_home_rollback_script().encode("utf-8"))
    )
    if state == "legacy":
        safe_path = f"{LEGACY_PERSISTENT}/frame-debloat-safe-rollback.sh"
        safe_script = legacy_home_rollback_script().encode("utf-8")
        write_remote_file(transport, safe_path, safe_script)
        rollback_action = f"run_checked {safe_path} {_sha(safe_script)}"
    else:
        rollback_action = f"run_checked {LEGACY_PERSISTENT}/home-rollback.sh {expected}"
    # Every original overlay and stock byte must be restored before backups go.
    postconditions = _legacy_clean_guards(include_directory=False).replace(
        f"test ! -e {LEGACY_RUNTIME}; test ! -L {LEGACY_RUNTIME}\n", ""
    )
    command = _surface_header() + _runtime_functions() + _mutation_context(token, owns=True) + f"""set -eu
test \"$(sha256sum {LEGACY_PERSISTENT}/home-rollback.sh | cut -d' ' -f1)\" = {expected}
stop_started=1
quiesce
{rollback_action}
test \"$(sha256sum {TERRA_NATIVE} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.ni.dll']}
test \"$(sha256sum {HOME_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompHome.dll']}
test \"$(sha256sum {TERRA_DLL} | cut -d' ' -f1)\" = {STOCK_HASHES['CompTerra.dll']}
{postconditions}
rm -rf -- {LEGACY_PERSISTENT} {LEGACY_RUNTIME}
printf 'Home overlay rolled back\\n'
"""
    output = transport.run(command)
    if "Home overlay rolled back" not in output:
        raise HomeError("Home rollback returned an unexpected result")


# The source candidate stays root-owned. Only the unmounted package placeholder
# mirrors Samsung's 201:0 ownership; a bind exposes the candidate's root metadata.
PERSISTENT = "/opt/frame-managed-home-surface-2026"
MUTATION_LOCK = "/opt/frame-home-surface-mutation.lock"
SURFACE_DLL = "/opt/usr/apps/com.samsung.tv.coba.edenview/shared/res/ViewPluginPageFrameSurface.dll"
CSFS_DATA = "/opt/usr/home/owner/apps_rw/com.samsung.tv.csfs/data"
SURFACE_THEME = f"{CSFS_DATA}/frame-home-theme"
SURFACE_HASHES = {
    "ViewPluginPageFrameSurface.dll": "e1febec073c31faa71626ac75b2875a9ce83aea7edef337ebd9e274af422cbc2",
    "gallery-artwork.jpg": "6730ec291958ed2d45497b94e85834636b1dba96a42a72fc4b825915bd7727f4",
    "live-tv.png": "fee74d1990ebd01070042139943c4acf95e8e959188d4ffa5658ad032bf241d1",
}
# The one supported in-place predecessor is the exact two-theme bundle already
# installed on the reference TV. Keep this explicit: accepting arbitrary old
# bundle metadata would turn an upgrade into an unbounded trust decision.
PREVIOUS_SURFACE_HASHES = {
    "ViewPluginPageFrameSurface.dll": "644231addf148e6a7bf503dcfbe59695dcaa598aedb1c89a21c09b2c046be6fe",
    "gallery-artwork.jpg": "6730ec291958ed2d45497b94e85834636b1dba96a42a72fc4b825915bd7727f4",
    "live-tv.png": "fee74d1990ebd01070042139943c4acf95e8e959188d4ffa5658ad032bf241d1",
}
# Migration-only lineage. The immediate predecessor allowed these exact asset
# hashes in its retained scripts, and its upgrade flow could leave this bundle
# in the local prepared manifest after the TV had advanced one release. Never
# accept it as an ordinary current or remote manifest.
FORMER_PREVIOUS_SURFACE_HASHES = {
    "ViewPluginPageFrameSurface.dll": "81bf5f7af93f9082c89c41b8a1422a52e3bb94cdd1dc2219965bf6441633b120",
    "gallery-artwork.jpg": "a2c6fb940277cb67dae509693a0c2295b3179f8fe39e6dcc2a5ab778c2491e21",
    "live-tv.png": "54f394f0bff2f6a6e536386e6299df444b1b9da05ce5ab4b80bfab10ffe48b68",
}
SURFACE_FILES = ("gallery-artwork.jpg", "live-tv.png", "frame-home-theme")
EMPTY_SHA256 = _sha(b"")
CSFS_LABEL = "User::Pkg::com.samsung.tv.csfs"


def _surface_themes(bundle: dict[str, str]) -> tuple[str, ...]:
    if bundle in (PREVIOUS_SURFACE_HASHES, FORMER_PREVIOUS_SURFACE_HASHES):
        return PREVIOUS_SURFACE_THEMES
    if bundle == SURFACE_HASHES:
        return THEMES
    raise HomeError("Home surface bundle has no supported themes")


def surface_assets() -> dict[str, bytes]:
    directory = resources.files("frame_debloat").joinpath("home_surface")
    result = {}
    for name, expected in SURFACE_HASHES.items():
        try:
            data = directory.joinpath(name).read_bytes()
        except OSError as exc:
            raise HomeError(f"Home surface asset is unavailable: {name}") from exc
        if _sha(data) != expected:
            raise HomeError(f"Home surface asset failed its hash check: {name}")
        result[name] = data
    return result


def preflight_host(dotnet: str = "dotnet") -> str:
    # Keep the compatibility argument; no host runtime is invoked.
    surface_assets()
    return ""


def _valid_hex(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _validate_metadata(value: object, original: bool = False) -> dict:
    import re
    expected = {"identity", "uid", "gid", "mode", "label"} | ({"sha256"} if original else set())
    if not isinstance(value, dict) or set(value) != expected:
        raise HomeError("Home surface manifest has invalid metadata")
    if (not isinstance(value["identity"], str) or not re.fullmatch(r"[0-9]+:[0-9]+", value["identity"])
            or any(type(value[key]) is not int or not 0 <= value[key] < 2**32 for key in ("uid", "gid"))
            or not isinstance(value["mode"], str) or not re.fullmatch(r"[0-7]{1,4}", value["mode"])
            or not isinstance(value["label"], str) or not re.fullmatch(r"[A-Za-z0-9_.:-]+", value["label"])
            or (original and not _valid_hex(value["sha256"]))):
        raise HomeError("Home surface manifest has invalid metadata values")
    return value


def _validate_profile(value: object, bundle: dict[str, str] | None = None) -> dict:
    allowed_bundles = (SURFACE_HASHES, PREVIOUS_SURFACE_HASHES) if bundle is None else (bundle,)
    if (not isinstance(value, dict) or set(value) != {"schema", "kind", "bundle", "originals", "data_parent"}
            or type(value["schema"]) is not int or value["schema"] != 3
            or value["kind"] != "frame-surface"
            or not any(value["bundle"] == candidate for candidate in allowed_bundles)
            or not isinstance(value["originals"], dict) or set(value["originals"]) != set(SURFACE_FILES)):
        raise HomeError("Home surface manifest does not match this release")
    _validate_metadata(value["data_parent"])
    for original in value["originals"].values():
        if original is not None:
            _validate_metadata(original, original=True)
    return value


def _profile(originals: dict, data_parent: dict) -> dict:
    return _validate_profile({"schema": 3, "kind": "frame-surface", "bundle": SURFACE_HASHES,
                              "originals": originals, "data_parent": data_parent}, SURFACE_HASHES)


def _current_profile(profile: dict) -> dict:
    profile = _validate_profile(profile)
    return _profile(profile["originals"], profile["data_parent"])


def _rebundle_profile(profile: dict, bundle: dict[str, str]) -> dict:
    return _validate_profile({**profile, "bundle": dict(bundle)}, bundle)


def _manifest_bytes(profile: dict) -> bytes:
    return (json.dumps(_validate_profile(profile), sort_keys=True) + "\n").encode()


def _parse_manifest(data: bytes) -> dict:
    try:
        return _validate_profile(json.loads(data))
    except (ValueError, UnicodeError) as exc:
        raise HomeError("Home surface manifest is unreadable") from exc


def _parse_prepared_manifest(data: bytes) -> dict:
    """Parse local preparation, including the one exact stale upgrade lineage."""
    try:
        value = json.loads(data)
        if isinstance(value, dict) and value.get("bundle") == FORMER_PREVIOUS_SURFACE_HASHES:
            return _validate_profile(value, FORMER_PREVIOUS_SURFACE_HASHES)
        return _validate_profile(value)
    except (ValueError, UnicodeError) as exc:
        raise HomeError("Home surface manifest is unreadable") from exc


def _surface_header() -> str:
    return f'''#!/bin/sh
set -eu
p={PERSISTENT}
plugin={SURFACE_DLL}
data={CSFS_DATA}
mutation_lock={MUTATION_LOCK}
mutation_token=
mutation_owned=0
regular() {{ test -f "$1" && test ! -L "$1"; }}
absent() {{ test ! -e "$1" && test ! -L "$1"; }}
digest() {{
  digest_output=$(sha256sum "$1") || return 1
  digest_value=${{digest_output%% *}}
  test "${{#digest_value}}" = 64 || return 1
  case "$digest_value" in *[!0-9a-f]*) return 1 ;; esac
  printf '%s\\n' "$digest_value"
}}
identity() {{
  identity_value=$(stat -c '%d:%i' "$1") || return 1
  case "$identity_value" in ''|*[!0-9:]*) return 1 ;; esac
  case "$identity_value" in *:*) ;; *) return 1 ;; esac
  identity_device=${{identity_value%%:*}}; identity_inode=${{identity_value#*:}}
  case "$identity_device:$identity_inode" in :*|*:|*:*:*) return 1 ;; esac
  printf '%s\\n' "$identity_value"
}}
same_inode() {{
  first_identity=$(identity "$1") || return 1
  second_identity=$(identity "$2") || return 1
  test -n "$first_identity" && test -n "$second_identity" && test "$first_identity" = "$second_identity"
}}
mount_count() {{ awk -v p="$1" '$2==p{{n++}}END{{print n+0}}' /proc/mounts; }}
no_mount() {{ count=$(mount_count "$1") || return 1; test "$count" = 0; }}
one_mount() {{ count=$(mount_count "$1") || return 1; test "$count" = 1; }}
readonly_mount() {{
  one_mount "$1" || return 1
  awk -v p="$1" '$2==p && $4 ~ /(^|,)ro(,|$)/ && $4 ~ /(^|,)nosuid(,|$)/ && $4 ~ /(^|,)nodev(,|$)/{{n++}}END{{exit n!=1}}' /proc/mounts
}}
label() {{
  label_output=$(ls -Zd "$1") || return 1
  label_value=$(printf '%s\\n' "$label_output" | awk 'NR==1 {{print $1}}') || return 1
  case "$label_value" in ''|*[!A-Za-z0-9_.:-]*) return 1 ;; esac
  printf '%s\\n' "$label_value"
}}
metadata_matches() {{
  metadata_value=$(stat -c '%u:%g:%a' "$1") || return 1
  test "$metadata_value" = "$2:$3:$4" || return 1
  actual_label=$(label "$1") || return 1
  test "$actual_label" = "$5"
}}
run_checked() {{
  regular "$1" && test -r "$1" || return 1
  script_digest=$(digest "$1") || return 1
  test "$script_digest" = "$2" || return 1
  checked_script=$1
  shift 2
  # Tizen's user-executable policy rejects unsigned script path execution even
  # through /bin/sh.  Feed the already hash-verified bytes to the signed shell
  # over stdin while preserving the recovery token as $1.
  /bin/sh -s -- "$@" < "$checked_script"
}}
mutation_join() {{
  case "$1" in ''|*[!0-9a-f]*) return 1 ;; esac
  test "${{#1}}" = 32 || return 1
  test -d "$mutation_lock" && test ! -L "$mutation_lock" || return 1
  regular "$mutation_lock/token" || return 1
  lock_metadata=$(stat -c '%u:%g:%a' "$mutation_lock") || return 1
  token_metadata=$(stat -c '%u:%g:%a' "$mutation_lock/token") || return 1
  test "$lock_metadata" = 0:0:700 && test "$token_metadata" = 0:0:600 || return 1
  locked_token=$(cat "$mutation_lock/token") || return 1
  test "$locked_token" = "$1" || return 1
  mutation_token=$1
}}
mutation_acquire() {{
  case "$1" in ''|*[!0-9a-f]*) return 1 ;; esac
  test "${{#1}}" = 32 || return 1
  test ! -L "$mutation_lock" || return 1
  mkdir -m 700 "$mutation_lock" || return 1
  (umask 077; printf '%s\\n' "$1" > "$mutation_lock/token") || return 1
  chown 0:0 "$mutation_lock" "$mutation_lock/token" || return 1
  chmod 700 "$mutation_lock" || return 1
  chmod 600 "$mutation_lock/token" || return 1
  mutation_join "$1" || return 1
  mutation_owned=1
}}
mutation_release() {{
  mutation_join "$mutation_token" || return 1
  rm -- "$mutation_lock/token" || return 1
  rmdir "$mutation_lock" || return 1
  mutation_owned=0
}}
temporary=
cleanup_temporary() {{ if test -n "$temporary"; then rm -f -- "$temporary"; fi; }}
trap cleanup_temporary EXIT
publish() {{
  source=$1; target=$2; uid=$3; gid=$4; mode=$5; wanted_label=$6
  published_identity=
  check_parent
  test ! -L "$target"
  if test -e "$target"; then
    regular "$target"
    source_hash=$(digest "$source"); target_hash=$(digest "$target")
    if test "$source_hash" = "$target_hash" && metadata_matches "$target" "$uid" "$gid" "$mode" "$wanted_label"; then
      published_identity=$(identity "$target")
      return 0
    fi
  fi
  temporary=$(mktemp "$target.frame-surface-XXXXXX")
  cp "$source" "$temporary"
  chown "$uid:$gid" "$temporary"
  chmod "$mode" "$temporary"
  chsmack -a "$wanted_label" "$temporary"
  metadata_matches "$temporary" "$uid" "$gid" "$mode" "$wanted_label"
  check_parent
  test ! -L "$target"
  if test -e "$target"; then regular "$target"; fi
  mv -T "$temporary" "$target"
  temporary=
  published_identity=$(identity "$target")
  regular "$target"
  metadata_matches "$target" "$uid" "$gid" "$mode" "$wanted_label"
}}
'''


def _previous_runtime_functions() -> str:
    """Return the exact process-control block shipped with the predecessor."""
    return '''app_pids() {
  ps_output=$(ps -eo pid,args) || return 1
  printf '%s\n' "$ps_output" | awk -v app="$1" '{for(i=2;i<=NF;i++) if($i==app){print $1;break}}'
}
csfs_app=/opt/usr/apps/com.samsung.tv.csfs/bin/csfs.dll
home_app=/opt/usr/apps/com.samsung.tv.home.media/bin/HomeMedia.dll
stop_started=0
quiesce() {
  csfs_pids=$(app_pids "$csfs_app")
  home_pids=$(app_pids "$home_app")
  set -- $csfs_pids; test "$#" -le 1
  set -- $home_pids; test "$#" -le 1
  stop_started=1
  app_launcher -k com.samsung.tv.home.media -u 5001 >/dev/null 2>&1 || true
  app_launcher -k com.samsung.tv.csfs -u 5001 >/dev/null 2>&1 || true
  for pid in $csfs_pids $home_pids; do
    current=$(app_pids "$csfs_app"); other=$(app_pids "$home_app")
    case " $current $other " in *" $pid "*) kill -TERM "$pid" 2>/dev/null || true ;; esac
  done
  attempt=0
  while test "$attempt" -lt 30; do
    remaining=$(app_pids "$csfs_app"); other=$(app_pids "$home_app")
    test -n "$remaining$other" || break
    attempt=$((attempt + 1)); sleep 0.2
  done
  for pid in $csfs_pids $home_pids; do
    current=$(app_pids "$csfs_app"); other=$(app_pids "$home_app")
    case " $current $other " in *" $pid "*) kill -KILL "$pid" 2>/dev/null || true ;; esac
  done
  attempt=0
  while test "$attempt" -lt 10; do
    remaining=$(app_pids "$csfs_app"); other=$(app_pids "$home_app")
    test -n "$remaining$other" || break
    attempt=$((attempt + 1)); sleep 0.2
  done
  remaining=$(app_pids "$csfs_app"); other=$(app_pids "$home_app")
  test -z "$remaining"; test -z "$other"
}
restart() {
  new_csfs=$(app_pids "$csfs_app") || return 1
  set -- $new_csfs
  case "$#" in
    0) app_launcher -s com.samsung.tv.csfs -u 5001 entry_point cold_booting ICULoadDisable ICULoadDisable __K_BG_LAUNCH enable __K_EX_FORCE_BOOST enable || return 1
       sleep 4 || return 1 ;;
    1) ;;
    *) return 1 ;;
  esac
  new_home=$(app_pids "$home_app") || return 1
  set -- $new_home
  case "$#" in
    0) app_launcher -s com.samsung.tv.home.media -u 5001 || return 1
       sleep 7 || return 1 ;;
    1) ;;
    *) return 1 ;;
  esac
  new_csfs=$(app_pids "$csfs_app") || return 1
  set -- $new_csfs; test "$#" = 1 || return 1
  new_home=$(app_pids "$home_app") || return 1
  set -- $new_home; test "$#" = 1 || return 1
  stop_started=0
}
'''


def _runtime_functions() -> str:
    return '''app_pids() {
  app_target=$1
  app_attempt=1
  while :; do
    if app_matches=$(grep -lFzx "$app_target" /proc/[0-9]*/cmdline 2>/dev/null); then
      break
    else
      app_rc=$?
      test "$app_rc" = 1 && return 0
      test "$app_attempt" -ge 5 && return 1
      app_attempt=$((app_attempt + 1))
      sleep 0.01
    fi
  done
  for app_cmdline in $app_matches; do
    case "$app_cmdline" in /proc/*/cmdline) ;; *) return 1 ;; esac
    app_pid=${app_cmdline#/proc/}; app_pid=${app_pid%/cmdline}
    case "$app_pid" in ''|*[!0-9]*) return 1 ;; esac
    printf '%s\n' "$app_pid"
  done
}
csfs_app=/opt/usr/apps/com.samsung.tv.csfs/bin/csfs.dll
home_app=/opt/usr/apps/com.samsung.tv.home.media/bin/HomeMedia.dll
stop_started=0
apps_absent() {
  absent_csfs=$(app_pids "$csfs_app") || return 1
  absent_home=$(app_pids "$home_app") || return 1
  test -z "$absent_csfs$absent_home"
}
quiesce() {
  stop_started=1
  app_launcher -k com.samsung.tv.home.media -u 5001 >/dev/null 2>&1 || true
  app_launcher -k com.samsung.tv.csfs -u 5001 >/dev/null 2>&1 || true
  attempt=0
  quiet=0
  while test "$attempt" -lt 40; do
    remaining=$(app_pids "$csfs_app") || return 1
    other=$(app_pids "$home_app") || return 1
    set -- $remaining; test "$#" -le 1 || return 1
    set -- $other; test "$#" -le 1 || return 1
    if test -z "$remaining$other"; then
      quiet=$((quiet + 1))
      test "$quiet" -ge 2 && return 0
    else
      quiet=0
      if test -n "$remaining"; then
        app_launcher -k com.samsung.tv.csfs -u 5001 >/dev/null 2>&1 || true
      fi
      if test -n "$other"; then
        app_launcher -k com.samsung.tv.home.media -u 5001 >/dev/null 2>&1 || true
      fi
      if test "$attempt" -lt 30; then signal_name=TERM; else signal_name=KILL; fi
      for pid in $remaining; do
        current=$(app_pids "$csfs_app") || return 1
        case " $current " in *" $pid "*) kill -"$signal_name" "$pid" 2>/dev/null || true ;; esac
      done
      for pid in $other; do
        current=$(app_pids "$home_app") || return 1
        case " $current " in *" $pid "*) kill -"$signal_name" "$pid" 2>/dev/null || true ;; esac
      done
    fi
    attempt=$((attempt + 1)); sleep 0.2
  done
  return 1
}
restart() {
  restart_mode=${1:-normal}
  case "$restart_mode" in normal) apps_absent || return 1 ;; recovery) ;; *) return 1 ;; esac
  new_csfs=$(app_pids "$csfs_app") || return 1
  set -- $new_csfs
  case "$#" in
    0) app_launcher -s com.samsung.tv.csfs -u 5001 entry_point cold_booting ICULoadDisable ICULoadDisable __K_BG_LAUNCH enable __K_EX_FORCE_BOOST enable || return 1
       sleep 4 || return 1 ;;
    1) ;;
    *) return 1 ;;
  esac
  new_home=$(app_pids "$home_app") || return 1
  set -- $new_home
  case "$#" in
    0) app_launcher -s com.samsung.tv.home.media -u 5001 || return 1
       sleep 7 || return 1 ;;
    1) ;;
    *) return 1 ;;
  esac
  new_csfs=$(app_pids "$csfs_app") || return 1
  set -- $new_csfs; test "$#" = 1 || return 1
  new_home=$(app_pids "$home_app") || return 1
  set -- $new_home; test "$#" = 1 || return 1
  stop_started=0
}
'''


def _mutation_context(token: str | None = None, owns: bool = False) -> str:
    if token is None:
        entry = '''if test "$#" -gt 0; then
  mutation_join "$1"
  shift
else
  fresh_token=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \\n')
  mutation_acquire "$fresh_token"
fi
'''
    else:
        entry = f'mutation_join {shlex.quote(token)}\nmutation_owned={int(owns)}\n'
    return entry + '''mutation_recover() { return 0; }
mutation_exit() {
  mutation_rc=$?
  trap - EXIT
  set +e
  cleanup_temporary
  if test "$mutation_rc" -ne 0; then
    mutation_recover
    recovery_rc=$?
    if test "$recovery_rc" -ne 0; then mutation_rc=97; fi
    if test "${stop_started:-0}" = 1; then
      restart recovery
      resume_rc=$?
      if test "$resume_rc" -ne 0; then
        printf 'Home/CSFS resume is unproven; managed backups retained\\n' >&2
        mutation_rc=97
      fi
    fi
  fi
  if test "$mutation_owned" = 1; then
    mutation_release
    release_rc=$?
    if test "$release_rc" -ne 0; then mutation_rc=97; fi
  fi
  exit "$mutation_rc"
}
trap mutation_exit EXIT
'''


def _previous_mutation_context(token: str | None = None, owns: bool = False) -> str:
    """Return the predecessor context, whose failure restart had no mode."""
    current = _mutation_context(token, owns)
    previous = current.replace("      restart recovery\n", "      restart\n", 1)
    if previous == current:
        raise AssertionError("current mutation context no longer contains the predecessor delta")
    return previous


def _acquire_mutation(transport: TlsRootTransport) -> str:
    token = secrets.token_hex(16)
    output = transport.run(_surface_header() + f'mutation_acquire {token}\nprintf "HOME_MUTATION={token}\\n"\n')
    if output.strip() != f"HOME_MUTATION={token}":
        raise HomeError("Home mutation lock acquisition returned an unexpected result; marker retained")
    return token


def _parent_guard(profile: dict) -> str:
    metadata = profile["data_parent"]
    return f'''check_parent() {{
  test -d "$data" && test ! -L "$data" || return 1
  parent_identity=$(identity "$data") || return 1
  test "$parent_identity" = {shlex.quote(metadata['identity'])} || return 1
  metadata_matches "$data" {metadata['uid']} {metadata['gid']} {metadata['mode']} {shlex.quote(metadata['label'])}
}}
check_parent
'''


def _legacy_mount_guards() -> str:
    targets = [HOME_DLL, LEGACY_HOME_DLL, TERRA_DLL, TERRA_NATIVE, *(target for _, target, _ in _theme_overlays())]
    return "".join(f'''count=$(mount_count {shlex.quote(target)})
case "$count" in
  0) ;;
  1) awk -v p={shlex.quote(target)} '$2==p && $4 ~ /(^|,)ro(,|$)/{{n++}}END{{exit n!=1}}' /proc/mounts ;;
  *) exit 78 ;;
esac
''' for target in targets)


def _legacy_clean_guards(include_directory: bool = True) -> str:
    targets = [HOME_DLL, LEGACY_HOME_DLL, TERRA_DLL, TERRA_NATIVE, *(target for _, target, _ in _theme_overlays())]
    lines = [f"test ! -e {LEGACY_RUNTIME}; test ! -L {LEGACY_RUNTIME}"]
    if include_directory:
        lines.append(f"test ! -e {LEGACY_PERSISTENT}; test ! -L {LEGACY_PERSISTENT}")
    for target in targets:
        lines.append(f'no_mount {shlex.quote(target)}')
    for name, target in (("CompHome.dll", HOME_DLL), ("CompTerra.dll", TERRA_DLL), ("CompTerra.ni.dll", TERRA_NATIVE)):
        lines.append(f'regular {shlex.quote(target)}; test "$(digest {shlex.quote(target)})" = {STOCK_HASHES[name]}')
    for _, target, digest in _theme_overlays():
        lines.append(f'regular {shlex.quote(target)}; test "$(digest {shlex.quote(target)})" = {digest}')
    return "\n".join(lines) + "\n"


def _surface_bundle_checks(bundle: dict[str, str] = SURFACE_HASHES) -> str:
    lines = [f'regular "$p/{name}"; test "$(digest "$p/{name}")" = {digest}' for name, digest in bundle.items()]
    lines.append('metadata_matches "$p" 0 0 755 User::Home')
    lines.append('metadata_matches "$p/ViewPluginPageFrameSurface.dll" 0 0 644 User::Home')
    return "\n".join(lines) + "\n"


def _metadata_check(path: str, original: dict, identity: bool = False) -> str:
    result = (f'regular "{path}"; test "$(digest "{path}")" = {original["sha256"]}\n'
              f'metadata_matches "{path}" {original["uid"]} {original["gid"]} {original["mode"]} {shlex.quote(original["label"])}\n')
    if identity:
        result += f'test "$(identity "{path}")" = {shlex.quote(original["identity"])}\n'
    return result


def _surface_original_checks(profile: dict) -> str:
    return "".join(f'absent "$p/originals/{name}"\n' if original is None else
                   _metadata_check(f"$p/originals/{name}", original)
                   for name, original in sorted(profile["originals"].items()))


def _surface_file_guards(profile: dict, bundle: dict[str, str] | None = None,
                         allow_previous: bool = False,
                         previous_hashes: dict[str, str] | None = None) -> str:
    bundle = profile["bundle"] if bundle is None else bundle
    themes = _surface_themes(bundle)
    if previous_hashes is None:
        previous_hashes = PREVIOUS_SURFACE_HASHES
    lines = []
    for name, original in sorted(profile["originals"].items()):
        allowed = ([bundle[name]] if name in bundle else [_sha(f"{theme}\n".encode()) for theme in themes])
        if allow_previous and name in previous_hashes:
            allowed.append(previous_hashes[name])
        if original is not None:
            allowed.append(original["sha256"])
        lines.append(f'''target="$data/{name}"
test ! -L "$target"
if test -e "$target"; then
  regular "$target"
  case "$(digest "$target")" in {'|'.join(allowed)}) ;; *) exit 78 ;; esac
fi
''')
    return "".join(lines)


def _surface_plugin_guard(require_readonly: bool = True,
                          bundle: dict[str, str] = SURFACE_HASHES) -> str:
    return f'''test ! -L "$plugin"
plugin_mounts=$(mount_count "$plugin")
case "$plugin_mounts" in
  1)
    regular "$plugin"
    test "$(digest "$plugin")" = {bundle['ViewPluginPageFrameSurface.dll']}
    {'readonly_mount "$plugin"' if require_readonly else 'one_mount "$plugin"'}
    same_inode "$p/ViewPluginPageFrameSurface.dll" "$plugin"
    ;;
  0)
    if test -e "$plugin"; then
      regular "$plugin"
      test "$(digest "$plugin")" = {EMPTY_SHA256}
      metadata_matches "$plugin" 201 0 644 User::Home
    fi
    ;;
  *) exit 78 ;;
esac
'''


def _active_checks(bundle: dict[str, str] = SURFACE_HASHES) -> str:
    lines = ['readonly_mount "$plugin"', 'same_inode "$p/ViewPluginPageFrameSurface.dll" "$plugin"',
             f'test "$(digest "$plugin")" = {bundle["ViewPluginPageFrameSurface.dll"]}']
    for name in SURFACE_FILES:
        lines.append(f'regular "$data/{name}"; metadata_matches "$data/{name}" 5001 1051 660 {CSFS_LABEL}')
        if name != "frame-home-theme":
            lines.append(f'test "$(digest "$data/{name}")" = {bundle[name]}')
    lines.append(f'case "$(cat "$data/frame-home-theme")" in {"|".join(_surface_themes(bundle))}) ;; *) exit 78 ;; esac')
    return "\n".join(lines) + "\n"


def _rollback_postconditions(profile: dict) -> str:
    result = _surface_header() + _parent_guard(profile) + 'no_mount "$plugin"; absent "$plugin"\n'
    for name, original in sorted(profile["originals"].items()):
        result += (f'absent "$data/{name}"\n' if original is None else _metadata_check(f"$data/{name}", original))
    return result + "printf 'Home restoration postconditions verified\\n'\n"


def _home_apply_script(profile: dict, bundle: dict[str, str], runtime: str,
                       mutation: str, phased_restart: bool,
                       allow_previous: bool = False,
                       previous_hashes: dict[str, str] | None = None) -> str:
    _validate_profile(profile, bundle)
    themes = _surface_themes(bundle)
    result = (_surface_header() + runtime + mutation + _parent_guard(profile)
              + _legacy_clean_guards() + _surface_bundle_checks(bundle) + _surface_original_checks(profile)
              + 'quiesce\n' + _parent_guard(profile) + _surface_plugin_guard(bundle=bundle)
              + _surface_file_guards(profile, bundle, allow_previous, previous_hashes) + f'''
theme=$(cat "$p/theme")
case "$theme" in {'|'.join(themes)}) ;; *) exit 78 ;; esac
if test -f "$data/frame-home-theme"; then
  live_theme=$(cat "$data/frame-home-theme")
  case "$live_theme" in {'|'.join(themes)}) theme=$live_theme ;; esac
fi
printf '%s\\n' "$theme" > "$p/theme.next"
mv -T "$p/theme.next" "$p/theme"
publish "$p/gallery-artwork.jpg" "$data/gallery-artwork.jpg" 5001 1051 660 {CSFS_LABEL}
publish "$p/live-tv.png" "$data/live-tv.png" 5001 1051 660 {CSFS_LABEL}
publish "$p/theme" "$data/frame-home-theme" 5001 1051 660 {CSFS_LABEL}
if no_mount "$plugin"; then
  if absent "$plugin"; then
    temporary=$(mktemp "$plugin.frame-surface-XXXXXX")
    chown 201:0 "$temporary"; chmod 644 "$temporary"; chsmack -a User::Home "$temporary"
    absent "$plugin"
    mv -T "$temporary" "$plugin"; temporary=
  fi
  mount --bind "$p/ViewPluginPageFrameSurface.dll" "$plugin"
  mount -o remount,bind,ro,nosuid,nodev "$plugin"
fi
''' + _parent_guard(profile) + _active_checks(bundle))
    if phased_restart:
        return (result + "printf 'HOME_APPLY_PHASE=mounted\\n'\nrestart\n"
                + "printf 'HOME_APPLY_PHASE=restart-complete\\n'\n"
                + _parent_guard(profile) + _active_checks(bundle)
                + "printf 'HOME_APPLY_PHASE=verified\\n'\n"
                + "printf 'home surface active\\n'\n")
    return result + 'restart\n' + _parent_guard(profile) + _active_checks(bundle) + "printf 'home surface active\\n'\n"


def home_apply_script(profile: dict) -> str:
    return _home_apply_script(profile, SURFACE_HASHES, _runtime_functions(), _mutation_context(), True, True)


def _previous_home_apply_script(profile: dict) -> str:
    # Reproduce the exact retained scripts installed with the immediate
    # predecessor. That release already used the current runtime and phased
    # restart protocol, and allowed its own exact predecessor during apply.
    return _home_apply_script(profile, PREVIOUS_SURFACE_HASHES, _runtime_functions(),
                              _mutation_context(), True, True,
                              FORMER_PREVIOUS_SURFACE_HASHES)


def _former_home_apply_script(profile: dict) -> str:
    return _home_apply_script(profile, FORMER_PREVIOUS_SURFACE_HASHES,
                              _previous_runtime_functions(), _previous_mutation_context(), False)


def _home_rollback_script(profile: dict, bundle: dict[str, str], runtime: str,
                          mutation: str, allow_previous: bool = False,
                          previous_hashes: dict[str, str] | None = None) -> str:
    _validate_profile(profile, bundle)
    restore = []
    for name, original in sorted(profile["originals"].items()):
        if original is None:
            restore.append(f'check_parent; test ! -L "$data/{name}"; if test -e "$data/{name}"; then regular "$data/{name}"; rm -- "$data/{name}"; fi')
        else:
            restore.append(f'publish "$p/originals/{name}" "$data/{name}" {original["uid"]} {original["gid"]} {original["mode"]} {shlex.quote(original["label"])}')
    return (_surface_header() + runtime + mutation + _parent_guard(profile)
            + _surface_bundle_checks(bundle) + _surface_original_checks(profile) + 'quiesce\n'
            + _parent_guard(profile) + _surface_plugin_guard(require_readonly=False, bundle=bundle)
            + _surface_file_guards(profile, bundle, allow_previous, previous_hashes) + f'''
if one_mount "$plugin"; then umount "$plugin"; fi
no_mount "$plugin"
if test -e "$plugin"; then
  regular "$plugin"
  test "$(digest "$plugin")" = {EMPTY_SHA256}
  metadata_matches "$plugin" 201 0 644 User::Home
  rm -- "$plugin"
fi
''' + "\n".join(restore) + '\n'
            + 'restart\n' + "printf 'home surface rolled back\\n'\n")


def home_rollback_script(profile: dict) -> str:
    return _home_rollback_script(profile, SURFACE_HASHES, _runtime_functions(), _mutation_context(), True)


def _previous_home_rollback_script(profile: dict) -> str:
    return _home_rollback_script(profile, PREVIOUS_SURFACE_HASHES, _runtime_functions(),
                                 _mutation_context(), True, FORMER_PREVIOUS_SURFACE_HASHES)


def _former_home_rollback_script(profile: dict) -> str:
    return _home_rollback_script(profile, FORMER_PREVIOUS_SURFACE_HASHES,
                                 _previous_runtime_functions(), _previous_mutation_context())


def _prepared_surface_manifest(state_directory: Path) -> Path:
    return state_directory / "home" / "surface-manifest.json"


def _replace_prepared_surface_manifest(state_directory: Path, profile: dict) -> None:
    _replace_private_file(_prepared_surface_manifest(state_directory), _manifest_bytes(profile))


def _surface_preflight() -> str:
    lines = [_surface_header(), 'absent "$mutation_lock"\n', _legacy_clean_guards(), f'''absent "$p"
test -d "$data"; test ! -L "$data"
test -d {SURFACE_DLL.rsplit('/', 1)[0]}
absent "$plugin"; no_mount "$plugin"
for command in sha256sum stat mount umount chsmack chown mktemp cp mv ls ps kill od tr grep; do command -v "$command" >/dev/null; done
mv_help=$(mv --help 2>&1)
case "$mv_help" in *-T*) ;; *) exit 78 ;; esac
ps -eo pid,args >/dev/null
parent_id=$(identity "$data")
parent_metadata=$(stat -c '%u|%g|%a' "$data")
parent_label=$(label "$data")
printf 'HOME_PARENT=%s|%s|%s\\n' "$parent_id" "$parent_metadata" "$parent_label"
''']
    for name in SURFACE_FILES:
        lines.append(f'''target="$data/{name}"
test ! -L "$target"
if test -e "$target"; then
  regular "$target"
  file_digest=$(digest "$target"); file_id=$(identity "$target")
  file_metadata=$(stat -c '%u|%g|%a' "$target"); file_label=$(label "$target")
  printf 'HOME_ORIGINAL={name}|%s|%s|%s|%s\\n' "$file_digest" "$file_id" "$file_metadata" "$file_label"
else
  printf 'HOME_ORIGINAL={name}|absent\\n'
fi
''')
    return "\n".join(lines) + "printf 'Home surface preflight verified\\n'\n"


def _parse_metadata_fields(fields: list[str], original: bool = False) -> dict:
    if len(fields) != (6 if original else 5):
        raise HomeError("Home preflight returned invalid metadata fields")
    try:
        identity, uid, gid, mode, label = fields[-5:]
        value = {"identity": identity, "uid": int(uid), "gid": int(gid), "mode": mode, "label": label}
        if original:
            value["sha256"] = fields[0]
        return _validate_metadata(value, original)
    except ValueError as exc:
        raise HomeError("Home preflight returned invalid numeric metadata") from exc


def prepare_home(transport: TlsRootTransport, state_directory: Path, dotnet: str = "dotnet") -> None:
    preflight_host(dotnet)
    manifest = _prepared_surface_manifest(state_directory)
    if manifest.exists():
        raise HomeError(f"refusing to replace existing Home surface preparation: {manifest}")
    output = transport.run(_surface_preflight())
    if "Home surface preflight verified" not in output:
        raise HomeError("Home surface preflight returned an unexpected result")
    originals, parent = {}, None
    for line in output.splitlines():
        if line.startswith("HOME_PARENT="):
            if parent is not None:
                raise HomeError("Home preflight returned duplicate parent metadata")
            parent = _parse_metadata_fields(line[len("HOME_PARENT="):].split("|"))
        elif line.startswith("HOME_ORIGINAL="):
            name, *fields = line[len("HOME_ORIGINAL="):].split("|")
            if name in originals or name not in SURFACE_FILES:
                raise HomeError("Home preflight returned duplicate or unknown originals")
            originals[name] = None if fields == ["absent"] else _parse_metadata_fields(fields, True)
    data = _manifest_bytes(_profile(originals, parent))
    manifest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(manifest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


def _script_payloads(profile: dict) -> dict[str, bytes]:
    profile = _validate_profile(profile)
    if profile["bundle"] == SURFACE_HASHES:
        apply = home_apply_script(profile)
        rollback = home_rollback_script(profile)
    elif profile["bundle"] == PREVIOUS_SURFACE_HASHES:
        apply = _previous_home_apply_script(profile)
        rollback = _previous_home_rollback_script(profile)
    else:  # _validate_profile keeps this branch unreachable and explicit.
        raise HomeError("Home surface manifest does not match this release")
    return {"home-apply.sh": apply.encode(), "home-rollback.sh": rollback.encode(),
            "home-postrollback.sh": _rollback_postconditions(profile).encode()}


def _former_script_payloads(profile: dict) -> dict[str, bytes]:
    profile = _validate_profile(profile, FORMER_PREVIOUS_SURFACE_HASHES)
    return {
        "home-apply.sh": _former_home_apply_script(profile).encode(),
        "home-rollback.sh": _former_home_rollback_script(profile).encode(),
        "home-postrollback.sh": _rollback_postconditions(profile).encode(),
    }


def _validate_script_payload_lines(payloads: dict[str, bytes]) -> str:
    return "".join(
        f'regular "$p/{name}"; test -r "$p/{name}"; test "$(stat -c \'%u:%g:%a\' "$p/{name}")" = 0:0:700; test "$(digest "$p/{name}")" = {_sha(data)}\n'
        for name, data in payloads.items()
    )


def _validate_script_lines(profile: dict) -> str:
    return _validate_script_payload_lines(_script_payloads(profile))


def _manifest_check(profile: dict, bundle: dict[str, str] | None = None) -> str:
    data = (_manifest_bytes(profile) if bundle is None else
            (json.dumps(_validate_profile(profile, bundle), sort_keys=True) + "\n").encode())
    return f'regular "$p/manifest.json"; test "$(digest "$p/manifest.json")" = {_sha(data)}\n'


def _upgrade_install_action(predecessor: dict, profile: dict, payloads: dict[str, bytes],
                            token: str, stage: str) -> str:
    previous = stage + ".previous"
    checks = "".join(
        f'regular {stage}/{name}; test "$(digest {stage}/{name})" = {_sha(data)}\n'
        for name, data in payloads.items()
    )
    prepared_checks = "".join(
        f'regular {stage}/{name}; test "$(digest {stage}/{name})" = {_sha(data)}\n'
        for name, data in payloads.items() if name != "theme"
    )
    prepared_checks += f'''regular {stage}/theme
case "$(cat {stage}/theme)" in {'|'.join(PREVIOUS_SURFACE_THEMES)}) ;; *) exit 78 ;; esac
test "$(cat {stage}/theme)" = "$upgrade_theme"
'''
    copied_backups = []
    for name, original in sorted(predecessor["originals"].items()):
        if original is None:
            copied_backups.append(f'absent "$p/originals/{name}"; absent "{stage}/originals/{name}"')
        else:
            copied_backups.extend([
                _metadata_check(f"$p/originals/{name}", original).rstrip(),
                f'cp "$p/originals/{name}" {stage}/originals/{name}',
                f'chown {original["uid"]}:{original["gid"]} {stage}/originals/{name}',
                f'chmod {original["mode"]} {stage}/originals/{name}',
                f'chsmack -a {shlex.quote(original["label"])} {stage}/originals/{name}',
                _metadata_check(f"{stage}/originals/{name}", original).rstrip(),
            ])
    predecessor_directory = (_manifest_check(predecessor) + _surface_bundle_checks(PREVIOUS_SURFACE_HASHES)
                             + _surface_original_checks(predecessor) + _validate_script_lines(predecessor))
    predecessor_live = (_surface_plugin_guard(require_readonly=False, bundle=PREVIOUS_SURFACE_HASHES)
                        + _surface_file_guards(predecessor, PREVIOUS_SURFACE_HASHES))
    current_directory = (_manifest_check(profile) + _surface_bundle_checks(SURFACE_HASHES)
                         + _surface_original_checks(profile) + _validate_script_lines(profile))
    transition_live = (_surface_plugin_guard(require_readonly=False, bundle=SURFACE_HASHES)
                       + _surface_file_guards(profile, SURFACE_HASHES, True))
    apply_hash = _sha(payloads["home-apply.sh"])
    previous_apply_hash = _sha(_script_payloads(predecessor)["home-apply.sh"])
    return (_surface_header() + _runtime_functions() + _mutation_context(token, owns=True) + f'''old_moved=0
current_installed=0
old_unmounted=0
upgrade_committed=0
upgrade_theme=
mutation_recover() {{
  if test "$upgrade_committed" = 1; then
    rm -f -- "$p/.mutation-running" {stage}/.mutation-running {previous}/.mutation-running
    test ! -e {previous}; test ! -L {previous}
    return 0
  fi
  (
    set -eu
    if test "$current_installed" = 1; then
''' + _parent_guard(profile) + current_directory + transition_live + f'''      case "$(cat "$p/theme")" in {'|'.join(PREVIOUS_SURFACE_THEMES)}) ;; *) exit 78 ;; esac
      test "$(cat "$p/theme")" = "$upgrade_theme"
      quiesce
''' + _parent_guard(profile) + current_directory + transition_live + f'''      test "$(cat "$p/theme")" = "$upgrade_theme"
      if one_mount "$plugin"; then umount "$plugin"; fi
      no_mount "$plugin"
      absent {stage}
      mv -T "$p" {stage}
    fi
    if test "$old_moved" = 1; then
      test -d {previous}; test ! -L {previous}
      absent "$p"
      mv -T {previous} "$p"
    fi
    if test "$old_moved" = 1 || test "$old_unmounted" = 1; then
''' + _parent_guard(predecessor) + predecessor_directory
            + _surface_plugin_guard(require_readonly=False, bundle=PREVIOUS_SURFACE_HASHES)
            + _surface_file_guards(profile, SURFACE_HASHES, True) + f'''      case "$upgrade_theme" in {'|'.join(PREVIOUS_SURFACE_THEMES)}) ;; *) exit 78 ;; esac
      test "$(cat "$p/theme")" = "$upgrade_theme"
      quiesce
''' + _parent_guard(predecessor) + _surface_file_guards(profile, SURFACE_HASHES, True) + f'''      publish "$p/gallery-artwork.jpg" "$data/gallery-artwork.jpg" 5001 1051 660 {CSFS_LABEL}
      publish "$p/live-tv.png" "$data/live-tv.png" 5001 1051 660 {CSFS_LABEL}
      publish "$p/theme" "$data/frame-home-theme" 5001 1051 660 {CSFS_LABEL}
      run_checked "$p/home-apply.sh" {previous_apply_hash} "$mutation_token"
''' + _parent_guard(predecessor) + _active_checks(PREVIOUS_SURFACE_HASHES) + f'''      rm -rf -- {stage}
    fi
    rm -f -- "$p/.mutation-running" {stage}/.mutation-running {previous}/.mutation-running
  )
}}
printf '%s\n' "$$" > {stage}/.mutation-running
''' + _parent_guard(predecessor) + checks + _legacy_clean_guards()
            + predecessor_directory + predecessor_live + f'''case "$(cat "$p/theme")" in {'|'.join(PREVIOUS_SURFACE_THEMES)}) ;; *) exit 78 ;; esac
upgrade_theme=$(cat "$p/theme")
mkdir -m 700 {stage}/originals
''' + "\n".join(copied_backups) + f'''
chmod 755 {stage}
chown 0:0 {stage} {stage}/ViewPluginPageFrameSurface.dll
chmod 644 {stage}/ViewPluginPageFrameSurface.dll
chsmack -a User::Home {stage} {stage}/ViewPluginPageFrameSurface.dll
chmod 700 {stage}/home-apply.sh {stage}/home-rollback.sh {stage}/home-postrollback.sh
printf '%s\n' "$upgrade_theme" > {stage}/theme
quiesce
''' + _parent_guard(predecessor) + prepared_checks + _legacy_clean_guards()
            + predecessor_directory + predecessor_live + f'''test "$(cat "$p/theme")" = "$upgrade_theme"
if one_mount "$plugin"; then umount "$plugin"; old_unmounted=1; fi
no_mount "$plugin"
absent {previous}
mv -T "$p" {previous}
old_moved=1
mv -T {stage} "$p"
current_installed=1
run_checked "$p/home-apply.sh" {apply_hash} "$mutation_token"
''' + _parent_guard(profile) + _active_checks(SURFACE_HASHES) + f'''rm -f -- "$p/.mutation-running"
rm -rf -- {previous}
test ! -e {previous}; test ! -L {previous}
upgrade_committed=1
printf 'Home surface postconditions verified\n'
''')


def _lineage_predecessor_profile(profile: dict) -> dict:
    profile = _validate_profile(profile)
    if profile["bundle"] == SURFACE_HASHES:
        return _rebundle_profile(profile, PREVIOUS_SURFACE_HASHES)
    if profile["bundle"] == PREVIOUS_SURFACE_HASHES:
        return _rebundle_profile(profile, FORMER_PREVIOUS_SURFACE_HASHES)
    raise HomeError("Home surface has no supported upgrade predecessor")


def _upgrade_reconciliation_body(profile: dict, stage: str) -> str:
    profile = _validate_profile(profile)
    predecessor = _lineage_predecessor_profile(profile)
    predecessor_bundle = predecessor["bundle"]
    predecessor_scripts = (
        _former_script_payloads(predecessor)
        if predecessor_bundle == FORMER_PREVIOUS_SURFACE_HASHES
        else _script_payloads(predecessor)
    )
    current_directory = (
        _manifest_check(profile)
        + _surface_bundle_checks(profile["bundle"])
        + _surface_original_checks(profile)
        + _validate_script_lines(profile)
    )
    predecessor_directory = (
        _manifest_check(predecessor, predecessor_bundle)
        + _surface_bundle_checks(predecessor_bundle)
        + _surface_original_checks(predecessor)
        + _validate_script_payload_lines(predecessor_scripts)
    )
    quoted_stage = shlex.quote(stage)
    quoted_previous = shlex.quote(stage + ".previous")
    return (
        _parent_guard(profile)
        + _legacy_clean_guards()
        + current_directory
        + _active_checks(profile["bundle"])
        + f'''test ! -e {quoted_stage}; test ! -L {quoted_stage}
if test -e {quoted_previous} || test -L {quoted_previous}; then
  test -d {quoted_previous}; test ! -L {quoted_previous}
  p={quoted_previous}
'''
        + _parent_guard(predecessor)
        + predecessor_directory
        + '''absent "$p/.mutation-running"
'''
        + f'''p={shlex.quote(PERSISTENT)}
  rm -rf -- {quoted_previous}
fi
test ! -e {quoted_previous}; test ! -L {quoted_previous}
p={shlex.quote(PERSISTENT)}
'''
        + _parent_guard(profile)
        + current_directory
        + _active_checks(profile["bundle"])
        + "printf 'Home upgrade reconciliation verified\\n'\n"
    )


def _reconcile_completed_upgrade(transport: TlsRootTransport, profile: dict,
                                 stage: str | None) -> None:
    if stage is None:
        return
    # Build and validate every local byte before acquiring the remote lease.
    body = _upgrade_reconciliation_body(profile, stage)
    token = _acquire_mutation(transport)
    action = _surface_header() + _mutation_context(token, owns=True) + body
    if "Home upgrade reconciliation verified" not in transport.run(action):
        raise HomeError("Home surface upgrade reconciliation returned an unexpected result")


def _advance_local_upgrade_state(state_directory: Path, prepared: dict, profile: dict,
                                 stage: str | None) -> None:
    # The prepared manifest selects the remote operation on retry, so advance it
    # before committing the journal. A failure before either write remains
    # predecessor/current reconcilable; a journal failure remains current/current
    # idempotent.
    if prepared != profile:
        _replace_prepared_surface_manifest(state_directory, profile)
    if stage is not None:
        _home_stage_journal(state_directory, stage, True)


def install_prepared_home(transport: TlsRootTransport, state_directory: Path) -> None:
    prepared = _parse_prepared_manifest(_prepared_surface_manifest(state_directory).read_bytes())
    former_upgrade = prepared["bundle"] == FORMER_PREVIOUS_SURFACE_HASHES
    if former_upgrade:
        reconciled = _rebundle_profile(prepared, PREVIOUS_SURFACE_HASHES)
        if inspect_home(transport) != "managed" or _read_surface_manifest(transport) != reconciled:
            raise HomeError(
                "former Home upgrade preparation requires the exact managed predecessor"
            )
        stage = _read_home_stage(state_directory)
        _reconcile_completed_upgrade(transport, reconciled, stage)
        _advance_local_upgrade_state(state_directory, prepared, reconciled, stage)
        return

    upgrade = prepared["bundle"] == PREVIOUS_SURFACE_HASHES
    profile = _current_profile(prepared)

    state = inspect_home(transport)
    if state == "managed":
        remote = _read_surface_manifest(transport)
        if remote == profile:
            stage = _read_home_stage(state_directory)
            _reconcile_completed_upgrade(transport, profile, stage)
            _advance_local_upgrade_state(state_directory, prepared, profile, stage)
            return
        if not upgrade or remote != prepared:
            raise HomeError("installed Home surface profile does not match this preparation")
    elif state == "recoverable":
        raise HomeError("installed Home surface is recoverable, not fully managed")
    elif upgrade:
        raise HomeError("prepared Home upgrade requires the exact managed predecessor")
    elif state != "absent":
        raise HomeError("fresh Home installation requires an absent managed surface")

    payloads = {**surface_assets(), "manifest.json": _manifest_bytes(profile), "theme": b"gallery\n", **_script_payloads(profile)}
    stage = f"/opt/frame-debloat-home-stage-{secrets.token_hex(6)}"
    _home_stage_journal(state_directory, stage, False)
    token = _acquire_mutation(transport)
    if upgrade:
        transport.run(f"set -eu; test -d {PERSISTENT}; test ! -L {PERSISTENT}; "
                      f"test ! -e {PERSISTENT}/.mutation-running; test ! -e {LEGACY_PERSISTENT}; "
                      f"test ! -e {stage}.previous; test ! -L {stage}.previous; "
                      f"mkdir -m 700 {stage}; printf 'pending\\n' > {stage}/.mutation-running")
    else:
        transport.run(f"set -eu; test ! -e {PERSISTENT}; test ! -L {PERSISTENT}; test ! -e {LEGACY_PERSISTENT}; "
                      f"mkdir -m 700 {stage}; printf 'pending\\n' > {stage}/.mutation-running")
    try:
        for name, data in payloads.items():
            write_remote_file(transport, f"{stage}/{name}", data)
        if upgrade:
            action = _upgrade_install_action(prepared, profile, payloads, token, stage)
            if "Home surface postconditions verified" not in transport.run(action):
                raise HomeError("Home surface upgrade returned an unexpected result")
            _advance_local_upgrade_state(state_directory, prepared, profile, stage)
            return
        checks = "".join(f'regular {stage}/{name}; test "$(digest {stage}/{name})" = {_sha(data)}\n' for name, data in payloads.items())
        backups = []
        for name, original in sorted(profile["originals"].items()):
            if original is None:
                backups.append(f'absent "$data/{name}"')
            else:
                backups.append(_metadata_check(f"$data/{name}", original, identity=True))
                backups.append(f'cp "$data/{name}" {stage}/originals/{name}')
                backups.append(f'chown {original["uid"]}:{original["gid"]} {stage}/originals/{name}')
                backups.append(f'chmod {original["mode"]} {stage}/originals/{name}')
                backups.append(f'chsmack -a {shlex.quote(original["label"])} {stage}/originals/{name}')
                backups.append(_metadata_check(f"{stage}/originals/{name}", original))
        apply_hash = _sha(payloads["home-apply.sh"])
        rollback_hash = _sha(payloads["home-rollback.sh"])
        post_hash = _sha(payloads["home-postrollback.sh"])
        action = (_surface_header() + _runtime_functions() + _mutation_context(token, owns=True) + f'''installed=0
mutation_recover() {{
  retained_rc=0
  if test "$installed" = 1; then
    run_checked "$p/home-rollback.sh" {rollback_hash} "$mutation_token"
    rollback_rc=$?
    run_checked "$p/home-postrollback.sh" {post_hash}
    post_rc=$?
    if test "$rollback_rc" = 0 && test "$post_rc" = 0; then
      rm -rf -- "$p" || retained_rc=1
    else
      printf 'Home surface recovery requires the retained managed backups\\n' >&2
      retained_rc=1
    fi
  fi
  rm -f -- "$p/.mutation-running" {stage}/.mutation-running || retained_rc=1
  return "$retained_rc"
}}
printf '%s\\n' "$$" > {stage}/.mutation-running
''' + _parent_guard(profile) + checks + _legacy_clean_guards() + f'''absent "$p"; absent "$plugin"; no_mount "$plugin"
mkdir -m 700 {stage}/originals
quiesce
''' + _parent_guard(profile) + _legacy_clean_guards()
                  + 'absent "$p"; absent "$plugin"; no_mount "$plugin"\n' + "\n".join(backups) + f'''
chmod 755 {stage}
chown 0:0 {stage} {stage}/ViewPluginPageFrameSurface.dll
chmod 644 {stage}/ViewPluginPageFrameSurface.dll
chsmack -a User::Home {stage} {stage}/ViewPluginPageFrameSurface.dll
chmod 700 {stage}/home-apply.sh {stage}/home-rollback.sh {stage}/home-postrollback.sh
absent "$p"
mv -T {stage} "$p"
installed=1
run_checked "$p/home-apply.sh" {apply_hash} "$mutation_token"
''' + _parent_guard(profile) + _active_checks() + '''rm -f -- "$p/.mutation-running"
printf 'Home surface postconditions verified\n'
''')
        if "Home surface postconditions verified" not in transport.run(action):
            raise HomeError("Home surface install returned an unexpected result")
        _home_stage_journal(state_directory, stage, True)
    except BaseException:
        # A lost transport cannot prove its remote writer has stopped. Keep the
        # journal and staging marker for explicit reconciliation on the next run.
        raise


def install_home(transport: TlsRootTransport, state_directory: Path, dotnet: str = "dotnet") -> None:
    prepare_home(transport, state_directory, dotnet)
    install_prepared_home(transport, state_directory)


def _read_surface_manifest(transport: TlsRootTransport) -> dict:
    return _parse_manifest(read_remote_file(transport, f"{PERSISTENT}/manifest.json", 32768))


def inspect_home(transport: TlsRootTransport) -> str:
    output = transport.run(_surface_header() + f'''absent "$mutation_lock"
test ! -L "$p"; test ! -L {LEGACY_PERSISTENT}
if test -e "$p"; then
  test -d "$p"; test ! -e {LEGACY_PERSISTENT}
  absent "$p/.mutation-running"
  absent "$mutation_lock"
  printf 'HOME_FORMAT=surface\\n'
elif test -e {LEGACY_PERSISTENT}; then
  absent "$mutation_lock"
  printf 'HOME_FORMAT=legacy\\n'
else
  absent "$plugin"; no_mount "$plugin"
''' + _legacy_clean_guards() + '''  absent "$mutation_lock"
  printf 'HOME_FORMAT=absent\n'
fi
''')
    if output.strip() == "HOME_FORMAT=absent":
        return "absent"
    if output.strip() == "HOME_FORMAT=legacy":
        if _inspect_legacy_home(transport) not in ("legacy", "managed"):
            raise HomeError("legacy Home state changed during inspection")
        return "legacy"
    if output.strip() != "HOME_FORMAT=surface":
        raise HomeError("Home state inspection returned an unexpected result")
    profile = _read_surface_manifest(transport)
    bundle = profile["bundle"]
    themes = _surface_themes(bundle)
    allow_previous = bundle == SURFACE_HASHES
    command = (_surface_header() + 'absent "$mutation_lock"\n' + _parent_guard(profile) + _legacy_clean_guards()
               + _manifest_check(profile) + _surface_bundle_checks(bundle)
               + _surface_original_checks(profile) + _validate_script_lines(profile)
               + _surface_plugin_guard(require_readonly=False, bundle=bundle)
               + _surface_file_guards(profile, bundle, allow_previous) + f'''
theme=$(cat "$p/theme")
case "$theme" in {'|'.join(themes)}) ;; *) exit 78 ;; esac
if no_mount "$plugin"; then
  absent "$mutation_lock"
  printf 'HOME_STATE=recoverable\\n'
  exit 0
fi
''' + 'if /bin/sh -c ' + shlex.quote(_surface_header() + _parent_guard(profile) + _active_checks(bundle))
               + " >/dev/null 2>&1; then absent \"$mutation_lock\"; printf 'HOME_STATE=managed\\n'; else absent \"$mutation_lock\"; printf 'HOME_STATE=recoverable\\n'; fi\n")
    result = transport.run(command).strip()
    if result == "HOME_STATE=managed":
        return "managed"
    if result == "HOME_STATE=recoverable":
        return "recoverable"
    raise HomeError("Home surface verification returned an unexpected result")


def get_home_theme(transport: TlsRootTransport) -> str:
    state = inspect_home(transport)
    if state == "legacy":
        raise HomeError("legacy Home overlay must be rolled back and reinstalled before theme switching")
    if state not in ("managed", "recoverable"):
        raise HomeError("Home themes require an installed managed Home surface")
    profile = _read_surface_manifest(transport)
    themes = _surface_themes(profile["bundle"])
    command = (_surface_header() + 'absent "$mutation_lock"\n' + _parent_guard(profile) + f'''regular "$data/frame-home-theme"
theme=$(cat "$data/frame-home-theme")
absent "$mutation_lock"
case "$theme" in {'|'.join(themes)}) printf 'HOME_THEME=%s\\n' "$theme" ;; *) exit 78 ;; esac
''')
    result = transport.run(command).strip()
    if result not in tuple(f"HOME_THEME={theme}" for theme in themes):
        raise HomeError("Home theme query returned an unexpected result")
    return result.split("=", 1)[1]


def set_home_theme(transport: TlsRootTransport, theme: str) -> None:
    if theme not in THEMES:
        raise HomeError(f"unknown Home theme: {theme}")
    previous = get_home_theme(transport)
    profile = _read_surface_manifest(transport)
    bundle = profile["bundle"]
    if theme not in _surface_themes(bundle):
        raise HomeError(f"Home theme is not supported by the installed bundle: {theme}")
    allow_previous = bundle == SURFACE_HASHES
    apply_hash = _sha(_script_payloads(profile)["home-apply.sh"])
    token = _acquire_mutation(transport)
    command = (_surface_header() + _runtime_functions() + _mutation_context(token, owns=True) + _parent_guard(profile)
               + _validate_script_lines(profile) + f'''
previous={shlex.quote(previous)}
changed=0
changed_identity=
published_identity=
mutation_recover() {{
  if test "$changed" = 1; then
    # The child has its own strict shell and shares this operation's lock token.
    /bin/sh "$p/theme-restore.sh" "$mutation_token" "${{changed_identity:-$published_identity}}"
    restored=$?
    if test "$restored" -ne 0; then
      printf 'Theme recovery is unproven; managed backups retained\\n' >&2
      return 1
    fi
  fi
  return 0
}}
quiesce
''' + _parent_guard(profile) + _surface_file_guards(profile, bundle, allow_previous) + f'''
test "$(cat "$data/frame-home-theme")" = "$previous"
printf '%s\\n' {shlex.quote(theme)} > "$p/theme.next"
changed=1
publish "$p/theme.next" "$data/frame-home-theme" 5001 1051 660 {CSFS_LABEL}
changed_identity=$published_identity
mv -T "$p/theme.next" "$p/theme"
run_checked "$p/home-apply.sh" {apply_hash} "$mutation_token"
''' + _active_checks(bundle) + f'''test "$(cat "$data/frame-home-theme")" = {shlex.quote(theme)}
printf 'HOME_THEME={theme}\\n'
''')
    # The restore script only owns the exact value installed by this invocation.
    restore = (_surface_header() + _runtime_functions() + _mutation_context() + _parent_guard(profile) + f'''quiesce
''' + _parent_guard(profile) + f'''regular "$data/frame-home-theme"
test "$(cat "$data/frame-home-theme")" = {shlex.quote(theme)}
test -n "$1"; test "$(identity "$data/frame-home-theme")" = "$1"
metadata_matches "$data/frame-home-theme" 5001 1051 660 {CSFS_LABEL}
printf '%s\\n' {shlex.quote(previous)} > "$p/theme.restore"
publish "$p/theme.restore" "$data/frame-home-theme" 5001 1051 660 {CSFS_LABEL}
mv -T "$p/theme.restore" "$p/theme"
run_checked "$p/home-apply.sh" {apply_hash} "$mutation_token"
''' + _active_checks(bundle) + f'test "$(cat "$data/frame-home-theme")" = {shlex.quote(previous)}\n')
    # Store the bounded recovery program privately; validate it before execution.
    write_remote_file(transport, f"{PERSISTENT}/theme-restore.sh", restore.encode())
    command = command.replace('/bin/sh "$p/theme-restore.sh"', f'run_checked "$p/theme-restore.sh" {_sha(restore.encode())}')
    if f"HOME_THEME={theme}" not in transport.run(command):
        raise HomeError("Home theme switch returned an unexpected result")


def rollback_home(transport: TlsRootTransport) -> None:
    state = inspect_home(transport)
    if state == "absent":
        return
    if state == "legacy":
        token = _acquire_mutation(transport)
        _rollback_legacy_home(transport, token)
        return
    profile = _read_surface_manifest(transport)
    scripts = _script_payloads(profile)
    token = _acquire_mutation(transport)
    command = (_surface_header() + _runtime_functions() + _mutation_context(token, owns=True) + _parent_guard(profile)
               + 'stop_started=1\n'
               + f'run_checked "$p/home-rollback.sh" {_sha(scripts["home-rollback.sh"])} "$mutation_token"\n'
               + f'run_checked "$p/home-postrollback.sh" {_sha(scripts["home-postrollback.sh"])}\n'
               + 'rm -rf -- "$p"\n' + "printf 'Home surface rolled back\\n'\n")
    if "Home surface rolled back" not in transport.run(command):
        raise HomeError("Home surface rollback returned an unexpected result")
