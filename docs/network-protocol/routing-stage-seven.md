# Discovery under competing requests

Sending one request per initial neighbor with bounded permission to continue, then rechecking even a single cached route, raised simulated recall from 43.10% to 52.68% and lowered the modeled control-byte budget by 24.17%. It also reduced the number of searches returning two internally disjoint paths from 5,579 to 3,863. The measured tradeoff concerns the synthetic workload. Deployment of any alternative remains open. [Per-case results](evidence/discovery-stage-seven.jsonl) · [Comparison](../../net/sim/discovery_study.py)

## Equal conditions and independent costs

The six policies share 157,235 requests across regional and chordal graphs of 96 and 384 nodes. Each case spans 96 two-second ticks. The four original seeds are 17, 83, 419 and 877. Two additional seeds are 2027 and 10007. For every original case the comparison checks every published baseline count against stage six. Graphs, two recurring destinations per origin, churn, partitions, congestion, willingness, missing metadata, request order and initial per-node search capacity are identical across policies. Each policy consumes its own service budget over that ordered schedule. Only the observer can see global reachability. [Stage-six oracle](routing-stage-six.md) · [Shared network generator](../../net/sim/discovery.py)

The policy-aware oracle counts 45,140 searches with a physically available path of at most three edges through permitted relays. Of those, 38,940 have a path on uncongested links through cooperative relays. Recall uses the original 45,140 denominator. Path quality compares the delivered primary against the fewest edges available under the latter, stricter conditions at the time of that request. A disjoint backup shares no intermediate node with the primary. It may still share failure domains.

| Policy | Eligible reached | Recall | Shortest among reached | Disjoint backups | Modeled bytes per success | Peak packed cache per node |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 19,456 | 43.10% | 95.76% | 5,579 | 6,247 | 582 B |
| Single-path reuse | 22,253 | 49.30% | 93.78% | 3,603 | 5,091 | 582 B |
| One round, 4 initial / 2 deep | 20,854 | 46.20% | 96.25% | 5,933 | 4,712 | 582 B |
| One round and single-path reuse, 4 / 2 | 23,778 | 52.68% | 94.58% | 3,863 | 3,876 | 614 B |
| Same, 4 / 4 | 24,681 | 54.68% | 94.25% | 3,822 | 4,228 | 550 B |
| Same, 6 / 2 | 23,906 | 52.96% | 94.69% | 4,011 | 3,946 | 582 B |

The baseline first queries up to four neighbors. A second round may query two neighbors again and allow each to follow one onward branch. Baseline cache reuse requires two recent, separately proven first hops. Single-path reuse independently checks the surviving cached paths and returns without seeking further backups if at least one works. One-round policies rotate the local starting point, prioritize a directly visible destination and assign continuation permission in the initial requests. All policies challenge at most two fresh candidates, enforce the same radius and spend at most eight query hops per search. Rechecking a stale cache can entail additional proofs.

## Why paths go missing

Offline destinations (65,228), disconnected graphs (21,343), policy partitions (3,192) and permitted paths outside the three-edge radius (22,332) account for 112,095 requests outside the oracle denominator. The remaining reasons below attribute each unsuccessful eligible request once, in order. A later category applies only if a path survives every preceding test.

| Miss within the eligible set | Baseline | One round and single-path reuse, 4 / 2 |
|---|---:|---:|
| Congestion blocks all eligible paths | 3,276 | 3,276 |
| Every remaining path crosses an uncooperative relay | 2,924 | 2,924 |
| Every remaining fresh path lacks relay metadata | 1,099 | 1,035 |
| Earlier requests exhausted required relay service | 9,704 | 6,116 |
| A potential fresh path remains but bounded search fails | 8,681 | 8,011 |

For the 8,681 baseline residual misses, the observer enumerates viable paths at request start. Direct lookup alone was unavailable in 694 cases. Candidate selection dropped a viable reply in two cases. The same search spent a required service slot before a later lookup in 1,137 cases. A served deep branch chose no useful continuation in 3,514 cases. An initial branch needed more depth in 2,567 cases, and the initial requests skipped every viable first hop in 767. These are ordered counterfactual filters. Multiple constraints can apply to one search.

Reuse avoided new discovery 3,320 times in the baseline and 13,615 times under 4 / 2 with single-path reuse. The latter saw 4,281 previously populated entries outside the five-tick proof window and 3,463 unavailable first hops among 21,820 young cached paths. As in stage six, the model can reprove an interior hop whose fresh metadata is unavailable during that tick. This affected 75 successful primaries under 4 / 2 with single-path reuse, against zero for the baseline. Real packets require current signed permissions at each hop. The simulation has static consent and models temporary metadata unavailability without implementing certificate expiry or revocation.

## Individual regressions and overhead

Across matching requests, 4 / 2 with single-path reuse found 5,592 routes missed by the baseline and lost 1,270 baseline successes. Where both succeeded it chose fewer hops 367 times and more hops 664 times. Plain one-round 4 / 2 dropped from 418 to 414 successes on the 96-node regional graph at seed 17. For the two additional seeds together, recall was 45.61% for baseline, 48.70% for plain one-round 4 / 2 and 55.18% for 4 / 2 with single-path reuse. The 4 / 4 variant reached 47.15% on large chordal graphs against 43.56% for 6 / 2. On small regional graphs 6 / 2 reached 58.94% against 58.11% for 4 / 4.

| Policy | Model discovery B | Model proof B | Signed replies | Proofs attempted / failed | Peak network cache B | Peak returned candidate list B |
|---|---:|---:|---:|---:|---:|---:|
| Baseline | 106,444,523 | 15,097,844 | 28,900 | 28,372 / 1,846 | 54,512 | 388 |
| Single-path reuse | 96,747,130 | 16,531,878 | 17,044 | 29,875 / 3,149 | 53,518 | 388 |
| One round, 4 / 2 | 81,420,597 | 16,841,490 | 24,030 | 30,744 / 2,081 | 55,931 | 452 |
| One round and single-path reuse, 4 / 2 | 73,579,824 | 18,589,014 | 14,875 | 32,426 / 3,612 | 55,269 | 420 |
| Same, 4 / 4 | 84,361,579 | 19,985,744 | 15,698 | 33,728 / 3,921 | 55,292 | 484 |
| Same, 6 / 2 | 75,702,041 | 18,631,576 | 15,050 | 32,669 / 3,629 | 54,859 | 614 |

The overhead estimate charges each request hop 83 bytes plus 32 per visited identifier. Each reply hop costs 83 bytes plus 32 per path identifier and one 172-byte representative signed announcement. A challenge reserves both directions on all hops even on failure, using 97 bytes of framing, 32 per remaining hop and a representative 26-byte record. Signed replies and proof attempts indicate potential verification work. Actual processing time, gossip, session establishment, transport headers, retransmission, varying record lengths and carrier traffic need separate measurements. [Frame structures](../../net/crates/keystone-proto/src/wire.rs) · [Representative encodings](../../net/conformance/v1.json)

Packed memory includes two eight-byte cursors per origin and, per remembered destination, 32 bytes for the pin, eight for the last proof time and one for the path count. Each path takes one length byte and 32 bytes per node, including endpoints. With two destinations and two paths each, the modeled limit is 614 bytes per origin. The network column measures maximum simultaneous occupancy. The candidate list is transient storage for one search. These values exclude allocator overhead, transport queues, signed metadata, lookup transactions and simulator instrumentation. Two recurring destinations favor reuse. Wall-clock delay, unrestricted destination churn, traffic-dependent congestion and WAN failure domains are outside this experiment.

## Reproduce

```sh
python3 net/sim/discovery.py | diff -u docs/network-protocol/evidence/route-model-stage-five.json -
python3 net/sim/discovery.py --oracle --nodes 96 384 | diff -u docs/network-protocol/evidence/discovery-oracle-stage-six.json -
python3 net/sim/discovery_study.py | diff -u docs/network-protocol/evidence/discovery-stage-seven.jsonl -
python3 net/sim/discovery_study.py --nodes 96 --seeds 17
```
