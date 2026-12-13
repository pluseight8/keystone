# Stage eight review packet

Independent review remains outstanding. Use the [prior boundary map](audit-stage-seven.md), [wire specification](specification.md), [journal](verification-stage-eight.md) and [private reporting channel](https://github.com/pluseight8/keystone/security/advisories/new). The KNP wire format and the policy of leaving periodic fresh session replacement disabled are unchanged. The source publication includes locally controlled experiments and aggregate data. It grants no operator approval or binary distribution clearance. Review [licensing](licensing.md) and [distribution scope](censorship-and-legal.md) before sharing builds.

| Boundary | What to reproduce |
|---|---|
| [Provider and contact selection](existing-vpn-stage-eight.md) | Compare KNP contacts, the independently authorized exit and the existing-VPN-only app. Check that the selected link and reviewed list survive retries, a lost session stops selection, no contact grants transit, DNS uses the requested scope and identity survives forgetting the selection. See [Linux controls](evidence/vpn-selection-stage-eight.json) and [Android scope](evidence/android-v20-stage-eight.json). |
| Session and parser | Run the confirmation-loss model, locked protocol tests, frozen vectors and all three CI dependency checks. Keep idle-key expiry, replay, clock rollback and update trust separate from throughput. |
| [Cryptographic inventory](cryptography-stage-eight.md) | Check device pins, neighbor TLS, end-to-end key agreement and the release trust policy independently. Reproduce the offline object sizes. No post-quantum protection is negotiated in KNP v1. |
| [Admission](transport-stage-eight.md) | Cancel a blocked sender, confirm FIFO order and inspect ownership through partial writes. Reproduce the ordered stream fallback and compare producer expiry with the default workload. Caller-owned waiting buffers remain outside the writer bound. |
| [TCP receive queue](tcp-drain-stage-eight.md) | Confirm sequence checks, successful completion and the reset on a still-full queue. Check that callers release both flow maps before awaiting space. Measure delay to unrelated traffic over the same neighbor. |
| [DNS flow lifetime](android-capacity-stage-eight.md) | Repeat the [four-slot TLS fixture](../../net/crates/keystone-node/tests/internet_tun.rs). Confirm that only one answered, single-request grant can retire under pressure after five seconds. Check both IP families, a pending reply, tuple reuse, session change and a reduced limit. Matching DNS header fields give no proof of application receipt. |
| [Transit quotas](ledger-stage-eight.md) | Compare exact persistence with the optional Unix build, including an abrupt process exit, a failed directory sync and a reduced allowance. Check daily and monthly overcount separately. Repeat [shared-link tests](relay-budget-stage-eight.md) with the same seed and both clients. |
| [Relay approval](relay-consent-stage-eight.md) | Compare equal-cost Wi-Fi associations, revocation and reacquisition. Verify that only authorized transit increments the ledger and that personal traffic survives. The user-facing clients have no transit role. |
| [Private routed link](nearby-stage-eight.md#joining-two-private-networks) | Check receiver binding, mutually verified identity, unicast and multicast separation and expiry. Repeat the two one-sided controls and link loss while local adjacency persists. Keep the extra slot independent of the local ring. |
| [Nearby](nearby-stage-eight.md) | Confirm that only authenticated KNP Hello neighbors appear in the count. Compare the selected interface and public ID disclosure on both platforms. Local participation must leave routes, DNS, access lists, transit and exit permissions alone. Verify Disconnect, Android Home, and selection of another network. |
| [First connection](evidence/android-v15-stage-eight.json) | Distinguish an ordinary installation from the separately provisioned peer fixture. Check recipient ID, exit pin, resolver review, cancellation, system VPN permission, revocation and same-signer updates. |
| [Linux installation](bazzite-stage-eight.md) | Verify the independently supplied archive digest and recorded worker revision. Exercise the private installer with a modified file, an existing menu item, and a missing menu link. Alternate between /home and /var/home on [fresh read-only roots](../../net/platforms/linux/fedora/test_read_only.sh). Check that the local UI never grants a relay or exit role. Metered and uncertain cost must select Economy. |
| [VM services](linux-vm-stage-eight.md) | Compare lockdown at boot, restricted device access and worker capabilities across restart. Keep the network guard in a disconnected provisioned guest. |
| [Update cut](evidence/update-cut-stage-eight.json) | Replay the [offline Rust installer fixture](../../net/platforms/linux/vm_update_cut.py) with disposable signatures and an isolated disk copy. Check which executable runs after the stop and after a retry. The GNOME archive installer has a separate lifecycle. |
| [Android network changes](android-handover-stage-eight.md) | Compare [ordinary first](evidence/android-v20-paired-first-stage-eight.json) and [bound first](evidence/android-v20-paired-second-stage-eight.json). Keep the failed setup guest in the first report. Check the guest marker, the selected generation, all verified reply numbers and the operation that failed. Record fresh TCP independently from socket continuity. |
| [Android](../../net/platforms/android/README.md) | Compare certificate pins before copying the artifact. Verify unchanged device identity on the same-signer emulator upgrade. Run the [identity test](../../net/platforms/android/identity-test/README.md) in a fresh guest. Confirm refusal to replace a lost key, recovery with the original file and a read-only background launch. Test billing changes during an authenticated peer session and [live relay loss](android-relay-stage-eight.md) separately. |
| FFI | Repeat the CI Linux ASan test, both numeric transport families, Windows broker attachment and pump shutdown checks, and Apple serial drain/restart test. Signed device lifetimes need independent native checks. |

To prepare an identifiable source-only copy, select the reviewed commit and use a new output directory. Review the exact published range and keep receipts, credentials, capture files, local paths and signing material outside the archive.

```sh
review=$(git rev-parse HEAD)
out=$(mktemp -d)
git archive --format=tar --prefix=keystone-audit/ "$review" \
  README.md LICENSE.md net docs/network-protocol .github/workflows/network-protocol.yml \
  | gzip -n > "$out/keystone-audit.tar.gz"
gzip -dc "$out/keystone-audit.tar.gz" | git get-tar-commit-id
sha256sum "$out/keystone-audit.tar.gz"
```

## Idle retirement over real sockets

The [idle reconnect example](../../net/crates/keystone-node/examples/idle_reconnect.rs) uses two ephemeral participants per transport with an IP link and a pinned peer. After authenticated probes in both directions it disconnects both neighbors. It checks both endpoint lookups immediately, after 890 seconds and again 12 seconds later. Each pair then reconnects to the same identities, establishes a session and repeats both probes. TLS and QUIC run concurrently. No clock advancement, live tunnel, persistent key or internet exit is involved.

On [Bazzite](evidence/idle-reconnect-stage-eight.json) both pairs still exposed the session at 890.003 seconds. Neither exposed it at 902.007 seconds. Reconnecting and verifying the probes took 7.078 ms over TLS and 7.432 ms over QUIC on loopback. This brackets the [15-minute idle deadline](session-stage-seven.md). Lookup refusal alone cannot show when the allocation was freed or whether secret memory was erased. It also cannot establish behavior across physical suspend or a safe schedule for automatic replacement.

Run as an ordinary Linux user in a checkout with the locked dependencies already cached. Allow just over 15 minutes after the build.

```sh
cargo +1.99.1 build --offline --locked --release --manifest-path net/Cargo.toml \
  -p keystone-node --example idle_reconnect
timeout --kill-after=5s 960s unshare --user --map-root-user --net --pid --fork \
  --mount-proc --kill-child bash -euc '
    ip link set lo up
    test -z "$(ip route show default)"
    test -z "$(ip -6 route show default)"
    exec net/target/release/examples/idle_reconnect'
```
