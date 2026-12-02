# Discovery recall during churn

The oracle uses breadth-first search on the actual graph at the instant of each search. Its denominator includes online destinations with a physically available path of at most three edges through willing intermediate participants. The oracle can see the entire graph. The tested search has the same local view and capacity limits as the stage-five simulation. For this experiment about one thirteenth of nodes grant endpoint-only access. A pair of valid endpoint proofs remains necessary for a cached backup. The experimental scheduler rotates the initial four candidate slots and checks a directly visible destination first. The comparison uses the same exogenous events for both schemes. No discovery, relay or exit permissions change in the shipping worker.

| Nodes | Graph | Searches | Eligible | Current recall | Rotating recall | Discovery hop attempts |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 96 | regional | 10,849 | 3,486 | 48.16% | 48.14% | 49,853 → 49,740 |
| 96 | chordal | 10,458 | 3,183 | 39.30% | 40.31% | 59,724 → 59,778 |
| 384 | regional | 41,570 | 13,407 | 48.61% | 49.18% | 191,109 → 190,760 |
| 384 | chordal | 42,234 | 10,833 | 32.47% | 33.04% | 247,090 → 247,220 |

A failed search has one attributed reason, in order: destination offline, physical partition, policy partition, path exceeding the search radius, link congestion, unwilling forwarding after admission, missing relay metadata, exhausted relay search capacity, or residual bounded-search miss. These are nested counterfactual graph checks. A residual miss can include direct-neighbor search refusal or a candidate rejected after another lookup consumes capacity. Metadata unavailability models both expiry and rejection. Overlapping causes cannot be inferred from these counts. Invalidating every cached relay would hide the value of reusing a recently authenticated pair, so an actual successful challenge counts before failure attribution.

Four fixed seeds cover each topology and size. At 96 regional nodes the rotation slightly reduced recall. These results do not justify promoting the candidate into the live router. The existing real-process contact and failover fixtures cover separate questions about delivery and authorization.

```sh
python3 net/sim/discovery.py --oracle --nodes 96 384
python3 net/sim/discovery.py | diff -u docs/network-protocol/evidence/route-model-stage-five.json -
```

[Per-seed counts and cost](evidence/discovery-oracle-stage-six.json) · [Simulator](../../net/sim/discovery.py)
