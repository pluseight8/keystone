# Verification record and isolated testbed

This page records the first development stage. [Stage-two verification](verification-stage-two.md) covers the subsequent full exit mode.

Local runs on 1 December 2026 used x86-64 Linux 7.2.15, rustc 1.99.1, Python 3.14.8 and iproute2 7.3. The KNP tests used loopback sockets, disposable network namespaces or a dedicated Android emulator. Production routes, DNS and firewall settings on the workstation were outside the testbed. There was no deployment on a public network.

## Reproduce from the repository root

Cargo downloads the pinned dependencies on the first run. Add `--offline` once they are cached. Linux kernel tests require Python 3.12+, `/dev/net/tun`, unprivileged user/network namespaces, iproute2, nftables and util-linux. The `--netem` variant also needs the kernel netem qdisc. No host routing setup, daemon installation or public endpoints are required.

```sh
cargo test --locked --manifest-path net/Cargo.toml --workspace
cargo build --locked --manifest-path net/Cargo.toml -p keystone-node --bins --examples
node net/conformance/check.mjs
net/target/debug/keystone-node demo-testbed
python3 net/platforms/linux/cli_lab.py
python3 net/platforms/linux/netns_lab.py
python3 net/platforms/linux/netns_lab.py --v6-underlay
python3 net/platforms/linux/netns_lab.py --v6-underlay --soak-seconds 360
net/fuzz/run.sh 1500000
```

For real NAT64, pass the path to a built TAYGA executable. The run used 0.9.6 at commit `7f00122b75d808f696df0efe481a8c8919ba9bd7`. Building from a separate checkout with `make` sufficed on the test host. The helper creates the translator's configuration and TUN inside the private gateway namespace. [TAYGA source](https://github.com/apalrd/tayga/tree/7f00122b75d808f696df0efe481a8c8919ba9bd7)

```sh
python3 net/platforms/linux/netns_lab.py --v6-underlay --tayga /absolute/path/to/tayga
```

For interactive local control, run `net/target/debug/keystone-node start --state-dir /path/to/private/profile`. Use the printed loopback control URL and per-run bearer token. A fresh standalone node has participant permission, ephemeral listener ports and an unknown-cost underlay. Assistance requires explicit role consent, a durable profile and eligible underlay conditions. For an exit, supply an explicit policy file, any local `--deny-prefix` exclusions, and a numeric `--dns-upstream` to offer proxy DNS. Use `--contact FULL_ID@QUIC_ADDR,TLS_ADDR` for direct introductions. An alternative is a freshly generated `--write-invite FILE` and an independently verified `--invite FULL_ID@FILE`. Invitations expire in five minutes. Each listener in an exported invitation must have a concrete unicast address. The three-process fixture provides an executable configuration example. [CLI](../../net/crates/keystone-node/src/main.rs) · [Standalone fixture](../../net/platforms/linux/cli_lab.py)

## What crossed the boundary

| Scenario | Observation and limits |
| --- | --- |
| Client → relay → exit → service → client | The proxy tests opened real TCP, UDP and DNS sockets. The controlled TCP service read application bytes and returned a checked response. A service-side connection counter detects unexpected upstream connects after total path loss. The relay test also inspected bounded envelope samples. The cryptographic security argument rests on authenticating the endpoint and protecting the record, independent of the sample check. [E2E suite](../../net/crates/keystone-node/tests/e2e_verification.rs) |
| Relay failure and bootstrap loss | Blackout of the measured primary caused the supervisor to select the second relay to the same pinned exit. Stopping contact A left B usable. A fresh process with the same key and re-supplied contact list discovered the exit and transferred again while A stayed offline. Complete partition stopped protected forwarding. A change of exit resets outstanding TCP and requires an explicit new connection. [Recovery tests](../../net/crates/keystone-node/tests/e2e_verification.rs) |
| Transport change and flow integrity | Pinned TLS/TCP carried traffic when the local fault fixture dropped UDP. Linux exercised replacing a TLS neighbor with QUIC, invalidating stale measurements and enforcing the original transport constraints. A stale reader could not repopulate current observations. Out-of-sequence TCP records and a truncated finish reset the stream. An unsolicited late UDP reply did not open an upstream socket. The proxy treats an unclean interruption as an error. Application-level replay or transparent TCP half-close across arbitrary failures is outside its contract. [Flow and neighbor lifetime tests](../../net/crates/keystone-node/src/node.rs) |
| Independent CLI processes | A relay learned the exit via a manually pinned contact. A client accepted the relay's signed introduction, discovered the pinned exit and exchanged TCP bytes through both processes with a fourth service socket. A wrong pin and a modified announcement were rejected. The service saw the gateway-side address. Revoking relay consent stopped assistance, and reopening the profile yielded the same device identity. |
| Kernel IP path | An ordinary app socket handed kernel TCP and DNS traffic to its TUN. KNP forwarded it through a relay to the assigned exit's TUN. Forwarding and SNAT in the gateway namespace delivered packets to the separate service. IPv4 and IPv6 each transferred 8,192 application bytes and their reversed echo. A UDP query returned the expected complete DNS A response over each family. The service verified source addresses 198.51.100.1 and 2001:db8:2::1. The Rust worker had zero effective and bounding capabilities and a 1 GiB virtual address-space limit. The three logical KNP instances in this fixture share that worker. [Setup and assertions](../../net/platforms/linux/netns_lab.py) · [IP worker](../../net/crates/keystone-node/examples/tun_lab.rs) |
| IPv6-only KNP and NAT64 | With all IPv4 addresses removed from the KNP underlay, the IPv6 application sent TCP and DNS to a synthetic /96 destination. TAYGA translated them to an IPv4-only service. The service observed the expected IPv4 source address. This used an operator-defined prefix, explicit static translation and an exact test-service allowlist. Carrier DNS64 discovery, arbitrary PMTU and public NAT traversal remain field questions. |
| DNS and alternate egress | A separate veth link exchanged DNS successfully before the fixture installed the shipped nftables output chain. Previously established UDP sockets on this real alternative delivered no requests after installation or after worker shutdown. DNS to the protected route stopped when the worker stopped. This covers the test namespace and supplied destinations. Device-wide DNS, OS exceptions and boot filtering require individual platform tests. [Filter](../../net/platforms/linux/killswitch.nft) |
| Resource and admission boundaries | For a two-neighbor limit and one occupied slot, six simultaneous local callers gained one additional slot. The original participant completed a subsequent authenticated probe. Scheduler tests covered resource use per peer across many flows, zero-length and oversized frames, control bursts and own-app priority. A quota precharge persisted across restart. Old calendar records migrate conservatively and rolling the clock backward grants no new allowance. Loss or rollback of the ledger file and network-interface bytes outside process accounting limit the guarantee. [Policy](../../net/crates/keystone-policy/src) · [Router](../../net/crates/keystone-router/src) |
| Isolation, authentication and parser errors | Wrong responder identity, wrong TLS pin, signature tampering, unsupported data, replay, unsolicited local peer packets and unavailable path all failed closed in their tested entry points. Egress checks covered local interfaces, special addresses, mapped or well-known NAT64 embedded IPv4 and explicit local deny prefixes. Private lab targets required an exact fixture allowlist. The local status API required its bearer token. |
| Protocol conformance and updates | Rust matches the frozen fixture. A separate Node.js encoder/crypto check reproduced the node ID, signed announcement, three HKDF outputs and AEAD probe. The manifest verifier enforced threshold, revocation and supplied installed-version constraints. Full independent client negotiation and a deployed update chain remain open. [Vectors](../../net/conformance/v1.json) · [Independent check](../../net/conformance/check.mjs) |

## Performance under concurrent bulk transfer

Each row is one successive run on the same host and debug binary, with the same IPv4 app, gateway, service, TCP payload and ordinary UDP DNS request/response. Each run issued 64 queries while a competing TCP loop sent 8 KiB and checked an 8 KiB reply. Goodput counts validated application bytes in both directions. Jitter here means mean absolute difference between successive successful DNS RTTs. Percentiles use nearest rank, and the DNS timeout was 500 ms. The two impaired runs applied 2 ms delay and 1% seeded random outer-packet loss on the private underlay loopback interface after setup.

| Path | DNS loss | p50 / p95 / p99, ms | Jitter, ms | TCP goodput, Mbit/s |
| --- | --- | --- | --- | --- |
| Direct KNP, QUIC | 0/64 | 1.650 / 3.529 / 6.850 | 1.293 | 31.249 |
| One relay, QUIC | 0/64 | 4.395 / 13.211 / 14.541 | 4.280 | 10.138 |
| One relay, TLS/TCP | 0/64 | 2.126 / 5.424 / 6.625 | 2.446 | 22.464 |
| One relay, QUIC, netem | 3/64 | 11.141 / 19.639 / 45.220 | 3.542 | 1.648 |
| One relay, TLS/TCP, netem | 0/64 | 15.549 / 34.049 / 35.613 | 7.998 | 3.583 |

The worker asserted the actual transport on both links. Netem reported 36 outer drops in the QUIC run and 33 in the TLS/TCP run. Three of the 64 DNS transactions timed out in the impaired QUIC run. All 64 completed in the impaired TLS/TCP run. Both impaired runs had longer tails and lower goodput. This experiment combines induced delay and loss and includes retransmission in the reliable layers. It cannot attribute a given delay to a single layer, estimate radio performance, or establish a preferred transport for all destinations. [QUIC DATAGRAM behavior](https://www.rfc-editor.org/rfc/rfc9221.html#section-5)

```sh
python3 net/platforms/linux/netns_lab.py --benchmark --direct
python3 net/platforms/linux/netns_lab.py --benchmark
python3 net/platforms/linux/netns_lab.py --benchmark --tls
python3 net/platforms/linux/netns_lab.py --benchmark --netem
python3 net/platforms/linux/netns_lab.py --benchmark --netem --tls
```

## Idle traffic on the Economy profile

Two private network namespaces used identical fixture keys, listen ports, one direct authenticated QUIC/IPv4 path to a Normal exit and zero application or transit traffic. The client profile was the only intentional difference. After setup and a one-second warmup each process measured 70 seconds, ending before the next 120-second periodic announcement. Both verified the selected path again at the end. Loopback TX counts traffic in both directions once and includes the underlay protocol. The client ledger counted KNP-layer overhead separately.

| Client profile | Client KNP RX | Client KNP TX | Loopback bytes | Loopback packets |
| --- | ---: | ---: | ---: | ---: |
| Normal | 4,550 | 4,445 | 16,034 | 106 |
| Economy | 260 | 254 | 2,201 | 26 |

The loopback byte count fell 86.3% over this idle interval. An earlier run gave the same KNP byte counts and slightly different loopback totals. This measures the effect of less frequent maintenance under these conditions. It excludes the handshake and carries no application payload. Radio wake time, airtime, operator billing and long-term bandwidth savings need separate measurements. [Fixture and counter definitions](../../net/crates/keystone-node/examples/idle_overhead.rs)

```sh
unshare -Urn sh -c 'ip link set lo up && exec "$@"' sh net/target/debug/examples/idle_overhead normal --seconds 70
unshare -Urn sh -c 'ip link set lo up && exec "$@"' sh net/target/debug/examples/idle_overhead economy --seconds 70
```

## Parser and lifetime checks

The locked Linux Rust workspace completed 55 tests, including 14 E2E cases. The existing TypeScript application network suite also passed 19 tests across 15 files with loopback-only connectivity. The nearby-hardware evidence test explicitly recorded the absence of a second physical device. The deterministic malformed-input test is separate from coverage-guided fuzzing. A final libFuzzer run on the outer frame and E2E envelope decoders completed 1,500,000 executions with four starting fixtures and no reported crash or timeout. LibFuzzer reported 107 initial and 992 final coverage counters, 29 MiB RSS and two seconds in the fuzz loop after building. These are instrumentation counters. This stable-LLVM run omitted ASan, handshake-state fuzzing, platform drivers and OS packet flows. [Harness](../../net/fuzz/fuzz_targets/wire.rs) · [Reproduction script](../../net/fuzz/run.sh)

A 360-second constrained run across IPv6 initially timed out after active path observations expired. The fix refreshes a live IP route and periodically renews announcements. A subsequent run passed 179 sets of TCP and DNS exchanges across both families. The two-thread worker's sampled RSS went from 15,676 to 15,948 KiB, with a peak of 15,956 KiB. A second six-minute run with the reachable alternate-interface fixture completed 178 sets and logged 13,896 / 10,296 / 14,212 / 10,296 KiB first/minimum/maximum/last. The established alternate sockets remained blocked. RSS was sampled approximately every two seconds with a 128 MiB stop condition. This covers one workload over six minutes. Multi-day saturation, disk-failure behavior across real reboots, mobile energy and large-network convergence need further evidence.

## Control interface and code checks

Headless Chromium 155.0.8059.84 with a matching ChromeDriver verified the local status screen in a network namespace. A missing token returned 401 and hid settings. An authenticated user saw the five status cards, applied MaxAssist and low-latency mode, and enabled or disabled relay and exit separately. An exit request without a policy returned 422 and immediately restored the confirmed permissions displayed on screen. Clearing the token removed the previous status. The browser test can be repeated after the debug build with `python3 net/platforms/linux/dashboard_lab.py`. [Browser fixture](../../net/platforms/linux/dashboard_lab.py)

The repository documentation checker passed. Regular Clippy completed with warnings, including a deprecated atomic update method, complex callback types and style suggestions. A strict warnings-as-errors check did not pass. The checked-in CI workflow was validated locally as YAML. Remote runners, especially the Apple SDK build, still need to execute it.

## Platform and release boundary

Use the [platform matrix](platforms-and-ui.md) for all five operating systems and the [Android](../../net/platforms/android/README.md), [Windows](../../net/platforms/windows/README.md) and [Apple](../../net/platforms/apple/README.md) build instructions. Linux runs include real kernel TUN and netfilter. The Android APK includes arm64-v8a and x86_64 JNI libraries. On an AOSP API 35 x86_64 emulator the full split-route description and Connect/Disconnect controls were visible before consent. Real TCP and UDP reached both assigned peer addresses following changes to the same Wi-Fi network’s billing status and guest Wi-Fi/cellular transitions. Sleep/wake, force-stop and manual reconnection after reboot were exercised. An emulator cannot measure a physical carrier or battery. Windows x64 PE builds passed 23 node/CLI/FFI and integration tests under Wine 11.20, along with release demo and vector checks. Wine used TLS/TCP fallback on this system. Native Windows QUIC, Wintun and WFP require target verification. Linux can exercise the shared Apple packet ABI and generate both Xcode app/extension pairs. Apple OS builds and signing, native Windows Wintun/WFP, physical radio handover, device-wide leak handling, multi-operator WAN connectivity and independent protocol review remain prerequisites for stronger deployment claims. CI configuration is included. Remote CI and store submissions were outside this local verification.
