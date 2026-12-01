# Stage three Economy admission and observed cost

This result concerns a single Linux host with virtual policy events. The observer uses AF_PACKET on isolated IPv4 loopback. It verifies independently that an already open own TCP flow survives the transitions and that denied transit sends no traffic on its egress leg.

## Admission and accounting

On a cost-sensitive underlay, the default denies unsolicited inbound TCP before processing TLS. The kernel can still reply at the TCP level and peer traffic can already have arrived. Quinn ignores unauthorised UDP connection attempts without sending a QUIC response. The application cannot avoid those received packets. A separately authorised relay or exit role, a configured personal peer, or a pinned static contact at its configured address can justify bounded passive establishment. The configured private purposes still require the authenticated peer identity. A private peer with a changing address may cause a bounded TLS or QUIC handshake before the identity decision.

A policy or interface transition interrupts outstanding passive admissions and transit dials. Existing transit socket generations and queues retire on revocation. An unapproved passive participant link also retires when Economy disables assistance. Independent, explicitly initiated own traffic can retain its connection. These rules begin when the process receives the transition and cannot retract packets the OS has already admitted.

The core precharges locally originated Economy service transmissions by encoded KNP length plus up to four bytes of reliable framing. Essential recovery work gets a 6 KiB burst and roughly 192 bytes/s. Background work gets a separate 2 KiB burst and roughly 64 bytes/s. This prevents background announcements and probes from using the budget needed for first-path recovery. Secondary route probes use the background budget. A healthy primary avoids monitoring its backup on each Economy tick. Unnecessary periodic announcements and peer gossip are suppressed in Economy. A relay or exit advertises effective permission and sends a new announcement when it changes.

A node has at most four concurrent outbound dial groups across transports, with six initial Economy groups and one refill every two seconds. A group can try QUIC then fall back to TLS. The static contact retry interval doubles from two seconds to at most 120 seconds. Permitted Economy passive handshakes use a separate two-attempt burst and a ten-second refill. For a platform-supplied socket the group admission bounds Rust authentication. The platform controls preceding socket creation. This limit is per running node and independent of user transit quotas.

The existing own, transit and total overhead fields retain their meaning as KNP-layer counters. The overhead subdivisions include announcement bytes, session setup records and route maintenance. Backup probe bytes are a subset of route maintenance. Own proxy DNS and stream-control messages count as app traffic even when they use the control queue. Setup and retry counts, early and late inbound refusal counts, denied reservations and reserved KNP TX bytes are separate telemetry. TLS records, QUIC acknowledgements, TCP retransmissions, IP headers, already received packets and the physical interface require independent observation. The transmit budget does not cap carrier bills or radio bytes. [Accounting](../../net/crates/keystone-policy/src/accounting.rs) · [Admission budget](../../net/crates/keystone-policy/src/service_budget.rs) · [Neighbor implementation](../../net/crates/keystone-node/src/node.rs)

## Repeatable observer

Run both commands from the repository root. The fixture creates a new network namespace and refuses any active network interface other than loopback. The app stream and foreign stream are locally generated. The capture records only lengths and packet counts by test port.

```sh
cargo build --locked --manifest-path net/Cargo.toml -p keystone-node --example metered_underlay
python3 net/platforms/linux/metered_underlay_lab.py
```

Four TCP attempts in the repeated baseline produced 10,560 aggregate IPv4 bytes, including 7,792 bytes of TCP payload. Four TCP attempts in the new cellular phase produced 2,276 aggregate IPv4 bytes. The node received 1,668 IPv4 bytes including 1,012 TCP payload bytes, and sent 608 IPv4 bytes with no TCP payload. An additional QUIC attempt generated two received Initial packets, 2,456 IPv4 bytes total, with zero observed response bytes. No passive handshakes started and six transport attempts were refused before handshake, including the two QUIC Initial deliveries counted separately. The same results were observed after marking Wi-Fi metered without changing its simulated type or interface ID.

| Phase | Own verified app bytes | Foreign app bytes | Forwarded relay records | Foreign egress IPv4 bytes |
| --- | ---: | ---: | ---: | ---: |
| Unmetered Wi-Fi | 262,144 | 254,976 | 500 | 365,023 |
| Cellular policy | 260,096 | 0 | 0 | 0 |
| Wi-Fi restored | 264,192 | 256,000 | 502 | 366,739 |
| Same Wi-Fi marked metered | 262,144 | 0 | 0 | 0 |

Each transfer window lasted approximately two seconds. Both denied phases reported zero metered transit in the ledger. The cellular phase reserved 132 KNP path-control TX bytes on the separate own connection. Capture counts include outer IPv4 and transport headers and retransmissions. The stage-two baseline did not include the additional QUIC attempt, so the baseline comparison applies to TCP separately. These outcomes do not measure carrier billing or physical Wi-Fi and cellular changes.
