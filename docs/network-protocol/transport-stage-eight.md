# Producer backlog and voluntary relay measurements

Follow-up tests compared [transit schedules](relay-pacing-stage-eight.md) and [per-client limits on outstanding requests](relay-inflight-stage-eight.md). Neither experiment justified changing the shipping policy.

The [reliable sender](../../net/crates/keystone-transport/src/queue.rs) now admits one encoder per neighboring link at a time. In a blocked-writer test, 64 concurrent calls each supplied 16 KiB. Stage seven retained 64 additional encodings waiting for admission, totaling 1 MiB. The same test now retains one, totaling 16 KiB. These counts exclude caller-owned input frames, allocator overhead and the active write. A larger legal frame can still occupy the byte budget exclusively.

The encoder takes a FIFO turn before allocating its output. Canceling a waiter releases its turn. A QUIC datagram that fits still bypasses this queue. Oversized datagrams can reuse the encoding when uncontended and must encode again after waiting. The wire format, authentication, 16-slot queue, 16 KiB writer budget and reliable ordering are unchanged. Sender applications still need their own bounds on pending work.

## What delay does the application see?

On Bazzite 45.20261207 x86-64, Rust 1.99.1, the [isolated neighbor fixture](../../net/platforms/linux/transport_lab.py) offered 7,200 frames in 12 seconds. The [stage-seven burst profile](latency-stage-seven.md) uses 4 Mbit/s, 12 ms one way, 64 packets and seeded Gilbert–Elliott loss in each direction. The echo gets the next seed. A 3 s drain follows. The baseline uses `cf5a129c52bc6eb5af110ac629b981176fdaeda9` built on this host. [Machine-readable observations](evidence/latency-stage-eight.jsonl)

The new fixture records the time from the original schedule to the verified echo of each small frame. It can skip synthetic offers already over a chosen age **before construction**. The production client has no such expiry policy. The default experiment submits in schedule order until cutoff. With a 25 ms limit the generator skips stale offers, keeping every twentieth original offer small. Echo validation uses each submitted frame's ordinal so skipped offers cannot mask a gap on a reliable stream. Reliable frames already admitted can still take seconds to arrive.

| Transport / seed | Verified of 7,200, seven / eight / eight at 25 ms | Expired / unsent at cutoff, 25 ms | Construction lag p99 ms, eight / 25 ms | Small echo from schedule p99 ms, eight / 25 ms |
|---|---:|---:|---:|---:|
| QUIC stream / 311 | 3,721 / 3,701 / 4,176 | 3,013 / 11 | 5,797 / 24.8 | 6,057 / 1,695 |
| QUIC stream / 71 | 3,848 / 3,878 / 3,674 | 3,479 / 47 | 3,903 / 24.8 | 6,039 / 2,017 |
| TLS / 311 | 5,643 / 5,661 / 5,515 | 1,672 / 13 | 2,545 / 24.7 | 3,432 / 958 |
| TLS / 71 | 5,698 / 5,673 / 5,614 | 1,575 / 11 | 2,506 / 24.8 | 3,804 / 1,426 |

Every submitted echo in the table verified. Only successful small echoes enter the last column. Expiry changed which offers were sent and reduced verified count in three of four pairs. Without expiry the new single-producer benchmark still accumulated seconds of lag. On the 20 Mbit/s clean profile both new modes returned all 7,200 offers with either budget. Without expiry, clean client CPU seconds rose from 0.58 to 0.70 on QUIC and from 0.41 to 0.56 on TLS. These are individual runs with additional measurement work in the new executable. The client peak RSS includes pre-exec overhead. The independent 4 s datagram check returned only 653 of 2,400 on burst loss and all 2,400 on clean.

## Sharing a QUIC leg

The [relay fixture](../../net/crates/keystone-node/examples/relay_load.rs) ran for 16 s with one relay, Low Latency and the own-load signal. The relay offered 800 of its own UDP transactions. Two TLS clients offered 120 or 300 transactions/s each. The shared QUIC path used the same burst profile. The [per-flow rows](evidence/relay-load-stage-eight.jsonl) distinguish successful replies, actual attempts and offers, and include Jain's index for the two clients' in-window reply bytes. A score near 1 can accompany poor delivery.

At 300/s per client the stage-seven build returned 642 and 647 own replies on seed 311 and 273 and 573 on seed 71. The new build returned 646 and 615 on seed 311 and 456 and 546 on seed 71. Another seed-311 run after rebuilding returned just 303 replies in 704 attempts. Even at 120/s, seed 311 regressed from 722 to 613 while seed 71 improved from 694 to 732. With the same rate limit but no configured loss both builds returned all own and transit replies at 120/s. The results leave the own UDP problem open. Neither a fixed half-full reliable-queue cutoff at the relay nor a 4 KiB datagram buffer reservation at the exit consistently improved delivery in exploratory trials. Neither change is enabled.

## Reproduce

Use Python 3.12 or newer, `ip`, `tc`, user and network namespaces and netem. Run as a regular user. These checks use separate temporary veth pairs. The shared host had other active workloads. Packet boundaries, scheduling and loss positions vary even with fixed seeds. Each row records a binary hash and the build series.

The paired runs used the original stage-seven dependency lock with serde_json 1.0.154. The extra `eight-final` rows repeat one case per binary after adding the fallback FIFO unit test and rebuilding. The `eight-updated` rows rerun those two cases after updating serde_json to 1.0.157. That last QUIC run verified 4,504 submissions with 2,673 expired offers and 23 unsent at cutoff. The relay received 660 of its 800 own replies. These single runs cannot isolate any effect of the dependency change. The commands below use the checkout's lock for current builds.

```sh
manifest=net/Cargo.toml
cargo test --locked --release --manifest-path "$manifest" -p keystone-transport --features benchmark-observer --all-targets
python3 net/platforms/linux/test_transport_lab.py
out=$(mktemp -d)
mkdir "$out/old"
git archive cf5a129c52bc6eb5af110ac629b981176fdaeda9 net | tar -xf - -C "$out/old"
for series in seven eight; do
    src=net
    if [ "$series" = seven ]; then src="$out/old/net"; fi
    target="$out/$series"
    cargo build --locked --release --manifest-path "$src/Cargo.toml" --target-dir "$target" \
      -p keystone-transport --features benchmark-observer --example transport_observe
    cargo build --locked --release --manifest-path "$src/Cargo.toml" --target-dir "$target" \
      -p keystone-node --example relay_load
    observe="$target/release/examples/transport_observe"
    relay="$target/release/examples/relay_load"
    budgets=0
    if [ "$series" = eight ]; then budgets="0 25"; fi
    for budget in $budgets; do
        python3 net/platforms/linux/transport_lab.py --binary "$observe" --seconds 12 \
          --seeds 311 71 --profiles burst clean --modes stream tls --max-build-lag-ms "$budget" \
          --output "$target/producer-$budget.jsonl"
    done
    for seed in 311 71; do
        for trial in first repeat; do
            rates=300
            if [ "$trial" = first ]; then rates="300 120"; fi
            python3 net/platforms/linux/relay_load_lab.py --binary "$relay" --seconds 16 \
              --profiles burst --modes quic --rates $rates --seed "$seed" \
              --output "$target/relay-$seed-$trial.jsonl"
        done
    done
    python3 net/platforms/linux/relay_load_lab.py --binary "$relay" --seconds 16 \
      --profiles rate-only --modes quic --rates 120 300 --seed 311 --output "$target/rate.jsonl"
done
python3 net/platforms/linux/transport_lab.py --binary "$observe" --seconds 4 --seeds 311 \
  --profiles burst clean --modes datagram --max-build-lag-ms 25 --output "$out/datagram.jsonl"
python3 net/platforms/linux/transport_lab.py --binary "$observe" --seconds 4 --seeds 311 \
  --profiles burst --modes stream tls --stages --max-build-lag-ms 25 --output "$out/stages.jsonl"
python3 net/platforms/linux/transport_lab.py --binary "$observe" --seconds 12 --seeds 311 \
  --profiles burst --modes stream --max-build-lag-ms 25 --output "$out/producer-final.jsonl"
python3 net/platforms/linux/relay_load_lab.py --binary "$relay" --seconds 16 --seed 311 \
  --profiles burst --modes quic --rates 300 --output "$out/relay-final.jsonl"
```
