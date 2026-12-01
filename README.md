# Samsung Frame Debloat

An experimental, dry-run-first installer for Samsung TVs with the same Tizen 9 and ARMv7 platform used by the Frame we tested. It verifies the television, uses the SDB filename-injection and signed-archive path to obtain root for the current boot, creates fresh per-TV mutual-TLS credentials, and applies the same advertising, analytics, TV Plus, Remote PC, and Home cleanup used on the research TV.

**Experimental pre-release.** The current three-theme plugin, SHA-256 `e1febec073c31faa71626ac75b2875a9ce83aea7edef337ebd9e274af422cbc2`, has been installed and attested in Cinema, cold-start benchmarked, and restored to its starting managed state on the owned `QN55LS03FAFXZA` running `T-PTMFAKUC-0090-1301.0`, within boot `034479c3-225b-4fa9-a8ce-e1ef4b8e6ad9`. One-pair live regression canaries also restored exact managed Gallery and Launcher after each temporary stock cycle. A private full-screen capture records the live Cinema renderer. Physical-remote selector navigation and native actions have not been demonstrated for this exact binary. Earlier same-boot action and Gallery-to-Cinema switch proof belongs to the prior two-theme plugin with SHA-256 `644231addf148e6a7bf503dcfbe59695dcaa598aedb1c89a21c09b2c046be6fe`. Neither result proves reboot or physical power-cycle persistence, a clean install on a second device, or compatibility with another firmware.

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
- Keeps an app rail on screen in three distinct layouts: artwork-led `gallery` (the default), programme-led `cinema`, and app-first `launcher`.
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

The client private key remains on the owner's computer. The server key is placed only on that TV. A client without the generated certificate is rejected. After the technical checks pass, visually confirm Gallery, Cinema, Launcher, the three-choice selector, native app launching, Continue Watching resume, remote navigation, Art Mode and SmartThings.

## Current Home summary

The source-owned NUI page provides Gallery, Cinema, and Launcher layouts over Samsung's native app and Continue Watching data. The current exact DLL has live same-boot install, attestation, cold-renderer, restoration, and full-screen Cinema capture evidence on the one reference TV. Its source-defined selector, focus graph, and action bridge still require physical-remote checks on this exact build. The detailed layout, implementation, proof boundary, and benchmark result appear below after the privacy settings.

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

The current three-theme DLL has same-boot install, attestation, renderer, benchmark-restoration, full-screen Cinema capture, and automated Gallery and Launcher stock-cycle restoration proof on the reference TV. It has no physical-remote selector or native-action proof. The Gallery and Launcher checks were one-pair regression canaries rather than publication-strength performance runs. The earlier exact two-theme DLL has same-boot migration, managed-state, Gallery-to-Cinema switch, and selected-action proof. No reboot or physical power cycle has verified either exact binary. The research TV has an owner-user boot helper that successfully restored still earlier root and Home revisions across earlier physical power cycles. A later SMACK-label correction passed a same-boot replay but has not had another changed-boot-ID test. That device-specific boot helper is therefore not enabled by this private installer. The full uninstall is implemented and covered by offline transaction tests, but has not been run on the research TV or a second device. The next release gate is a clean second-device install followed by physical interaction checks, a physical reboot, rollback, interrupted-install recovery, and full uninstall.

## Privacy choices still use Samsung's UI

On the tested TV these were under **Settings → General & Privacy → Terms & Privacy → Privacy Choices**. The owner enabled **Do Not Sell or Share My Personal Information** and withdrew the optional Viewing Information, Interest-Based Advertisements, and Art Store agreements. Menu names can vary by region, so the installer does not click these consent choices automatically.

The Samsung TV Plus launcher icon was removed through its normal long-press menu. This script disables its selected apps and services but does not automate that UI action.

## Source-owned Home page

The page is a native NUI plugin with internal assembly name `Frame.PageSurface`. Samsung loads it from `ViewPluginPageFrameSurface.dll` in the existing page plugin directory. Its `Tizen.TV.Service.ViewPlugin.Page.Factory` implementation registers `TabMediaLayer` version 22 over the stock version 21. The normal path hosts the repository-owned surface directly from `PageViewBase`, while retaining Samsung's `NewPageModel` and nested `MultiViewModel` data. `TabMediaView` is constructed only as a lazy failure fallback. The visible Gallery, Cinema, and Launcher page trees, selector, cards, and remote focus behavior are maintained in this repository's source.

The three fixed layouts have explicit capacities and no scrolling or pagination:

| Theme | App positions | Continue Watching positions | Initial focus |
| --- | ---: | ---: | --- |
| `gallery` · default | 6 total: Live TV + 5 native apps | 3 | Live TV |
| `cinema` | 10 total: Live TV + 9 native apps | 5 | First available Continue Watching item, then Live TV |
| `launcher` | 10 total: Live TV + 9 native apps | 5 full-width rows | Live TV |

`gallery` gives the landscape artwork most of the screen, with apps and Continue Watching in one bottom lane. `cinema` uses a bounded, aspect-preserving treatment for the selected programme's artwork and shows its title and saved progress above a five-card row, with an app shelf along the bottom. `launcher` removes the hero, keeps ten labelled app positions across the top, and turns Continue Watching into a readable five-row queue with artwork, context, progress, provider, and remaining time. Missing or unbound native presentations are hidden, so the capacities do not promise that every installed app will appear.

The compact selector is ordered Gallery, Cinema, Launcher. Each label is a distinct focus target and Select applies it directly. Left and Right traverse selector choices; Down enters the active layout. Gallery is one horizontal apps-to-programmes lane. Cinema maps vertically between its programme and app rows. Launcher has a horizontal app row above a vertical Continue Watching list: Down from any app enters the first available row, and Up from that row returns to Live TV. Rows do not wrap, Back returns to stock navigation, and an unhandled Left at a row boundary returns to Samsung's rail. A theme change restores the same semantic app or Continue Watching slot when available; otherwise it uses the initial-focus rule above. The selected theme persists as `gallery`, `cinema`, or `launcher`, with Gallery used for a fresh install.

`NativeActionBinding` validates the component identity before forwarding the original entity identifiers to Samsung's native selection handler. The current three-theme DLL has no physical-remote action proof. On the earlier exact two-theme DLL, live tests opened the HBO Max profile chooser, opened Live TV's tuner screen, and resumed *Slow Horses* from Continue Watching at its saved position. The tuner showed no signal, so that result establishes launch behavior rather than reception. Those earlier checks do not validate the current selector, Launcher actions, revised Cinema path, other apps, or other resume targets.

The full-size design source is [`design/home-concepts/index.html`](design/home-concepts/index.html). It currently contains a proposed v3 visual redesign for review; these mockups are not part of the deployed DLL or the performance result below. Its three complete 1920×1080 references are:

- [`gallery-concept-v3.png`](design/home-concepts/gallery-concept-v3.png)
- [`cinema-concept-v3.png`](design/home-concepts/cinema-concept-v3.png)
- [`launcher-concept-v3.png`](design/home-concepts/launcher-concept-v3.png)

The wheel contains the owner-built plugin DLL, Gallery artwork and Live TV icon. Samsung reference assemblies and debug symbols are excluded. The earlier private DLL-pair and icon-overlay themes are legacy states for guarded recovery; they are not the architecture of this page.

Version 0.5.1 includes a guarded in-place migration for the exact source-owned Home bundle shipped by 0.5.0. The migration verifies that predecessor's manifest, assets, retained scripts, original-file backups, metadata, live files and mount before replacing it. Any other old or modified bundle is rejected, and a failed migration restores and reapplies the verified predecessor.

### Current controlled renderer-restart result

The completed private evidence stream `home-benchmark-20261024T190153Z-e6cd3cdb.jsonl` has SHA-256 `9a2bee7920c3decf3bfdfae38a538797cd08aae891bce97fe5cd653e75594e5d`. It attested the current managed DLL SHA-256 `e1febec073c31faa71626ac75b2875a9ce83aea7edef337ebd9e274af422cbc2` and starting Cinema theme on `QN55LS03FAFXZA`, firmware `T-PTMFAKUC-0090-1301.0`, boot `034479c3-225b-4fa9-a8ce-e1ef4b8e6ad9`.

Two mirrored blocks ran managed–stock–stock–managed and then stock–managed–managed–stock. Each of the eight phases discarded one warmup and kept four measured cold CSFS restarts, producing sixteen measured samples per condition. Collection finished with zero recorded errors and verified restoration of managed Home and the starting Cinema theme.

| Endpoint | Stock | Managed | Stock − managed |
| --- | ---: | ---: | ---: |
| Monotonic cold-start envelope → first sole-opaque CSFS observation | 2,840 ms median; 3,100 ms p95/max; 2,240–3,100 ms range | 2,265 ms median; 2,410 ms p95/max; 2,160–2,410 ms range | **+575 ms median; +690 ms p95** |
| Endpoint CSFS + HomeMedia PSS | 119,903 kB median | 106,860.5 kB median | +13,042.5 kB |
| Endpoint CSFS + HomeMedia RSS | 200,762 kB median | 185,838 kB median | +14,924 kB |

The managed renderer reached the observed endpoint 575 ms earlier at the median, a 20.2% reduction relative to stock, and 690 ms earlier at p95, a 22.3% reduction. Both complete-block median effects were positive at +580 ms and +560 ms. All four adjacent mirrored phase-pair effects were also positive at +605 ms, +570 ms, +295 ms, and +630 ms. Those monotonic comparisons are an offline reanalysis of the raw samples using the gate rules now implemented. The retained live summary itself passed the earlier wall-clock gate. In this run the uptime envelope includes the adjacent wall-clock reads, with at most 69 ms absolute wall-versus-uptime difference in any measured sample; both clocks agree on every aggregate, block, and adjacent-pair direction. The harness now uses uptime for the live gate and places future uptime samples immediately before dispatch and immediately after the successful compositor observation.

The PSS and RSS values are descriptive endpoint snapshots from one television and one boot. They are not peaks and do not establish a general memory reduction. The timing endpoint is the first compositor query which observed freshly launched CSFS as the only opaque top-level window; it is an observation upper bound rather than proof of final pixels or input readiness. See [the benchmark protocol and interpretation limits](benchmarks/README.md) for the exact reset, identity, restoration, clock, and metric definitions. Private raw evidence stays outside Git.

## Tests

All automated tests are offline:

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover -s tests -v
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m unittest discover -s benchmarks -v
```

The two suites cover the renderer benchmark scheduler and summaries as well as the capability manifest, dynamic public/SDB identity binding, dry-run behavior, private-address gate, packaged asset hashes, certificate permissions and pinning, filename bound, the generated TLS shell and client end to end on localhost, Home preparation before cleanup mutation, shell syntax, postconditions, two-pass baseline rollback, delayed uninstall generation, receipt validation, and resumable uninstall journaling.

See [`docs/ROOT.md`](docs/ROOT.md) for the root chain and [`docs/SAFETY.md`](docs/SAFETY.md) for the failure and recovery boundaries.
