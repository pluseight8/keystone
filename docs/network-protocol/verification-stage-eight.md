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
