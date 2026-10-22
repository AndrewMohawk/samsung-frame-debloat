# Root transport and the proven mechanism

This debloater does not acquire root. It consumes a root command transport which the owner configures explicitly.

## What worked on the tested television

Developer Mode exposed Samsung's SDB service, but the retail capability response reported both interactive-shell support and SDB root permission as disabled.

The first bounded command path came from SDB's application installer. A crafted package filename caused command substitution in the install path. The installer evaluated it twice, so the proof used a unique gate and a fixed action. It initially ran as the unprivileged `sdk` account.

The firmware also contained Samsung executables with the capabilities required to create a private mount namespace and invoke the signed-archive launcher. Inside that private namespace, temporary account and verification-key views allowed the launcher to verify a newly signed, one-member archive. The archive's fixed action ran with real and effective UID and GID 0. Hashes of the global `/etc/passwd` and stock SDB verification key matched before and after, and the temporary stage was removed.

The long-lived root service used OpenSSL on TCP 26446 with mutual TLS:

- The client pinned the television's server certificate.
- The television accepted only the owner's client certificate.
- The listener was restricted to the TV's LAN address and the owner's client address.
- Each connection handled one command session, exited, and was restarted by systemd.

Those certificates and network values belong to that one installation and are intentionally absent here.

## Persistence result

The tested persistence design used the Tizen `owner` user manager. An owner unit temporarily changed Developer Host to loopback, submitted a fixed signed archive through TV-local SDB, restored Developer Host, and waited for the root listener. The root action recreated the runtime root service and later the Remote PC masks.

An earlier root revision and an earlier Home revision each survived a physical power cycle. A later update failed because two persistent files had the `System::Privileged` SMACK label, which prevented the owner user manager from loading them. Relabelling the unchanged files `User::App::Shared` fixed a same-boot replay. A new changed-boot-ID test was not performed after that final label repair, and firmware-update survival is unknown.

For that reason this repository does not package the original signed startup archive as a generally proven installer. It expects an owner-supplied root transport and makes no persistence claim.

## Transport contract

`root_command` is a JSON array of local program arguments. The CLI appends one remote shell program as its final argument. The client must:

1. Authenticate the intended TV and pin its server identity.
2. Send the supplied string as one shell command without evaluating it locally.
3. Return the remote command's exit status.
4. Write remote standard output and error to its own standard streams.

Before changing anything, this tool independently checks the public model, firmware, and operating-system identity. It then asks the transport to verify UID 0, `armv7l`, and the `System::Privileged` SMACK context.

Do not use a generic unauthenticated network shell as the transport.
