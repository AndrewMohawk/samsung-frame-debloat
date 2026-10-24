# Samsung Frame Debloat

An experimental, dry-run-first installer for Samsung TVs with the same Tizen 9 and ARMv7 platform used by the Frame we tested. It verifies the television, uses the SDB filename-injection and signed-archive path to obtain root for the current boot, creates fresh per-TV mutual-TLS credentials, and applies the same advertising, analytics, TV Plus, Remote PC, and Home cleanup used on the research TV.

**Private pre-release.** On the owned reference TV, this repository's installer migrated the recorded legacy Home overlay to the source-owned plugin and verified the resulting managed state. A real Gallery-to-Cinema switch was also verified on the TV. These same-boot results do not prove reboot or physical power-cycle persistence, a clean install on a second device, or compatibility with any other firmware.

## Compatibility gate

Model and firmware are observed and recorded, but they are not allowlisted. Every modifying run requires these capabilities:

| Field | Required value |
| --- | --- |
| Operating system | Tizen 9.0 |
| Architecture | `armv7l` |
| SDB identity | A valid `device::MODEL::0` banner whose model matches the public TV identity |
| Root context | `System::Privileged` |
| Home surface | Expected native plugin and CSFS data paths, no existing plugin at the managed loader path, and checksum-verified owner payload |

The only physically tested reference is `QN55LS03FAFXZA` on `T-PTMFAKUC-0090-1301.0`. Runtime gates prevent known mismatches; they do not establish broad model or firmware compatibility. The installer still refuses a hostname, public address, cross-endpoint identity mismatch, incompatible platform, conflicting Home surface state, occupied root port, incomplete credential set, or failed postcondition. Existing install state remains bound to the model and firmware recorded for that transaction so it cannot be replayed against a different TV at the same IP address.

## What it does

The complete service and package change list is in [`frame_debloat/manifest.json`](frame_debloat/manifest.json):

- Disables nine selected Samsung advertising, analytics, ACR, TV Plus, Remote PC, and Workspace application IDs without uninstalling them.
- Installs three exact condition blockers for four advertising and TV Plus services.
- Masks the Remote PC service and D-Bus trigger for the current boot.
- Supplies an owner-built native Home page plugin with source-owned NUI layouts, cards and focus handling.
- Reuses Samsung's native page models and entity data for installed apps and Continue Watching.
- Keeps apps visible in both the artwork-led `gallery` layout and the programme-led `cinema` layout.
- Leaves Samsung's left navigation rail available for Art Mode, SmartThings and the rest of the stock shell.
- Retains recognition and guarded rollback of earlier private patched-assembly Home installations.
- Saves the original app, blocker, and mask state for guarded rollback.

Art Mode, SmartThings, the Samsung Store and normal streaming apps are not selected for removal. Art Mode and SmartThings were user-confirmed working on the reference TV with the stock navigation rail preserved.

The new page changes what Home renders and still reuses Samsung's native data path. It does not prove that Home stopped requesting the underlying recommendation payload. Security reporting, emergency logging, and ordinary system logs are not disabled because the research did not establish that they were advertising or tracking components.

## Before running it

You need:

- A Samsung TV on a private network you control that reports Tizen 9.0 and ARMv7 over SDB.
- Python 3.10 or newer.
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
7. Verifies the packaged source-owned plugin and the TV's Home surface prerequisites, recording any original artwork and theme files before changing Home.
8. Applies and verifies the manifest.
9. Installs the prepared Home page plugin with a read-only bind mount, publishes its artwork and theme file, and verifies the managed payload and mount state.

The client private key remains on the owner's computer. The server key is placed only on that TV. A client without the generated certificate is rejected. After the technical checks pass, visually confirm Gallery and Cinema, native app launching, Continue Watching resume, remote navigation, Art Mode and SmartThings.

## Source-owned Home page

The page is a native NUI plugin with internal assembly name `Frame.PageSurface`. Samsung loads it from `ViewPluginPageFrameSurface.dll` in the existing page plugin directory. Its `Tizen.TV.Service.ViewPlugin.Page.Factory` implementation registers `TabMediaLayer` version 22 over the stock version 21. The normal path hosts the repository-owned surface directly from `PageViewBase`, while retaining Samsung's `NewPageModel` and nested `MultiViewModel` data. `TabMediaView` is constructed only as a lazy failure fallback. The visible Gallery and Cinema page trees, cards and remote focus behavior are maintained in this repository's source.

`gallery` gives the landscape artwork most of the screen, with apps and Continue Watching side by side along the bottom. `cinema` uses the selected programme's artwork, title and saved progress above a Continue Watching row, with an app shelf along the bottom. Apps are visible on entry in both layouts. The on-page remote control switches themes; a real Gallery-to-Cinema switch was verified on the reference TV.

`NativeActionBinding` validates the component identity before forwarding the original entity identifiers to Samsung's native selection handler. Live tests opened the HBO Max profile chooser, opened Live TV's tuner screen, and resumed *Slow Horses* from Continue Watching at its saved position. The tuner showed no signal, so that test establishes launch behavior rather than reception. Other apps and resume targets need their own checks.

The wheel contains the owner-built plugin DLL, Gallery artwork and Live TV icon. Samsung reference assemblies and debug symbols are excluded. The earlier private DLL-pair and icon-overlay themes are legacy states for guarded recovery; they are not the architecture of this page.

Version 0.5.1 includes a guarded in-place migration for the exact source-owned Home bundle shipped by 0.5.0. The migration verifies that predecessor's manifest, assets, retained scripts, original-file backups, metadata, live files and mount before replacing it. Any other old or modified bundle is rejected, and a failed migration restores and reapplies the verified predecessor.

### Controlled renderer-restart profile

The final profile measured the packaged plugin with SHA-256 `644231addf148e6a7bf503dcfbe59695dcaa598aedb1c89a21c09b2c046be6fe`. It compared Samsung's stock Home surface with the managed surface on one reference TV and one boot. The stock condition restored only Samsung's Home surface; every other debloat control stayed active.

Two mirrored blocks ran managed–stock–stock–managed and then stock–managed–managed–stock. Each of the eight phases discarded one warmup and kept four measured cold CSFS restarts, producing sixteen measured samples per condition.

| Endpoint | Stock median (Tukey IQR; range) | Managed median (Tukey IQR; range) | Stock − managed |
| --- | ---: | ---: | ---: |
| Start dispatch → `app_launcher` return | 592 ms (531–704; 345–1,391) | 582 ms (545–684; 417–770) | +10 ms |
| Return → first sole-opaque CSFS observation | 2,268 ms (1,939–2,337; 1,361–2,680) | 1,829 ms (1,641–1,931; 1,331–2,060) | +439 ms |
| Start dispatch → first sole-opaque CSFS observation | 2,838 ms (2,763–2,926; 2,283–3,076) | 2,372 ms (2,302–2,498; 2,029–2,791) | **+466 ms** |
| Endpoint CSFS + HomeMedia PSS | 115,559 kB (114,111–128,544; 111,518–137,622) | 110,895 kB (108,993–129,261; 104,576–155,721) | +4,664 kB |

The revised managed surface reached the first sole-opaque observation 466 ms earlier at the aggregate median, a 16.4% reduction relative to stock. Both complete-block differences and all four adjacent mirrored pairs favoured managed at that endpoint. Launcher-return medians differed by 10 ms; most of the timing difference appeared after return in the renderer path. The overlapping PSS ranges and four HomeMedia process episodes per condition do not support a strong general memory claim.

These are descriptive results from one television, firmware and boot. The endpoint is the first compositor query which observed freshly launched CSFS as the only opaque top-level window; it is an observation upper bound rather than final pixels or input readiness. See [the benchmark protocol and interpretation limits](benchmarks/README.md) for the exact reset, identity, restoration and metric definitions. Private raw evidence stays outside Git.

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

Rollback first verifies all tracked objects. For the new page, it removes the plugin mount and owned loader file and restores the recorded original artwork and theme files. Earlier private patched-assembly installations use their separate guarded recovery path, including restoration of the verified native image. Rollback also restores each application's recorded enabled or disabled state, removes only blockers and masks created by this transaction, and leaves root available for recovery.

After rollback has completed, a separate dry-run-first command removes the root listener and its TV-side credentials:

```sh
.venv/bin/frame-debloat uninstall --tv 192.168.1.50
.venv/bin/frame-debloat uninstall --tv 192.168.1.50 --execute
```

Uninstall rechecks the recorded transaction identity, baseline, stock Home hashes and mounts, bootstrap staging paths, root directory contents, file hashes, modes, ownership, running unit, and process ID. It then schedules a delayed one-shot finalizer so the TLS command can return before its own service is stopped. The finalizer removes the runtime unit and exact root files, confirms port 26446 is no longer listening, and writes a token-bound receipt to owner-readable SDK staging. The computer retrieves and validates that receipt over SDB before recording completion. Local credentials, journals, baseline, and the receipt are retained as private recovery evidence.

## Current limitation: reboot persistence

This private installer establishes root and the Home changes for the **current boot**. The application disable flags, condition blockers and managed plugin payload are persistent, but runtime masks, the plugin bind mount and the mTLS root service disappear at reboot. The plugin mount is required for the page to load; persistent payload files alone do not establish reboot persistence. `recover-root` restores authenticated access so the guarded rollback can also recognize and restore that rebooted Home state.

The live repository-installer migration, managed-state verification, and Gallery-to-Cinema switch were all same-boot checks. No reboot or physical power cycle has verified the final source-owned plugin revision. The research TV has an owner-user boot helper that successfully restored earlier root and Home revisions across earlier physical power cycles. A later SMACK-label correction passed a same-boot replay but has not had another changed-boot-ID test. That device-specific boot helper is therefore not enabled by this private installer. The full uninstall is implemented and covered by offline transaction tests, but has not been run on the research TV or a second device. The next release gate is a clean second-device install followed by a physical reboot, rollback, interrupted-install recovery, and full uninstall.

## Privacy choices still use Samsung's UI

On the tested TV these were under **Settings → General & Privacy → Terms & Privacy → Privacy Choices**. The owner enabled **Do Not Sell or Share My Personal Information** and withdrew the optional Viewing Information, Interest-Based Advertising, and Art Store agreements. Menu names can vary by region, so the installer does not click these consent choices automatically.

The Samsung TV Plus launcher icon was removed through its normal long-press menu. This script disables its selected apps and services but does not automate that UI action.

## Tests

All automated tests are offline:

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover -s tests -v
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover -s benchmarks -v
```

The two suites cover the renderer benchmark scheduler and summaries as well as the capability manifest, dynamic public/SDB identity binding, dry-run behavior, private-address gate, packaged asset hashes, certificate permissions and pinning, filename bound, the generated TLS shell and client end to end on localhost, Home preparation before cleanup mutation, shell syntax, postconditions, two-pass baseline rollback, delayed uninstall generation, receipt validation, and resumable uninstall journaling.

See [`docs/ROOT.md`](docs/ROOT.md) for the root chain and [`docs/SAFETY.md`](docs/SAFETY.md) for the failure and recovery boundaries.
