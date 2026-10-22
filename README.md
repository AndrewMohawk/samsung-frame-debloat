# Samsung Frame Debloat

A small, conservative tool for disabling the advertising, analytics, Samsung TV Plus, and Remote PC components observed on one 2025 Samsung Frame.

## Compatibility

This release supports exactly one tested target:

| | Verified value |
| --- | --- |
| Model | `QN55LS03FAFXZA` |
| Firmware | `T-PTMFAKUC-0090-1301.0` |
| Operating system | Tizen 9.0 |
| Architecture | ARMv7 (`armv7l`) |

The tool reads the TV's public AirPlay and Samsung API identity, requires every value above to match, and then verifies that the configured command transport reaches UID 0 in the `System::Privileged` security context. A mismatch stops before a change is made.

Other sizes, model years, regions, and firmware revisions are unsupported even if their menus look identical. Please open an issue with read-only evidence instead of removing the gate.

## What it changes

`manifest.json` is the complete change list. It contains:

- Nine global application-disable flags for Samsung Analytics, ACR, advertising, targeted advertising, TV Plus, Remote PC, PC on Screen, and Workspace.
- Three empty condition files which stop four independently launched advertising and TV Plus services.
- Two `/run/systemd/system` masks which stop Remote PC and its D-Bus trigger for the current boot.

Packages are not uninstalled, system partitions are not rewritten, and Art Mode, SmartThings, the Samsung Store, the ordinary launcher, and streaming apps are not selected by the manifest.

The Remote PC masks live under `/run`, so they must be recreated after every boot. The original TV's owner boot helper does that; this repository does not install a persistence mechanism.

## What it does not include

This repository contains no Samsung binaries, modified Home assemblies, device certificates, private keys, LAN addresses, TV databases, diagnostic logs, or saved state from the original television.

The original Home result also replaced the large banner and filtered two recommendation rows by patching exact Samsung assemblies and moving an exact native image. Those files cannot be redistributed, and that patch has not been generalized safely. This release therefore handles the reversible package and service cleanup. It does not promise to remove every visible Home promotion.

Privacy choices are also left to Samsung's UI. On the tested TV they were under **Settings → General & Privacy → Terms & Privacy → Privacy Choices**. The owner enabled **Do Not Sell or Share My Personal Information** and withdrew the optional Viewing Information, Interest-Based Advertising, and Art Store agreements. Menu wording can vary by region.

The Samsung TV Plus launcher icon was removed with its ordinary long-press menu. That UI action is not automated here; disabling its two app IDs and services does not itself prove that the launcher tile has disappeared.

## Requirements

- Python 3.10 or newer on your computer.
- The exact compatible TV above, on a private network you control.
- An already working root command client which accepts one shell command as its final argument, returns the remote exit status, and authenticates the TV.

The root transport is deliberately external. The tested TV used a pinned mutual-TLS client, but its certificates, address restrictions, and boot material are unique to its owner. See [docs/ROOT.md](docs/ROOT.md) for what was proved and what remains unreleased.

## Setup

Clone the repository, then copy the sample config:

```sh
cp config.example.json config.json
```

Edit `config.json`. `root_command` is an argument array; the tool appends one remote shell command as the final argument. For a client with a `--command` option it looks like this:

```json
{
  "tv_address": "192.0.2.10",
  "root_command": ["python3", "/absolute/path/root-client.py", "--command"],
  "timeout_seconds": 30
}
```

Keep the client certificate and key outside this repository. Make sure the command client is pinned to the same TV named by `tv_address`.

Run from the repository without installing:

```sh
python3 -m frame_debloat --config config.json identify
python3 -m frame_debloat --config config.json status
```

## Apply

`apply` is a dry run unless `--execute` is present:

```sh
python3 -m frame_debloat --config config.json apply
```

Review the printed steps and `manifest.json`. Then explicitly execute them:

```sh
python3 -m frame_debloat --config config.json apply --execute
python3 -m frame_debloat --config config.json status
```

If a remote step fails, the tool stops. Earlier successful steps may remain applied; run `status` before retrying or rolling back.

## Roll back

Rollback is also a dry run by default:

```sh
python3 -m frame_debloat --config config.json rollback
python3 -m frame_debloat --config config.json rollback --execute
```

Rollback removes a condition file only when it is still an empty, root-owned mode-0644 file, and removes a runtime mask only when it is still a symlink to `/dev/null`. It then re-enables the nine applications. It does not automatically start every restored service; normal activation or the next boot can do that.

## Tests

The test suite is offline and does not contact a television:

```sh
python3 -m unittest discover -s tests -v
```

## Evidence boundary

On the original TV, the post-cleanup capture showed all nine selected apps disabled, four gated services inactive with failed conditions, both Remote PC units masked and inactive, and no matching processes. Art Mode and SmartThings still worked. Home felt faster, but the available before/after measurements were taken at different boot ages and do not establish a performance percentage.

Read [docs/SAFETY.md](docs/SAFETY.md) before using the execute flag.
