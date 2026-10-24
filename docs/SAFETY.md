# Safety and recovery

## Hard stops

The installer makes no TV connection without `--apply`. A modifying run stops before mutation when any of these checks fail:

- The address is not one literal private IPv4 address.
- Public model, firmware, or operating-system identity is missing, malformed, or oversized.
- The SDB banner is malformed or its model differs from the public identity.
- The SDB platform or CPU architecture differs from Tizen 9.0 and ARMv7.
- A packaged helper or Home payload hash differs.
- TCP 26446 already belongs to an unrecognized service.
- Local credentials are incomplete or have unsafe permissions.
- The source-owned plugin or artwork hash differs, required Home surface paths are unavailable, or the managed plugin loader path already exists.
- A task-owned persistent directory already exists.

## Transaction evidence

Private state is stored under `~/.local/share/samsung-frame-debloat/TV_IP/` by default. It contains:

- Per-device mutual-TLS credentials and the pinned server fingerprint.
- `install-state.json`, including the random root package name, target identity, asset hashes, and last verified phase.
- `bootstrap-state.json`, used only to clean interrupted staging and recover current-boot root without replacing the install journal.
- `home-stage.json`, the exact random Home upload path used to remove an interrupted pre-commit stage safely.
- `baseline.json`, containing the original application flags and whether each blocker or mask existed before the run.
- The Home source and payload evidence required by the recorded transaction. Earlier private installations also retain the owner's original Home assemblies and generated Gallery/Cinema pairs for guarded rollback.

Do not publish or share this directory.

Fresh installs do not restrict the observed model or firmware. Once a transaction is created, recovery, status, rollback, and uninstall require the same recorded model, firmware, and operating-system identity. This prevents a reused IP address from applying one TV's private credentials or baseline to another device. An OTA therefore requires an explicit migration design with a stable hardware identifier before lifecycle operations can safely accept firmware drift.

## Ambiguous transport failures

An SDB close or network timeout after dispatch is not proof that a command failed. The root bootstrap reconciles by attempting the pinned root proof; it does not blindly replay a second root action. Later shell commands are not automatically replayed after an ambiguous disconnect.

## Rollback

Baseline rollback validates every application row, blocker, and mask before its first baseline mutation. Drift stops rollback without making those baseline changes. The Home rollback verifies the exact managed scripts, plugin payload and recorded original artwork and theme files before removing the plugin mount and owned loader file. It restores the recorded originals. An earlier private patched-assembly state uses its separate guarded script and verified stock native-image backup.

The current-boot root service remains available after rollback so recovery can be inspected.

Full uninstall is a separate transaction and is accepted only from the `rolled_back_current_boot` state. It proves the strict recorded baseline, fully stock Home state, absent bootstrap staging, and exact root artifact tree before writing `uninstall_dispatching` to the local journal. The exact arm marker advances it to `uninstall_armed`. A delayed one-shot finalizer then stops the root service, removes its runtime unit and files, confirms that its listener is gone, and leaves a token-bound SDB receipt. Only a matching success receipt advances the local journal to `uninstalled_verified`.

If receipt retrieval is interrupted, rerunning the same uninstall command first looks for the original receipt. If the finalizer did not run and authenticated root is still available, it resumes with the same recorded token. If root was detached before a power loss, the uninstall-specific recovery path uses the pinned SDB bootstrap, verifies the token tombstone, and resumes. A validated failure receipt advances to `uninstall_failed_recoverable`; the next run hash-checks and removes that attempt's exact receipt and helper files, then reuses the same token so any partial tombstone is reconciled before completion. `recover-root`, status, and rollback are unavailable during this sequence and after verified uninstall. Local keys, journals, and attempt receipts are retained rather than silently erased.

## Recovery

If root bootstrap fails before TCP 26446 appears, leave Developer Mode enabled and retain the local state directory. Do not create a new certificate set over the partial state. If SDB is unavailable, restore the Host PC IP in the TV's Developer Mode menu and restart the TV before retrying a read-only status check.

Bootstrap staging is mode 0700 and the staged server key is mode 0600. A later bootstrap uses the separate bootstrap journal to remove only the prior random transaction's staging files before creating a new stage.

The clean-device installer requires both Remote PC runtime mask paths to be absent in the captured baseline. It refuses preexisting runtime masks because `/run` is cleared at reboot and their original state could not be restored honestly after a changed boot.

After a reboot, run `recover-root --apply` before status or rollback. It reuses the pinned certificates and keeps `install-state.json` and `baseline.json` intact. Home rollback recognizes the active plugin mount, the expected rebooted state with its mount gone, and guarded partial rollback states. This recovery recognition does not prove that the new page starts automatically after reboot.

For an earlier private patched-assembly installation, if Home setup stops after creating `/opt/frame-managed-home-2025`, do not delete it manually. It may contain the only verified backup of `CompTerra.ni.dll`. Use the recorded hashes and root recovery transport to reconcile it first.

## Source-owned Home page boundary

The new Home page is an owner-built NUI plugin loaded through Samsung's native page plugin mechanism. Its visible Gallery and Cinema trees are source-owned. It reuses Samsung's native page models and entity data, validates component identities, and dispatches selections through the existing native action route. Samsung's left navigation rail remains available; Art Mode and SmartThings were user-confirmed working on the reference TV.

The repository installer completed a live migration of the owned reference TV from its recorded legacy Home overlay to this source-owned plugin. The resulting managed state passed verification.

Live tests on that TV opened the HBO Max profile chooser, opened the Live TV tuner screen, resumed *Slow Horses* at its saved position, and performed a real Gallery-to-Cinema switch. These were same-boot checks. They do not establish every app, every resume target, reboot or physical power-cycle persistence, another device's compatibility, or compatibility with another firmware.

The wheel packages the plugin's own assembly, Gallery artwork and Live TV icon. Proprietary Samsung reference assemblies and debug symbols are excluded from the distributable. Existing patched-assembly Home states and their native-image backups still require their recorded recovery path; do not delete them merely because the plugin has its own loader.

## Evidence boundary

The repository installer has one live migration result on the owned reference model and firmware. It has not completed a clean install on a second device or any live run on another firmware. The full-uninstall transaction remains covered only by offline tests. This release remains experimental until a second compatible television completes install, changed-boot verification, guarded rollback, interruption recovery, and uninstall. Offline tests cannot prove another firmware's final systemd state strings, native page API compatibility, or SDB receipt visibility after teardown. The runtime gates can accept other model and firmware identities, but passing capability, path, hash, baseline and postcondition checks does not replace physical validation of the native page and recovery lifecycle. Broad firmware compatibility is not established.
