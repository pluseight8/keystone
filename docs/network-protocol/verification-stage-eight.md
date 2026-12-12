# Stage eight verification journal

KNP 1.0 remains the common protocol. This journal tracks controlled Alpha checks. A build or a checkpoint alone cannot establish daily readiness.

## 12 December 2026 · Recovery

Recovered the full Git history at [cf5a129c52bc6eb5af110ac629b981176fdaeda9](https://github.com/pluseight8/keystone/commit/cf5a129c52bc6eb5af110ac629b981176fdaeda9). Both [Network protocol](https://github.com/pluseight8/keystone/actions/runs/47191062929) and [Build Keystone](https://github.com/pluseight8/keystone/actions/runs/47191063047) succeeded there. No prior local KNP build, identity, test signing key or terminal day receipt was found after reinstall. The [stage-seven evidence](verification-stage-seven.md) verifies 9,000 active seconds including 90 IPv6 UDP retries in 26 sets overlapping controlled loss. Neither historical day attempt has a recovered success receipt. Their final states are unknown.

On Bazzite 45.20261207 GNOME, Rust 1.99.1 built a locked x86-64 release worker from this revision with SHA-256 `7e10d94362a3a70c7c3d6b6d0892505450e97b109e4b9cbadc99cefd1a1103d7`. The workspace passed 114 tests with the private VM input generator ignored. The KNP wire vectors, confirmation-loss model, Linux observation, policy routing, pacing and controller tests passed. The host ran the paced GTK fixture under Xvfb and the saved-profile IP lab in private namespaces. The latter verified dual-stack HTTPS, DNS and DoH, relay failover, recovery from partition and worker restart. Its independent capture saw 7,374 packets, zero drops and zero direct service packets. These observations cover the protected application only.

A fresh [supervised series](day-stage-six.md) starts at zero on the fixed worker. Each duration requires a separate directory and validated terminal status before the next stage. No earlier time carries forward.

## 12 December 2026 · Peer adapters

[Windows](../../net/platforms/windows/README.md#broker-attachment-and-pump-shutdown) limits the wait for a participant before starting a Wintun session. The GNU cross-build, classifier and Wine pump checks covered a missing and an early participant. The [Apple provider](../../net/platforms/apple/README.md#packet-failure-and-restart) closes a failed channel before accepting a new start. The shared lifecycle test passed under Swift 6.1.2 on Linux and the generator included the source in both extension targets. Native CI, provisioned Wintun and signed macOS/iOS extension acceptance are separate gates.

## 12 December 2026 · Android Alpha 10

The [Android test client](../../net/platforms/android/README.md#stage-eight--019-alpha-test-10) now reschedules pending peer probes after a billing change. Four native Rust tests passed. A local APK with both arm64-v8a and x86_64 passed alignment and signature checks. The build refused a mismatched pinned certificate and preserved the existing output. On an isolated Android 15 x86_64 emulator, an update from a locally re-signed code 9 to code 10 kept the NodeId. Android refused a different signer. The historical signing key was unavailable, so this is a fresh-install test build only. Handset upgrades, energy use, real roaming and store distribution remain open. No signing material or APK is in the source tree.

## 12 December 2026 · Corrected dependency and transport

The [security job on 6ea6a2d](https://github.com/pluseight8/keystone/actions/runs/48978502476/job/150645467616) rejected serde_json 1.0.154. All three KNP locks now use 1.0.157 for [RUSTSEC-2026-0649](https://rustsec.org/advisories/RUSTSEC-2026-0649.html), [0650](https://rustsec.org/advisories/RUSTSEC-2026-0650.html) and [0659](https://rustsec.org/advisories/RUSTSEC-2026-0659.html). CI populates the registry index before the offline audit. The locked workspace passed 116 tests with one fixture generator ignored, the Android JNI suite passed four, and the parser harness compiled. No automatic periodic fresh session exchange was enabled.

The [sender measurements](transport-stage-eight.md) cover FIFO admission before encoding, seeded overload, producer delay and the cost of voluntary transit. One additional encoded buffer waited behind a blocked reliable writer with 64 concurrent producers. Caller-owned frames still need limits. The deadline experiment discards stale synthetic offers only. Own UDP still suffers under shared-link loss.

The [300-second reference receipt](evidence/regression-stage-eight.json) covers all 30 sets, both induced outages and zero UDP retries on cf5a129. The patched Linux worker has a different hash and needs its own series.

## 12 December 2026 · Bazzite and corrected builds

[Commit c6042edd02be118abd5110215c30317489f33115](https://github.com/pluseight8/keystone/commit/c6042edd02be118abd5110215c30317489f33115) passed [all eight protocol jobs](https://github.com/pluseight8/keystone/actions/runs/48979194994). The [separate product preflight](https://github.com/pluseight8/keystone/actions/runs/48979194972) flagged a substring in a Rust test name. The renamed test passes the original scanner and its regression suite. No rule or exception changed.

| Work item | Evidence | Still open |
|---|---|---|
| [Bazzite client](bazzite-stage-eight.md) | Private install, refusal of a conflicting launcher and wrong hash, upgrade, menu recovery, rollback and removal. Installed GTK modules in Xvfb verified dual-stack UDP, observed RTT, exit loss, Stop and three modes using controlled cost input. | Long-term use on a roaming host and an actual OS rebase. |
| Fedora 45 | Rootless Podman built Rust, tested releases 1 and 2, disposable signing, RPM verification, update and removal on a read-only source mount. | Distribution signing, live upgrade on Fedora, new Arch transaction test. |
| [System worker](linux-vm-stage-eight.md) | Dedicated Debian 13.8 guest enforced reduced privileges through restart, reapplied a fixed NetworkManager profile and restored routing and DNS. | Physical system deployment remains disabled. |
| [UDP order](udp-stage-eight.md) | Two separate controlled trials, 12 outages, 32 verified replies. Reversing the order shifted the retry counts to IPv4. | Original historical timeout cause and real link behavior. |
| [Android](evidence/android-stage-eight.json) | Corrected APK on Android 15 x86_64, 28 new peer echoes across cost, sleep, radio and reboot checks. | Physical ARM64, energy and carrier evidence. No historical signing key. |
| Windows and Apple | Five Windows artifacts cross-built, 22 FFI/protocol tests and three queue tests in Wine. Native CI exercised Windows and unsigned Apple targets. | Real Wintun and signed NetworkExtension operation. |

The old dependency series was intentionally stopped after 429 sampled active seconds of its 9,000-second attempt. The supervisor recorded interruption (143). The corrected worker SHA-256 is `13c91477b46950f1d7e56f56c8890af9f6f2ccdc0c51951d0743a4fb338117fa`. Its separate [300-second result](evidence/regression-patched-stage-eight.json) verified 30 sets, both outages, a worker restart and relay failover, with zero UDP retries. Peak worker RSS was 12,120 KiB. The [supervisor](day-stage-six.md) then started a fresh 9,000-second run with the same frozen fixture. A complete day still requires its own validated receipt. The series uses the c6042ed copy of the launcher scripts, independent of subsequent packaging work.

On the patched release the saved-profile IP lab observed 7,394 packets with no capture drops or direct service packets. With outer IPv6 MTU 1280 the TLS and QUIC tests each transferred 1 MiB in both TCP directions, verified the router's Packet Too Big signal and a 1,232-byte UDP payload. Network status observed private address, gateway, carrier, DNS, firewall and rule changes without exporting those identifiers.

A [separate Android exit and Low Latency check](evidence/android-exit-stage-eight.json) paired the patched APK and patched Linux worker. Four private dual-stack suites included a gateway restart, app force-stop under Lockdown and an Always-on reboot. Eight 2 MiB HTTPS downloads matched, four DoH requests and a WebView page verified. The direct TCP control saw zero connections on six protected attempts and three successful positive controls. One readiness timeout each after gateway restart and guest reboot preceded successful recovery. Forget removed the VPN routes and required fresh consent. A separate peer trial observed two RTT samples over 25.02 s on unmetered Wi-Fi and Economy after a metered rebind. These emulator checks do not measure carrier billing or battery life.

## 12 December 2026 · Keeping the provisioned device after reinstall

[25d1255c5e603b67ec7aac697ab9ab70de703655](https://github.com/pluseight8/keystone/commit/25d1255c5e603b67ec7aac697ab9ab70de703655) passed the [Fedora 45 job](https://github.com/pluseight8/keystone/actions/runs/48980224273/job/150651090635). The release 1 portable archive built here had SHA-256 `e1086be73a15cb87f65472b73e15f8c9dbb9396536abdd006cc08024a606cf2f`. GNOME resolved the installed menu entry. The installed modules and matching c6042ed worker passed the private GTK test with upload pacing. The separate cost-transition fixture observed 556 relay frames on approved Wi-Fi, zero on cellular and metered Wi-Fi, then 550 on restored Wi-Fi. Both metered phases delivered own payloads, with no observed foreign exit traffic or passive handshake start. Only controlled cost signals were used.

The [product integration failure](https://github.com/pluseight8/keystone/actions/runs/48980224313/job/150651848613) reproduced with an 85 ms delay on the editor's first save. Shared Space tests now wait for actual document replication and completed message handling before restart. The two delayed-write cases, 57 integration tests and core type checks passed locally. The Windows pump test now requires cancellation of a pending pipe read and communication after reopening the pipe. It passed 20 Wine runs. Native CI still needs to exercise the new checks.

A recovered profile could previously cause a Linux IP client to generate a different device key when the old directory was unavailable. The worker now requires the existing key even after restart. The launcher checks metadata before starting the application. Tests moved a disposable device aside, observed refusal without generation and restored the original. The Rust workspace passed 118 tests with one VM input generator ignored. The new release worker SHA-256 is `52a524232707d0f56170ae9cd10f718d6af3cdc7f97bfc71d1cbf3c6402c1790`.

Two saved-profile trials with this worker observed 8,641 and 7,625 packets respectively. The second added HTTP/3 over both address families with curl 8.21.0 and aioquic 1.3.0. Both observed zero capture drops and zero direct service packets. IPv6 MTU 1280 checks over TLS and QUIC passed again. The new duration series started from zero on this exact binary. Its workload logs record both UDP completion timestamps and current resource counts alongside peaks. The c6042ed run remains a separate comparison. Neither series has a confirmed day result at this checkpoint.

The [disconnected NetworkManager VM](linux-vm-stage-eight.md) completed with this identity-preserving worker and a provisioned test key. The guest returned zero with 737 observed frames and zero socket drops. Worker isolation held before and after the two restarts. The fixed link reconnected, GTK exercised restoration and DNS and routes were restored.
