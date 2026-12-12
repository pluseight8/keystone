# Does UDP probe order change which family times out?

**Yes, in the controlled outage test.** Reversing the probe order moved every sequential timeout from IPv6 to IPv4. Starting both probes together exposed both families to the same loss. Every probe ultimately returned the expected 600 bytes. [Timings and binary hashes](evidence/udp-stage-eight.json)

The [stage-seven 9,000-second run](verification-stage-seven.md) recorded 90 IPv6 timeouts across 26 sets. Each affected set's IPv6 measurement overlapped an induced outage. The [canonical workload](../../net/platforms/linux/full_ip_lab.py) finishes IPv6, including retries, before starting IPv4. A zero IPv4 count therefore gives little information about IPv4 during those same outages.

| Probe schedule | Sets across two runs | IPv4 timeouts | IPv6 timeouts | Verified replies, IPv4 / IPv6 |
|---|---:|---:|---:|---:|
| IPv6 first under loss | 4 | 0 | 16 | 4 / 4 |
| IPv4 first under loss | 4 | 16 | 0 | 4 / 4 |
| Concurrent under loss | 4 | 16 | 16 | 4 / 4 |
| Concurrent before and after the faults | 4 | 0 | 0 | 4 / 4 |

Two fresh isolated fixtures on Bazzite 45.20261207 used the same release worker from `c6042ed`, SHA-256 `13c91477b46950f1d7e56f56c8890af9f6f2ccdc0c51951d0743a4fb338117fa`. Each fixture had a protected application, two available relays, a pinned exit and a private dual-stack echo service. The [observer](../../net/platforms/linux/udp_pair_lab.py) reuses the ordinary fresh-socket retries, 750 ms attempt timeout and 30 s limit per family. It runs the three schedules in forward and reverse order, with an unaffected concurrent check at either end. Every fault applies 100% netem loss to the private `under0` egress for two seconds.

The per-set clock starts after installing loss and before signaling the application. The recorded loss interval ends immediately before requesting removal. The observer checks that each exposed probe started at least 750 ms before removal, timed out and recovered after removal. Each sequential control began after the first family's success. Concurrent probes during loss started within 0.043 ms of each other. Exposed probes verified 3.155–3.386 s after the set began. The two captures observed 9,158 and 9,225 underlay packets, with zero capture drops and zero direct service matches.

This short experiment deliberately aligns a fresh probe with each outage. It establishes how a sequential schedule can produce one-sided retry counts. It cannot attribute all 90 historical attempts, exclude a separate IPv6 issue, identify where individual packets were lost, or establish day-scale reliability. The qualification workload and its counters are unchanged.

## Reproduce

Use the [private Linux fixture prerequisites](../../net/platforms/linux/README.md), Python 3.12 or newer and `tc` with netem. Run as an ordinary user. Set `worker` to the release binary under test. Each invocation prints one timing record and creates fresh private namespaces.

```sh
sha256sum "$worker"
for trial in 1 2; do
    timeout --kill-after=5s 160s python3 net/platforms/linux/udp_pair_lab.py --binary "$worker"
done
```
