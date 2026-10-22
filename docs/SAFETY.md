# Safety and recovery

## Hard stops

The installer makes no TV connection without `--apply`. A modifying run stops before mutation when any of these checks fail:

- The address is not one literal private IPv4 address.
- Public model, firmware, or operating-system identity differs.
- The SDB banner, platform, or CPU architecture differs.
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
- The owner's original Home assemblies and locally generated patched copies.

Do not publish or share this directory.

## Ambiguous transport failures

An SDB close or network timeout after dispatch is not proof that a command failed. The root bootstrap reconciles by attempting the pinned root proof; it does not blindly replay a second root action. Later shell commands are not automatically replayed after an ambiguous disconnect.

## Rollback

Baseline rollback validates every application row, blocker, and mask before its first baseline mutation. Drift stops rollback without making those baseline changes. The Home rollback verifies the exact managed script and stock native-image backup before removing mounts or restoring the native image.

The current-boot root service remains available after rollback so recovery can be inspected. A full uninstall command will be added only after the clean second-device and reboot test.

## Recovery

If root bootstrap fails before TCP 26446 appears, leave Developer Mode enabled and retain the local state directory. Do not create a new certificate set over the partial state. If SDB is unavailable, restore the Host PC IP in the TV's Developer Mode menu and restart the TV before retrying a read-only status check.

Bootstrap staging is mode 0700 and the staged server key is mode 0600. A later bootstrap uses the separate bootstrap journal to remove only the prior random transaction's staging files before creating a new stage.

The clean-device installer requires both Remote PC runtime mask paths to be absent in the captured baseline. It refuses preexisting runtime masks because `/run` is cleared at reboot and their original state could not be restored honestly after a changed boot.

After a reboot, run `recover-root --apply` before status or rollback. It reuses the pinned certificates and keeps `install-state.json` and `baseline.json` intact. Home rollback accepts the fully active overlay, the expected rebooted state with its mounts gone, and independently verified partial rollback states.

If Home setup stops after creating `/opt/frame-managed-home-2025`, do not delete it manually. It may contain the only verified backup of `CompTerra.ni.dll`. Use the recorded hashes and root recovery transport to reconcile it first.

## Evidence boundary

The underlying stages worked on one owned TV. This combined installer is locally tested and remains experimental until a second compatible television completes install, changed-boot verification, guarded rollback, interruption recovery, and uninstall. It does not claim compatibility with any other model or firmware.
