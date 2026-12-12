# How many requests should each transit client keep pending?

Keep the current policy. A smaller window sometimes improved the relay’s own UDP delivery, but the same settings degraded transit or local delivery in other runs. Only the [load generator](../../net/crates/keystone-node/examples/relay_load.rs) has a new option. No existing participant, relay, queue policy, charging rule or transport format changed.

[Rayburst](https://github.com/AnInsomniacy/rayburst#features) separates the number of active tasks from the limits on streams and connections. Here the [Linux fixture](../../net/platforms/linux/relay_load_lab.py) restricts outstanding requests at each of two synthetic senders independently. The relay’s own sender keeps 96 slots. When there is no slot, an offer counts as skipped and remains in the denominator. The counters distinguish skips, requests rejected or failed, four-second timeouts and verified replies.

## Results

The [complete matrix](evidence/relay-inflight-stage-eight.jsonl) used four loss seeds for every setting. Each 16-second run offered 800 local datagrams of 96 bytes and two streams of 768-byte transit datagrams. Each row below combines four runs. Local success requires an exact reply within 150 ms of the original scheduled time. Transit counts only exact replies inside the 16-second window. The p95 column is the median of per-run p95 RTTs for successful local requests, so it excludes skipped and failed requests.

| Per-client offers/s | Per-client limit | Timely own / 3,200 | Own p95, ms | Transit replies | Transit vs 96 | Paired wins |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 300 | 96 | 1,497 | 278.48 | 14,479 | 100% | control |
| 300 | 64 | 1,910 | 202.04 | 15,072 | 104.10% | 2/4 |
| 300 | 32 | 2,796 | 105.51 | 18,596 | 128.43% | 3/4 |
| 120 | 96 | 2,419 | 213.48 | 12,715 | 100% | control |
| 120 | 64 | 2,637 | 190.62 | 13,366 | 105.12% | 2/4 |
| 120 | 32 | 2,143 | 115.30 | 10,330 | 81.24% | 3/4 |

A paired win requires more timely own replies **and** at least 95% of the control payload for **each** transit client at the same seed, rate and generator build. At 120/s with seed 137, a limit of 32 delivered 415 and 416 transit replies versus 1,718 and 1,708 for 96. Both clients shared the channel almost equally in either case. Fairness alone would miss the loss.

An earlier [21-run pilot](evidence/relay-inflight-pilot-stage-eight.jsonl) used a temporary generator with the limit selected by environment variable. After the first seed, the pilot omitted 64 at 120/s. Only the balanced repeat should be used for a four-seed comparison at that setting. At 300/s the pilot’s limit of 32 delivered 2,304 timely own replies versus 1,859 at 96, retaining 84.92% of transit. At 120/s it yielded 2,555 versus 2,031 and retained 109.00%. Across both series only four of thirteen repeated comparisons won twice. Two lost twice and seven changed outcome.

The generator hashes are `c3e9d077bf0f5ebe49d22e4cea2badc67e4abe2c9571b1371f78c32aee027eea` (pilot) and `0aba772e68d2c605af15b9bf5045e1827a0edd94ef187b445717ca83aac6fb66` (repeat). Both used the same production sources as [3fce737](https://github.com/pluseight8/keystone/commit/3fce737a946e72c23e5dfa5fd8db4ef436dc8e90). The shared Bazzite machine ran other tests concurrently. Repeating a netem seed does not fix packet order, CPU scheduling or cryptographic session randomness.

## Reproduce

Check both recorded series with standard Python. The [comparison](../../net/platforms/linux/relay_inflight_compare.py) reports each build separately, followed by totals matched to the control within each build. Counts and byte balances, the per-run Jain index, duplicate rows and the exact sets of trials are checked.

```sh
python3 net/platforms/linux/relay_inflight_compare.py \
  docs/network-protocol/evidence/relay-inflight-pilot-stage-eight.jsonl \
  docs/network-protocol/evidence/relay-inflight-stage-eight.jsonl
```

To repeat the full matrix on a private Linux lab host, use Python 3.12+, Rust 1.99.1, iproute2 with netem and unprivileged user namespaces. The [burst profile](../../net/platforms/linux/transport_lab.py) uses a separate veth pair per run with 4 Mbit/s, 12 ms one way, 64 packets per queue and burst loss. The one-hop QUIC fixture fixes the [schedule](relay-pacing-stage-eight.md) to aligned, with a 10,485,760 B/s ceiling and an effective 1,572,864 B/s under own load. No public host is involved. Omitting `--transit-inflight` preserves the old result shape.

```bash
set -euo pipefail
export RUSTUP_TOOLCHAIN=1.99.1
cargo build --release --locked --manifest-path net/Cargo.toml -p keystone-node --example relay_load
out=$(mktemp -d)
seeds=(311 71 137 509)
for i in 0 1 2 3; do
    rates=(300 120)
    if ((i % 2)); then rates=(120 300); fi
    for rate in "${rates[@]}"; do
        caps=(32 64 96)
        if ((rate == 120)); then caps=(96 64 32); fi
        for j in 0 1 2; do
            limit=${caps[(i+j)%3]}
            file="$out/$rate-${seeds[i]}-$limit.jsonl"
            python3 -B net/platforms/linux/relay_load_lab.py \
              --binary net/target/release/examples/relay_load --modes quic --hops 1 \
              --seconds 16 --rates "$rate" --seed "${seeds[i]}" --profiles burst \
              --transit-schedule aligned --transit-inflight "$limit" --output "$file"
            cat "$file" >> "$out/matrix.jsonl"
        done
    done
done
python3 -B net/platforms/linux/relay_inflight_compare.py "$out/matrix.jsonl"
```
