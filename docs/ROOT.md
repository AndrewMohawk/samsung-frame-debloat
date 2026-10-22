# Root bootstrap

This installer packages the root chain demonstrated on the owned `QN55LS03FAFXZA` running `T-PTMFAKUC-0090-1301.0`.

1. The tool reads and records the public Samsung and AirPlay model, firmware, and operating-system identity. Model and firmware are evidence rather than an install allowlist.
2. It opens SDB only at the explicitly supplied private IPv4 address, strictly parses the `device::MODEL::0` banner, requires its model to match the public Samsung identity, and requires the Tizen 9.0 and ARMv7 capability fields.
3. A bounded `appinstall` package-filename injection runs a short command as the SDK user. The request may close before SDB reports a conventional success result, so the installer never treats the transport close as proof.
4. The command starts the locally authored `ArchiveRoot.dll`. Inside a private mount namespace it temporarily bind-mounts an ephemeral archive verification key and a one-line UID-0 passwd view, then invokes Samsung's `sdbd-tarlauncher` on a freshly signed archive.
5. The root archive installs a small OpenSSL service for the current boot. The TV verifies the per-device client certificate; the client pins the TV server certificate by its DER SHA-256 digest.
6. Only a successful pinned connection returning UID 0, `armv7l`, and the `System::Privileged` context advances the transaction.
7. The randomly named SDK staging directory, archive, signature, and ephemeral signing material are removed after verification.

The stock `/etc/passwd` and `/usr/share/sdbd/public.pem` are only overlaid inside the helper's private mount namespace. The installer does not replace either stock file.

The packaged `ArchiveRoot.dll` is locally authored and checksum pinned. Its runtime configuration selects the .NET 6 runtime present in this firmware. No Samsung binary or signing identity is included.

Passing the root checks does not imply that every cleanup target is compatible. Before changing application or service state, the installer requires the known Home assembly and native-image hashes and a complete, unambiguous baseline for the configured package and service paths. Unknown Home binaries stop safely after root bootstrap and before debloat mutations.

## Authentication

Each owner gets a new RSA server key and client key. Private files are created under a mode-0700 state directory with mode 0600. The client key is never uploaded. The TV receives its server key, server certificate, and the public client certificate. OpenSSL accepts one certificate-authenticated connection, then systemd starts a fresh listener.

## Root teardown

Root removal is allowed only after guarded rollback has restored the immutable baseline. The uninstaller requires an exact, hash-checked root directory with no foreign entries and an active runtime unit whose file, restart policy, and process ID match the transaction. It arms a randomly named timer and one-shot service under `/run`, returns from the TLS request, then lets that separate process remove the listener and its TV-side keys.

The finalizer removes the restart sentinel before stopping the service. It verifies the inactive state and zero process ID, removes the runtime unit, confirms TCP 26446 is no longer listening, atomically detaches the root directory, and deletes only its exact checked files. It removes its temporary unit and script before writing a nonce-bound JSON receipt for SDB retrieval. If power is lost after detachment, the next uninstall run can use the same pinned SDB bootstrap to recreate authenticated root, verify and clear the token-specific tombstone, and finish the original transaction.

Mutating commands take a per-TV local transaction lock. `recover-root`, rollback, and status are rejected while uninstall is active and after its success receipt has been verified. Local credentials, journals, and all attempt receipts remain private evidence after TV-side root is removed.

## Persistence boundary

The first installer release intentionally stops at current-boot root. The research TV's persistence design used an owner-user systemd unit, TV-local SDB, a fixed signed archive, recovery markers, and exact SMACK labels. Earlier revisions passed physical power cycles. The final label correction has only a same-boot replay, so the generalized installer does not claim or enable reboot persistence yet.
