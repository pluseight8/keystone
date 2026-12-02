# Controlled two-relay discovery

Stage four adds a bounded opt-in to the existing KNP 1.0 `RouteFind` and `RouteFound` messages. On Linux, supply `--discovery-pin FULL_NODE_ID` on `start`, `forward`, `ip-client` or `ip-gateway` for each operator-approved participant on the permitted search topology. Configure the actual authenticated neighbor links with the existing pinned contacts. Configure relay consent and an exit pin separately. `NodeConfig.discovery_pins` supplies the same metadata permission to embedded nodes. The empty list retains shallow discovery.

The additional 450 ms window starts at most two independently correlated first-hop branches. A relay picks at most one onward authenticated link, subject to its pins, current signed relay advertisements, transit permission, cost and normal service budgets. A request cannot visit an identity twice. In-flight records are bound to authenticated ingress and egress generations and expire after 450 ms. Each node reserves at most 32 entries and two per ingress pin. Up to 64 reverse hints remain local. The unproven hint expires after 12 seconds. Authenticated traffic can refresh it with a five-minute idle limit. The origin verifies the endpoint session and probes at most two candidate paths before using them. Route metadata supplies no endpoint authorization.

Pinned adjacency narrows who can supply metadata. A group of trusted relays can still eclipse the operator's configured topology, suppress matches or mislead the search. Independent contacts and explicit pin provenance matter. The current reference never dials a peer because of PEX, and it rebuilds transient routes after restart from the operator's saved contacts and invitations. A separate introduction policy would need signed endpoint claims, expiry and replay protection, endpoint scope, independent origins and dial budgets before PEX can trigger a connection. Deployed peer behavior still needs mixed-version and WAN validation.

## Reproduce

```sh
cargo test --locked --manifest-path net/Cargo.toml -p keystone-node --test e2e_verification
cargo test --locked --manifest-path net/Cargo.toml -p keystone-node \
  seeded_changing_topology_compares_discovery_cost_and_delivery -- --nocapture
node net/conformance/check.mjs
```

The real loopback TLS fixture formed two independent paths with two relays each. It authenticated endpoint identities, held an open TCP connection through an interior relay failure, blocked protected traffic after total partition, then reconnected. It also checked bidirectional `PeerData` between permitted endpoints without granting the exit role. The deterministic model used the same changing 1,536-node graph and 8,192 scheduled queries for both profiles.

| Model measure | Shallow search | Controlled search |
| --- | ---: | ---: |
| Searches with a route | 3,332 | 7,447 |
| Searches with a backup | 450 | 3,977 |
| Encoded discovery bytes | 2,957,077 | 18,771,238 |
| Aggregate scheduled search windows, ms | 3,668,400 | 7,134,300 |

The model measures discovery and encoding with deterministic topology changes. Its windows are a budget model, and encoded bytes are at the KNP layer. They do not measure transport retransmissions, process RSS, host CPU or user throughput. One modeled terminal saw two transit and two reverse entries at its peak. Base entry sizes were 192 and 56 bytes respectively before hash-table and variable storage. For real timing and throughput on existing paths, see the [performance report](performance-stage-four.md).

## Stage five reuse of measured routes

When the origin already has two policy-eligible paths through different first hops and a session to the selected exit, it can verify both before issuing another discovery query. Both paths need successful local end-to-end measurements within the last ten seconds (or the configured shorter freshness limit), no subsequent failure and approved intermediate pins. The origin sends fresh encrypted challenges over each route. An unsuccessful challenge returns immediately to ordinary bounded discovery in the same request. Replacing the first link discards its measurements. This spends up to two extra challenges on a stale pair. It removes both 450 ms search windows when both paths still work.

Run the real TLS test below with `--nocapture`. In one controlled run the origin accounted for 2,010 path-maintenance bytes on the first exit preparation after peer setup and 650 on the next preparation. Both produced a primary and a backup. The test subsequently disconnects an interior link, continues an existing TCP stream, cuts the other path and verifies recovery. The counters cover the origin's KNP maintenance traffic, excluding underlay headers and other nodes' traffic.
