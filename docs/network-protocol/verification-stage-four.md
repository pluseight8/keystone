# Stage four verification

The reference commit is `e158eb23fe67fa5e3df5e0cb48f6a2cd1451a7f7`. Git history remains fast-forward. Rust formatting shipped as `4c5780d4394603954bc467da17de968ad865eb00`, independently checked with 68 tests, the frozen vectors and `cargo fmt --check` across the workspace, Android native crate and fuzz crate. [Aggregate machine-readable evidence](evidence/stage-four.json)

## Closing stage three

The original stage-three 24-hour workload runs on the immutable Linux binary with SHA-256 `c882f116935a99df98709681b3133fbc4377508c4e29dd91597c1111479d5c5c`. It began at `2026-12-01T19:50:06Z`. The stage-four checkpoint at `2026-12-01T21:17:54Z` showed 5,268 seconds, peak worker RSS of 12,196 KiB, one observed key epoch step, 29 underlay loss windows and six transit policy cycles. The workload remained in progress. At `21:18:34Z` the whole service cgroup had consumed 32.295 seconds of CPU, accounted for 75,517,952 memory bytes and contained 84 tasks. Those are fixture-wide observations. The frozen runner's completed receipt is still required for its worker CPU, queues, connections, open-flow and overhead verdicts. The separate completed 305-second follow-up reported 56 checked live samples and two verified recoveries. [Stage-three workload and evidence](verification-stage-three.md#restart-ipv6-pmtu-and-long-run)

The reference GitHub run passed all eight jobs. The earlier canceled run hit its 25-minute maximum downloading two MinGW compiler variants. The bounded single-compiler setup at `c1c474a1a8b4210e044a5c576fe9c40d3650e84e` passed all eight jobs and completed MinGW in 3 minutes 28 seconds. [Reference run](https://github.com/pluseight8/keystone/actions/runs/46736761424) · [Corrected run](https://github.com/pluseight8/keystone/actions/runs/46743392552)

## Linux fixed-underlay guard

In disposable Debian 13.8 QEMU/KVM guests with no QEMU network interface, a deny-first filter blocked direct IPv4, IPv6 and DNS after activation. It protected the gap before the profile could be read, blocked traffic after an invalid profile and preserved the original unrelated nftables table. The configured guard and unprivileged worker recovered from service restart and virtual carrier loss. Stopping either service retained protection. Explicit restoration returned the original policy rules, routes and resolver. The fixture used reachable direct controls and an independent AF_PACKET observer. Startup before the deny-first table commits remains outside its protection boundary. [Lifecycle and reproduction](../../net/platforms/linux/README.md#whole-system-scope-in-a-dedicated-linux-vm)

A separate actual reboot with the opt-in lockdown enabled established that its `ActiveEnterTimestampMonotonic` preceded `network-pre.target`. No direct IPv4, IPv6 or DNS appeared in the protected phase. After explicit release, the observer counted seven other frames and one DNS query per IP family on the controlled underlay. The capture socket received 35 packets across both directions and reported zero drops. The explicit-restart fixture with rule integrity checking logged 564 received packets and zero capture drops. It retained startup lockdown after deletion of the configured table rules while the VM latch was active. Initramfs, ordinary distribution integration, a physically roaming interface and suspend/resume remain open.

## Controlled discovery and load

Two disjoint two-relay routes, an established TCP flow across interior failure, total partition blocking and authenticated recovery passed the loopback integration. The seeded model found 7,447 routes out of 8,192 against 3,332 with shallow discovery. Encoded control traffic increased from 2.96 MB to 18.77 MB in the modeled workload. The controlled policy is explicit and bounded. [Topology, limits and commands](discovery-stage-four.md)

The Linux performance audit completed 60 trials over direct and one-relay paths. In an interleaved impaired QUIC comparison, median TCP goodput was 2.524 Mbit/s before and 2.904 Mbit/s after, with overlapping ranges. The initial wider apparent difference did not repeat. The serial reader passed the reliable-order regression, independently of timing. The measured samples support no universal latency or goodput improvement. [Full baseline and comparison](performance-stage-four.md)

## Integrated Linux build and Economy

The locked x86_64 GNU release was built from `68ebb9951d77025ca1dea0a9ff67acb041a0bb1a` with Rust 1.99.1. SHA-256 `1de1f7efdb8d00052ce9f88f8e60685ea5cc96a280f9a15ad3cf5325869bb306`. The workspace passed 77 tests and the independent KNP 1.0 vectors. Its exact binary passed the application-scope kernel matrix. The observer saw 8,845 frames and zero direct matches to the two service IPs. IPv6 PMTU passed separately over TLS/TCP and QUIC/UDP with 1280-byte inner and outer links.

The separate packet observer recorded zero foreign app and egress bytes in simulated cellular and metered Wi-Fi. Own applications delivered 284,672 and 285,696 verified bytes respectively. Each denied TCP phase recorded 2,276 total IPv4 bytes. These figures are for a loopback capture. Platform battery, carrier billing and real roaming remain separate acceptance cases. [Economy observer procedure](economy-stage-three.md#repeatable-observer) · [PMTU commands](assurance-stage-three.md#linux-ipv6-path-mtu)

## Security and updates

The independent source review covered key lifecycle, packet intake and ordering, resource use and the FFI boundary. The reference receiver retains only the previous receive key for a bounded 120-second grace. The QUIC reliable reader now maintains ordering and bounded backpressure. RustSec found zero matching advisories in the three audited lockfiles, Clippy completed and bounded parser fuzzing completed without a crash. These are engineering checks. External cryptographic review, an authenticated fresh-key strategy after session-secret exposure, and the remaining cross-boundary findings stay open. [Review and exact coverage](security-stage-four.md)

The update verification layer authenticates a manifest, selects an exact platform artifact, bounds and verifies streamed bytes, and offers a monotonic rollback-state record for a trusted platform store. An installer, durable trust store, publication key rotation and rollback after failed installation require platform-specific integration. [Update boundary and tests](updates-stage-four.md)

## Client dashboard

The local dashboard puts reported traffic protection first, separates network and exit status, and preserves local authorization for profile and role changes. English and Russian are available alongside system, light and dark appearance. Chromium exercised keyboard submission and visible focus, measured text and input contrast in both themes, and verified localization, diagnostics, a 320 CSS pixel viewport and the local authorization boundary. The primary action reads status from the worker. Connecting and disconnecting use the platform lifecycle. Complete native user journeys and assistive-technology testing remain open. [Dashboard fixture](../../net/platforms/linux/dashboard_lab.py)

## Platform gates

The owner test build of Android is `org.keystone.net` version `0.1.2-lab` (3), arm64-v8a and x86_64, temporary RSA-2048 APK v3. Its source is `f4030dda96c4d18a6d724c79853d0294e210e622`. APK SHA-256 `b8dd7220d5a8f8a3522677fa087535a14ca85cfd9b0c7ea21051540ea77398a6`. The exact package passed the isolated Android 15/API 35 x86_64 dual-stack smoke, including Always-on, Lockdown, gateway recovery, force-stop, reboot, explicit disconnect and revoke. The IPv4 direct TCP decoy had a positive control on either side of protection. The authorized ADB inventory contained no physical device. Radio migration was outside this exact package's smoke. [Physical acceptance and build prerequisites](../../net/platforms/android/README.md)

Windows GNU adapters cross-build on GitHub Actions and native Rust tests execute on a Windows runner. Native Wintun, WFP, system routing and DNS lifecycle require a dedicated signed-driver Windows environment. Apple hosted builds link the unsigned macOS and iOS apps and extensions. The currently shipped Apple mode is pinned participant routing. Signed installation and real dual-stack and DNS acceptance require entitlements and devices. [Windows runbook](../../net/platforms/windows/README.md) · [Apple deployment boundary](../../net/platforms/apple/README.md)

The next prioritized gates are the 24-hour completion receipt, broader bounded discovery under partition and mixed peer versions, an independent cryptographic review, and signed native platform acceptance. The reference builds are available for controlled verification. Read release boundaries before distributing binaries or operating external services. [Distribution assessment](censorship-and-legal.md#publication-of-the-stage-three-materials) · [Governance proposal](governance.md)
