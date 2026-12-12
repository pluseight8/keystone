# Own UDP on a shared QUIC relay

With two clients offering 300 requests/s each on a lossy link, an explicit volunteer budget of **4,000,000 B/s** raised the relay's own timely replies from **62.7% to 80.4%** of offers. All six seeds improved on that measure. The cost was **52.6% fewer verified transit replies**. At 120 requests/s per client only four seeds improved. These [60 private trials](evidence/relay-budget-stage-eight.jsonl) support a choice for this particular load. Production defaults and consent settings are unchanged.

## Burst loss

Each row combines six 16-second trials with 4,800 own offers. The two clients together offered 57,600 transactions at 300/s each or 23,040 at 120/s each. A win means more own replies by 150 ms than the 10 MiB/s default on the same seed. The p95 column takes the median of six per-run RTT percentiles among verified own replies.

| Offers/client/s | Cap B/s | Effective B/s | Own verified | Own by 150 ms | Wins | p95 ms | Transit verified | Min Jain |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 300 | 10,485,760 | 1,572,864 | 3,616 | 3,011 | — | 259.8 | 28,204 | 0.99635 |
| 300 | 4,000,000 | 600,000 | 4,294 | 3,857 | 6/6 | 228.0 | 13,379 | 0.98071 |
| 300 | 2,000,000 | 300,000 | 4,200 | 4,097 | 5/6 | 93.3 | 4,876 | 0.90887 |
| 300 | 1,000,000 | 150,000 | 4,448 | 4,372 | 6/6 | 51.4 | 1,309 | 0.89597 |
| 120 | 10,485,760 | 1,572,864 | 4,196 | 3,769 | — | 236.2 | 20,069 | 0.99997 |
| 120 | 4,000,000 | 600,000 | 4,269 | 3,920 | 4/6 | 222.8 | 15,462 | 0.96391 |
| 120 | 2,000,000 | 300,000 | 4,281 | 4,131 | 4/6 | 86.1 | 6,527 | 0.77354 |
| 120 | 1,000,000 | 150,000 | 4,517 | 4,504 | 6/6 | 47.5 | 2,664 | 0.90699 |

At 4,000,000 B/s the high-load p95 improved on only four seeds. At 120/s on seed 311 timely own replies fell from 633 to 516. With a 2,000,000 B/s cap on seed 19 at 120/s the two clients verified 911 and 271 replies. Jain's index compares their verified payload bytes returned inside the sending window. It can be high when both clients receive very little.

Four unloaded burst controls returned 3,031 of 3,200 own offers by 150 ms. In eight rate-only controls with no configured loss, every budget returned all 800 own replies by 150 ms at 120/s. Only the default returned all 3,840 transit replies at that rate.

## Measurement and replay

The [workload](../../net/crates/keystone-node/examples/relay_load.rs) uses one relay, local TLS client legs and a shared QUIC hop to a pinned exit with a loopback UDP echo. The [stage-seven link](latency-stage-seven.md) has 4 Mbit/s, 12 ms delay and a 64-packet queue per direction. The relay offers 96-byte requests at 50/s and the clients use 768 bytes each. Each origin permits 96 outstanding requests with a four-second timeout. `by_due_plus_150ms` counts verified replies within 150 ms of the original scheduled time, including scheduling lag. Skipped opportunities stay in the denominator.

The fixture keeps Low Latency and the own-load signal active throughout. The policy admits transit at 15% of `max_transit_bytes_per_sec` with one second of burst credit. It charges ingress and projected egress together. This experiment does not test automatic load detection. Omitting `--transit-bytes-per-sec` retains the policy default.

Run the [Linux runner](../../net/platforms/linux/relay_load_lab.py) from the repository root with Python 3.12+, `ip`, `tc`, netem, rootless namespaces and cached Cargo dependencies.

```sh
set -eu
out=$(mktemp -d)
cargo +1.99.1 build --locked --offline --release --manifest-path net/Cargo.toml \
  --target-dir "$out/target" -p keystone-node --example relay_load
relay_trial() {
  python3 net/platforms/linux/relay_load_lab.py --binary "$out/target/release/examples/relay_load" \
    --seconds 16 --modes quic --hops 1 --profiles "$1" --seed "$2" \
    --transit-bytes-per-sec "$3" --rates "$4" --output "$out/$1-$2-$3-$4.jsonl"
}
for cap in 10485760 4000000 2000000 1000000; do
  for rate in 300 120; do
    for seed in 311 71 137 509 19 997; do relay_trial burst "$seed" "$cap" "$rate"; done
    relay_trial rate-only 311 "$cap" "$rate"
  done
done
for seed in 311 71 137 509; do relay_trial burst "$seed" 10485760 0; done
wc -l "$out"/*.jsonl
```

The replay runs sequentially. The historical `series` labels identify the four concurrent main seeds, two additional seeds (19 and 997) and 12 controls. Each trial had private namespaces on a shared host. There is one sample per combination. Scheduling and packet boundaries can change the loss sequence even with identical seeds.

The 60 rows came from Bazzite 45.20261207 x86-64, Rust 1.99.1 and an export of `25d1255c5e603b67ec7aac697ab9ab70de703655`. A temporary example read the budget from an environment variable and took separate clock readings for RTT, window and deadline. Its SHA-256 was `bda7fd19ac1d17a35d11444041f006ebf03ffa2e2c3cca856f27f3d93681e0a7`. The maintained example accepts a command argument and takes one verification timestamp for all three measurements. Its separate six-second checks on burst seed 311 at 300/s used SHA-256 `f940a150ac58acb05b861b9961b34b67181024f9b1f107e7b271e7f007907c62` and confirmed effective rates of 1,572,864 B/s with no flag and 600,000 B/s at 4,000,000 B/s.
