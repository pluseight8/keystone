# TCP receive queue under a sustained upload

On 12 December 2026 a private client, relay and gateway on Bazzite interchanged a 32 KiB request and 48 KiB response across two generations of KNP 1.0. All 16 combinations of binary placement and transport passed. Increasing both directions to 1 MiB caused eight premature request endings. A second matrix with the updated implementation passed all small transfers and 14 of 16 large ones. Both remaining failures used a stage-seven gateway over TLS.

## Cause and change

A separate instrumented gateway recorded four early endings in twelve attempts. All four had the expected sequence number, a live upstream channel and zero free slots. The relay reported no policy blocks. The [aggregate](evidence/tcp-drain-stage-eight.json) includes the observed byte offsets, independent binary hashes and exact matrix. Its labels 7, 8 and 9 denote local executables built from cf5a129, 687a21f and the receive queue change on top of 6c7a7e4. They have the same wire version.

The [TCP proxy](../../net/crates/keystone-node/src/node.rs) advances the sequence once for a successful enqueue. When that consumes the last slot it releases the flow map, waits for capacity for at most 50 ms, then immediately returns the permit. No additional payload or task is parked outside the 64-record queue. This applies to both directions. The proxy never resends application bytes. A record that finds the queue full still fails, including a final record that cannot be delivered. A stalled stream can delay control and other application traffic on its neighbor. The timeout applies once per fill, so delays can add up. The raw IP path used by Android and protected Linux applications has separate admission.

## Paired check

The same 687a21f client and relay ran against each gateway in 16 rounds. TLS ran first on odd rounds and QUIC first on even rounds. The old gateway ran first for two rounds, then the new one first for two. Each attempt used a fresh private namespace, no default route and the unmodified [CLI fixture](../../net/platforms/linux/mixed_version_lab.py). Success requires exact request and reply content, a service connection from the exit, relay forwarding and successful client exit.

| Transport | Original gateway | Updated gateway | All three updated in a separate repeat |
|---|---:|---:|---:|
| TLS | 6/16 | 16/16 | 32/32 |
| QUIC | 14/16 | 16/16 | 32/32 |

The separate repeat used a local copy with extra diagnostics for an early EOF. Request and response checks were identical. The comparisons cover these binaries on one host. They establish neither an optimal deadline nor compatibility under all loads. Old receivers can still reset during a burst.

## Repeat

Use a complete checkout containing this change. Build isolated release binaries with Rust 1.99.1 and the locked dependencies. To repeat the mixed matrix also build cf5a129 and independently select the executable for each of the three roles. Omit the byte counts to run the smaller control.

```bash
work=$(mktemp -d)
for rev in 687a21fad13c59aa86841d3ca7b95eba259dbb3a HEAD; do
    mkdir "$work/$rev"
    git archive "$rev" net | tar -xf - -C "$work/$rev"
    cargo +1.99.1 build --locked --release --manifest-path "$work/$rev/net/Cargo.toml" \
        -p keystone-node --bin keystone-node
done
prior="$work/687a21fad13c59aa86841d3ca7b95eba259dbb3a/net/target/release/keystone-node"
current="$work/HEAD/net/target/release/keystone-node"
for transport in tls quic; do
    for gateway in "$prior" "$current"; do
        timeout --kill-after=5s 45s python3 -B net/platforms/linux/mixed_version_lab.py \
            --client "$prior" --relay "$prior" --gateway "$gateway" \
            --request-bytes 1048576 --reply-bytes 1048576 --transport "$transport"
    done
done
```

Record failures as well as successes. CI runs both transports with all three roles on the current debug build. The [300-second run](evidence/regression-flow-stage-eight.json) and [GNOME Web check](evidence/application-flow-stage-eight.json) tested the release binary in the separate IP mode.

In a [separate same-neighbor measurement](flow-latency-stage-eight.md), all 32 control probes under load returned before the updated receiver finished reading. The median fell from 3.422 to 2.549 ms on TLS and rose from 0.851 to 1.449 ms on QUIC. The trial used loopback and an active reader.
