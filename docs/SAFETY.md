# Safety, scope, and recovery

## Read this first

The manifest was observed on one United States 55-inch 2025 Frame running firmware `T-PTMFAKUC-0090-1301.0`. Samsung can change package IDs, service conditions, dependencies, and Home behavior in any firmware update. The CLI refuses a firmware mismatch.

Use this only on a television you own or are authorized to administer. Keep ordinary physical control of the TV and do not experiment during a firmware update.

## Staged workflow

1. Run `identify` and save the output for yourself.
2. Run `status` before making changes.
3. Run dry-run `apply` and inspect `manifest.json`.
4. Keep the rollback command available in another terminal.
5. Run `apply --execute`.
6. Run `status`, then check Home, streaming playback, the remote, Art Mode, and SmartThings.
7. Roll back if a feature you use is affected.

No reboot is required by this repository. The two Remote PC masks are runtime-only and disappear naturally at reboot unless a separate boot helper recreates them.

## Recovery properties

- Applications remain installed; rollback changes their global flag back to enabled.
- Condition blockers are empty files on writable storage. Rollback refuses to remove one if its owner, group, mode, or size changed.
- Remote PC masks are symlinks under `/run`. Rollback refuses to remove a path that is no longer an exact symlink to `/dev/null`.
- The tool does not alter the read-only firmware filesystem, bootloader, kernel, `/etc/passwd`, or the stock SDB verification key.

Rollback reopens the service conditions and application flags. It leaves service startup to normal activation or a later boot so that rollback does not unexpectedly interrupt foreground playback.

## Known limitations

- There is no second-device end-to-end result yet.
- The tool does not acquire or persist root.
- The tool does not automate Samsung's privacy-consent UI.
- It does not redistribute or apply the Samsung Home assembly patches used on the original TV.
- Runtime Remote PC masks are not persistent by themselves.
- Firmware-update survival is untested.
- This does not prove that every telemetry route is disabled or that previously collected information was deleted.
- The before/after process snapshots were not a controlled performance benchmark.
- Rooting and changing package state can create local security and diagnostic records.
