# Linux mixed-workload acceptance

Stage five could return success when the child exited zero and left no final JSON. The regression uses a child that does exactly that. The controller now returns 1 and records `failed`. CI and operators should use the controller's exit code and its `--status` command for a particular output directory.

```sh
python3 net/platforms/linux/test_day_run.py
python3 net/platforms/linux/day_run.py --binary /path/to/keystone-node --output /private/new-run --seconds 300
python3 net/platforms/linux/day_run.py --status --output /private/new-run
```

The supported durations are 1 to 259,200 seconds. Allocate 7,500 seconds or more for two hourly epoch transitions across the scheduled client restart, 86,400 for a day or 259,200 for three days. Each invocation requires a new or empty directory owned by the operator with private permissions. The controller copies the binary and the nine fixture source/configuration files before launch, records their SHA-256 digests, and runs the copies. Child Python assertions are enabled. The ordinary Linux fixture requires user namespaces, TUN, iproute2, nftables, GNU timeout and the [system-IP fixture dependencies](../../net/platforms/linux/full_ip_lab.py).

## Acceptance and status

Completion requires a successful fixture exit and a bounded, well-formed final receipt. Both monotonic controller elapsed time and measured application duration must reach the requested duration. The controller checks the initial connected/external observations, the two 2 MiB HTTPS probes, independent service observations for TCP, UDP, DNS, DNS over HTTPS, HTTPS and the larger transfer, and a nonempty underlay observation with zero dropped or plain service packets. Each completed workload set requires an echo over the held TCP stream, IPv4 UDP and IPv6 UDP. HTTPS bytes, latency, worker samples, memory, threads, sockets, file descriptors, neighbors, CPU and scheduler counters are validated. Runs of at least 30 seconds must include an idle interval. Runs of at least 300 seconds also require a verified relay failover, worker restart, voluntary transit-policy cycle and recovery from induced underlay loss. A run of at least 7,500 seconds requires two observed epoch advances.

| Status query | Exit | Meaning |
| --- | ---: | --- |
| `completed` | 0 | Terminal record and independent final JSON agree and pass validation. |
| `starting`, `running` | 3 | Supervisor holds the run lock and is starting or has a recent heartbeat. |
| `stalled` | 4 | Run remains locked with an expired heartbeat. |
| `failed`, `interrupted`, `unverified` | Nonzero | Recorded failure, lost supervision, historical format or invalid evidence. A handled SIGTERM yields 143 and SIGINT yields 130. |

The supervisor writes and fsyncs a temporary lifecycle file, renames it and fsyncs the containing directory. It enforces 180 seconds to obtain fixture progress, 60 seconds between advancing samples and an absolute deadline of the requested duration plus 240 seconds. It refreshes its own heartbeat every 10 seconds. An independent timeout runs inside a private PID namespace. Killing the supervisor or namespace owner tears down descendants including workloads that created new sessions. A SIGKILL or reboot can prevent a terminal write. The next status query reconciles an unlocked running record to `interrupted`, identifying a changed boot by a per-run salted boot fingerprint. It records the reconciliation time. A disk write failure returns a nonzero process status and may leave an older or unreadable record. An unlocked or unreadable record cannot establish success without a valid completed lifecycle and matching receipt. Historical schema-less records are left intact and reported as unverified. The fixture’s `mixed.status.json` is a workload checkpoint and can retain the final live sample after the run ends.

## Verification

Ten test methods cover valid completion, missing/corrupt/early evidence, malformed fields, abnormal child exit, startup and progress stalls, output reuse, terminal write failure and a kernel-enforced file size limit. SIGTERM and SIGKILL are delivered to live controllers owning detached descendants. Reacquiring a lock held by the descendant checks cleanup. A distinct boot fingerprint exercises reboot reconciliation. No physical reboot or power cut was performed.

A 12-second private Linux smoke run used stage-five binary SHA-256 `8aa02ef94def655a147b3c00e2681e408daa06ccda791bb03d2858df92e6dc39` with the stage-six fixture snapshot. It completed two mixed transactions in 24.524 seconds of controller wall time including setup and teardown. The observer counted 12,584 underlay packets, zero capture drops and zero plain service packets. This run checks controller integration. Day-scale acceptance requires a full terminal receipt from the identified candidate build.

## Publishing a live or terminal snapshot

Use the release receipt's exact digest. The exporter reuses the supervisor's status check and preserves its exit status. It emits selected aggregate counters, UTC times, the verified binary digest and a digest over the fixture filename/hash manifest. A running export contains a timestamped workload sample. A completed export contains checked application and independent capture counters. Private journal lines, controller identifiers, local paths and arbitrary failure strings stay in the local receipt.

```sh
python3 net/platforms/linux/public_day_status.py --output "$RUN_DIR" --binary-sha256 "$EXPECTED_SHA256"
```

For sequential acceptance, run the same frozen source and worker with durations 300, 9000 and 86400 seconds in three empty directories. For a fourth trial use 259200 seconds. Advance only after both the controller and its terminal status verifier return zero. A changed binary begins a new series.

## Checking the stage-eight journals

Each journal line must be one JSON object. The reader rejects duplicate keys, including nested duplicates, and nonfinite numbers. Outer loss, relay cost changes, relay failover and worker restart must each have complete start and end records matching the terminal counts. Different fault types can overlap. A failed cross-check invalidates the run for publication.

Use the [evidence checker](../../net/platforms/linux/day_evidence.py) on one private directory at a time. It preserves the supervisor's live status and return code. For a completed workload it also rehashes the original worker and fixture files, matches the count and payload totals of application transactions, checks retry sequence numbers against both family counters and pairs the loss events. It emits only aggregate data and digests. The hashes identify what was measured. They require a separate trusted build record.

```sh
python3 net/platforms/linux/test_day_evidence.py
python3 net/platforms/linux/day_evidence.py --output "$RUN_DIR" --binary-sha256 "$EXPECTED_SHA256"
```

Median and nearest-rank p99 cover verified UDP transactions including retries. A retry overlaps induced loss when its measured transaction interval intersects at least one recorded loss interval. The test probes IPv6 first. Older logs with no IPv4 completion timestamps return null for IPv4 overlap. Worker windows compare the first and last 60 current samples, or half the available samples for a shorter run. A restart can shift a median. A sampled zero queue cannot exclude transient backlog. This check makes no inference about unsampled resources, packet loss outside the fixture or hardware power draw.

The checker requires one status record at worker observation 1 and every fifth observation thereafter. A missing record makes the resource trace incomplete even if the transfer finished. Cumulative CPU, peaks, overhead, epoch advances and restart counts must remain monotonic and within their terminal values. A second pair of windows begins at the first sample reporting the last verified restart. This lets a reviewer compare the same worker over time. Old fixtures without current counters produce no resource windows.

### Interrupted supervision

During [one stage-eight run](evidence/reboot-stage-eight.json) a host reboot left a zero-byte progress file. The durable lifecycle was still readable. For a terminal `interrupted` or `failed` receipt the public exporter now preserves the nonzero exit code and marks an unreadable checkpoint without importing progress from partial journals. Only the recognized reboot reason is reported as `boot_changed`. There is no change to receipt validation for live or completed runs. The frozen exporter in earlier series may still reject an interrupted run with an empty progress file.

The [December interruption records](evidence/interrupted-stage-eight.json) contain one gap above 60 seconds in each series. On a host under memory pressure, both the fixture and the controller can stop making progress. Previously the controller could see a newer sample on resumption, reset the timer and miss the gap. It now checks the previous deadline before accepting another sample or a normal child exit. Two regression cases delay the supervisor with the child still advancing or already finished. The journal checker independently rejects adjacent worker samples separated by more than 60 monotonic seconds even with consecutive counters. It exports the largest observed interval for current worker windows. Sleep time remains outside the monotonic duration. The terminal checks and qualification periods are unchanged.
