# How long does another request wait during a TCP upload?

With the bounded wait enabled at the receiving exit, **32 of 32 uploads completed** and every concurrent path probe returned before the service finished reading. The previous exit completed 21 of 32 uploads. Median probe time under load fell on TLS and rose on QUIC. The slowest successful probe with the updated exit took 5.492 ms. [Individual timings and build hashes](evidence/flow-latency-stage-eight.json)

| Transport | Exit | Uploads with old CLI | Uploads with new CLI | Loaded probes returned | Idle median, µs | Loaded median, µs | Loaded max, µs |
|---|---|---:|---:|---:|---:|---:|---:|
| TLS/TCP | Before | 6/8 | 6/8 | 16/16 | 172 | 3,422 | 6,030 |
| TLS/TCP | After | 8/8 | 8/8 | 16/16 | 188 | 2,548.5 | 5,492 |
| QUIC | Before | 6/8 | 3/8 | 15/16 | 229.5 | 851 | 1,823 |
| QUIC | After | 8/8 | 8/8 | 16/16 | 213.5 | 1,448.5 | 4,260 |

The [loopback fixture](../../net/crates/keystone-node/examples/flow_latency.rs) pairs the real CLI `forward` sender with a Rust exit. Each fresh namespace has only loopback, one authenticated neighbor and a private TCP service. A single pinned contact offers one transport. An upload succeeds when the service verifies all 1 MiB, the application receives its two-byte acknowledgment and the CLI exits successfully. The 11 incomplete uploads delivered matching prefixes of 319,461–765,925 bytes. All used the previous exit.

The exit issues an authenticated `probe_path` to the CLI before the upload, again when the service has received 256 KiB and once more after reading stops. The middle probe runs concurrently with the remaining reads. Each latency measures elapsed monotonic time through the probe call, including local scheduling. The table pools both CLI versions and includes every successful probe, even on incomplete uploads. With the previous exit 27 of 32 middle probes finished before reading stopped, four returned later and one failed. The final probe returned 22/32 times with the previous exit and 32/32 with the new one. A null latency records no successful reply.

At 256 KiB the CLI has sent at least 64 records. That matches the queue capacity but does not establish that it filled. The updated receiver allows up to 50 ms for a slot to become available after the last slot is used. It can wait again on another record. The test measures what a second request experienced on the same connection. It neither counts waits inside the worker nor establishes a worst-case bound. These are control probes on a direct path, with an actively reading application and a tmpfs ledger. Results do not cover a stalled reader, application UDP, a relayed path or a physical link. Other workloads shared the Bazzite host.

## Reproduce

Use the two CLI releases under test as `before_worker` and `after_worker`. The exit builds used Rust 1.99.1, the same base tree and identical example code. Only `node.rs` changed between them. The receipt includes both source hashes. Check the working copy against the recorded revision before interpreting a replay. Both the CLI and the example use two Tokio worker threads.

```bash
set -euo pipefail
out=$(mktemp -d)
export TMPDIR="$XDG_RUNTIME_DIR"
git archive 6c7a7e40c09a6a1d29eb5354fea595188c42962c net/Cargo.toml net/Cargo.lock net/crates |
  tar -xf - -C "$out"
example=net/crates/keystone-node/examples/flow_latency.rs
node=net/crates/keystone-node/src/node.rs
cp "$example" "$out/$example"
sha256sum "$before_worker" "$after_worker" "$example"
for revision in before after; do
  if [[ $revision == after ]]; then cp "$node" "$out/$node"; fi
  cargo +1.99.1 build --release --locked --offline -j1 --manifest-path "$out/net/Cargo.toml" \
    --target-dir "$out/target" -p keystone-node --example flow_latency
  install -m 500 "$out/target/release/examples/flow_latency" "$out/flow-$revision"
  sha256sum "$out/$node" "$out/flow-$revision"
done
for round in {1..8}; do
  modes=(tls quic)
  clients=(before after)
  exits=(before after)
  if (( (round-1) & 1 )); then exits=(after before); fi
  if (( (round-1) & 2 )); then clients=(after before); fi
  if (( (round-1) & 4 )); then modes=(quic tls); fi
  for mode in "${modes[@]}"; do
    for client in "${clients[@]}"; do
      worker="$before_worker"
      if [[ $client == after ]]; then worker="$after_worker"; fi
      for exit in "${exits[@]}"; do
        timeout --kill-after=3s 18s unshare -Urn bash -eu -c 'ip link set lo up; exec "$@"' -- \
          "$out/flow-$exit" "$worker" "$mode" > "$out/$round-$mode-$client-$exit.json"
      done
    done
  done
done
```
