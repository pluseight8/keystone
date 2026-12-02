# Stage five scoped contact introductions

KNP 1.0 uses the existing signed node announcement and authenticated neighbor transport. An operator can authorize a known introducer to supply a changing TLS address for a specific peer. Incoming gossip alone never opens a connection. Local route preparation can use the hint without requiring the user to enter a path or the subject's exact address. Each device chooses its own initial neighbors, permissions, trusted devices and exit.

The repeatable `--introduction` argument is available in `start`, `forward`, `ip-client` and `ip-gateway`. For example, with full public NodeIds obtained over an independent channel, the following rule can be added to a local command or service profile.

```sh
--introduction "direct,${INTRODUCER_ID},${PEER_ID},192.0.2.16/28,45311"
```

Here the introducer must be the actual authenticated immediate sender of the announcement. The subject signs its own endpoint, and the receiving device independently checks the subject's full key during TLS and neighbor Hello. The listener must advertise a reachable numeric address within the chosen prefix and the exact port. At most sixteen rules are accepted. All introducers of a particular subject must agree on its locally granted relay scope. Each prefix covers at most sixteen IPv4 or IPv6 addresses. Hostnames, unspecified and multicast addresses, link-local addresses, mapped IPv6, scoped IPv6, and IPv4 broadcast addresses are ineligible. A private or loopback prefix is usable when the operator explicitly supplies that scope. Only operator-controlled address ranges and ports should be granted.

| Input or permission | Effect |
| --- | --- |
| Unsigned PEX contact | No dialing or authorization |
| Signed announcement from another peer | Can enter ordinary routing metadata. A scoped hint requires delivery by the named introducer |
| Current scoped hint in `direct` mode | Permits a direct connection when the local device prepares a route to that exact ID. The device rejects using that introduced subject as an intermediate relay |
| Explicit `relay` mode | Also permits preparing this neighbor as an intermediate on an unmetered known underlay, when it has a current relay advertisement. Configured multi-relay discovery pins and existing policy still apply |
| Established TLS neighbor | Proves the adjacent key. Private application data still needs the peer ACL. An internet connection still needs a separately selected exit, role negotiation and authenticated endpoint proof |

The local book retains at most one signed claim fingerprint and endpoint per rule. It rechecks validity and the exact signed record currently held in the verified router cache at dial time. A permitted higher-sequence announcement can replace an address. Out-of-scope replacements suppress the old address. Replays, cache eviction and expired claims cannot initiate a new connection. An established neighbor can outlive its announcement and still has to authenticate its traffic. A signed but misleading address can cause a TCP/TLS attempt within the owner's narrowly approved scope.

One introduction dial runs at a time per node, lasting at most three seconds. The scheduler attempts at most one new introduction per two seconds globally and one per subject per thirty seconds. Selecting its own target takes priority over an optional relay. A change to the local underlay or role policy cancels an in-progress attempt. The usual dial concurrency controls and Economy budget also apply. On a cost-sensitive or unknown underlay, only a locally selected target is eligible. No extra background sweep or retry loop is created by receiving announcements.

## Reproduction and limits

```sh
cargo test --locked --offline --manifest-path net/Cargo.toml -p keystone-node --lib introductions::tests
cargo test --locked --offline --manifest-path net/Cargo.toml -p keystone-node --test introductions
```

The integration fixture runs four independently keyed nodes with separate in-memory routing state and real loopback TLS connections. The client starts with bootstrap A. The destination starts with bootstrap B. A and B have an authenticated link. The destination's signed announcement crosses B and A. Upon preparing that specific peer, the client dials it directly and delivers an ACL-permitted payload. The test checks that the direct-only subject cannot be installed or manually used as an intermediate and that the client has no active exit. It restarts the client with the same identity and grants, waits for a new authorized publication and confirms application delivery again. Unit checks cover source, allowed prefixes, port, freshness, sequence, cooldown, cache replacement, relay scope and underlay policy.

Configured grants persist wherever the owner saves the command or application profile. Learned hints stay in memory and require a fresh authorized publication after restart. A partition or withholding introducer can still prevent a new contact. Multiple authorized introducers reduce dependence on one path. This result covers independent configurations on one host. It does not establish cross-operator WAN performance, public discovery, or durable on-disk gossip history.
