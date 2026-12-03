#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Compare local discovery policies against the stage-six reachability oracle."""
import argparse
from collections import Counter
from dataclasses import dataclass, field
import json
from pathlib import Path

from discovery import Node, classify, distance, network

ROOT = Path(__file__).resolve().parents[2]
VECTORS = json.loads((ROOT / "net/conformance/v1.json").read_text())
ANNOUNCEMENT = len(bytes.fromhex(VECTORS["announcement_postcard_hex"]))
PROBE = len(bytes.fromhex(VECTORS["probe_data_record_hex"]))
INELIGIBLE = {"destination_offline", "no_physical_path", "policy_partition", "beyond_search_radius"}


@dataclass(frozen=True)
class Policy:
    name: str
    reuse_single: bool
    # Zero means the original four shallow requests plus two second-round requests.
    first: int = 0
    deep: int = 0


POLICIES = [
    Policy("baseline", False),
    Policy("single", True),
    Policy("one_round", False, 4, 2),
    Policy("one_round_single", True, 4, 2),
    Policy("more_depth", True, 4, 4),
    Policy("more_breadth", True, 6, 2),
]


@dataclass
class Trace:
    requested: set = field(default_factory=set)
    deep: set = field(default_factory=set)
    refused: set = field(default_factory=set)
    found: list = field(default_factory=list)


def path_bytes(paths):
    return sum(1 + 32 * len(path) for path in paths)


class Search:
    def __init__(self, policy, nodes):
        self.policy = policy
        self.local = [Node() for _ in range(nodes)]
        self.stats = Counter()
        self.capacity = []
        self.cache_bytes = 16 * nodes

    def prove(self, world, path):
        hops = len(path) - 1
        self.stats["proof_attempts"] += 1
        self.stats["challenge_hop_attempts"] += hops
        # Reserve both directions even if a failed request stops early.
        self.stats["proof_bytes"] += 2 * sum(97 + PROBE + 32 * i for i in range(hops))
        success = all(world.usable(a, b) for a, b in zip(path, path[1:])) and all(
            world.permitted(x) and not world.unreliable[x] for x in path[1:-1]
        )
        if not success:
            self.stats["failed_proofs"] += 1
        return success

    def lookup(self, world, target, path, deep, trace):
        last = path[-1]
        self.stats["query_hops"] += 1
        self.stats["discovery_bytes"] += 83 + 32 * (len(path) - 1)
        trace.requested.add(path)
        if self.capacity[last] == 0:
            self.stats["capacity_refusal"] += 1
            trace.refused.add(path)
            return
        self.capacity[last] -= 1
        if last == target:
            candidate = path
        elif target in world.graph[last] and world.usable(last, target):
            candidate = (*path, target)
        elif deep:
            trace.deep.add(last)
            onward = [p for p in world.graph[last]
                      if p not in path and p not in world.invalid
                      and world.usable(last, p) and world.permitted(p)]
            if onward:
                branch = self.local[last]
                hop = onward[branch.cursor % len(onward)]
                branch.cursor += 1
                self.lookup(world, target, (*path, hop), False, trace)
            return
        else:
            return
        reply_hops = len(path) - 1
        self.stats["reply_hops"] += reply_hops
        self.stats["signed_replies"] += 1
        self.stats["discovery_bytes"] += reply_hops * (83 + 32 * len(candidate) + ANNOUNCEMENT)
        if candidate not in trace.found:
            trace.found.append(candidate)

    def discover(self, world, tick, origin, target, trace):
        local = self.local[origin]
        first = [p for p in world.graph[origin] if world.usable(origin, p)
                 and p not in world.invalid and (p == target or world.permitted(p))]
        age, cached = local.cache.get(target, (-100, []))
        if cached and tick - age > 5:
            self.stats["aged_out_cache_entries"] += 1
        if tick - age <= 5:
            self.stats["young_cached_paths"] += len(cached)
            self.stats["cached_first_hop_unavailable"] += sum(p[1] not in first for p in cached)
            if self.policy.reuse_single:
                reusable = [p for p in cached if p[1] in first and self.prove(world, p)]
                if reusable:
                    self.stats["reuse"] += 1
                    return reusable
            elif len(cached) == 2 and all(p[1] in first for p in cached):
                if all(self.prove(world, p) for p in cached):
                    self.stats["reuse"] += 1
                    return cached
                self.stats["stale_pair"] += 1
        if not first:
            return []

        if self.policy.first:
            # A single request authorizes at most one continuation. Neither
            # node learns whether another branch has a route to the target.
            start = local.primary_cursor % len(first)
            local.primary_cursor += 1
            ordered = first[start:] + first[:start]
            if target in ordered:
                ordered.remove(target)
                ordered.insert(0, target)
            deep_left = self.policy.deep
            for peer in ordered[:self.policy.first]:
                deep = peer != target and deep_left > 0
                deep_left -= int(deep)
                self.lookup(world, target, (origin, peer), deep, trace)
        else:
            for peer in first[:4]:
                self.lookup(world, target, (origin, peer), False, trace)
            if len(trace.found) < 2:
                start = local.cursor % len(first)
                local.cursor += 2
                for peer in (first[start:] + first[:start])[:2]:
                    self.lookup(world, target, (origin, peer), True, trace)
        candidates = []
        for path in sorted(trace.found, key=len):
            if all(path[1] != previous[1] for previous in candidates):
                candidates.append(path)
            if len(candidates) == 2:
                break
        return [p for p in candidates if self.prove(world, p)]

    def remember(self, tick, origin, target, paths):
        local = self.local[origin]
        before = 41 + path_bytes(local.cache[target][1]) if target in local.cache else 0
        self.cache_bytes += 41 + path_bytes(paths) - before
        local.cache[target] = tick, paths
        resident = 16 + sum(41 + path_bytes(entry) for _, entry in local.cache.values())
        assert len(local.cache) <= 2 and resident <= 614
        self.stats["peak_cache_bytes_per_node"] = max(resident, self.stats["peak_cache_bytes_per_node"])
        self.stats["peak_cache_bytes_network"] = max(self.cache_bytes, self.stats["peak_cache_bytes_network"])


def fresh_paths(world, origin, target):
    """Observer only. Enumerate viable branches for counterfactual miss attribution."""
    def fresh(p):
        return world.permitted(p) and not world.unreliable[p] and p not in world.invalid

    for a in world.graph[origin]:
        if not world.usable(origin, a):
            continue
        if a == target:
            yield (origin, target)
            continue
        if not fresh(a):
            continue
        if target in world.graph[a] and world.usable(a, target):
            yield (origin, a, target)
        for b in world.graph[a]:
            if b not in (origin, target) and b in world.graph[target] and fresh(b):
                if world.usable(a, b) and world.usable(b, target):
                    yield (origin, a, b, target)


def bounded_reason(routes, trace, capacity, invalid):
    # Capacity is measured before this origin spends any search service.
    available = [p for p in routes if all(capacity[hop] > 0 for hop in p[1:-1])]
    if not available:
        return "relay_search_capacity"
    paths = [p for p in available if len(p) > 2 or (p[1] not in invalid and capacity[p[1]] > 0)]
    if not paths:
        return "direct_lookup_unavailable"
    if any(p in trace.found for p in paths):
        return "candidate_cutoff"
    if any(p[:2] in trace.refused or p[:3] in trace.refused for p in paths):
        return "capacity_spent_in_search"
    if any(p[1] in trace.deep for p in paths):
        return "continuation_skipped"
    if any(p[:2] in trace.requested for p in paths):
        return "shallow_only"
    return "first_hop_skipped"


def trial(kind, seed, nodes):
    searches = [Search(policy, nodes) for policy in POLICIES]
    for tick, world in enumerate(network(kind, seed, nodes, 96, audit=True)):
        for search in searches:
            search.capacity = world.capacity.copy()
        for origin, target in world.requests:
            # Exogenous conditions are identical. Each policy spends its own
            # initial budget on the same scheduled requests in the same order.
            reason = classify(world.graph, origin, target, world.online, world.physical,
                              world.permitted, world.usable, world.unreliable, world.invalid, world.capacity)
            eligible = reason not in INELIGIBLE
            deliverable = eligible and reason not in {"link_congestion", "uncooperative_relay"}
            shortest = distance(world.graph, origin, target, world.usable,
                                lambda p: world.permitted(p) and not world.unreliable[p], 3) if deliverable else None
            routes = list(fresh_paths(world, origin, target)) if reason == "bounded_search_miss" else []
            base_hops = None
            for search in searches:
                trace = Trace()
                stats = search.stats
                stats["searches"] += 1
                stats["oracle_eligible"] += int(eligible)
                stats["oracle_deliverable"] += int(deliverable)
                spent = stats["query_hops"]
                capacity = search.capacity.copy() if routes else None
                paths = search.discover(world, tick, origin, target, trace)
                assert stats["query_hops"] - spent <= 8
                search.remember(tick, origin, target, paths)
                scratch = path_bytes(trace.found)
                stats["peak_found_path_bytes"] = max(scratch, stats["peak_found_path_bytes"])
                hops = len(paths[0]) - 1 if paths else None
                if search is searches[0]:
                    base_hops = hops
                if hops is not None:
                    assert eligible and shortest is not None and shortest <= hops <= 3
                    stats["success"] += 1
                    stats["primary_without_fresh_relay_metadata"] += int(
                        any(p in world.invalid for p in paths[0][1:-1])
                    )
                    stats["shortest_primary"] += int(hops == shortest)
                    stats["extra_hops"] += hops - shortest
                    if len(paths) == 2:
                        assert paths[0][1] != paths[1][1]
                        stats["backup"] += 1
                        stats["disjoint_backup"] += int(set(paths[0][1:-1]).isdisjoint(paths[1][1:-1]))
                    if base_hops is None:
                        stats["gained"] += 1
                    elif base_hops != hops:
                        stats["both_shorter" if hops < base_hops else "both_longer"] += 1
                else:
                    if base_hops is not None:
                        stats["lost"] += 1
                    miss = reason
                    if reason == "bounded_search_miss":
                        assert routes
                        detail = bounded_reason(routes, trace, capacity, world.invalid)
                        if detail == "relay_search_capacity":
                            miss = detail
                        else:
                            stats["residual_" + detail] += 1
                    stats["miss_" + miss] += 1

    results = {}
    base = searches[0].stats
    for search in searches:
        stats = search.stats
        stats["discovery_hops"] = stats["query_hops"] + stats["reply_hops"]
        assert stats["success"] + sum(v for k, v in stats.items() if k.startswith("miss_")) == stats["searches"]
        assert sum(v for k, v in stats.items() if k.startswith("residual_")) == stats["miss_bounded_search_miss"]
        assert stats["success"] - base["success"] == stats["gained"] - stats["lost"]
        results[search.policy.name] = dict(sorted(stats.items()))
    return dict(topology=kind, seed=seed, nodes=nodes, ticks=96, policies=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nodes", type=int, nargs="+", default=[96, 384])
    parser.add_argument("--seeds", type=int, nargs="+", default=[17, 83, 419, 877, 2027, 10007])
    args = parser.parse_args()
    if any(n < 16 or n > 1024 or n % 8 for n in args.nodes):
        parser.error("--nodes must be multiples of eight in 16..1024")
    old = json.loads((ROOT / "docs/network-protocol/evidence/discovery-oracle-stage-six.json").read_text())
    baseline = {(r["topology"], r["seed"], r["nodes"]): r["current"] for r in old}
    for nodes in args.nodes:
        for kind in ("regional", "chordal"):
            for seed in args.seeds:
                row = trial(kind, seed, nodes)
                expected = baseline.get((kind, seed, nodes))
                if expected:
                    actual = row["policies"]["baseline"]
                    for key, value in expected.items():
                        assert actual.get(key) == value, (kind, nodes, seed, key, value, actual.get(key))
                print(json.dumps(row, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
