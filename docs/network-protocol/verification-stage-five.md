# Stage five alpha verification

The Linux and Android owner-test builds in this record use KNP 1.0 at `df64e2c303cf3daf07117545543b56101f224cb7`. The stage-four baseline is `0e7a32890f469471554998dfbf2f671203ee9d40`. Subsequent harness and documentation commits have their own history. Binary packages and private test material remain local. [Release source](https://github.com/pluseight8/keystone/commit/df64e2c303cf3daf07117545543b56101f224cb7) · [Protocol CI history](https://github.com/pluseight8/keystone/actions/workflows/network-protocol.yml) · [Distribution scope](censorship-and-legal.md#stage-five-source-review-and-measurement-scope)

| Local artifact | Version | SHA-256 |
| --- | --- | --- |
| Linux x86-64 ELF, release | keystone-node 0.1.0 | `efce15ea9d86f173dca987516932904b492b0c29a7393604d5b614226ce88c08` |
| Android APK with arm64-v8a and x86_64 | org.keystone.net 0.1.3-alpha-test (4) | `7af25ff999c235fbda9da00bbc5cac16511ad4ee8323375ba6b9007b28d59099` |

Rust 1.99.1 and the committed locks built the binaries in an immutable source checkout. The APK passed 16 KiB zip alignment and APK v3 signature verification. Its locally generated test certificate has SHA-256 `a8ee9ffb10b6d4507fe9bcecd494699d232dbff0abab073aa6444ceb4e3f1e5c`. New default builds generate their own test signer. Use an owner-managed keystore for upgrade tests that preserve the device identity. [Android build and device acceptance](../../net/platforms/android/README.md)

## What works in the controlled topology

| Surface | Verified behavior | Boundary |
| --- | --- | --- |
| Endpoint sessions | Fresh keys stay private on the initiator until an authenticated matching reply. Crossed offers converge. An open KNP exit TCP stream can continue when a refresh is deferred. Idle expired receive keys are actively retired when the runtime schedules the timer. | Loss of the final proof reply can leave peers on different sessions until another explicit exchange. Automatic periodic full re-handshakes and independent external cryptographic review are outstanding. [Analysis and model](crypto-stage-five.md) · [Loss and open-flow tests](confirmation-stage-five.md) |
| Handshake pressure | Concurrent unconfirmed work, per-ingress work, per-source slots, reply verification and proof age have bounds. Another legitimate ingress exchanged authenticated application data during the local saturation fixture. | A shared saturated relay or enough independent ingresses can still deny availability. [Limits, fairness and test sizes](admission-stage-five.md) |
| Joined networks and routes | Two independently bootstrapped participants connected from a scoped signed introduction and exchanged bytes. Reuse rechecks two recent, separately anchored paths. The selected exit remains pinned. | Hints expire in RAM. Reconnection after restart needs an authorized fresh publication or a saved contact. A partition can make the destination unreachable. [Discovery tests](introductions-stage-five.md) · [Routing and throughput](performance-stage-five.md) |
| Android | Restored a saved profile, imported an independently pinned signed backup, and connected while the primary was unreachable. An ordinary UID exercised TCP, UDP, DNS, DoH, 2 MiB certificate-verified HTTPS per family and WebView. During gateway loss, lockdown force-stop and offline boot the direct TCP decoy remained blocked. Manual stop and system revocation restored direct reachability. Fresh OS consent was required after Forget. | API 35 x86_64 emulator. A previous unattended boot on the Internet-isolated SSID failed to regain an underlay. The explicit offline-boot test restored virtual Wi-Fi after verifying protection. Physical arm64 power, vendor lifecycle, real cellular handover and optional relay are separate gates. [Acceptance harness](../../net/platforms/android/emulator_internet.py) |
| Linux | The scoped CLI and GTK launch a real ordinary application with a private saved profile, display observed protection/RTT/usage, and stop it. A native two-slot portable update can atomically advance both executable and trust state. A dedicated VM tests the guard separately. | Application scope runs on the tested Arch/Omarchy host. General whole-system installation, dynamic recovery across physical interfaces, suspend/resume and broad distribution acceptance remain open. [Linux evidence](linux-stage-five.md) · [Update lifecycle](updates-stage-five.md) |
| Windows and Apple | Counted C ABI v2, bounded handles, interruption and drain on stop. Both adapters accept an optional pinned IPv6 host pair. The Windows participant core exchanged both families under Wine. | Wintun runtime, WFP/system-wide policy, signed Apple NetworkExtension, full-device Apple DNS/egress and real sleep/wake need native acceptance. [ABI and dynamic checks](ffi-stage-five.md) · [Platform matrix](platforms-and-ui.md) |

## Security checks and release scope

The integrated Rust workspace passed 93 tests on Linux. Independent JavaScript vectors matched identity, signed metadata, three HKDF outputs and AEAD probe bytes. Rustfmt passed across the workspace, Android native and fuzz manifests. Clippy completed with outstanding warnings. ProVerif checked the scoped symbolic model, with positive controls. In the ABI campaign ASan and libFuzzer exercised 50,000 inputs. A local cargo-audit 0.23.0 scan of the three locks at RustSec revision `9f3c50ad6a9b0dd1c74c5a15e16df52c7e29604c` reported zero known advisories (local scan excluded yanked-package lookup). GitHub also runs the online dependency audit, wire vectors, platform builds and kernel packet checks. [Security limits](threat-model.md) · [Disclose an issue privately](https://github.com/pluseight8/keystone/security/advisories/new)

The endpoint, admission and introduction state machines have dedicated modules with tests. The main coordinator still joins several subsystems. Safety and privacy continue to depend on correct independent pins, the trustworthiness of a chosen exit, OS routing scope and local key storage. Neither the shared dashboard nor a transport handshake alone establishes working internet reachability. Normal, Economy and Low Latency share the same security policy. Separate usage budgets and transit permissions remain subject to the local underlay. Real-device energy, large WAN behavior and validation by independent operators remain open. [Economy and accounting](economy-stage-three.md) · [Endpoint and path status](platforms-and-ui.md) · [Licenses and patent position](licensing.md)

## Original 24-hour trial

The third-stage binary was frozen at SHA-256 `c882f116935a99df98709681b3133fbc4377508c4e29dd91597c1111479d5c5c`. Its last sample at 2026-12-02 08:08:17 UTC recorded 8,579 active seconds of 86,400, peak RSS 12,196 KiB, two epoch transitions, 48 loss periods and ten transit-policy cycles. An IPv6 UDP probe timed out and the application exited. The old supervisor continued to display running and produced no final mixed-workload receipt. This is a failed workload. The revised runner detects a dead application while monitoring. No stage has a 24-hour pass in this record. [Observer correction](https://github.com/pluseight8/keystone/commit/47dd510ee31c19e472ff03a72957a537865f7672)

The separate five-minute run of the stage-five Linux release completed all 30 held TCP checks. It recorded zero UDP timeouts, two recovered induced-loss periods, 11,748 KiB peak worker RSS and 440 ms sampled worker CPU. The supervisor observed 29,483 underlay frames and zero direct fixture-service matches. This run covers 300 workload seconds; it does not fill the missing day. [Anonymized receipt, dependency scan and build identities](evidence/stage-five.json)

## Reproduction

Use an isolated host, a dedicated emulator or a VM with the platform prerequisites. The Linux system-guard fixture owns its guest interfaces. The Android fixture uses synthetic services inside a host network namespace with no default route. Instance identities, signing material, access tokens and captures stay private.

```sh
cargo test --locked --manifest-path net/Cargo.toml --workspace
node net/conformance/check.mjs
cargo build --locked --release --manifest-path net/Cargo.toml -p keystone-node --bins --example tun_lab
python3 net/platforms/linux/full_ip_lab.py --binary net/target/release/keystone-node --saved-profile
python3 net/platforms/linux/day_run.py --binary net/target/release/keystone-node --output "$NEW_PRIVATE_DIR" --seconds 300
bash net/platforms/android/build.sh "$LOCAL_APK"
```

For the Android acceptance series use the prerequisites and isolated emulator commands in the platform runbook. For the impaired throughput comparison use the alternating runner and exact comparison commits. Keep each run’s binary hashes with its results. [Android runbook](../../net/platforms/android/README.md) · [Linux runbook](../../net/platforms/linux/README.md) · [Performance reproduction](performance-stage-five.md#reproduction)
