# Safety and recovery

## Hard stops

The installer makes no TV connection without `--apply`. A modifying run stops before mutation when any of these checks fail:

- The address is not one literal private IPv4 address.
- Public model, firmware, or operating-system identity is missing, malformed, or oversized.
- The SDB banner is malformed or its model differs from the public identity.
- The SDB platform or CPU architecture differs from Tizen 9.0 and ARMv7.
- A packaged helper or patcher hash differs.
- TCP 26446 already belongs to an unrecognized service.
- Local credentials are incomplete or have unsafe permissions.
- The stock Home assembly or native-image hash differs.
- A task-owned persistent directory already exists.

## Transaction evidence

Private state is stored under `~/.local/share/samsung-frame-debloat/TV_IP/` by default. It contains:

- Per-device mutual-TLS credentials and the pinned server fingerprint.
- `install-state.json`, including the random root package name, target identity, asset hashes, and last verified phase.
- `bootstrap-state.json`, used only to clean interrupted staging and recover current-boot root without replacing the install journal.
- `home-stage.json`, the exact random Home upload path used to remove an interrupted pre-commit stage safely.
- `baseline.json`, containing the original application flags and whether each blocker or mask existed before the run.
- The owner's original Home assemblies and the locally generated Gallery and Cinema pairs.

Do not publish or share this directory.

Fresh installs do not restrict the observed model or firmware. Once a transaction is created, recovery, status, rollback, and uninstall require the same recorded model, firmware, and operating-system identity. This prevents a reused IP address from applying one TV's private credentials or baseline to another device. An OTA therefore requires an explicit migration design with a stable hardware identifier before lifecycle operations can safely accept firmware drift.

## Ambiguous transport failures

An SDB close or network timeout after dispatch is not proof that a command failed. The root bootstrap reconciles by attempting the pinned root proof; it does not blindly replay a second root action. Later shell commands are not automatically replayed after an ambiguous disconnect.

## Rollback

Baseline rollback validates every application row, blocker, and mask before its first baseline mutation. Drift stops rollback without making those baseline changes. The Home rollback verifies the exact managed script and stock native-image backup before removing mounts or restoring the native image.

The current-boot root service remains available after rollback so recovery can be inspected.

Full uninstall is a separate transaction and is accepted only from the `rolled_back_current_boot` state. It proves the strict recorded baseline, fully stock Home state, absent bootstrap staging, and exact root artifact tree before writing `uninstall_dispatching` to the local journal. The exact arm marker advances it to `uninstall_armed`. A delayed one-shot finalizer then stops the root service, removes its runtime unit and files, confirms that its listener is gone, and leaves a token-bound SDB receipt. Only a matching success receipt advances the local journal to `uninstalled_verified`.

If receipt retrieval is interrupted, rerunning the same uninstall command first looks for the original receipt. If the finalizer did not run and authenticated root is still available, it resumes with the same recorded token. If root was detached before a power loss, the uninstall-specific recovery path uses the pinned SDB bootstrap, verifies the token tombstone, and resumes. A validated failure receipt advances to `uninstall_failed_recoverable`; the next run hash-checks and removes that attempt's exact receipt and helper files, then reuses the same token so any partial tombstone is reconciled before completion. `recover-root`, status, and rollback are unavailable during this sequence and after verified uninstall. Local keys, journals, and attempt receipts are retained rather than silently erased.

## Recovery

If root bootstrap fails before TCP 26446 appears, leave Developer Mode enabled and retain the local state directory. Do not create a new certificate set over the partial state. If SDB is unavailable, restore the Host PC IP in the TV's Developer Mode menu and restart the TV before retrying a read-only status check.

Bootstrap staging is mode 0700 and the staged server key is mode 0600. A later bootstrap uses the separate bootstrap journal to remove only the prior random transaction's staging files before creating a new stage.

The clean-device installer requires both Remote PC runtime mask paths to be absent in the captured baseline. It refuses preexisting runtime masks because `/run` is cleared at reboot and their original state could not be restored honestly after a changed boot.

After a reboot, run `recover-root --apply` before status or rollback. It reuses the pinned certificates and keeps `install-state.json` and `baseline.json` intact. Home rollback accepts the fully active overlay, the expected rebooted state with its mounts gone, and independently verified partial rollback states.

If Home setup stops after creating `/opt/frame-managed-home-2025`, do not delete it manually. It may contain the only verified backup of `CompTerra.ni.dll`. Use the recorded hashes and root recovery transport to reconcile it first.

## Evidence boundary

The underlying stages worked on one owned TV. This combined installer and its full-uninstall transaction are locally tested and remain experimental until a second compatible television completes install, changed-boot verification, guarded rollback, interruption recovery, and uninstall. Offline tests cannot prove another firmware's final systemd state strings, Home assembly compatibility, or SDB receipt visibility after teardown. The runtime gates allow other model and firmware identities, but compatibility is established only when every capability, path, hash, baseline, and postcondition check succeeds.
