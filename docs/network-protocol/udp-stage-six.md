# Historical IPv6 UDP timeout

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

## Reproduction and follow-up

```sh
python3 net/platforms/linux/full_ip_lab.py --binary "$FROZEN_WORKER" \
  --udp-diagnose --result "$CASE_DIR/udp-diagnostic.json"
python3 net/platforms/linux/day_run.py --binary "$FROZEN_WORKER" \
  --seconds 300 --output "$UNUSED_PRIVATE_DIR"
python3 -m unittest discover -s net/platforms/linux -p test_udp_observation.py
```

The day workload saves per-family UDP errors, completed application transactions, service-side UDP arrivals, fault times and sampled resource counters alongside its result. The sample includes a per-run relay index, current endpoint epoch, kernel conntrack count when available, and suspended seconds since the start. The worker's kernel-visible socket descriptor count and the gateway's conntrack count measure different resources. The scheduler sample is a point observation. For the selected-relay intervention the original relay stays stopped until the held application completes a full transaction on its alternate. For a worker restart the supervisor verifies a new process and the same pinned identity, then waits for a new application transaction. The idle gaps are between scheduled transactions. [Workload](../../net/platforms/linux/full_ip_lab.py) · [Receipt validation](../../net/platforms/linux/day_run.py)

An independent 8,700-active-second replay uses the original day code and historical executable to cross the previous failure point. The first launch ended before workload startup when the service did not become ready in ten seconds. A separate launch with a bounded resolver timeout reached the workload at 18:50:28 UTC on December 2. At 18:50:38 UTC it had completed ten active seconds. The historical runner needs its completed receipt to establish a result.
