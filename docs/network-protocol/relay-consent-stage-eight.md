# Relay consent across two unmetered Wi-Fi networks

The [loopback example](../../net/crates/keystone-node/examples/relay_consent.rs) exercises the existing [interface allowlist](../../net/crates/keystone-policy/src/profile.rs) and [relay shutdown logic](../../net/crates/keystone-node/src/node.rs). A simulated adapter reports a distinct opaque `interface_id` for each association. Networks A and B have identical Wi-Fi, cost, charging and thermal signals. The volunteer starts with the relay role, an empty allowlist, a temporary usage ledger and no internet exit. Each approval replaces the list with one association ID. Revocation clears it.

Four fresh nodes use TLS/TCP on loopback. The volunteer sends authenticated `PeerData` to its personal peer and checks a reply on the same connection in every measured phase. The other pair uses the volunteer as its only intermediate hop. Each successful exchange verifies both 64-byte messages, their source pins and their channel.

When permission ends, only the personal link may remain and the transit queue must be empty. The volunteer must refuse a new transit dial. The test reconnects both neighbors as participants, then attempts an encrypted end-to-end probe through the volunteer. The probe must fail while both links remain live, the policy denial count must rise, and forwarded frames and both transit byte counters must stay unchanged. Subsequent approval must restore the verified exchange.

## Results

Ten sequential trials in fresh network namespaces on Bazzite produced the [same report](evidence/relay-consent-stage-eight.json). All 70 personal exchanges succeeded. Each of the 30 denied probes registered a policy refusal with zero forwarded frames. The 40 approved exchanges verified the foreign payload in both directions. The volunteer stayed in Normal during all seven measured phases, and its exit role stayed off.

| Phase | Own bytes | Foreign bytes | Forwarded frames | Policy denials | Transit TX debited, bytes |
|---|---:|---:|---:|---:|---:|
| Approve A | 128 | 128 | 6 | 0 | 1,271 |
| Switch to B | 128 | — | 0 | 1 | 0 |
| Approve B | 128 | 128 | 4 | 0 | 639 |
| Revoke on B | 128 | — | 0 | 1 | 0 |
| Approve B again | 128 | 128 | 4 | 0 | 639 |
| Rejoin B with a new association ID | 128 | — | 0 | 1 | 0 |
| Approve the new association | 128 | 128 | 4 | 0 | 639 |

A dash marks a denied probe in place of a foreign application exchange. The recorded pause reason is `InterfaceNotPermitted`. Before the rejoin, a simulated loss of the underlay separately triggered Economy and closed both transit links. The debit counts reflect KNP accounting, including session setup on the first path. The probe checks policy and delivery counters without a packet capture.

The test used Rust 1.99.1 and a debug build. SHA-256 values were `39017b64ecb9d9a8b2d729fc03b7d26b18715bc66748a8f0b95e1f3d2be51b71` for the example source, `182507b6df15e4a063b8451cff481e32db043b83d2d2a07c13476e3fe554c4f5` for the local executable and `ea24371573ed2f4ba289f908df2221dd1b72376290e6ef917c7cd11a78ce3de6` for each output. Debug build paths and encoded lengths can vary across builds.

## Reproduce

On Linux with rootless user and network namespaces, `ip` and cached Rust dependencies, run from the repository root.

```sh
set -eu
umask 077
out=$(mktemp -d)
cargo +1.99.1 build --locked --offline -j1 --manifest-path net/Cargo.toml \
  --target-dir "$out/target" -p keystone-node --example relay_consent
for i in 1 2 3 4 5 6 7 8 9 10; do
  TMPDIR="$out" unshare -Urn sh -ec 'ip link set lo up; exec "$1"' sh \
    "$out/target/debug/examples/relay_consent" > "$out/run-$i.json"
done
sha256sum "$out"/run-*.json
```

Only the fixture supplies the approval decisions and fresh association IDs. Reusing an adapter name across networks would lose this distinction. The example changes no client defaults. It does not measure native roaming, tethering, battery use, billing or physical packets on a radio. Linux GTK and Android remain participant clients. The [metered-link test](economy-stage-three.md) separately covers changes in cost.
