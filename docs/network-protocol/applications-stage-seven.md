# Through the application tunnel

Three overload repeats on the new Linux worker gave game p99 of **3.89–5.71 s** without pacing. With FQ-CoDel and a manual 2,600 kbit/s inner limit at both endpoints, all game and voice echoes returned, game p99 was **223–274 ms**, and the 2 MiB HTTPS download verified in every run. Only 4,690–4,720 of the 15,840 video offers returned. Keeping video at its original rate would still make a call unusable. [Full counters and percentiles](evidence/interactive-stage-seven.json)

## Selecting a limit

GTK offers an optional upload limit for the launched application. Set it below the measured sustainable upload capacity to leave room for encryption, headers and control. The private Linux gateway operator can separately pace traffic to the participant. Both launchers accept `--inner-kbit` with 0 to disable or a rate from 128 through 50000. The limit applies for one launch. An unavailable qdisc stops setup. An inaccurate limit can hurt performance. It is disabled by default. The existing KNP low latency profile also changes the path probe interval where policy permits.

Linux applies a token bucket with a 6 KiB burst and a 256-flow FQ-CoDel child with a shared 96-packet limit and 1,280-byte quantum to the dedicated tunnel device. It uses flow headers before sealing. No payload inspection or sender-supplied priority is needed. Congestion can mark or discard ordinary IP packets there, including TCP segments that the OS may retransmit. This queue is upstream of admission to a reliable KNP transport. It does not authorize discarding or replaying reliable KNP records. The token bucket's initial 80 ms latency parameter is not a hard deadline once the child queue replaces its FIFO. This static budget cannot track a fluctuating radio or ensure fairness across identities.

## Workload and denominator

A private application namespace routes both families through an authenticated KNP exit via one of two eligible relays. Client to relay is over loopback. Relay to exit is TLS/TCP across a shaped veth. A second link reaches an isolated service through the exit firewall. Positive unshaped dual-stack DNS, UDP and certificate tests precede shaping. The observer checks that no service packets are directly visible on the outer link and that capture did not drop observations.

For 24 s the application attempts 60 × 64 B/s game echoes, 50 × 160 B/s IPv6 voice echoes, 860-byte video echoes at the indicated rate, repeated 4 KiB TCP exchanges on one socket up to 10 Hz and a simultaneous HTTPS download limited to 115 KiB/s. Payloads are synthetic. The nonblocking UDP send loops continue through stalls. Echoes are checked by sequence and entire payload. A TCP timeout ends that flow. HTTPS times out at 35 s and earns no verified bytes until the file hash matches.

| Case | Video offers/s | Peak reply payload Mbit/s before headers | Capacity per direction | One-way delay ± jitter | Configured random loss |
|---|---:|---:|---:|---:|---:|
| Light | 55 | 1.74 | 4 Mbit/s | 15 ± 1 ms | 0 |
| Near | 310 | 3.50 | 4 Mbit/s | 15 ± 1 ms | 0 |
| Heavy | 660 | 5.91 | 4 Mbit/s | 15 ± 1 ms | 0 |
| Mobile model | 130 | 2.26 | 2 Mbit/s | 45 ± 5 ms | 0.3% |

The mobile budget uses 1,300 kbit/s. The link queue holds up to 80 packets per direction. Fixed seeds 311 and 312 cannot ensure identical packet timing or loss positions across implementations. Application send errors, missed scheduling opportunities, missing echoes at a common 3 s drain cutoff, replies by 150 ms, adjacent RTT differences, in-window bytes, sender lag, process CPU and end RSS appear separately. The reported Jain index compares the three fractions of offered UDP packets answered by 150 ms. Equally poor fractions can give a high index. Packet RTT percentiles include only replies received by the cutoff. Overhead is the node ledger delta. It excludes outer IP/TLS framing and can differ from billed bytes. Process allocations are measured separately during [mixed-version forwarding](evidence/clients-stage-seven.json).

## Comparison

Each game flow offers 1,440 packets and each voice flow 1,200. Video offers total 1,320, 7,440, 15,840 or 3,120. Counts show verified replies. The denominator includes offers the local socket could not send. The first set was collected during harness development. Two further paired overload runs use the [committed harness](https://github.com/pluseight8/keystone/tree/c11fea7891057939c886256df94aa5f2f3f726b6). Both worker hashes are in the evidence.

Native IP moves the same shaper to the service link and omits the tunnel. The Linux WireGuard baseline uses the same underlay, MTU, assigned addresses, NAT boundary and service. It has one direct kernel tunnel. KNP has an extra authenticated relay hop and one shared TLS stream. The comparison evaluates these concrete paths. Under two-sided pacing the direct kernel tunnel had a shorter game tail (56 ms) with similar video delivery. KNP 6 and 7 below identify engineering stages of the same wire protocol.

| Case | Path | Game p99 ms | Game | Voice | Video | TCP echoes | HTTPS s |
|---|---|---:|---:|---:|---:|---:|---:|
| light | Native Linux | 124 | 1440 | 1200 | 1320 | 239 | 17.9 |
| light | WireGuard | 122 | 1440 | 1200 | 1320 | 238 | 17.9 |
| light | KNP 6 | 194 | 1440 | 1200 | 1320 | 230 | 18.0 |
| light | KNP 7 | 190 | 1440 | 1200 | 1320 | 228 | 18.0 |
| light | KNP 7 both | 144 | 1440 | 1200 | 1320 | 238 | 18.0 |
| near | Native Linux | 176 | 1376 | 1153 | 7359 | 198 | 17.9 |
| near | WireGuard | 166 | 1420 | 1184 | 7412 | 108 | 18.0 |
| near | KNP 6 | 797 | 1440 | 1200 | 7440 | 61 | 26.4 |
| near | KNP 7 | 735 | 1433 | 1193 | 7399 | 68 | 27.4 |
| near | KNP 7 client only | 807 | 1432 | 1196 | 7410 | 61 | 26.4 |
| near | KNP 7 both | 197 | 1440 | 1200 | 4717 | 228 | 18.3 |
| heavy | Native Linux | 277 | 495 | 535 | 12965 | 14 | timeout |
| heavy | WireGuard | 297 | 360 | 430 | 12082 | 3 | timeout |
| heavy | KNP 6 | 2668 | 208 | 173 | 2278 | 6 | timeout |
| heavy | KNP 7 | 4294 | 560 | 465 | 6243 | 6 | timeout |
| heavy | WireGuard paced | 56 | 1440 | 1200 | 4756 | 240 | 18.2 |
| heavy | KNP 6 paced | 254 | 1440 | 1200 | 4734 | 214 | 18.5 |
| heavy | KNP 7 client only | 737 | 1412 | 1176 | 7977 | 49 | 29.5 |
| heavy | KNP 7 both | 266 | 1440 | 1200 | 4703 | 220 | 18.3 |
| mobile | Native Linux | 344 | 1280 | 1084 | 2982 | 51 | 19.1 |
| mobile | WireGuard | 327 | 1382 | 1166 | 3065 | 34 | 24.3 |
| mobile | KNP 6 | 1279 | 1348 | 1124 | 2916 | 28 | 34.1 |
| mobile | KNP 7 | 1125 | 1348 | 1128 | 2926 | 33 | timeout |
| mobile | KNP 7 both | 502 | 1440 | 1200 | 1922 | 106 | 31.3 |

The unpaced new tunnel recovered more heavy-load game packets than the old one, with a longer tail among survivors. Client-only pacing helped under overload but gave slightly worse tails near capacity. The same two-sided pacing also helped the old worker. This isolates the benefit of scheduling before encapsulation from the transport changes. Results are conditional on this link and flow mix.

## Reproduce

Use a Linux test environment supporting user namespaces, TUN, nftables, netem with seeds, TBF and FQ-CoDel. Set worker variables to the verified binaries. Run without elevated host privileges. No default route on the owner's machine is changed.

```sh
python3 net/platforms/linux/test_interactive_lab.py
for case in light near heavy mobile; do
  python3 net/platforms/linux/full_ip_lab.py --binary "$OLD" --performance "$case" --native-reference
  python3 net/platforms/linux/full_ip_lab.py --binary "$NEW" --performance "$case"
  python3 net/platforms/linux/full_ip_lab.py --binary "$NEW" --performance "$case" --underlay-budget both
done
python3 net/platforms/linux/full_ip_lab.py --binary "$NEW" --performance heavy --underlay-budget client
python3 net/platforms/linux/client_gui_lab.py --binary "$NEW" --paced
```

For the optional kernel comparison, install trusted WireGuard tools in the lab environment and enable kernel WireGuard support. The script uses ephemeral key pipes and sets routes only to the private fixture inside new namespaces. It ships no third-party code.

```sh
for case in light near heavy mobile; do
  python3 net/platforms/linux/wireguard_comparison.py "$case"
done
python3 net/platforms/linux/wireguard_comparison.py heavy --paced
```
