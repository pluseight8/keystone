# 23 December 2026 · Independent VPN safety regression

The `verification/one-click` baseline is `40bc1f5691f211a95ddfdf82167856a1f52a38a5`. The Linux participant now checks the selected existing tunnel immediately before the worker starts, in addition to the routine runtime checks. The new isolated regression failed against the baseline and passed after the change. All 23 participant tests and all 5 VPN-underlay tests passed using Python 3.12.16 on an isolated cloud worker. These use synthetic workers and mocked network observations; they do not prove physical Bazzite or Android routing, DNS safety or full end-to-end availability.

No production network configuration, active endurance run or installation artifact was changed. Android forced-stop DNS protection remains a release blocker; a status display correction alone cannot close it. No stable release or new protocol version is claimed.

## Scope and next release gates

- VPN and non-VPN sessions are separate user-approved modes. Loss of an approved VPN must never select a direct connection without a new user decision. Reachability still depends on permitted network paths. No route can create connectivity where no physical or logical link exists. Relays and exits remain explicit opt-in roles.
- Routine diagnostic exports should contain aggregate counters and a diagnostic category, not packet samples, addresses, identifiers, route histories, tokens or secrets. Detailed local troubleshooting exports require explicit consent, preview and redaction, with no automatic upload. Confirm the absence of outbound diagnostic traffic in isolated fresh-install, normal-session and failure tests before claiming no telemetry. These are acceptance requirements, not verified claims.
- The current neighbor TLS hybrid handshake does not establish post-quantum application sessions. Advance cryptographic changes only with independent review, compatible versioning, standard libraries and isolated conformance checks.
- Do not claim global anonymity, guaranteed availability or independent governance without supporting evidence. See [threat model](threat-model.md), [governance](governance.md) and [daily-use verification](daily-readiness.md).
