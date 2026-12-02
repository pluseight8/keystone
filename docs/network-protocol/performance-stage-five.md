# Stage five routing and application measurements

The seven-node socket fixture measured 2,010 origin maintenance bytes for an initial exit search and 650 on the next search with two fresh independent first hops. Both paths still needed authenticated endpoint replies. The same fixture kept the original TCP stream working across a relay failure and stopped protected traffic when both branches were partitioned. This counter covers traffic charged at the origin. It excludes other nodes’ costs and transport headers. [Socket fixture](../../net/crates/keystone-node/tests/e2e_verification.rs) · [Path eligibility](discovery-stage-four.md)

## Per-node simulation

Each of 96 nodes has local scheduling state and a cache. Seeded runs use two graph families, two destinations per origin, 96 two-second ticks, intermittent endpoints, 30% more-mobile nodes, finite per-tick search capacities, varying link congestion, a regional partition, invalid metadata and peers that withhold a valid forward. The same random network events and request schedule drive both policies for a given seed. Simulation seeds are 17, 83, 419 and 877. Cache reuse requires two distinct paths observed in the previous ten seconds. A failed challenge returns the origin to bounded discovery. Capacity and congestion are abstract. The model omits actual transport, timers, cryptography and OS resource consumption. [Simulator](../../net/sim/discovery.py) · [Per-seed results](evidence/route-model-stage-five.json)

| Topology | Searches | Success, full → reuse | Two valid paths | Discovery frame-hops | Proof hop attempts |
| --- | ---: | ---: | ---: | ---: | ---: |
| Regional | 10,849 | 1,747 → 1,778 | 675 → 823 | 55,013 → 52,592 | 4,786 → 5,295 |
| Chordal | 10,458 | 1,301 → 1,313 | 256 → 319 | 63,598 → 62,574 | 3,224 → 3,471 |

Discovery frame-hops fell 4.4% and 1.6%. Additional challenges offset part of the saving. Even on this small network many endpoint pairs were unavailable during churn. The stage-four simulation used a different workload and accounting unit. Its total bytes and success counts cannot serve as the baseline for this table.

## Matched real-process trials

The first series alternated frozen stage four `0e7a32890f469471554998dfbf2f671203ee9d40` and stage five `30624923821aebcd61e6f4c00d41821104dcf8af` with the same one-relay TUN fixture. Four paired trials per condition ran on the same x86-64 host. A trial times 64 DNS probes during TCP echo load, then verifies bursts of 960-byte UDP echoes. TCP goodput counts validated payload in both directions. UDP goodput counts received verified payload once. The figures below are medians of per-trial results. Each p99 is the slowest successful DNS probe in its trial. CPU includes the fixture and its waited-for children. [Alternating runner](../../net/platforms/linux/compare_workloads.py) · [Packet workload](../../net/platforms/linux/netns_lab.py) · [First series and executable digests](evidence/transport-pilot-stage-five.json)

| Pilot condition | RTT p50 / p95 / p99, ms | Jitter, ms | TCP / UDP, Mbit/s | Fixture CPU, s | DNS timeouts / 256 | UDP echoes / 256 |
| --- | --- | --- | --- | --- | --- | --- |
| TLS clean, before | 0.265 / 0.555 / 0.825 | 0.208 | 169.167 / 191.304 | 0.263 | 0 | 256 |
| TLS clean, after | 0.221 / 0.422 / 0.626 | 0.195 | 195.355 / 234.576 | 0.257 | 0 | 256 |
| QUIC impaired, before | 8.582 / 13.175 / 27.419 | 2.343 | 2.435 / 2.237 | 0.368 | 6 | 249 |
| QUIC impaired, after | 8.545 / 12.328 / 28.718 | 2.045 | 1.454 / 0.829 | 0.343 | 7 | 252 |

Both conditions use one relay. The impaired fixture applies 2 ms netem delay and 1% random outer packet loss with seed 27. Scheduler timing determines which packets encounter loss. A timeout within a short echo burst materially changes measured goodput. Full-path individual async task lifetimes, head-of-line blocking and physical radio energy still need instrumentation. A separate four-node process profile measures heap allocations, resident memory and kernel threads. [Allocation and loss-seed measurements](allocations-stage-five.md) The in-process cipher measurement is recorded separately. [Record cost](crypto-stage-five.md#record-processing-cost)

## Release-candidate comparison

A second series compared the same frozen stage-four executable with `df64e2c303cf3daf07117545543b56101f224cb7`, including private initiator confirmation. Eight alternating pairs per condition ran on the same host while other isolated verification was active. Compare each build within its own series. This short workload is sensitive to packet scheduling and cannot isolate a particular code change. [All 32 trials and executable digests](evidence/transport-final-stage-five.json)

| Final condition | RTT p50 / p95 / p99, ms | Jitter, ms | TCP / UDP, Mbit/s | Fixture CPU, s | DNS timeouts / 512 | UDP echoes / 512 |
| --- | --- | --- | --- | --- | --- | --- |
| TLS clean, before | 0.300 / 0.668 / 1.337 | 0.276 | 141.674 / 163.308 | 0.279 | 0 | 512 |
| TLS clean, after | 0.267 / 0.617 / 1.054 | 0.216 | 159.633 / 165.377 | 0.277 | 0 | 512 |
| QUIC impaired, before | 8.701 / 14.203 / 39.310 | 3.005 | 4.791 / 0.842 | 0.453 | 13 | 499 |
| QUIC impaired, after | 8.640 / 13.263 / 32.468 | 2.055 | 1.969 / 2.517 | 0.396 | 10 | 504 |

The final run reproduced the lower TCP goodput on the impaired QUIC link (4.791 → 1.969 Mbit/s). UDP goodput moved in opposite directions between series. Clean TLS had higher median TCP goodput in both. The consistently lower impaired TCP result warrants investigation before a performance release. Three additional loss seeds produced mixed results, with the candidate faster in six of twelve pairs. Neither series estimates a WAN or game latency improvement. [Additional seeds](allocations-stage-five.md#impaired-quic-with-other-loss-seeds)

## Corrected TLS release

The last series compared stage-four `0e7a328` with `ee7a5fdc416e8daa925aa083034d9482ccc4238f`. The latter drains decrypted TLS data after each rustls processing step. Four alternating pairs per condition used the same fixture and seed 27. Impaired QUIC TCP goodput in this series rose despite the prior series’ decrease. This spread limits conclusions about QUIC performance. The TLS burst correction addresses a separately reproduced failure to deliver every byte. [All 16 additional application trials](evidence/transport-corrected-stage-five.json) · [Cross-version burst checks](evidence/mixed-burst-stage-five.json)

| Condition | RTT p50 / p95 / p99, ms | Jitter, ms | TCP / UDP, Mbit/s | Fixture CPU, s | DNS timeouts / 256 | UDP echoes / 256 |
| --- | --- | --- | --- | --- | --- | --- |
| TLS clean, before | 0.297 / 0.523 / 0.738 | 0.213 | 166.659 / 186.065 | 0.272 | 0 | 256 |
| TLS clean, after | 0.285 / 0.481 / 0.944 | 0.226 | 174.988 / 181.754 | 0.267 | 0 | 256 |
| QUIC impaired, before | 8.581 / 14.947 / 37.581 | 3.628 | 3.141 / 0.847 | 0.404 | 5 | 250 |
| QUIC impaired, after | 8.672 / 13.864 / 16.889 | 2.323 | 4.159 / 0.845 | 0.424 | 6 | 253 |

## Reproduction

Build the example in separate checkouts at each source commit with Rust 1.99.1 and separate target directories. Run the same stage-five Python fixture for both executables in disposable network namespaces with TUN, iproute2 and nftables. Result paths must be unused.

```sh
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-node --example tun_lab
python3 net/platforms/linux/compare_workloads.py --before "$BEFORE" --after "$AFTER" --pairs 4 --output paired.json
# For the release-candidate comparison, use --pairs 8 and a new output file.
python3 net/sim/discovery.py --seeds 17 83 419 877 > model.json
cargo test --locked --manifest-path net/Cargo.toml -p keystone-node --test e2e_verification controlled_discovery -- --nocapture
```
