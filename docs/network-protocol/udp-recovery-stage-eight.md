# Why can UDP wait another 1.4 seconds after a two-second outage?

**The first echo requests reached the service alongside a TCP retransmission.** In the original private fixture both hops use TLS over TCP. An earlier [probe order test](udp-stage-eight.md) explained which address family sees the outage. Here, moving the first UDP request 450 ms later cut the wait after recovery by about 1.2 seconds for both families. [Original TLS measurements and file hashes](evidence/udp-recovery-stage-eight.json)

| First probe after loss began | Sets, IPv4 / IPv6 | UDP timeouts per set | TCP retransmissions per set | Echo requests at service per set | Probe to verified echo, ms | Loss removed to verified echo, ms |
|---|---:|---:|---:|---:|---:|---:|
| No loss | 4 / 4 | 0 | 0 | 1 | 0.784–1.446 | — |
| 100 ms | 4 / 4 | 4 | 5 | 5 | 3,339.519–3,367.021 | 1,437.351–1,464.326 |
| 550 ms | 4 / 4 | 2 | 4 | 3 | 1,671.908–1,682.726 | 220.569–231.477 |

The [fixture](../../net/platforms/linux/full_ip_lab.py) supplies TLS-only contacts on the client and both relays. Its private link to the exit carries the [ordered transport](../../net/crates/keystone-transport/src/lib.rs) even when the inner application sends UDP. For each of 16 outages only one of the two relay-to-exit TCP sockets recorded retransmissions. Relative to the **first probe**, its counter increased around 0.2, 0.4, 0.8 and 1.7 seconds. For the early probes the fourth increase still fell inside the outage. The next increase came around 3.34 seconds. For the later probes the fourth increase came after the link recovered.

The service saw the first request inside the final TCP counter interval in 15 cases and 0.220 ms after that interval in one case. These intervals were 14.677–16.058 ms wide. Each group of three or five requests reached the service within 0.385–0.947 ms. Verification followed the first service receipt within 1.298 ms. This supports a delay on the way **to** the service as TCP retransmits missing data and releases queued frames in order. A counter cannot identify which application packet a segment carried. The experiment cannot assign a cause to each historical timeout or predict QUIC or public-network behavior.

## Would QUIC help?

**It depended on when the probe started.** Four [additional runs](evidence/udp-recovery-comparison-stage-eight.json) used the same worker, one transport per run, in QUIC, TLS, TLS, QUIC order. Each row covers four probes per family during separate outages. Recovery runs from removal of the loss rule to verification by the application.

| First probe | Both hops | UDP timeouts across 8 sets | Median recovery, ms | Recovery range, ms |
|---|---|---:|---:|---:|
| 100 ms | TLS/TCP | 32 | 1,439.9 | 1,401.9–1,447.6 |
| 100 ms | QUIC | 18 | 106.1 | 101.7–352.6 |
| 550 ms | TLS/TCP | 16 | 225.4 | 223.7–229.1 |
| 550 ms | QUIC | 16 | 555.2 | 51.9–556.7 |

Every early QUIC probe recovered faster than every early TLS probe. Six of eight late QUIC probes took longer than the slowest late TLS probe, despite identical timeout counts. All 48 probes verified their payload, including 16 clean controls with no retries. Each set had as many service receipts as attempts. All four captures recorded zero drops and zero direct service matches.

The comparison exposes only the selected addresses on each pinned contact. No established TCP link to the exit appeared during QUIC sampling. The empty `tcp_retransmissions` array for QUIC says nothing about QUIC retransmissions. The client classifies [IP exit requests](../../net/crates/keystone-node/src/node.rs#L3022) as interactive. The [relay](../../net/crates/keystone-node/src/node.rs#L3918) prefers datagrams only for bulk traffic, so these requests use the [ordered QUIC stream](../../net/crates/keystone-transport/src/quic.rs#L307) on the impaired hop. This comparison does not isolate a QUIC timer or test a direct exit.

Keep the existing [QUIC preference with TLS fallback](../../net/crates/keystone-transport/src/lib.rs#L160) when both endpoints are available. These results give no consistent reason to force one transport or to extend the UDP deadline. Report time to a verified reply alongside retries. The later probes show why the count alone can miss a delay.

## Measurement and reproduction

The [separate observer](../../net/platforms/linux/udp_recovery_lab.py) reuses the ordinary 600-byte payload check, fresh socket per attempt, 750 ms timeout and 30 s limit. It runs one family at a time, repeats the fault sequence in reverse and checks both families before and after the faults. Each outage applies 100% netem loss to the private underlay egress for two seconds. All 24 probes eventually verified their payload. The two captures counted 9,273 and 8,953 packets with zero drops or direct service matches. The qualification workload and release worker are unchanged.

Times are monotonic milliseconds from installation of the loss rule or the start signal for a clean set. `restored_ms` is sampled after removal. `service_ms` records calls in the echo process immediately after receiving a datagram and before sending the reply. The observer polls `ss -ti` for the two private relay sockets. Each anonymous list in `tcp_retransmissions` contains triples of earliest time, latest time and change in the cumulative TCP_INFO retransmission count. The bounds span the start of the preceding read and the end of the current read. Empty lists mean no observed changes. The observer checks socket continuity and reports the observed increments without requiring a particular TCP timer schedule.

Adding transport selection changed the diagnostic script hashes in the second receipt. The default remains TLS. The original order test passed again on the updated runner with all 16 replies, 8,536 packets, zero capture drops and zero direct matches. Its result is under `order_control` in the comparison receipt.

Use the [Linux lab prerequisites](../../net/platforms/linux/README.md), Python 3.12 or newer, `tc` with netem and `ss` with TCP_INFO. The Bazzite runs used Linux `7.3.6-ogc4.1.fc45.x86_64`, iproute2 7.0.0, private tmpfs scratch space and the `b5ad524` worker with SHA-256 `52a524232707d0f56170ae9cd10f718d6af3cdc7f97bfc71d1cbf3c6402c1790`. Set `worker` to the release binary under test. Run as an ordinary user.

```bash
set -euo pipefail
sha256sum "$worker"
ss -V
for transport in quic tls tls quic; do
  TMPDIR="$XDG_RUNTIME_DIR" timeout --kill-after=5s 160s \
    python3 -B net/platforms/linux/udp_recovery_lab.py --binary "$worker" --transport "$transport"
done
TMPDIR="$XDG_RUNTIME_DIR" timeout --kill-after=5s 160s \
  python3 -B net/platforms/linux/udp_pair_lab.py --binary "$worker"
```
