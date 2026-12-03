# Private inter-network acceptance

**Blocked on three independent operators and their authorized networks.** The local rehearsal below exercises real sockets in Linux namespaces on one machine. It establishes neither WAN performance nor the availability of any independent contact. No remote machine or public Internet exit took part.

## Preconditions

Use disposable single-user machines A (requester), B (selected peer) and R (volunteer relay) under independent administration. Obtain each owner's permission for the addresses, ports, traffic allowance, duration and interruption. Require private routed connectivity between the sites, or owner-provided isolated links. Record privately whether another tunnel carries the traffic. Dedicate one TCP listener and one intentionally refused port. Limit network ingress **and** egress to the trial peers at the perimeter. Stop if the owners cannot enforce isolation. Discovery pins are not a relay access-control list.

The `wan_peer` example accepts numeric loopback, RFC 1918 or IPv6 ULA addresses on high ports. Its endpoints start with unknown network cost, voluntary transit disabled and a mutual peer-data allowlist for the echo service. R requires explicit consent, a persistently accounted 1 MiB daily transit limit and a fixed unmetered wired network with no alternate uplink. **The relay trusts the operator's network declaration and cannot detect mobility.** Do not run it on a shared, mobile, metered or changing network. All roles expire after 180 seconds. None configures a TUN, DNS, an exit, a public bootstrap service or a control API. Use a fresh private state directory per operator. Keep the same directory across a relay restart.

## Build and enroll

Use the same reviewed commit on all machines. These commands run from the repository root with a populated Cargo cache.

```sh
git rev-parse HEAD
cargo build --offline --locked --release --manifest-path net/Cargo.toml \
  -p keystone-node --bin keystone-node --example wan_peer
build=net/target/release
trial="$build/examples/wan_peer"
sha256sum "$build/keystone-node" "$trial"
umask 077
state=$(mktemp -d)
local_id=$("$build/keystone-node" keygen --state-dir "$state" |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["node_id"])')
printf '%s\n' "$local_id"
```

Verify all three full public IDs with the owners over a separate authenticated channel. Put them in shell variables `A`, `B` and `R` locally. Every command checks its own ID against the seed. Public IDs and addresses are visible to local process observers. Keep these values, the state directory, logs and captures private.

## Direct link, address families and unavailable contact

Set `b_addr` to B's assigned private address and reserved port. Set `b_closed` to the same address and the owner-reserved refused port. Use IPv4 `address:port` first, then repeat from fresh processes with IPv6 `[address]:port`. Only test allocated addresses. Start B first and wait for `ready`.

```sh
# B
"$trial" "$state" "$B" echo "$A" "$b_addr"

# A
"$trial" "$state" "$A" send "$B" "$b_addr" --try-first "$b_closed" --attempts 30
```

Check the refusal counter at the owner-managed firewall and A's `failed_dials`. Confirm the observed address family and remote source privately at B using `ss -Htn state established`. For a source NAT case compare with A's local socket and the owner's translation record. If IPv6 or NAT is absent, keep that case open. This procedure exercises outbound connections through NAT. It does not test hole punching, unsolicited inbound NAT traversal, QUIC or general Internet connectivity.

With B still running, repeat on A using R's ID as the deliberately incorrect pin at B's valid listener. Expect zero verified responses, no application bytes on A and a nonzero exit. Stop B with Ctrl-C.

```sh
"$trial" "$state" "$A" send "$R" "$b_addr" --attempts 4
```

## Only route through R

Keep the original B pin. Deny any direct A–B network path. Set `r_addr` and `r_closed` to R's approved listening and refused addresses. Both endpoints dial outward. For IPv4 NAT verify both connections privately at R before and after restart. Run each command in its owner's terminal, in order.

```sh
# R, only after confirming the isolation and cost conditions
"$trial" "$state" "$R" isolated-wired-relay "$A" "$B" "$r_addr" \
  --confirm-isolated-unmetered

# B
"$trial" "$state" "$B" echo "$A" "$r_addr" --via "$R"

# A
"$trial" "$state" "$A" send "$B" "$r_addr" --via "$R" \
  --try-first "$r_closed" --attempts 30
```

After a verified reply, stop R with Ctrl-C. Wait for a failed attempt on A, then restart **only R** with the identical command. Check that A resumes verified exchange with B without any change of pin, and the final two attempts succeed. Stop B and R with Ctrl-C for final counters. Record operator timing uncertainty. Use A's monotonic `completed_ms` for the interval from the last verified reply to the first after recovery. Repeat each supported family separately. Dispose of the trial identities according to the owners' retention policy.

## Reading a trial

Each attempt uses a fresh random 32-byte message. A verifies the exact prepared hop list on initial and recovery searches and checks the paired source, channel and bytes on every echo. Only R is configured as a contact in the relayed case. A pauses one second between attempts, with a six-second deadline per attempt. `ready` precedes asynchronous contact completion. An early `prepare` failure counts in the denominator. An unexpected `path` invalidates the trial. Report every failure and its phase, including those before the first echo. A successful process exit alone is insufficient.

Report the commit, binary hashes, address family, NAT observation, attempts, verified echoes, first echo time, interruption and recovery, and nearest-rank p50/p95 of successful `echo_us`. Echo time counts the application round trip after preparation. Report KNP overhead, own and transit RX/TX separately per role. A and B must have zero transit. R must show positive transit and zero own application bytes. R's monthly counters persist across restarts. Subtract the pre-trial baseline when reusing R and repeat any run straddling a ledger rollover. KNP counts exclude lower-layer headers and retransmissions. Publish only anonymized aggregates, including missing cases.

## Local rehearsal

Linux needs Python 3.12 or later, unprivileged user/network namespaces, iproute2, nftables, util-linux and sysctl. The fixture creates a new router namespace before changing links, forwarding or firewall rules. The three worker namespaces have no default route. A fresh temporary directory holds all state.

```sh
cargo test --offline --locked --manifest-path net/Cargo.toml -p keystone-node --example wan_peer
unshare -Urn python3 -B net/sim/wan_trial.py "$build"
unshare -Urn python3 -B net/sim/wan_trial.py "$build" --relay-ipv6-only
```

The fixture checks kernel TCP peers, IPv4 masquerading, untranslated IPv6, first-port TCP rejection, attempted contact on the live port, wrong-pin refusal, interruption, two final verified replies and role counters. The deliberately incorrect pin prints `Error: final echo missing` to stderr. The fixture itself must exit zero. Relay termination is abrupt in this rehearsal. Stop and relaunch times use one controller's monotonic clock, measured until it reads a verified sample. A relay crash can leave the persistent ledger behind in-memory totals.

### Local findings

The [release rehearsal](evidence/wan-stage-seven.jsonl) retains all unsuccessful indices and role totals. The build used [c11fea7891057939c886256df94aa5f2f3f726b6](https://github.com/pluseight8/keystone/commit/c11fea7891057939c886256df94aa5f2f3f726b6) plus the two trial files, Rust 1.99.1 and Python 3.14.10. The first record identifies the binaries. SHA-256 of the [example](../../net/crates/keystone-node/examples/wan_peer.rs) is `666e3c28ce7541687ff0c29dc47160951d7a7fd5d790cd942230a23fcaa08490`, and of the [original controller](https://github.com/pluseight8/keystone/blob/e86b4ead6ff3a5910d88e09d55e280f75b878706/net/sim/wan_trial.py) is `0ce8abe38ac181256c7e886416733d960a03a03bbbd4e39cc16c8035a8a3a65e`. Rebuilds and timings can vary.

| TLS/TCP case | Verified / attempts | First echo (ms) | p50 / p95 (µs) | A service RX + TX (bytes) |
|---|---:|---:|---:|---:|
| IPv4 with source NAT | 29 / 30 | 1,453 | 224 / 345 | 2,085 |
| Routed IPv6 | 29 / 30 | 1,454 | 293 / 1,844 | 2,091 |
| Wrong direct pin | 0 / 4 | — | — | 0 |
| IPv4 with source NAT and R restart | 27 / 30 | 1,905 | 488 / 812 | 4,898 |

All three positive cases missed the first preparation. The relay case also missed one send and one preparation around the interruption. A verified B again 3,891 ms after stopping R and 2,905 ms after relaunch. Both endpoints reported zero transit and every role reported zero service-budget denials. R reported 11,552 transit bytes received and 9,632 sent. The router blocked direct A–B traffic in both directions. This single run cannot rank transports or address families. Independent networks remain open.

An additional release control called `prepare_peer` before **every** relayed echo. Only 5 of 12 attempts succeeded. Attempts 8–11 failed in preparation and B counted 10 service-budget denials. A accounted for 13,897 service bytes. That control used the same roles and crash/relaunch sequence. The controller had not yet added explicit A–B firewall drops, though neither endpoint had a direct contact. To reproduce the extra workload in a disposable copy, replace `if !last` in the example with `if index < attempts`, rebuild, and use 12 attempts on A with fresh state. Report denials and failed indices even if A exits nonzero. The ordinary trial prepares on first contact and after failures, without increasing anyone's budget. Exact denial counts depend on timing.

### IPv6 relay restart

Rebuilding [e86b4ead6ff3a5910d88e09d55e280f75b878706](https://github.com/pluseight8/keystone/commit/e86b4ead6ff3a5910d88e09d55e280f75b878706) produced the same two Linux release binaries. The [extended controller](../../net/sim/wan_trial.py) checked R's two distinct untranslated IPv6 peers before and after interruption with direct A–B traffic blocked. Each invocation used a fresh topology and ledger. The [follow-up results](evidence/wan-ipv6-stage-seven.jsonl) include both controller hashes and a replay of all four original cases. Their verified counts were unchanged.

| IPv6 relay run | Verified / attempts | First echo (ms) | p50 / p95 (µs) | Stop / relaunch to verified (ms) | A service RX + TX (bytes) |
|---|---:|---:|---:|---:|---:|
| Immediate start | 25 / 30 | 3,963 | 588 / 2,002 | 3,881 / 2,907 | 4,702 |
| Immediate start, repeat | 25 / 30 | 3,909 | 614 / 938 | 3,901 / 2,906 | 4,904 |
| Five seconds idle before startup | 27 / 30 | 1,905 | 607 / 815 | 3,901 / 2,905 | 4,702 |

Both immediate starts missed three preparations before the first reply. The idle control missed one. To reproduce it in a disposable copy, insert `time.sleep(5)` immediately after `net = topology(stack)` at the same indentation and rerun the IPv6-only command. The delay precedes the first-echo timer. This observation suggests startup timing matters, but does not isolate a cause. Each restart cost one send and one preparation. Both endpoints retained their initial IDs and reported zero transit. No role reported a service-budget denial in these runs.
