# 23 December 2026 · Independent VPN safety regression

The `verification/one-click` baseline is `40bc1f5691f211a95ddfdf82167856a1f52a38a5`. The Linux participant now checks the selected existing tunnel immediately before the worker starts, in addition to the routine runtime checks. The new isolated regression failed against the baseline and passed after the change. All 23 participant tests and all 5 VPN-underlay tests passed using Python 3.12.16 on an isolated cloud worker. These use synthetic workers and mocked network observations; they do not prove physical Bazzite or Android routing, DNS safety or full end-to-end availability.

No production network configuration, active endurance run or installation artifact was changed. Android forced-stop DNS protection remains a release blocker; a status display correction alone cannot close it. No stable release or new protocol version is claimed.

## Follow-up hardening candidate

The follow-up builds on `6e1e7011012b7addc95ae2e7e6222a9223fc9cf2`. When exit permission is absent, its reported effective rate is zero. Desktop status prioritizes the absence of the selected VPN over previously reported worker state. Android's main title distinguishes authenticated exit identity from uncertain routes. Diagnostic tests assert an exact public field allowlist, including nested fields and unexpected numeric identifiers. No change adds a role, changes the wire or grants access to transit or egress.

| Check | Local result |
| --- | --- |
| Rust 1.99.1, policy profile | The relay-only regression failed on the baseline and all 8 profile tests passed after the correction. Formatting passed. |
| Complete policy crate | All 19 passed after making the address-classification test's interface inventory deterministic. Before that fixture-only correction, the same test failed on the baseline and candidate in this environment. The separate missing-interface and on-link denial tests are unchanged; no production egress rule has been changed. |
| Python 3.12.16 | 23 participant tests, 5 underlay tests and 6 isolated desktop status logic cases passed; the old stale status was reproduced. The GTK namespace/Wayland lab regression is added but not run here. |
| Kotlin 2.0.21, JVM | Baseline route-title assertions failed; the changed source and `checkUnderlay()` passed. A separate JVM check of the actual diagnostic-export function and revised test with JSON-java also passed. This does not substitute for the Android SDK, instrumentation, actual VPN service, or phone tests. |
| Node 24.24.0 | Existing independent v1 vectors passed. Hosted Node 22 remains a separate check. |

No public relay or exit was started, no physical device was changed, and no new installable artifact was generated. Android DNS after force-stop is still a release-blocking failure. Physical validation, hosted CI and fixed-build endurance evidence remain outstanding.

## Scope and next release gates

- VPN and non-VPN sessions are separate user-approved modes. Loss of an approved VPN must never select a direct connection without a new user decision. Reachability still depends on permitted network paths. No route can create connectivity where no physical or logical link exists. Relays and exits remain explicit opt-in roles.
- Routine diagnostic exports should contain aggregate counters and a diagnostic category, not packet samples, addresses, identifiers, route histories, tokens or secrets. Detailed local troubleshooting exports require explicit consent, preview and redaction, with no automatic upload. Confirm the absence of outbound diagnostic traffic in isolated fresh-install, normal-session and failure tests before claiming no telemetry. These are acceptance requirements, not verified claims.
- The current neighbor TLS hybrid handshake does not establish post-quantum application sessions. Advance cryptographic changes only with independent review, compatible versioning, standard libraries and isolated conformance checks.
- Do not claim global anonymity, guaranteed availability or independent governance without supporting evidence. See [threat model](threat-model.md), [governance](governance.md) and [daily-use verification](daily-readiness.md).
