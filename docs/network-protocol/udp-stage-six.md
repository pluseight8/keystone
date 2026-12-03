# Historical IPv6 UDP timeout

Both multi-epoch replays have since completed. The first day trial failed during DNS resolution. [Terminal results and separate retry](verification-stage-seven.md)

The original stage-three workload failed while receiving a 600-byte IPv6 UDP echo. The available record establishes the application failure and its retry window. It does not identify which hop lost the request or the reply. Independent controlled trials reproduced the same application symptom by withdrawing only the IPv6 service route. The historical fixture did not deliberately withdraw that route during the day workload. [Frozen workload source](https://github.com/pluseight8/keystone/blob/e091dd67ea887a3c5814ca7b7528147c58858209/net/platforms/linux/full_ip_lab.py) · [Trial measurements](evidence/udp-stage-six.json)

## What survives from the failed run

| Observation | Evidence and limits |
|---|---|
| Last live sample | At 08:08:17.376 UTC on December 2 the observer reported 8,579 active seconds. The traceback file's modification time was 08:08:18.329 UTC. The final stack frame is the echo socket's `recv`. Filesystem time locates the log write to within about one second of the sample. |
| Last successful transaction | Its timestamp and sequence are unknown. The frozen runner copied the private journal only when the workload finished. The separate 305-second success has its own journal and binary receipt. |
| Retry and MTU | Each attempt created a new IPv6 socket and used a 750 ms timeout. The final exception escaped after a 30-second retry window. The 600-byte payload and ordinary IPv6/UDP headers total 648 bytes on a 1,280-byte inner link. The run did not record the effective service-path MTU at failure. |
| Routing, link and endpoint session | The observer had counted two key-epoch increases, ten three-second transit-policy cycles and 48 two-second underlay loss windows. The scheduled start of the 48th window was 8,539.5 s. The tenth policy change was due at 8,220 s. The original heartbeat omitted actual event timestamps, selected relay, session state, and transport counters. The supplied relay and exit contacts selected TLS/TCP. The receipt gives no evidence that a QUIC fallback occurred. |
| Admission, resource load and scheduling | The application used a fresh tuple for each retry. The configured limit was 128 flows. The historical heartbeat held only peak worker RSS of 12,196 KiB for resource use. It did not retain the contemporaneous flow-table occupancy, denied requests, queue depth, relay quota, sockets or worker CPU. |
| Clock gap | UTC advanced 44,291.370 s between the start and the last sample, approximately 35,712 s more than the active clock. The retained files cannot distinguish host suspension from a wall-clock change. The new observer samples Linux boot time alongside monotonic time so that future runs can distinguish these cases. [Linux clock semantics](https://man7.org/linux/man-pages/man2/clock_gettime.2.html) |

The frozen day supervisor continued to advertise its last running state after the application exited. It was terminated later. Its final lifecycle is marked interrupted and it has no completed mixed receipt. The archived Python fixture's SHA-256 is `40d3ab6bf2602e91ce9f9ae415589ee054f2e3c09f610ec283bf7ce2aef29949`. It matches the published stage-three fixture byte for byte. [Historical report](verification-stage-five.md)

## Paired application trials

The same Linux host ran both executable versions in independent disposable namespaces. Each had two relays, a pinned exit, private IPv4/IPv6 services and a held TCP socket. Stage three used the frozen release with digest `c882f116935a99df98709681b3133fbc4377508c4e29dd91597c1111479d5c5c`. Corrected stage five used `8aa02ef94def655a147b3c00e2681e408daa06ccda791bb03d2858df92e6dc39` from commit `ee7a5fdc416e8daa925aa083034d9482ccc4238f`. Each table entry represents one run per executable. [Linux build identities](evidence/corrected-stage-five.json)

| Intervention and measured outcome | Stage three | Corrected stage five |
|---|---:|---:|
| Withdraw the exit's IPv6 route and continue sending IPv4 controls | 40 IPv6 timeouts in 30.088 s, 40 IPv4 replies | 40 IPv6 timeouts in 30.081 s, 40 IPv4 replies |
| Restore the same route | Existing IPv6 socket verified 600 B, new socket verified 1,232 B | Same |
| Black out all underlay packets for 2 s during active IPv6 probing | 8 timeouts at 400 ms, first verified reply 3.449 s after probe start | 8 timeouts, 3.457 s |
| Leave a connected IPv6 UDP socket idle beyond the 120 s grant lifetime | Same socket verified 1,232 B after 123.003 s | Same |
| Captured underlay frames for this diagnostic | 7,634, zero drops or direct service matches | 8,544, zero drops or direct service matches |
| Separate 300 s workload, IPv4 UDP / IPv6 UDP / held TCP | 30 / 30 / 30, zero UDP retries | 30 / 30 / 30, zero UDP retries |
| Both forced recoveries in the 300 s run | Two loss recoveries, one selected-relay failover, one client worker restart | Same |
| Sampled peak RSS / CPU over the mixed run | 11,476 KiB / 440 ms | 11,624 KiB / 440 ms |
| Sampled peak worker threads / descriptors / socket descriptors | 17 / 15 / 8 | 17 / 15 / 8 |

The ordinary IPv6 route withdrawal alone can produce the historical timeout. Both preserved workers also delivered after the tested short blackout, expired idle flow, selected-relay loss and client restart. These measurements leave the original cause open. No route, queue, transport or cryptographic defect can be identified from the original sample alone. The tests exercise single faults on a private host and do not establish day-scale stability. [Controlled interventions](../../net/platforms/linux/udp_diagnostic_lab.py) · [Raw-IP admission](../../net/crates/keystone-node/src/ip_link.rs)

## Independent UTC-step experiment

A second failure mode reproduces the original workload's 30-second IPv6 receive timeout. A per-process clock offset advanced UTC by 35,712 seconds on the client, exit and both relays in a private Linux namespace. Each worker kept the new offset and its clock continued advancing. An independent clock witness checked the offset and monotonic clock, and the launcher verified the mapped library on each of the four roles. The application, observer, kernel clocks, neighboring long runs and host clock ran on real time. The historical samples cannot locate the original time discrepancy within the failed run or distinguish suspension from a clock adjustment. [Fixture](../../net/platforms/linux/udp_clock_lab.py) · [libfaketime](https://github.com/wolfcw/libfaketime)

With the ordinary sequential workload, historical stage three, corrected stage five, intermediate stage six and the frozen stage-six worker `9d8187b634f782a8a4bf93cd51e3c46622af28b7c3bb947bccff74931cd5fce2` each recorded 40 consecutive IPv6 receive timeouts after the step and zero further complete transactions. The worker and both adjacent authenticated connections were still running. In the zero-offset historical control the workload verified five more complete transactions. An IPv6 timeout is the first visible failure because the ordinary workload always exercises IPv6 before IPv4 and held TCP.

A second application generated five independent byte-verified echo probes every five seconds, using fresh IPv4/IPv6 UDP and TCP sockets plus a single IPv4 TCP socket held from before the step. The held socket kept one unacknowledged request outstanding throughout a stall. The application never resubmitted that request or reopened that socket. Status sampling ran every half second. No interface faults, policy switches, worker restarts or clock rollback occurred during these measurements. Elapsed times below are measured from the step and include the probe cadence. [Recovery observer](../../net/platforms/linux/udp_clock_recovery.py)

| Early step or intervention | First absent selected path | First resumed selection | Verified new UDP4/6 and TCP4/6 | Same held TCP resumed |
|---|---:|---:|---:|---:|
| Stage three, ordinary publication | 7.772 s | 94.122 s | 95.631 s | 114.933 s |
| Frozen stage six, ordinary publication | 8.280 s | 94.570 s | 95.688 s | 115.576 s |
| Frozen stage six, same profile reapplied on both relays at +12.354 s | 8.277 s | 94.156 s | 95.647 s | 115.507 s |
| Frozen stage six, same profile reapplied on both relays and the exit at +12.291 s | 8.203 s | 12.796 s | 14.932 s | 14.932 s |

The final probe set completed 139.93–139.99 seconds after the step in these four trials. Each had 28 post-step sets. A later common step, applied 90 seconds into the workload, briefly removed selection between +24.020 and +24.525 s. All 28 sets in that trial verified on all five paths. In a separate fast-client-only trial the two relays and exit kept original UTC. All five paths verified at +4.968 s. Selection disappeared by +8.705 s. Every one of the following 27 probes on each path failed through +140.669 s, including after the ordinary publication interval. Each observer checks that its measured post-step span covers the required window. [Per-trial clock measurements](evidence/udp-clock-stage-six.json)

Reversing the skew left the client on its original UTC while the exit and both relays advanced. The client's previously accepted announcements still had valid local lifetimes. All five paths verified through +274.918 s. Selection disappeared by +278.660 s, followed by 13 failed sets per path through +340.617 s. A separate sampled control read all four workers' own UTC accounting-day indices. The common step advanced all four by one day, whereas the client-only step advanced only the client. Two adjacent neighbors remained authenticated in both polarities. [Per-role controls](evidence/udp-clock-stage-six.json)

The two authenticated neighbors persisted throughout all four cases. Historical and frozen stage six recovered without moving UTC back. In the zero-offset frozen control, all five paths replied throughout. A preliminary 1.5-second cadence had produced fresh-socket failures with a healthy selected path even in the zero-offset control. The lower cadence eliminated this confounder. In the preliminary frozen stage-six step, worker accounting had already advanced one UTC day by +1.2 s, and ordinary protected data including fresh flows was still verified at +6.0 s. The selected path became unavailable at +7.2 s. The frozen sender could reuse its cached path until maintenance rechecked the signed exit and relay metadata.

A separate client-only step sampled one connected IPv6 UDP tuple four times per second. The frozen client reported its new UTC accounting day by +2.203 s. It then verified 24 more echoes on that tuple, with the last reply at +8.194 s. The first failure completed at +8.592 s, and the series recorded 110 failed probes through +35.853 s. The independent five-second probes continued through +140.644 s. This bounds continued use of the cached selection on the frozen worker after the control API had already observed the clock change. [Subsecond UDP controls](evidence/udp-clock-stage-six.json)

Self-announcements carry an expiry 300 seconds after issue. Eligibility checks require a current signed exit and current signed announcements for all intermediate relays. The ordinary publisher waits 120 monotonic seconds between rounds. Reapplying a speaker's existing profile through its authenticated loopback API triggers a new signed announcement. Refreshing only the relays raised the client's announcement receive count without restoring the route. Refreshing the exit as well restored it while all four clocks were still ahead. This identifies a delay in renewing route authorization after the controlled common clock step. The snapshot's `identity_verified` field reflects the usable selected path. Its temporary loss alone cannot establish deletion of an end-to-end cryptographic session. [Frozen node implementation](https://github.com/pluseight8/keystone/blob/4b91c8b5ad8664e624ce68ad0b8511681833c711/net/crates/keystone-node/src/node.rs) · [Route eligibility](../../net/crates/keystone-router/src/table.rs)

## Corrected stage-six worker

The Linux release from `47c90f1ce0afbde873b1baff32d53931a5772439` had SHA-256 `87e84fa9fc82cb2e0d980eb87f567f3b81c7318735f6bd4ee7bdabd95bd42929`. Each trial checked the worker hash before and after execution. Authorized speakers can now publish fresh signed metadata after a common forward UTC step, and the client checks current signed path permissions at packet admission. [Worker source](https://github.com/pluseight8/keystone/tree/47c90f1ce0afbde873b1baff32d53931a5772439/net) · [Separate candidate measurements](evidence/udp-clock-47c90f1-stage-six.json)

With a common step, the canonical 80-second workload completed five further transactions. Its next IPv6 echo arrived at +9.958 s, with zero receive timeouts at that workload's ten-second cadence. The independent 250-ms UDP6 probe detected a shorter interruption. The last successful reply before the gap arrived at +1.439 s, the first timeout finished at +1.838 s and the first verified reply after the gap arrived at +6.441 s. Nineteen of 143 post-step edge probes missed their deadlines. Each of the four fresh-socket paths and the held TCP stream missed one five-second sample and verified again at +9.942 s. The last observation was +139.944 s. The same worker delivered no direct protected-service packets on the observed underlay and the observer reported zero capture drops.

When only the client moved ahead, its own accounting day changed by +1.714 s. The last verified UDP6 edge reply arrived at +1.470 s. All 137 subsequent edge probes failed through +35.882 s. The cached first-hop field still reported a selected path until +8.274 s. All 28 post-step independent UDP4/6, TCP4/6 and held TCP probes failed through +140.672 s. The client received new announcement traffic at +94.187 s and continued refusing data on the incompatible clocks.

The inverse clock split kept the client's own UTC day unchanged while the exit and both relay days advanced. The last verified reply on the high-frequency tuple arrived at +273.414 s and the first failed probe finished at +273.814 s. The retained route metadata reached its expiry on the client's original clock. The last verified five-probe set completed at +269.920 s. All 14 remaining sets failed through +340.621 s, and the saved first-hop field became empty at +278.148 s. Both adjacent authenticated neighbors persisted. These are bounded observations of the clock controls. The original 8,579-second event still lacks corresponding clock-domain and packet evidence.

## Observed system suspend

The two long-running trials experienced a real Linux s2idle interval on the same host. The concurrent kernel journal recorded 56,906.491 elapsed seconds between the suspend and resume messages, of which 3.078 were monotonic active seconds. The difference of 56,903.413 seconds agrees with the new fixture's boot-time and monotonic observer. The last complete transaction was 1.094 active seconds before the suspend entry. The next scheduled transaction finished 5.826 seconds after the resume entry. All nine transactions in the first 90 seconds after resume succeeded without an IPv4 or IPv6 UDP timeout. This establishes an upper bound from the scheduled samples on when traffic was usable. [Aggregate suspend evidence](evidence/suspend-1c14897-stage-six.json)

The historical worker was roughly 3,066 active seconds further into its own workload. It also delivered throughout the surrounding 5,350–5,470 active-second interval with zero IPv6 UDP retries. Its original fixture records scheduled elapsed time and omits per-reply monotonic timestamps. A long sleep alone therefore does not predict a timeout on every trial. The accessible kernel journal begins after the original failed run. The clock event in this paired trial cannot be attributed retrospectively to that earlier incident.

To verify an observed suspend, compare the differences in realtime and monotonic timestamps from the kernel journal's suspend entry and exit records to the change in `host_suspended_seconds` in the workload samples. Subtract the exit record's monotonic timestamp from the next `set_verified_monotonic_ns` with both values converted to nanoseconds. Count successes and per-family timeout fields in the next 90 active seconds. Only relative measurements are included in the public record.

## Reproduction and follow-up

```sh
python3 net/platforms/linux/full_ip_lab.py --binary "$FROZEN_WORKER" \
  --udp-diagnose --result "$CASE_DIR/udp-diagnostic.json"
python3 net/platforms/linux/day_run.py --binary "$FROZEN_WORKER" \
  --seconds 300 --output "$UNUSED_PRIVATE_DIR"
python3 -m unittest discover -s net/platforms/linux -p test_udp_observation.py
```

For a clock trial set `FAKETIME_MT` to the distribution's multithreaded libfaketime shared object and choose a different, unused private output directory for each command. The first command preserves the canonical workload's failure exit when IPv6 retries exhaust. The recovery command completes its observation even if individual probes fail and records verification outcomes for each protocol. Use `--after 90` for the late-step control, `--scope client` or `--scope speakers` to offset only one side, and `--refresh relays` or `--refresh speakers` for a signed-publication intervention. Add `--edge-probe` to sample a single UDP tuple every 250 ms around the common/client step or the slow client's local expiry.

```sh
python3 net/platforms/linux/udp_clock_lab.py --binary "$FROZEN_WORKER" \
  --clock-library "$FAKETIME_MT" --step 35712 --output "$UNUSED_MIXED_DIR"
python3 net/platforms/linux/udp_clock_lab.py --binary "$FROZEN_WORKER" \
  --clock-library "$FAKETIME_MT" --step 35712 --recovery --output "$UNUSED_PROBES_DIR"
```

The day workload saves per-family UDP errors, completed application transactions, service-side UDP arrivals, fault times and sampled resource counters alongside its result. The sample includes a per-run relay index, current endpoint epoch, kernel conntrack count when available, and suspended seconds since the start. The worker's kernel-visible socket descriptor count and the gateway's conntrack count measure different resources. The scheduler sample is a point observation. For the selected-relay intervention the original relay stays stopped until the held application completes a full transaction on its alternate. For a worker restart the supervisor verifies a new process and the same pinned identity, then waits for a new application transaction. The idle gaps are between scheduled transactions. [Workload](../../net/platforms/linux/full_ip_lab.py) · [Receipt validation](../../net/platforms/linux/day_run.py)

An independent 8,700-active-second replay uses the original day code and historical executable to cross the previous failure point. The first launch ended before workload startup when the service did not become ready in ten seconds. A separate launch with a bounded resolver timeout reached the workload at 18:50:28 UTC on December 2. At 2026-12-03T12:10:48.818124+00:00 the historical replay had reached 5,516 active seconds, one observed epoch advance, 31 induced loss windows and 6 policy cycles. The historical runner needs its completed receipt to establish a result.
