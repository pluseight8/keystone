# Stage eight verification journal

KNP 1.0 remains the common protocol. This journal tracks controlled Alpha checks. A build or a checkpoint alone cannot establish daily readiness.

## 12 December 2026 · Recovery

Recovered the full Git history at [cf5a129c52bc6eb5af110ac629b981176fdaeda9](https://github.com/pluseight8/keystone/commit/cf5a129c52bc6eb5af110ac629b981176fdaeda9). Both [Network protocol](https://github.com/pluseight8/keystone/actions/runs/47191062929) and [Build Keystone](https://github.com/pluseight8/keystone/actions/runs/47191063047) succeeded there. No prior local KNP build, identity, test signing key or terminal day receipt was found after reinstall. The [stage-seven evidence](verification-stage-seven.md) verifies 9,000 active seconds including 90 IPv6 UDP retries in 26 sets overlapping controlled loss. Neither historical day attempt has a recovered success receipt. Their final states are unknown.

On Bazzite 45.20261207 GNOME, Rust 1.99.1 built a locked x86-64 release worker from this revision with SHA-256 `7e10d94362a3a70c7c3d6b6d0892505450e97b109e4b9cbadc99cefd1a1103d7`. The workspace passed 114 tests with the private VM input generator ignored. The KNP wire vectors, confirmation-loss model, Linux observation, policy routing, pacing and controller tests passed. The host ran the paced GTK fixture under Xvfb and the saved-profile IP lab in private namespaces. The latter verified dual-stack HTTPS, DNS and DoH, relay failover, recovery from partition and worker restart. Its independent capture saw 7,374 packets, zero drops and zero direct service packets. These observations cover the protected application only.

A fresh [supervised series](day-stage-six.md) starts at zero on the fixed worker. Each duration requires a separate directory and validated terminal status before the next stage. No earlier time carries forward.

## 12 December 2026 · Peer adapters

[Windows](../../net/platforms/windows/README.md#broker-attachment-and-pump-shutdown) limits the wait for a participant before starting a Wintun session. The GNU cross-build, classifier and Wine pump checks covered a missing and an early participant. The [Apple provider](../../net/platforms/apple/README.md#packet-failure-and-restart) closes a failed channel before accepting a new start. The shared lifecycle test passed under Swift 6.1.2 on Linux and the generator included the source in both extension targets. Native CI, provisioned Wintun and signed macOS/iOS extension acceptance are separate gates.
