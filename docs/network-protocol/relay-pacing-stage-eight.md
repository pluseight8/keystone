# Does smoothing transit clients protect the relay’s own UDP?

The [next comparison](relay-inflight-stage-eight.md) holds the schedule constant and varies the number of outstanding requests per transit client.

**Neither schedule consistently improved own UDP while maintaining transit throughput.** At 300 requests/s per client, pacing yielded 12 extra timely replies out of 4,800 offers while the clients received 5.03% less payload within the window. At 120/s both experimental schedules returned fewer timely replies and less transit payload overall. Keep the existing default.

[Per-flow results](evidence/relay-pacing-stage-eight.jsonl) cover six loss seeds at each load, with one trial per combination. Each 16-second trial offered 800 own requests and 9,600 or 3,840 transit requests from two clients combined. A timely reply passed payload verification within 150 ms of the original offer time. Skipped offers remain in the denominator.

The [fixture](../../net/crates/keystone-node/examples/relay_load.rs) keeps the relay’s 50 requests/s, the 96 outstanding requests per origin and the four-second request timeout. The [shared QUIC link and budget](relay-budget-stage-eight.md) use the same burst loss, 4 Mbit/s, 12 ms one way and 64-packet queues. The volunteer limit stays at 10,485,760 B/s, with an effective 1,572,864 B/s under own load.

- `aligned` launches both synthetic clients on the same schedule.
- `staggered` delays the second client by half a period, 1.67 ms at 300/s or 4.17 ms at 120/s.
- `paced` also requires half a period between successive launches by the same client. This limits catch-up after a stall. All three modes use identical offer times for scoring.

These times describe task launches in the generator. The worker and its queue, admission, traffic accounting and packet handling are unchanged. Omitting `--transit-schedule` keeps the original timing and output fields.

## Burst loss

Each row combines six trials. The p95 column takes the median of the six RTT percentiles among verified own replies. Transit counts only verified 768-byte replies received by the end of the sending window. A win requires more timely own replies and at least 95% of the aligned transit volume on the same seed. Each winning pair also kept at least 95% for each client separately. Short gaps count successive launches by one client less than half a period apart.

| Requests/client/s | Schedule | Own verified | Own by 150 ms | p95 ms | Transit replies (% of aligned) | Wins | Short gaps |
|---:|---|---:|---:|---:|---:|---:|---:|
| 300 | `aligned` | 3,886 | 2,961 (61.7%) | 246.0 | 29,921 (100.00%) | — | 24 |
| 300 | `staggered` | 3,910 | 2,885 (60.1%) | 317.4 | 28,744 (96.07%) | 4/6 | 30 |
| 300 | `paced` | 4,016 | 2,973 (61.9%) | 344.3 | 28,416 (94.97%) | 2/6 | 0 |
| 120 | `aligned` | 4,124 | 3,747 (78.1%) | 234.2 | 19,984 (100.00%) | — | 0 |
| 120 | `staggered` | 3,591 | 3,027 (63.1%) | 324.1 | 16,699 (83.56%) | 2/6 | 0 |
| 120 | `paced` | 3,797 | 3,372 (70.2%) | 270.3 | 17,934 (89.74%) | 3/6 | 0 |

All trials reported zero policy blocks and zero scheduler drops. No client skipped an offer at the end of a burst trial. Clients skipped offers when 96 requests were outstanding. At 300/s that happened 23,019 times under aligned launches and 24,320 times with pacing. A high Jain index (minimum 0.99771) can accompany reduced throughput for both clients.

The aligned clients at 300/s had only 24 short gaps in 34,581 launches. At 120/s even the staggered clients had none. The large differences at 120/s cannot be attributed to removing measured launch bursts. Fixed netem seeds do not fix packet boundaries or scheduling. The shared Bazzite host also ran other workloads during parts of the series.

## Controls

On a rate-limited link without injected loss, four six-second controls at 120/s each verified all 300 own requests by 150 ms and all 1,440 transit replies, including the run without the schedule option. A two-second paced control with no transit verified 100 of 100 own requests by 150 ms.

We chose seed 71 at 120/s for a [separate repeat](evidence/relay-pacing-repeat-stage-eight.jsonl) after seeing only 179 verified replies with staggered launches. The first run's 71.6 ms p95 covered just those 179 successes out of 800 offers. The aligned run had a higher 232.9 ms p95 but verified 694 replies. Reversing the trial order on the same release binary changed which schedule won. The table above retains every original run and excludes this repeat.

| Schedule | Original own by 150 ms | Repeat own by 150 ms | Original transit in window | Repeat transit in window |
|---|---:|---:|---:|---:|
| Aligned | 625 | 628 | 3,408 | 3,324 |
| Staggered | 179 | 720 | 875 | 3,554 |
| Paced | 276 | 720 | 1,322 | 3,561 |

## Replay

Run the [Linux lab](../../net/platforms/linux/relay_load_lab.py) as an ordinary user with private network namespaces, Python 3.12+, `tc` with netem, `ip` and cached Rust dependencies. Each command creates its own isolated network. The measured executable had SHA-256 `532b5094fafc26a11274ec0364c5551c84e89c45102947bd1ec8e828df607df3`.

```bash
set -euo pipefail
out=$(mktemp -d)
cargo +1.99.1 build --release --locked --offline -j1 --manifest-path net/Cargo.toml \
  --target-dir "$out/target" -p keystone-node --example relay_load
relay_pacing_trial() {
  local profile=$1 rate=$2 seed=$3 mode=$4 seconds=$5
  local options=() destination=${6:-$out}
  if [[ $mode != default ]]; then options=(--transit-schedule "$mode"); fi
  python3 -B net/platforms/linux/relay_load_lab.py \
    --binary "$out/target/release/examples/relay_load" --hops 1 --modes quic \
    --profiles "$profile" --rates "$rate" --seed "$seed" --seconds "$seconds" \
    "${options[@]}" --output "$destination/$profile-$rate-$seed-$mode-$seconds.jsonl"
}
for rate in 300 120; do
  for seed in 311 71 137 509 19 997; do
    case "$seed" in
      311|137|19) modes=(aligned staggered paced) ;;
      *) modes=(paced staggered aligned) ;;
    esac
    for mode in "${modes[@]}"; do relay_pacing_trial burst "$rate" "$seed" "$mode" 16; done
  done
done
for mode in default aligned staggered paced; do relay_pacing_trial rate-only 120 311 "$mode" 6; done
relay_pacing_trial rate-only 0 311 paced 2
# Separate repeat in reverse order. Keep the original binary.
mkdir "$out/repeat"
for mode in aligned staggered paced; do
  relay_pacing_trial burst 120 71 "$mode" 16 "$out/repeat"
done
```
