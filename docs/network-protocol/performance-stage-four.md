# Stage-four transport performance baseline

This comparison uses the same pinned client, exit, assigned TUN routes, IPv4 service and release binary in every trial. The tested variables are TLS/TCP versus QUIC, a direct path versus one forwarding relay, and a clean underlay versus 2 ms netem delay with 1% seeded random outer-packet loss. The fixture authenticates the selected transport and verifies the returned application bytes. All paths are within disposable namespaces on one Linux machine. These measurements establish a baseline for subsequent changes. [Kernel fixture](../../net/platforms/linux/netns_lab.py) · [Rust fixture worker](../../net/crates/keystone-node/examples/tun_lab.rs)

Each trial sends 64 ordinary UDP DNS requests with a 500 ms timeout under concurrent TCP load. The load repeatedly opens a TCP connection, sends 8 KiB and verifies the 8 KiB reply. Goodput is the sum of those validated payload bytes in both directions divided by the workload time. RTT percentiles use nearest rank over successful queries. With at most 64 successful queries, the per-trial p99 is its maximum. Jitter is the mean absolute difference between successive successful RTT observations in acquisition order. DNS timeouts and netem outer packet drops measure different layers.

## Baseline results

The 24 trials ran from 21:06:40 to 21:07:20 UTC on 1 December 2026 on Linux `7.2.15-1-omarchy` x86-64, Rust 1.99.1, Python 3.14.8 and iproute2 7.3.0. Each condition had three trials in seeded shuffled order. The table shows medians of the three per-trial metrics and total losses for each condition.

| Path | Transport | Underlay | DNS timeouts | RTT p50 / p95 / p99, ms | Jitter, ms | TCP goodput, Mbit/s |
| --- | --- | --- | ---: | --- | ---: | ---: |
| Direct | QUIC | Clean | 0/192 | 0.185 / 0.453 / 1.104 | 0.185 | 186.095 |
| Direct | TLS/TCP | Clean | 0/192 | 0.193 / 0.362 / 0.644 | 0.149 | 223.629 |
| One relay | QUIC | Clean | 0/192 | 0.268 / 0.619 / 0.743 | 0.253 | 158.737 |
| One relay | TLS/TCP | Clean | 0/192 | 0.246 / 0.550 / 1.079 | 0.213 | 154.125 |
| Direct | QUIC | Netem | 3/192 | 4.328 / 8.368 / 12.444 | 1.344 | 5.028 |
| Direct | TLS/TCP | Netem | 0/192 | 4.370 / 8.805 / 24.881 | 1.970 | 11.566 |
| One relay | QUIC | Netem | 3/192 | 8.652 / 14.934 / 22.162 | 3.273 | 6.040 |
| One relay | TLS/TCP | Netem | 0/192 | 8.637 / 16.779 / 29.382 | 3.143 | 6.287 |

The impaired conditions recorded 61 direct and 138 relayed outer packet drops for QUIC, and 48 direct and 105 relayed drops for TLS/TCP. The worst successful RTT in individual TLS/TCP trials reached 217.912 ms direct and 232.369 ms relayed. Six QUIC queries timed out and therefore contribute to the loss counts. The successful-query RTT tails depend on which queries completed, and the workloads apply delay and loss together. This observation alone cannot isolate head-of-line blocking, estimate a stable p99 or rank the transports for arbitrary traffic.

Separate ten-second clean runs measured actual Rust fixture worker RSS after each combined TCP/DNS probe set. Each yielded five samples. Direct QUIC ranged from 8,572 to 8,664 KiB, direct TLS/TCP from 8,628 to 8,660 KiB, relayed QUIC from 8,964 to 9,044 KiB, and relayed TLS/TCP from 9,000 to 9,068 KiB. For the load trials the receipt records whole-fixture child-process CPU time. Per-condition medians span 0.171–0.307 user seconds and 0.069–0.143 system seconds. Those include namespace setup, Python service and probe code, and the Rust worker.

## Comparison with bounded QUIC receive work

Revision `f4030dda96c4d18a6d724c79853d0294e210e622` ran the same ordered schedule and fixture bytes from 21:08:45 to 21:09:25 UTC. Its release executable SHA-256 is `84b1ff1398d2d0b6e9aecf086855a459d39b4951905e3a9becf07d4b6a11375b`. This revision includes the serial QUIC receive parser, retired session key handling, the update verifier and Android package metadata. The comparison evaluates the two release builds together.

| Path | Transport | Underlay | DNS timeouts | RTT p50 / p95 / p99, ms | Jitter, ms | TCP goodput, Mbit/s |
| --- | --- | --- | ---: | --- | ---: | ---: |
| Direct | QUIC | Clean | 0/192 | 0.299 / 0.489 / 0.531 | 0.203 | 174.368 |
| Direct | TLS/TCP | Clean | 0/192 | 0.225 / 0.403 / 0.777 | 0.195 | 187.691 |
| One relay | QUIC | Clean | 0/192 | 0.295 / 0.560 / 0.674 | 0.242 | 143.408 |
| One relay | TLS/TCP | Clean | 0/192 | 0.198 / 0.447 / 0.711 | 0.215 | 202.566 |
| Direct | QUIC | Netem | 2/192 | 4.354 / 8.649 / 10.180 | 1.215 | 12.419 |
| Direct | TLS/TCP | Netem | 0/192 | 4.459 / 8.817 / 13.255 | 1.761 | 11.721 |
| One relay | QUIC | Netem | 0/192 | 8.680 / 13.472 / 44.156 | 2.933 | 0.936 |
| One relay | TLS/TCP | Netem | 0/192 | 8.710 / 16.595 / 22.465 | 2.510 | 6.481 |

The focused release-mode regression delivered 258 reliable QUIC frames in order across two consecutive streams. The first stream carried 257 frames against a receive channel capacity of 256. The revised parser grants one inbound reliable unidirectional stream and processes it serially. The latency workloads use ordinary peers, and the focused test independently verifies FIFO delivery across stream boundaries. [QUIC parser and regression](../../net/crates/keystone-transport/src/quic.rs) · [Stage-four security evidence](security-stage-four.md)

In the first matrices, impaired one-relay QUIC goodput differed substantially across builds. To check repeatability, a follow-up ran six interleaved pairs for that condition and reversed the build order every other pair. The initial 6.040 to 0.936 Mbit/s median decrease did not recur. Four pairs ran faster on the candidate and two ran faster on the baseline. Both builds had individual successful DNS requests above 200 ms. The two builds completed all fixture trials, and these runs establish neither a repeatable speedup nor a repeatable throughput regression.

| Build | TCP goodput median, Mbit/s | TCP goodput range, Mbit/s | DNS timeouts |
| --- | ---: | ---: | ---: |
| Baseline | 2.524 | 1.223–4.809 | 7/384 |
| Candidate | 2.904 | 1.501–6.008 | 6/384 |

## Reproduce the measurements

The baseline source revision is `c1c474a1a8b4210e044a5c576fe9c40d3650e84e`. Its `tun_lab` release executable SHA-256 is `49831eb2073add75eeca6d55f1d353ff345f47f9a82051b62e7714c3baf55b4a`. The Python fixture has the same SHA-256 for both revisions, `68dc506500b2b41af4534855594035b6489fb6733baf2c0c6a667160d79aa0d4`. Run on Linux with Rust, Python 3.12 or newer, iproute2 and nftables. The kernel needs `/dev/net/tun`, unprivileged user/network namespaces and the netem qdisc. Cargo can use the offline cache after dependencies are downloaded.

```sh
revision=c1c474a1a8b4210e044a5c576fe9c40d3650e84e
scratch=$(mktemp -d)
git archive "$revision" net | tar -xf - -C "$scratch"
cargo build --locked --release --manifest-path "$scratch/net/Cargo.toml" -p keystone-node --example tun_lab
python3 - "$scratch" <<'PY'
import itertools, random, subprocess, sys
from pathlib import Path
root = Path(sys.argv[1]) / 'net'
conditions = list(itertools.product(('direct', 'relay'), ('quic', 'tls'), ('clean', 'netem')))
order = random.Random(407)
for repetition in range(1, 4):
    schedule = conditions.copy()
    order.shuffle(schedule)
    for path, transport, condition in schedule:
        flags = [flag for enabled, flag in (
            (path == 'direct', '--direct'), (transport == 'tls', '--tls'),
            (condition == 'netem', '--netem'),
        ) if enabled]
        print(repetition, path, transport, condition, flush=True)
        subprocess.run([
            'timeout', '--kill-after=5s', '40s', sys.executable,
            root / 'platforms/linux/netns_lab.py', '--binary',
            root / 'target/release/examples/tun_lab', '--benchmark', *flags,
        ], check=True)
PY
```

To reproduce the second matrix, substitute its revision and create a fresh scratch directory. In the paired follow-up, run `--benchmark --netem` for both builds in each pair and alternate their order. To reproduce the separate baseline RSS measurement, replace `--benchmark` with `--soak-seconds 10`, omit `--netem`, and run one case for each direct/relay and QUIC/TLS combination. The fixture samples `VmRSS` in `/proc` after each probe set. The artifact folder preserves each aggregate workload observation, the trial order, the whole-fixture CPU counters and the separate RSS receipt.

## Measurement limits

This experiment covers local DNS latency under competing application traffic, short bidirectional TCP goodput, qdisc drops and sampled baseline memory. It leaves candidate memory, per-crate CPU and allocation profiles, startup, rekey and recovery timing, control traffic volume, and long-haul or heavily contended relay performance to separate fixtures. The underlay applies a fixed delay and random loss on one host. It cannot establish Internet, game or call latency. A rate observed over 64 sequential DNS requests can depend on the duration of a handful of timeouts and TCP connection starts.
