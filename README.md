# Samsung Frame Debloat

An experimental, dry-run-first installer for Samsung TVs with the same Tizen 9 and ARMv7 platform used by the Frame we tested. It verifies the television, uses the SDB filename-injection and signed-archive path to obtain root for the current boot, creates fresh per-TV mutual-TLS credentials, and applies the same advertising, analytics, TV Plus, Remote PC, and Home cleanup used on the research TV.

**This repository is private while the installer is being prepared for a second-device test.** The research TV proved each underlying stage, but this newly combined installer has not yet been run from stock state on a second television.

## Compatibility gate

Model and firmware are observed and recorded, but they are not allowlisted. Every modifying run requires these capabilities:

| Field | Required value |
| --- | --- |
| Operating system | Tizen 9.0 |
| Architecture | `armv7l` |
| SDB identity | A valid `device::MODEL::0` banner whose model matches the public TV identity |
| Root context | `System::Privileged` |
| Home profile | Exact recognized hashes for `CompHome.dll`, `CompTerra.dll`, and `CompTerra.ni.dll` |

The only physically tested reference is `QN55LS03FAFXZA` on `T-PTMFAKUC-0090-1301.0`. Other models and firmware can proceed when the runtime checks pass. The installer still refuses a hostname, public address, cross-endpoint identity mismatch, incompatible platform, unknown Home assembly profile, occupied root port, incomplete credential set, or failed postcondition. Existing install state remains bound to the model and firmware recorded for that transaction so it cannot be replayed against a different TV at the same IP address.

## What it does

The complete service and package change list is in [`frame_debloat/manifest.json`](frame_debloat/manifest.json):

- Disables nine selected Samsung advertising, analytics, ACR, TV Plus, Remote PC, and Workspace application IDs without uninstalling them.
- Installs three exact condition blockers for four advertising and TV Plus services.
- Masks the Remote PC service and D-Bus trigger for the current boot.
- Reads the exact stock `CompHome.dll` and `CompTerra.dll` from the owner's TV, verifies their firmware hashes, and patches them locally. Samsung assemblies are never shipped in this repository.
- Replaces the large Home advertising banner with the included landscape image.
- Keeps the app launcher and Continue Playing row while hiding the verified TV Plus Recommendation and Top Picks rows.
- Keeps apps visible on entry and generates distinct, switchable `gallery` and `cinema` native Home layouts with matching icon treatments.
- Moves the exact verified `CompTerra.ni.dll` to a managed backup because that native image otherwise bypasses the patched row filter.
- Saves the original app, blocker, and mask state for guarded rollback.

Art Mode, SmartThings, the Samsung Store, normal streaming apps, the launcher, and Continue Playing are not selected for removal.

The UI filter changes what Home renders. It does not prove that Home stopped requesting the underlying recommendation payload. Security reporting, emergency logging, and ordinary system logs are not disabled because the research did not establish that they were advertising or tracking components.

## Before running it

You need:

- A Samsung TV on a private network you control that reports Tizen 9.0 and ARMv7 over SDB.
- Python 3.10 or newer.
- A .NET 8 or newer desktop runtime for the local Home patcher.
- Developer Mode enabled on the TV, with the Host PC IP set to this computer's private IPv4 address, followed by a full TV restart.
- Physical access to the TV settings in case Developer Mode needs to be restored.

Do not forward SDB port 26101 or root port 26446 through a router.

## Simple run

Create an isolated Python environment and install the local package:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
```

The simple script is a dry run by default and makes no network connection:

```sh
.venv/bin/python debloat.py --tv 192.168.1.50
```

After reviewing the plan and [`docs/SAFETY.md`](docs/SAFETY.md), run the installer explicitly:

```sh
.venv/bin/python debloat.py --tv 192.168.1.50 --apply
```

The modifying run:

1. Reads and records the public model and firmware identity.
2. Verifies that SDB reports the same model, Tizen 9.0, and ARMv7.
3. Generates a fresh server and client certificate set under `~/.local/share/samsung-frame-debloat/TV_IP/`.
4. Uploads a checksum-pinned managed helper and a one-use signed root action.
5. Starts an mTLS root service on TCP 26446 and pins its server certificate.
6. Captures the cleanup baseline.
7. Downloads and locally patches a recognized Home assembly profile without changing Home.
8. Applies and verifies the manifest.
9. Installs the prepared Home overlay and verifies its hashes, mounts, and native-image state.

The client private key remains on the owner's computer. The server key is placed only on that TV. A client without the generated certificate is rejected. After the technical checks pass, visually confirm the banner, launcher, Continue Playing, remote navigation, Art Mode, and SmartThings.

## Home themes

`gallery` is the default. It puts a large app launcher directly below the landscape hero, followed by Continue Playing. `cinema` puts Continue Playing first and keeps a compact app shelf visible along the bottom edge. Both retain Samsung's native app launching and resume behavior.

Preview a change without contacting the TV:

```sh
.venv/bin/frame-debloat theme --tv 192.168.1.50 --set cinema
```

Apply either theme through the pinned root transport:

```sh
.venv/bin/frame-debloat theme --tv 192.168.1.50 --set cinema --apply
.venv/bin/frame-debloat theme --tv 192.168.1.50 --set gallery --apply
```

Theme changes use read-only bind mounts for a locally generated Home assembly pair and the verified local icon cache. Samsung assemblies are generated from the owner's exact stock files and are not included in the repository. The switch does not edit application packages, launcher identities, or launch actions. It verifies both DLLs and every selected icon, records the selected theme, restarts only Home, and restores the previous complete theme if applying the new one fails.

An installation made with the earlier private single-layout build is recognized only for guarded rollback. Roll it back with that TV's pinned local state, then install this version before switching layouts.

`gallery` uses distinct full-color service cards with a cool frame. `cinema` uses ivory marks on black cards with bronze frames. Both replace Samsung's small generic Live TV glyph with a larger screen-and-play mark and red live indicator.

## Status and rollback

While the current-boot root service is available:

```sh
.venv/bin/frame-debloat status --tv 192.168.1.50
.venv/bin/frame-debloat rollback --tv 192.168.1.50
.venv/bin/frame-debloat rollback --tv 192.168.1.50 --execute
```

If the TV has rebooted and the current-boot root listener is gone, recover only
the pinned root transport first, then run status or rollback. This preserves the
original install journal and immutable baseline:

```sh
.venv/bin/frame-debloat recover-root --tv 192.168.1.50
.venv/bin/frame-debloat recover-root --tv 192.168.1.50 --apply
```

Rollback first verifies all tracked objects. It then removes the Home overlays, restores the verified native image, restores each application's recorded enabled or disabled state, removes only blockers and masks created by this transaction, and leaves root available for recovery.

After rollback has completed, a separate dry-run-first command removes the root listener and its TV-side credentials:

```sh
.venv/bin/frame-debloat uninstall --tv 192.168.1.50
.venv/bin/frame-debloat uninstall --tv 192.168.1.50 --execute
```

Uninstall rechecks the recorded transaction identity, baseline, stock Home hashes and mounts, bootstrap staging paths, root directory contents, file hashes, modes, ownership, running unit, and process ID. It then schedules a delayed one-shot finalizer so the TLS command can return before its own service is stopped. The finalizer removes the runtime unit and exact root files, confirms port 26446 is no longer listening, and writes a token-bound receipt to owner-readable SDK staging. The computer retrieves and validates that receipt over SDB before recording completion. Local credentials, journals, baseline, and the receipt are retained as private recovery evidence.

## Current limitation: reboot persistence

This release establishes root and the Home overlays for the **current boot**. The application disable flags, condition blockers, managed Home payload, and native-image backup are persistent, but the runtime masks, bind mounts, and mTLS root service disappear at reboot. `recover-root` restores authenticated access so the guarded rollback can also recognize and restore that rebooted Home state.

The research TV has an owner-user boot helper that successfully restored root and Home across earlier physical power cycles. A later SMACK-label correction passed a same-boot replay but has not had another changed-boot-ID test. That device-specific boot helper is therefore not enabled by this first public installer. The full uninstall is implemented and covered by offline transaction tests, but has not been run on the research TV or a second device. The next release gate is a clean second-device install followed by a physical reboot, rollback, interrupted-install recovery, and full uninstall.

## Privacy choices still use Samsung's UI

On the tested TV these were under **Settings → General & Privacy → Terms & Privacy → Privacy Choices**. The owner enabled **Do Not Sell or Share My Personal Information** and withdrew the optional Viewing Information, Interest-Based Advertising, and Art Store agreements. Menu names can vary by region, so the installer does not click these consent choices automatically.

The Samsung TV Plus launcher icon was removed through its normal long-press menu. This script disables its selected apps and services but does not automate that UI action.

## Tests

All automated tests are offline:

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover -s tests -v
```

The suite covers the capability manifest, dynamic public/SDB identity binding, dry-run behavior, private-address gate, packaged asset hashes, certificate permissions and pinning, filename bound, the generated TLS shell and client end to end on localhost, Home preparation before cleanup mutation, shell syntax, postconditions, two-pass baseline rollback, delayed uninstall generation, receipt validation, and resumable uninstall journaling.

See [`docs/ROOT.md`](docs/ROOT.md) for the root chain and [`docs/SAFETY.md`](docs/SAFETY.md) for the failure and recovery boundaries.
