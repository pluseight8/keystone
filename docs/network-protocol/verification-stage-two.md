# Stage two verification

This stage adds the full internet-exit profile to Keystone Network Protocol 1.0. Linux applications launched in a private namespace and ordinary Android apps using the system VPN were exercised against a controlled, dual-stack exit. Existing two-address peer access and application-level forwarding remain available. No stage-two result uses a public WAN or physical cellular operator.

## Source and build scope

The base Git commit was `face91f39aad869c42a43e549712f3b4a484e94b`. The workspace already contained the untracked `net/` code, the protocol documents and the network workflow, plus modifications to `README.md`, `docs/protocol.md` and `docs/ru/README.md`. A pre-stage digest of 83 network files was `df50c9d51dcac8dc1d6455545537d491eb6d3d44c4ce8436d34fddaee8962ffc` using sorted per-file SHA-256 lines. New results were produced locally on 1 December 2026 on Linux 7.2.15 x86_64 with Rust 1.99.1. The accompanying artifact folders include build and acceptance logs, raw measurement JSON and file digests. Tests and binaries have separate scope where their source snapshots differ.

The historical base reran the locked Rust workspace, demo, separate CLI process scenario, and real TUN traffic with an IPv6-only KNP underlay. The stage-two acceptance below exercises a different IP profile through the actual Linux client launcher and separate gateway and relay processes.

## What went through the exit

| Test | Fresh Linux result | Android result |
| --- | --- | --- |
| Browser HTTPS | Headless Chromium fetched the named HTTPS page in its protected namespace. The CA existed only in a fixture NSS database in a disposable mount namespace. Curl separately rejected the untrusted certificate under its ordinary trust policy. | Chromium WebView in a separate ordinary application UID fetched the same type of controlled HTTPS endpoint under a test application trust scope. |
| Ordinary application TCP and large download | Both families downloaded 2,097,152 bytes via strict HTTPS and checked SHA-256. A TCP echo session exchanged packets again after switching to the verified alternative relay. | Both families downloaded and checked the same size, and exercised repeated echo on live TCP sockets. |
| UDP and HTTP/3 | Bidirectional UDP and DNS worked across both IP families. Curl required genuine HTTP/3 and the destination application confirmed two QUIC/HTTP3 requests backed by aioquic. | Bidirectional UDP and system DNS worked across the two family paths. Android HTTP/3 was not tested. |
| DNS and application-selected DoH | libc system resolution used explicitly configured tunneled resolvers. Curl also used its own HTTPS DNS endpoint before reaching a different HTTPS target. The observer saw requests arrive from the exit. | System resolver queries and an independently chosen DoH endpoint passed from the regular app. |
| MTU and return policy | An IPv4 egress destination route reduced to MTU 1,100 caused the application socket to learn that value and send a smaller datagram successfully. Unit/integration checks also cover negotiated IPv6 PTB parsing, tuple mismatch, and unsolicited return drops. Ordinary IPv6 fragmented traffic and IPv6 extension headers are unsupported. | Full mode uses the 1,280-byte inner MTU. Native Android PTB behavior remains a separate test. |

At the Linux service the observed source addresses were `198.18.12.1` and `2001:db8:12::1`, both on the gateway's egress link. The release acceptance evaluated 8,707 captured outer frames without a capture drop and observed zero direct packets carrying either protected fixture destination. There was a route from the observer's underlay into the monitored link that would expose a bypass attempt. Assertions cover the two recorded destination addresses, both address families and all test phases. Android additionally uses a reachable one-hop decoy to distinguish the absence of a connection from a network incapable of direct connection. Its logs are separate.

A routing failure after starting the prototype initially took up to two Economy monitoring periods to discover. Selected-exit advertisements and link retirement now wake discovery, and the monitor confirms path failure with a second timely probe. The successful kernel run recovered through the same relay-facing endpoint after a new process loaded the same exit key. [Architecture and setup](../../net/platforms/linux/README.md) · [Android procedures](../../net/platforms/android/README.md) · [Protocol and capability](specification.md)

A repeated release run recorded 9,431 frames without a direct match. It restored the pinned exit in 8.067 s and a restarted worker in 3.685 s. The two independent fault runs use the same Rust release binary. The second also masks the legacy shared system DNS cache in the application mount namespace.

## Failure matrix

Linux times below are wall time between the test trigger and observed result on one release run. The polling resolution is approximately 75 ms and blocking probes have their own time limits. They are fixture measurements. The dashboard path status reports whether an authenticated exit path is reachable.

| Fault | Established and new connections | Status, recovery and protection |
| --- | --- | --- |
| Primary relay killed | An already open TCP connection exchanged further data through the other relay. A new TCP connection also succeeded. | The active first-hop pin changed. Same path action completed in 0.076 s with the same pinned exit. |
| Both relay routes lost | Both families and explicit DNS stopped. With one relay back, fresh requests and the held TCP stream reached the same exit. | The node reported ProtectedTrafficStopped while partitioned. A response returned 3.776 s after restarting the relay in this run. |
| IPv4 service route removed | A new IPv4 TCP request failed while the same IPv6 test service remained reachable. | Restoring just the IPv4 route let new IPv4 requests work. Other destinations are not inferred from this result. |
| Both service routes at the exit removed | Fresh IPv4, IPv6 and DNS requests stopped. The held TCP stream transferred again after egress returned. | The authenticated overlay still reported Connected. Network egress and service availability are a separate layer. |
| Client worker SIGKILL | The remaining application namespace retained its restricted default routes. A new worker with the same pin carried fresh IPv4/TCP and IPv6/UDP after 3.683 s. | Previously open application sockets may fail across a new KNP session. KNP does not replay writes. The launcher can restart the worker within its configured limit. |
| Exit process SIGKILL | Fresh TCP and DNS could not reach either service. Fresh dual-stack transfer resumed to the restarted exit's existing identity. | Recovery measured 8.145 s after restart. New E2E authentication and flow admission were required. |
| Client interface removed | IPv4, IPv6 and DNS probes had no path. | The outer capture still observed zero matching direct packets. Launching a new Linux scope reprovisions its TUN. |
| Host reboot or suspend | Linux physical suspend, wake and reboot are unverified. Android guest restart and lockdown have separate logs. | The scoped Linux launcher creates a fresh network namespace on every invocation. It does not configure boot-wide protection. |

The browser accepted the fixture's normal HTTPS trust chain without a Keystone interception root. Neighbor QUIC/TLS terminates at the next hop and protects that hop. Ephemeral X25519/HKDF and authenticated record keys exist at the two KNP endpoints. A relay between a client and its exit can see adjacent addresses, KNP route identities, record sizes and timing. It has only the keys for its own neighbor links. Another enrolled device is its own E2E endpoint. The exit can read inner IP, transport headers and unencrypted application data. A destination sees the exit's external address. For HTTPS it terminates the separate application TLS connection and the app still verifies its certificate. [Separate crypto and local management verification](security-verification.md)

On the final Android APK, Android Settings enabled both Always-on and Block connections without VPN. A separate regular app could reach an underlay-only decoy before VPN setup. The same socket attempt timed out with the VPN active or the gateway stopped, and Android returned EACCES after the VPN package was force-stopped. Its listener recorded no additional successful connections. A guest reboot automatically opened the full VPN after access to the saved profile and key. Fresh TCP/UDP/DNS and HTTPS tests then passed. One earlier attempt lost a newly opened TCP connection while the guest network was still changing after boot. This release offers reconnection, with arbitrary TCP continuity across that transition outside the verified contract. Turning lockdown off and disconnecting restored ordinary decoy reachability. Forgetting the VPN in Android Settings revoked consent, removed both default routes and restored decoy reachability. The next Connect displayed a fresh system consent dialog. The two-address peer mode also passed independently after a force-stop. Metered Wi-Fi and a brief screen sleep succeeded in one peer-mode run. Another run timed out on its first post-wake TCP connection, and the final APK's virtual Wi-Fi/cellular handover was not verified. [Platform lifecycle instructions](../../net/platforms/android/README.md)

## Cost and network policy

The dedicated observer ran three approximately two-second phases in isolated IPv4 loopback using real sockets, active own traffic and a separate foreign stream. With simulated unmetered Wi-Fi it observed 299,157 IPv4 bytes on the relay's foreign egress leg and 410 forwarded records. With simulated cellular policy, foreign egress and forwarded records were zero. The same own TCP connection still exchanged 209,920 verified application bytes and accounted for 294,537 observed IPv4 bytes. Four separate, declined inbound attempts generated 10,560 IPv4 bytes of TCP and neighbor TLS. After returning to the permitted Wi-Fi profile, foreign egress carried 363,807 IPv4 bytes and 498 forwarded records. The ledger reported zero metered transit bytes during the denied phase. Observer counters include on-wire IP and transport headers and retransmissions. Application byte counts and the ledger are separate units. This simulated transition does not establish zero inbound overhead, radio energy or operator billing.

The core requires independent consent for relay and exit and suspends unapproved metered or unknown assistance. Sending and accounting are tied to the live neighbor generation, queued foreign work is discarded on revocation, and daily/monthly quota reservations survive a same-profile restart. The dashboard reports own, transit, and overhead bytes. It also exposes a separately tracked subset for authenticated path probes and bounded route searches. This is a KNP-layer byte count. Shared neighbor transport setup, padding, ACKs and retransmission are visible only in outer measurements, and no operator-billing claim follows. [Ledger](../../net/crates/keystone-policy/src/accounting.rs) · [Independent loopback observer](../../net/platforms/linux/metered_underlay_lab.py)

A fresh paired 70-second idle experiment with unchanged direct QUIC/IPv4 endpoints measured 8,995 KNP client bytes with Normal and 514 with Economy. Linux loopback counted 16,092 and 2,202 IPv4/transport bytes respectively. Startup, application payloads and physical radio use were outside this sample. The Android package reports aggregate overhead. The separately counted path-maintenance subset was added to the Linux/Windows worktree after that APK was built. [Idle fixture](../../net/crates/keystone-node/examples/idle_overhead.rs)

## Day-scale reproduction and platform bounds

The suite can run 86,400 seconds. It alternates DNS plus HTTPS, 2 MiB SHA-256 downloads, UDP echo and a held TCP stream with idle periods. It uses private netem outages and samples RSS, CPU, queues, neighbors and KNP bytes. A separate controlled crypto regression forces 23 key epochs plus endpoint restart. A separate route-expiry regression verifies remeasurement beyond the freshness window. The full day has yet to complete. Two shorter runs completed locally.

| Build and workload | Observations |
| --- | --- |
| Debug, 365 s, DNS/HTTPS, UDP and idle intervals | 37 successful sets, 14,682,374 verified HTTPS bytes, two two-second underlay loss windows, peak worker RSS 18,688 KiB, 3.02 s of worker CPU and zero UDP probe timeouts in the sampled intervals. Zero direct protected-service address matches in 39,874 captured frames. This run preceded the final per-probe accounting change. |
| Release, 125 s, with a single held TCP stream plus mixed DNS/HTTPS and UDP | All 13 expected echoes returned over the same TCP socket. 6,292,226 verified HTTPS bytes, one two-second underlay loss window, peak worker RSS 10,996 KiB, 0.21 s of worker CPU and two sampled neighbors. Queue snapshots were empty at sampling time. The KNP byte deltas were 2,860 overhead including 1,180 for route maintenance. The UDP median was 1.058 ms, with zero sampled timeouts. Zero direct matches in 21,544 captured frames. |

Nearest-rank UDP RTT p50/p95/p99 in the 365-second run was 2.526/5.100/6.622 ms and mean absolute successive RTT difference was 0.837 ms. The 125-second release run yielded 1.058/3.976/3.976 ms and 0.516 ms. These two samples use different build modes, durations and workloads.

For a matched transport comparison, the earlier assigned-TUN fixture ran five times using the same debug build, service, family and payload, with 64 DNS probes during a verified bulk TCP loop. The condition varied only by path or network emulation. Goodput is the sum of application bytes in both directions. Each row is a single local observation.

| Path and condition | DNS timeouts | RTT p50/p95/p99, ms | Successive RTT difference, ms | TCP goodput, Mbit/s |
| --- | ---: | --- | ---: | ---: |
| Direct QUIC | 0/64 | 1.217 / 2.681 / 2.942 | 1.193 | 39.827 |
| Relayed QUIC | 0/64 | 1.848 / 4.528 / 4.822 | 1.854 | 23.688 |
| Relayed TLS/TCP | 0/64 | 1.315 / 3.437 / 4.167 | 1.716 | 31.690 |
| Relayed QUIC, 2 ms and 1% netem | 3/64 | 9.501 / 15.172 / 15.734 | 1.666 | 2.675 |
| Relayed TLS/TCP, same netem setting | 0/64 | 10.937 / 24.286 / 229.704 | 17.231 | 3.692 |

The measured faults combine delay and loss. TCP's ordered fallback can delay later packets under retransmission. The comparison cannot attribute the outcome to a single layer. It does not predict WAN or gaming latency. [Paired fixture](../../net/platforms/linux/netns_lab.py)

The latest locked workspace passed 64 Rust tests, including the first-hop refresh and same-port recovery paths, sealed record negotiation, proxy compatibility, route limits, accounting and exit policies. A separate 1.5 million input run exercised the frame and envelope parsers without a registered crash. This is coverage-guided parser evidence, alongside targeted encrypted relay and kernel tests. The existing TypeScript gateway network test passed on its own. A separate combined run with the broader legacy network test was stopped after 3.5 minutes without a verdict. The object network code is outside the KNP workspace.

On a long run the rate of 2 MiB bursts drops to one every five minutes to stay within the default relay quota. Day rollover is included in the sampling arithmetic. Queue and RSS reports are sampled observations. The daily stress fixture is prepared and 24 hours was not completed on this host.

```sh
cargo test --locked --manifest-path net/Cargo.toml --workspace
cargo build --locked --manifest-path net/Cargo.toml -p keystone-node --bins --examples
node net/conformance/check.mjs
python3 net/platforms/linux/full_ip_lab.py --result /tmp/knp-full.json
python3 net/platforms/linux/full_ip_lab.py --soak 86400 --result /tmp/knp-day.json
python3 net/platforms/linux/full_ip_lab.py --soak 125 --soak-only --result /tmp/knp-persistent.json
python3 net/platforms/linux/metered_underlay_lab.py
python3 net/platforms/linux/dashboard_lab.py
net/fuzz/run.sh 1500000
```

With a Python environment containing `aioquic==1.3.0`, tools that support HTTP/3 and a private Chromium test NSS database, run `python3 net/platforms/linux/full_ip_lab.py --http3 --browser`. Browser and packet observer tests require isolated Linux namespaces. Verified targets, OS-specific instructions and residual risks are documented separately. [Linux requirements and commands](../../net/platforms/linux/README.md) · [Android emulator and hardware steps](../../net/platforms/android/README.md) · [Windows native steps](../../net/platforms/windows/README.md) · [Apple signing and acceptance](security-verification.md#native-peer-fixture)
