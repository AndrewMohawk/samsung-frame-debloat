# Root bootstrap

This installer packages the root chain demonstrated on the owned `QN55LS03FAFXZA` running `T-PTMFAKUC-0090-1301.0`.

1. The tool reads the public Samsung and AirPlay identity endpoints and requires the exact target tuple.
2. It opens SDB only at the explicitly supplied private IPv4 address and requires the exact banner `device::QN55LS03FAFXZA::0`, Tizen 9.0, and ARMv7 capability fields.
3. A bounded `appinstall` package-filename injection runs a short command as the SDK user. The request may close before SDB reports a conventional success result, so the installer never treats the transport close as proof.
4. The command starts the locally authored `ArchiveRoot.dll`. Inside a private mount namespace it temporarily bind-mounts an ephemeral archive verification key and a one-line UID-0 passwd view, then invokes Samsung's `sdbd-tarlauncher` on a freshly signed archive.
5. The root archive installs a small OpenSSL service for the current boot. The TV verifies the per-device client certificate; the client pins the TV server certificate by its DER SHA-256 digest.
6. Only a successful pinned connection returning UID 0, `armv7l`, and the `System::Privileged` context advances the transaction.
7. The randomly named SDK staging directory, archive, signature, and ephemeral signing material are removed after verification.

The stock `/etc/passwd` and `/usr/share/sdbd/public.pem` are only overlaid inside the helper's private mount namespace. The installer does not replace either stock file.

The packaged `ArchiveRoot.dll` is locally authored and checksum pinned. Its runtime configuration selects the .NET 6 runtime present in this firmware. No Samsung binary or signing identity is included.

## Authentication

Each owner gets a new RSA server key and client key. Private files are created under a mode-0700 state directory with mode 0600. The client key is never uploaded. The TV receives its server key, server certificate, and the public client certificate. OpenSSL accepts one certificate-authenticated connection, then systemd starts a fresh listener.

## Persistence boundary

The first installer release intentionally stops at current-boot root. The research TV's persistence design used an owner-user systemd unit, TV-local SDB, a fixed signed archive, recovery markers, and exact SMACK labels. Earlier revisions passed physical power cycles. The final label correction has only a same-boot replay, so the generalized installer does not claim or enable reboot persistence yet.
