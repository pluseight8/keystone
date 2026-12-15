# Sustained operation on Bazzite

The [supervised workload](day-stage-six.md#checking-the-stage-eight-journals) uses a protected IP path with a private test application, test relays and a consenting test exit. These results cover the specified release worker on one Bazzite host. They do not measure a public network, a phone or the system guard. The separate [three-node idle trial](nearby-stage-eight.md#idle-participation) exercises local participant sessions.

Each worker starts independent 300, 9,000 and 86,400 second tests in order. The clock starts over at each step. The previous installation's incomplete results remain excluded. Every row below links to the [verifier's](../../net/platforms/linux/day_evidence.py) sanitized output for one completed trial. The local comparison rechecks the frozen files and recomputes that output from the underlying journals.

## Runs of 9,000 active seconds

All seven finished 900 out of 900 transaction sets, including 900 TCP echoes, 900 IPv4 UDP echoes and 900 IPv6 UDP echoes. Each observed two epoch advances, one worker restart, one relay failover, ten transit permission cycles and recovery from 50 of 50 induced losses. No unprotected test-service packet or capture drop was observed. Restart and epoch changes are separate events. Automatic periodic replacement of complete cryptographic sessions remains disabled.

| Worker SHA-256 prefix | UDPv4 timeouts | UDPv6 timeouts | Retried sets, v4 / v6 | UDPv6 p99 with retries, ms | Longest recovery, ms | CPU, ms | Peak RSS, KiB | Captured packets |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [`1cd55a7c`](evidence/soak-device-id-stage-eight.json) | 0 | 74 | 0 / 22 | 3,321.132 | 7,991.530 | 4,790 | 12,312 | 174,041 |
| [`c2f226e8`](evidence/soak-flow-stage-eight.json) | 0 | 84 | 0 / 24 | 3,296.728 | 7,983.265 | 4,910 | 12,052 | 179,022 |
| [`ad5e5823`](evidence/soak-dns-stage-eight.json) | 0 | 84 | 0 / 25 | 3,312.697 | 7,987.845 | 4,960 | 12,488 | 181,373 |
| [`90ebb5eb`](evidence/soak-nearby-stage-eight.json) | 0 | 76 | 0 / 23 | 3,311.635 | 7,994.660 | 4,830 | 12,052 | 175,329 |
| [`05ed51cb`](evidence/soak-routed-stage-eight.json) | 0 | 86 | 0 / 25 | 3,316.181 | 7,992.567 | 4,920 | 12,388 | 176,671 |
| [`329b9ce6`](evidence/soak-vpn-stage-eight.json) | 4 | 84 | 1 / 24 | 3,303.285 | 7,997.989 | 4,970 | 12,620 | 175,032 |
| [`f41cf362`](evidence/soak-guard-stage-eight.json) | 0 | 76 | 0 / 22 | 3,321.597 | 7,988.536 | 5,020 | 12,372 | 183,291 |

The final row uses the worker in the installed r147 GNOME package. After its restart, the first and last 60-sample windows had median worker RSS of 11,708 and 10,200 KiB. File descriptors stayed at 15, with eight sockets and 17 threads at both medians. These are bounded observations. Peak scheduler occupancy between samples and resources outside the worker are not included.

The only IPv4 retries came from set 477 on `329b9ce6`. The recorded IPv6 reply preceded the start of loss by 0.160 ms. The next IPv4 probe began about 0.150 ms before loss, timed out four times and verified its reply after 3,299.551 ms. Loss lasted 2,001.756 ms. These timings use the monotonic event and transaction journals matching the hashes in that run's receipt. They describe the test controller's timing, with no wire-level timestamp.

All retried sets overlapped intentionally induced losses. The workload probes IPv6 first. The [order experiment](udp-stage-eight.md) and [loss timing experiment](udp-recovery-stage-eight.md) show how the first family can absorb the outage and subsequent TCP retransmission delay. Fewer timeouts than [stage seven](verification-stage-seven.md) in these samples do not establish a general IPv6 improvement.

## Runs of 86,400 active seconds

Each completed run below delivered all 8,640 sets, with a verified TCP echo and both UDP families per set. It recovered from all 480 induced losses and observed 23 hourly key epoch advances, one worker restart, one relay failover and 96 transit permission cycles. It verified 604,622,880 HTTPS bytes. No unprotected test-service packet or capture drop was observed. The verifier reported no host suspend time. These private test runs can overlap in wall time. Each starts from zero and uses a separately frozen worker and fixture.

| Worker SHA-256 prefix | UDPv4 timeouts | UDPv6 timeouts | Retried sets, v4 / v6 | UDPv6 p99 with retries, ms | Longest recovery, ms | CPU, ms | Peak RSS, KiB | Captured packets |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [`1cd55a7c`](evidence/day-device-id-stage-eight.json) | 0 | 716 | 0 / 204 | 3,318.987 | 7,993.775 | 47,260 | 13,148 | 1,621,970 |
| [`c2f226e8`](evidence/day-flow-stage-eight.json) | 4 | 744 | 1 / 209 | 3,320.214 | 7,997.426 | 46,650 | 13,108 | 1,683,685 |
| [`ad5e5823`](evidence/day-dns-stage-eight.json) | 0 | 760 | 0 / 215 | 3,305.372 | 7,996.033 | 47,990 | 12,848 | 1,689,590 |

Every set with a UDP retry overlapped an induced outage. The timing figures include the retries.

| Worker | Worker samples | Median RSS after restart, first → last, KiB | Max FDs / sockets / threads | Sampled KNP overhead, bytes |
| --- | ---: | ---: | ---: | ---: |
| `1cd55a7c` | 85,055 | 12,056 → 9,408 | 15 / 8 / 17 | 3,223,471 |
| `c2f226e8` | 85,056 | 12,016 → 9,396 | 15 / 8 / 17 | 3,305,200 |
| `ad5e5823` | 85,057 | 12,106 → 9,504 | 15 / 8 / 17 | 2,766,189 |

The first and last 60-sample windows after the restart had the same median descriptor, socket and thread counts on each listed worker. Peak RSS and cumulative CPU cover the sampled worker. The scheduler was empty at the sample points. Its occupancy between samples remains unknown. Observed epoch advances use the current session mechanism. The workload does not test automatic fresh session replacement.

The other four mixed runs, including the installed r147 binary, stopped at the [reinstallation checkpoint](verification-stage-eight.md#14-december-2026--reinstallation-checkpoint). None produced a terminal day receipt. Any replacement starts at zero. See the [current verification log](daily-readiness.md).
