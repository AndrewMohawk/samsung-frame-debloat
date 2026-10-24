# Same-boot Home benchmark

`home_benchmark.py` compares Samsung's stock Home surface with the installed source-owned Home surface without rebooting the television. All non-Home application disables, condition blockers, and runtime masks stay applied in both conditions.

The controller is dry-run-first. Run it from the repository root:

```sh
python -m benchmarks.home_benchmark --tv 192.168.1.50 --cold-home --trials 4
python -m benchmarks.home_benchmark --tv 192.168.1.50 --cold-home --trials 4 --execute
python -m benchmarks.home_benchmark --tv 192.168.1.50 --cold-home --protocol mirrored --blocks 2 --trials 2
```

`--cold-home` is the controlled real-TV renderer restart trial. The default `paired` protocol remains fixed to one stock-then-managed block. The `mirrored` protocol accepts 1 through 10 alternating four-position blocks. Both cold protocols require exactly one discarded warmup per position and accept 1 through 20 measured trials per position. The finalizer restores managed Home.

The normal mode requires the installer's `baseline.json` and `install-state.json`. One narrowly scoped migration mode supports the tested owner state that predates those journals:

```sh
python -m benchmarks.home_benchmark \
  --tv 192.168.1.50 \
  --state-root ~/.local/share/frame-owner \
  --existing-owner-state \
  --cold-home

python -m benchmarks.home_benchmark \
  --tv 192.168.1.50 \
  --state-root ~/.local/share/frame-owner \
  --existing-owner-state \
  --cold-home \
  --trials 4 \
  --execute
```

Without `--execute`, the command validates arguments and the local owner-state layout, prints the plan, and makes no TV connection or output file. `--execute` is the only switch that permits TV access and temporary Home mutations.

Each executed run creates one mode-0600 JSONL evidence stream and one mode-0600 summary JSON. The default `benchmarks/results/` directory is mode 0700 and ignored by the benchmark `.gitignore`. A custom output directory must be outside every Git checkout. The evidence contains device identity, exact PIDs, raw process and system counters, and attestation output; keep it access-controlled.

Every executed run now records a `managed_candidate_attestation` raw event and a matching `managed_candidate` summary object. They contain the exact manifest `bundle_sha256` map, the separate `ViewPluginPageFrameSurface.dll` SHA-256, and the starting Home theme. These are additive schema-1 fields, so existing result readers can continue to consume the prior fields.

Two optional expectation gates bind a run to the intended candidate:

```sh
python -m benchmarks.home_benchmark \
  --tv 192.168.1.50 \
  --cold-home \
  --expect-managed-dll-sha256 "$EXPECTED_DLL_SHA256" \
  --expect-starting-theme gallery \
  --trials 4 \
  --execute
```

The SHA-256 argument must contain exactly 64 hexadecimal characters and is normalized to lowercase. The theme must be one of the repository-supported managed themes. After authenticated read-only queries establish the managed manifest and theme, either mismatch is written to the raw evidence and refuses the run before the benchmark schedule, trace setup, or Home mutation begins. Runs without these flags retain the previous behavior.

For a release-gate cold comparison, `--release-gate` is an additional opt-in exit gate:

```sh
python -m benchmarks.home_benchmark \
  --tv 192.168.1.50 \
  --cold-home \
  --protocol mirrored \
  --blocks 2 \
  --trials 4 \
  --expect-managed-dll-sha256 "$EXPECTED_DLL_SHA256" \
  --expect-starting-theme gallery \
  --release-gate \
  --execute
```

The release gate requires both exact candidate expectations, at least two mirrored blocks, and at least four measured trials per phase. For two blocks this means all eight phases and 16 measured samples per condition. It passes only after the benchmark completes with zero errors and verified restoration, the managed primary `cold_start_to_opaque_uptime_ms` aggregate median and nearest-rank p95 are both strictly below stock, every requested complete-block primary stock-minus-managed uptime effect is positive, and both adjacent pairs in every block have positive primary uptime effects. Wall-clock timings remain diagnostic and do not decide the gate. The dispatch-to-`app_launcher`-return distributions and pair effects also remain in the evidence but do not decide this gate. A non-passing gate is explicit in `release_gate.status`, lists its failed checks, and makes the command exit nonzero; the benchmark `status` still describes whether collection and restoration themselves completed. Without `--release-gate`, `release_gate.status` is `not_requested` and exit behavior is unchanged. This is a deterministic evidence acceptance rule, not a statistical significance test.

## Completed current-candidate evidence

The finished private raw stream `home-benchmark-20261024T190153Z-e6cd3cdb.jsonl`, SHA-256 `9a2bee7920c3decf3bfdfae38a538797cd08aae891bce97fe5cd653e75594e5d`, attested `ViewPluginPageFrameSurface.dll` SHA-256 `e1febec073c31faa71626ac75b2875a9ce83aea7edef337ebd9e274af422cbc2` with the starting theme set to Cinema. The target was the owned `QN55LS03FAFXZA` on firmware `T-PTMFAKUC-0090-1301.0`, within boot `034479c3-225b-4fa9-a8ce-e1ef4b8e6ad9`.

The run completed two mirrored blocks, all eight requested phases, four measured trials per phase, and 16 measured samples per condition. It recorded zero errors, verified restoration of managed Home and the starting Cinema theme, and passed the harness's then-current wall-clock release gate. The monotonic values below were recomputed directly from the retained raw samples and satisfy every aggregate, complete-block, and adjacent-pair comparison required by the current uptime gate, but the old live summary is retained as the wall-clock receipt it actually produced.

After the benchmark-only theme-retention path was corrected, two one-pair live regression canaries exercised the same exact DLL from Gallery and Launcher. Gallery raw evidence `home-benchmark-20261024T200650Z-c926aea0.jsonl` has SHA-256 `7e2ae7d64e3184fdc5151240c0aea651875a535893bba91467ac8ffbcdc8e358`; Launcher raw evidence `home-benchmark-20261024T201954Z-dd351bc1.jsonl` has SHA-256 `ac5053633202ab3bfe26fe2f517bed9fd6b0f55e195c03c439df4a2f9080177a`. Each completed one stock and one managed measured trial with one discarded warmup per condition, recorded zero errors, and verified exact managed restoration to its starting theme. They are regression canaries, not release-gate performance runs.

| Metric | Stock | Managed | Stock − managed |
| --- | ---: | ---: | ---: |
| Monotonic cold-start envelope → first sole-opaque CSFS observation | 2,840 ms median; 3,100 ms nearest-rank p95/max; 2,240–3,100 ms range | 2,265 ms median; 2,410 ms nearest-rank p95/max; 2,160–2,410 ms range | **+575 ms median; +690 ms p95** |
| Endpoint combined CSFS + HomeMedia PSS | 119,903 kB median | 106,860.5 kB median | +13,042.5 kB |
| Endpoint combined CSFS + HomeMedia RSS | 200,762 kB median | 185,838 kB median | +14,924 kB |

Managed reached the observed endpoint 575 ms earlier at the median, a 20.2% reduction relative to stock, and 690 ms earlier at p95, a 22.3% reduction. The two complete-block median uptime effects were +580 ms and +560 ms. The four adjacent mirrored phase-pair uptime effects were +605 ms, +570 ms, +295 ms, and +630 ms; all requested primary comparisons therefore favoured managed. The retained run sampled uptime immediately outside two diagnostic wall-clock reads, so these values are labeled a cold-start envelope. The absolute wall-versus-uptime difference was at most 69 ms in any measured sample, and both clocks agreed on every aggregate, block, and adjacent-pair direction. Current code places the uptime samples directly around dispatch and the successful compositor observation.

The memory rows are descriptive same-boot snapshots captured after the readiness endpoint. They are not peak measurements and do not establish a general memory reduction. The raw stream remains private because it contains device and process evidence; its name and digest identify the exact source for recomputation.

## State and identity gates

### Installer journal mode

The default mode retains the installer requirements: an existing `debloat_verified_current_boot` transaction, valid baseline and install journals, a live identity matching the recorded identity, the manifest runtime compatibility gate, pinned mutual TLS root, exact live debloat postconditions, managed Home, and a valid starting theme.

### Existing owner-state migration mode

`--existing-owner-state` requires an explicit `--state-root`. The root, per-address directory, and `tls/` directory must already exist as real private directories. `tls/client.crt`, `tls/client.key`, and `tls/server-pin.sha256` must be private regular files, and the pin must be 64 hexadecimal characters. Both `baseline.json` and `install-state.json` must be absent. The normal journal mode is unchanged.

The migration identity gate validates the HTTP identity fields and requires the live model and firmware to equal `manifest.tested_reference`. Every executed benchmark also requires the public API `PowerState` field to be exactly `on`. It records the HTTP operating-system string, which this TV reports as `Tizen`, and then requires the authenticated root preflight to prove the manifest's `armv7l` architecture and `System::Privileged` context. The benchmark does not guess at a TV version file: no authoritative local version file is known to this workflow, so this mode relies on the exact tested-reference model and firmware plus the authenticated root architecture and security context.

This firmware exposes application disable state through `package_app_info(app_id, app_disable)`. Existing-owner mode requires exactly one `package_app_info` entry in `sqlite_master`, then requires exactly one row with both the minimum and maximum normalized `app_disable` equal to `true` for every exact manifest application ID. It requires exact root-owned, zero-byte blocker tuples: mode `0644` for `pisa-service` and mode `0600` for `bms` and `slive-provider-daemon`. Service states and runtime masks use the repository's canonical checks. Installer journal mode continues to use `cli.exact_status_command` unchanged, including canonical mode `0644` for all three blocker files.

The remote managed surface manifest is parsed and validated, retained scripts are regenerated from it, and every retained script used by the benchmark is hash-checked remotely. If `surface-migration-v1/home/surface-manifest.json` exists locally, its raw bytes must be canonical validated manifest bytes and must exactly match the remote profile. `surface-migration-v1/home-stage.json` is optional. The controller snapshots the hash and stable file metadata of every TLS and migration evidence file it uses, hashes the optional stage file, proves both journals remain absent, and compares every snapshot again during finalization.

Both modes hold the installer's per-TV transaction lock for the complete executed run.

## Experimental schedule

The default cold `paired` mode is fixed to one block:

| Position | Condition | Samples |
| --- | --- | --- |
| 0 | stock | 1 discarded cold warmup, then `--trials` measured cold starts |
| 1 | managed | 1 discarded cold warmup, then `--trials` measured cold starts |

Setup establishes managed Home. The stock position begins only from managed Home and dispatches the retained rollback and postrollback scripts. The managed position begins only from that recoverable stock state and dispatches the retained apply script. This preserves one stock-to-managed transition and leaves the complete block in managed state before final restoration.

For a two-block counterbalanced cold run against the existing owner state:

```sh
python -m benchmarks.home_benchmark \
  --tv 192.168.1.50 \
  --state-root ~/.local/share/frame-owner \
  --existing-owner-state \
  --cold-home \
  --protocol mirrored \
  --blocks 2 \
  --warmups 1 \
  --trials 2 \
  --execute
```

Two mirrored blocks contain four positions per condition. With `--trials 2`, the run requests 8 measured samples per condition, plus 8 discarded warmups, for 24 cold renderer starts. With `--trials 3`, it requests 12 measured samples per condition, plus the same 8 warmups, for 32 cold renderer starts. An invalid sample fails the run rather than being automatically replaced.

Each cold sample kills CSFS with `app_launcher -k com.samsung.tv.csfs -u 5001`, polls until the exact NUL-delimited command-line argument `/opt/usr/apps/com.samsung.tv.csfs/bin/csfs.dll` is absent, and starts CSFS with:

```sh
app_launcher -s com.samsung.tv.csfs -u 5001 entry_point cold_booting ICULoadDisable ICULoadDisable __K_BG_LAUNCH enable __K_EX_FORCE_BOOST enable
```

The sample timestamps immediately before the cold start dispatch and immediately after `app_launcher` returns successfully. It then polls for the first observed sole-opaque CSFS window; the first poll after launcher return is a valid observation. No Home key or other input is injected. After recording the first-positive timestamp and raw top-window table, it captures two matching reads of the fresh PID, `/proc/PID/stat` start ticks, and all four `/proc/PID/status` UID values, and requires every CSFS UID value to be 5001. It rejects reuse of the old `(PID, start_ticks)` tuple. Every sample records its start and end boot IDs, stop polls, launcher-return timestamps, readiness polls, raw top-window evidence, and fresh identity and UID evidence. Cold mode intentionally omits directional tracing and measured process intervals because CSFS is restarted inside every sample.

The original full benchmark mode remains available for offline development and historical evidence compatibility. Its source-reset fixture uses `app_launcher` as though it foregrounds the source application; that assumption is invalid on the real television, so do not use that mode for a real-TV Home latency claim.

The default `paired` protocol has two positions per block:

| Protocol | Block | Position order |
| --- | --- | --- |
| `paired` | Every block | stock, managed |
| `mirrored` | Even, beginning with block 0 | managed, stock, stock, managed |
| `mirrored` | Odd | stock, managed, managed, stock |

Setup establishes managed Home. In each paired block, the stock position requires that managed starting state, and the managed position requires the recoverable stock state left by the first position. Both measured states therefore follow one cross-state retained-script restart, and every complete paired block returns Home to managed. The checks use the transition's existing pre-dispatch inspection and do not add a restart. `mirrored` uses the four-position alternating schedule in both cold and original full modes, carrying the required predecessor state through every position and block boundary.

Every phase dispatches its retained script even when the preceding position has the same condition. Managed phases run the retained hash-checked `home-apply.sh`; stock phases run the retained hash-checked `home-rollback.sh` and `home-postrollback.sh`. Every actual dispatch is bracketed by lightweight process-identity probes. Each probe resolves exactly one CSFS and HomeMedia PID by matching a complete NUL-delimited command-line argument, double-reads each PID and `/proc/PID/stat` start time for stability, and records the boot ID. In cold mode, the transition is accepted only when the boot remains the established benchmark boot and each target's stable `(PID, start_ticks)` tuple changes after dispatch. Samsung process pooling can reassign an application to an older worker, so cold mode accepts greater, equal, or earlier start ticks when the changed PID makes the tuple distinct; an identical tuple is rejected. The raw `home_transition_restart_proof` event records this rule as `same_boot_and_each_stable_pid_start_ticks_tuple_changed` with both identities. The original full mode retains the stricter gate: each target's stable start ticks must strictly increase after dispatch, even when its PID changes, and the event records `same_boot_and_each_stable_start_ticks_strictly_increased`. These gates apply to same-state and cross-state transitions, including clean command returns. A transport ambiguity never causes mutation replay. Only the read-only post-dispatch identity probe may retry; the subsequent state inspection remains single-attempt, and the applicable restart proof is still required.

After the phase transition and configurable phase settle, the original full mode runs one full warmup sample by default. Warmups include Home timing and directional tracing, are written to JSONL, and are excluded from the summary and the measured `/proc` interval. `--warmups` accepts 1 through 10. Each measured position then runs an even number of trials, 2 through 20. Cold mode fixes the warmup count at one and accepts 1 through 20 measured trials.

In the original full mode, before every Home key, including warmups, the source must remain the sole opaque window for a fixed TV-side settle. `--source-settle` defaults to 0.25 seconds and accepts 0.05 through 2 seconds. Its transport timeout must exceed two complete opaque polling windows, source settle, trace window, and five seconds of command overhead. Cold mode instead budgets three polling windows for stop, readiness, and fresh identity plus command overhead. Invalid combinations are rejected before execution.

## Mutation and finalization

The stock condition is a benchmark-only suspension. It keeps `/opt/frame-managed-home-surface-2026`, its backups, manifest, scripts, and the local journals. The managed condition resumes only through the retained apply script.

The one-shot mTLS listener can reset while it restarts between commands. A benchmark-local paced transport therefore keeps at least 0.75 seconds between the completion of every TLS command and the start of the next command, including after failures and timed commands. This pacing does not redispatch anything. Setup and final attestation put a read-only retry proxy on top of that paced transport for multi-command helpers. The proxy retries only the individual failed `transport.run` call, with at most five attempts and restart delays of 0.75, 1.0, 1.25, and 1.5 seconds. It does not replay earlier successful commands in the helper, and every retry is written to the raw journal with its helper context, command ordinal, command hash, delay, and error. Ordinary phase attestations and measurement snapshots remain single attempt. Home mutations, theme mutation, key injections, timed Home trials, and all trace commands use the paced raw transport and are never retried. After an ambiguous Home mutation, only the read-only post-dispatch identity probe may retry; the following state inspection is single attempt. The 0.75-second host gap is outside each remote command; TV-side Home and trace timings are measured within one command and do not include it.

In the original full mode, the finalizer separately disables key trace logging and restores the saved numeric `tracing_on` value. Cold mode first proves that one stable CSFS renderer exists, relaunching it with the prescribed cold-start command when a failed trial left it absent or unstable. In both modes the finalizer then reconciles and restores managed Home, restores the starting theme, rechecks exact debloat postconditions and boot ID, and verifies all local evidence snapshots and required absences. A crash or total loss of network reachability can prevent proof of TV restoration; the summary records restoration as unverified in that case.

The compositor switch `key_input_ttrace_enable` is write-only on the tested firmware. Its original value cannot be read. The benchmark therefore requires the explicit disabled precondition: it sends `key_input_ttrace_enable 0` before tracing, enables it only inside a bounded trace probe, and a remote trap sends `0` again on every exit. `buffer_serial_log_enable` is never enabled. The benchmark restores the explicit disabled precondition rather than claiming it recovered an inaccessible prior value.

## Metrics

### Cold CSFS start dispatch to sole opaque CSFS window

Cold mode evaluates only the first `Top level windows` block returned by `enlightenment_info -topvwins`. It discovers the character offset of the `Opaq` column from that block's header and reads every numbered row at that fixed slice until the second `Top level windows` marker or end of output, so spaces inside earlier columns do not move the value. Separator and layer-label lines inside the first block are ignored because the live output places them between numbered layer groups. The observed domain is `-1` for non-opaque and `1` for opaque; any other or malformed numbered-row value invalidates the predicate. Readiness requires exactly one row with `Opaq=1`, requires that row to contain the exact CSFS executable path token `/opt/usr/apps/com.samsung.tv.csfs/bin/csfs.dll`, and rejects every additional opaque top window even when intervening rows are non-opaque.

The primary release-gate metric, `cold_start_to_opaque_uptime_ms`, starts immediately before the prescribed CSFS start dispatch and ends at the first observed sole-opaque CSFS poll. Its wall-clock counterpart, `cold_start_to_opaque_wall_ms`, covers the same interval but is diagnostic only. The secondary uptime metric `cold_start_dispatch_to_return_uptime_ms` covers dispatch through successful launcher return, with `cold_start_dispatch_to_return_wall_ms` retained as its wall-clock diagnostic. Cold mode emits no `home_to_opaque` metric. TV uptime is monotonic and has centisecond precision; the wall clock has finer displayed resolution but can be adjusted, so that resolution does not make it the release-gate clock. These values are observation upper bounds because readiness follows successful `app_launcher` return and a compositor query. Predicate execution and command overhead add to observation spacing.

This endpoint means the freshly launched CSFS process was first observed as the sole opaque top window. It does not establish the exact earlier instant when opacity changed, that every card finished loading, that the panel emitted the final photons, or that network content completed.

After timestamping and rechecking that endpoint, the same trial captures `Pss`, `Rss`, and `Swap` from `smaps_rollup` for the exact stable CSFS and HomeMedia processes, plus system `MemAvailable`, `SwapTotal`, and `SwapFree`. Both renderer processes must retain their exact PID, start ticks, cmdline, and UID 5001 identity through the reads. The summary reports distributions for combined CSFS plus HomeMedia PSS/RSS/Swap, system available memory, and system swap used. These are endpoint snapshots taken after readiness; they are not peak-memory measurements and do not show how much memory a launch allocated or freed.

### Home key to sole opaque CSFS window

Before every Home key, the TV launches `com.samsung.tv.aria-video` and polls `enlightenment_info -topvwins` until exactly one opaque top window belongs to that source and no other opaque top window exists. After the source settle it checks the predicate again, records `date +%s.%N` and `/proc/uptime`, injects `/usr/bin/enlightenment_input_key XF86Home`, and applies the analogous exact predicate to `com.samsung.tv.csfs`.

`home_to_opaque_wall_ms` is the TV wall-clock difference from injection to the first successful CSFS predicate. `home_to_opaque_uptime_ms` is the accompanying monotonic `/proc/uptime` delta. This original full-mode measurement is retained for historical evidence compatibility and does not decide the cold renderer release gate. The controller sleeps the configured fixed interval between unsuccessful polls, 25 ms by default, and retains every poll timestamp. Predicate execution and command overhead add to observation spacing.

This endpoint means Home became the sole opaque top window. It does not establish that every card finished loading, that the panel emitted the final photons, or that network content completed.

### Directional input to first HWC commit

With Home opaque, samples alternate `Left` and `Right`. Immediately before the trace marker and key injection, the TV reasserts that CSFS is still the sole opaque top window. The controller clears the bounded trace buffer, enables `key_input_ttrace`, writes a begin marker, injects the direction, waits for the bounded trace window, writes an end marker, disables tracing and log emission, and restores the saved `tracing_on` value.

The primary metric, `client_key_up_to_first_hwc_commit_ms`, starts at the CSFS-specific `INPUT:PROFILER: key up` event and ends at the first subsequent exact `DS:e_hwc_windows_commit` event. `_handler` events are excluded. Evidence also reports marker-to-client-key-down and marker-to-first-post-key-up-commit. A compositor commit is a directional response bound; it is not proof of scanout or visible photons.

### CPU, memory, and faults

In the original full mode, each measured condition position has raw start and end captures of:

- `/proc/stat`, `/proc/meminfo`, `/proc/vmstat`, and `/proc/uptime`
- `/proc/PID/stat`, `/proc/PID/status`, and `/proc/PID/smaps_rollup` for CSFS and HomeMedia

PIDs are found by enumerating `/proc/[0-9]*/cmdline` and matching one NUL-delimited argument exactly to the application path. The benchmark requires exactly one match and records the PID plus `/proc/PID/stat` start ticks before and after every snapshot. A process identity change invalidates the interval.

CPU values come only from counter deltas. `system_busy_percent` is non-idle aggregate ticks divided by total aggregate ticks. `cpu_machine_capacity_percent` is a process's tick delta divided by all CPU ticks, while `cpu_one_core_percent` multiplies that share by the stable online CPU count.

End-of-position memory summaries include summed CSFS plus HomeMedia `Pss`, `Rss`, and `Swap` from `smaps_rollup`, system `MemAvailable`, and swap used as `SwapTotal - SwapFree`. Summed RSS can count pages shared by the two processes twice; PSS apportions shared pages. Only rows carrying the literal `kB` unit enter fields labeled `_kb`; unitless status rows are excluded. The summary also provides interval deltas and per-second rates, using the `/proc/uptime` delta, for `pgfault`, `pgmajfault`, `pswpin`, and `pswpout`. All raw counters remain in JSONL for recomputation.

In that mode, the CPU and fault interval spans only the measured trial batch for that position. It includes source resets, opaque polling, Home transitions within each trial, directional tracing, and the enforced 0.75-second host gaps between TLS commands; warmups occur before the starting snapshot. CPU and fault rates are therefore averaged across those gaps, while Home and directional latency values remain TV-side within-command measurements. Cold mode does not report CPU deltas because restarting CSFS inside every sample prevents a single stable process interval.

## Interpretation

The summary provides descriptive medians, nearest-rank p95 values, ranges, and within-block stock-minus-managed median timing differences. For cold mirrored runs, `adjacent_phase_pair_median_differences_ms` also reports positions 0-1 and 2-3 from each exact complete block. It reduces each phase to its measured-trial median for cold start-to-opaque and dispatch-to-return, records whether managed or stock came first, and subtracts the managed phase median from the stock phase median. The release gate evaluates the monotonic uptime fields; corresponding wall-clock fields remain diagnostic. Incomplete blocks contribute no pair effects. These pair effects are descriptive phase-median units, not independent trial samples or tests of statistical significance. Two mirrored blocks counterbalance which condition comes first, but cache warmth, background jobs, content state, thermal behavior, and other same-boot drift can still differ across positions.

The stock condition restores Samsung's Home surface while the rest of the managed debloat state stays constant. It is not a fully stock television. Do not compare these measurements with snapshots from different boots, boot ages, devices, or workloads.
