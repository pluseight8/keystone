#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Compare bounded route discovery on identical synthetic networks; no sockets or external hosts."""
import argparse
from collections import Counter, deque
from dataclasses import dataclass
from typing import Callable
import json
import random


def topology(kind, n, rng):
    graph = [set() for _ in range(n)]
    def edge(a, b):
        if a != b:
            graph[a].add(b)
            graph[b].add(a)

    for i in range(n):
        edge(i, (i + 1) % n)
        if kind == "regional":
            hub = i // 8 * 8
            edge(i, hub)
            edge(hub, (hub + 8) % n)
            edge(i, hub + rng.randrange(8))
        else:
            edge(i, (i + 2) % n)
            edge(i, rng.randrange(n))
    return [sorted(row) for row in graph]


class Node:
    def __init__(self):
        self.cursor = 0
        self.primary_cursor = 0
        self.cache = {}  # destination -> (time of last local proof, paths)


def distance(graph, origin, target, link, relay, limit=None):
    """Minimum edges; endpoint consent and relay permission are separate."""
    queue = deque([(origin, 0)])
    seen = {origin}
    while queue:
        node, depth = queue.popleft()
        if limit is not None and depth >= limit:
            continue
        for peer in graph[node]:
            if peer in seen or not link(node, peer):
                continue
            if peer == target:
                return depth + 1
            if relay(peer):
                seen.add(peer)
                queue.append((peer, depth + 1))
    return None


def classify(graph, origin, target, online, physical, permitted, usable, unreliable, invalid, capacity):
    if not online[target]:
        return "destination_offline"
    hops = distance(graph, origin, target, physical, lambda _: True)
    if hops is None:
        return "no_physical_path"
    allowed = distance(graph, origin, target, physical, permitted)
    if allowed is None:
        return "policy_partition"
    if allowed > 3:
        return "beyond_search_radius"
    if distance(graph, origin, target, usable, permitted, 3) is None:
        return "link_congestion"
    cooperative = lambda peer: permitted(peer) and not unreliable[peer]
    if distance(graph, origin, target, usable, cooperative, 3) is None:
        return "uncooperative_relay"
    # If metadata or search service is unavailable on *every* valid route,
    # fresh discovery can be impossible even though data would be deliverable.
    fresh = lambda peer: cooperative(peer) and peer not in invalid
    if distance(graph, origin, target, usable, fresh, 3) is None:
        return "relay_metadata_unavailable"
    if distance(graph, origin, target, usable, lambda peer: fresh(peer) and capacity[peer] > 0, 3) is None:
        return "relay_search_capacity"
    return "bounded_search_miss"


@dataclass
class NetworkTick:
    graph: list
    online: list
    unreliable: list
    capacity: list
    invalid: set
    permitted: Callable
    physical: Callable
    usable: Callable
    requests: list


def network(kind, seed, n, ticks, audit):
    """Yield the same exogenous events for each policy. Consume a tick before advancing."""
    rng = random.Random(seed)
    graph = topology(kind, n, rng)
    online = [True] * n
    mobile = [rng.random() < 0.30 for _ in graph]
    unreliable = [rng.random() < 0.06 for _ in graph]
    service = [rng.choice([4, 8, 24]) for _ in graph]
    edges = [(i, j) for i in range(n) for j in graph[i] if j > i]
    # Repeated device pairs can be up to three edges apart in the initial graph.
    targets = []
    for i in range(n):
        local = {i}
        for _ in range(3):
            local |= {hop for peer in local for hop in graph[peer]}
        targets.append(rng.sample(sorted(local - {i}), 2))
    # Opt-in and stable across schemes. A denied relay can still be a destination.
    def permitted(node):
        return not audit or (node * 31 + seed) % 13 != 0

    for tick in range(ticks):
        for i in range(n):
            if rng.random() < (0.20 if mobile[i] else 0.025):
                online[i] = not online[i]
        capacity = [max(1, rng.randrange(1, limit + 1)) for limit in service]
        # All randomness is consumed before running either search policy.
        congested = {edge for edge in edges if rng.random() < 0.045}
        invalid = {i for i in range(n) if rng.random() < 0.025}
        schedule = rng.sample(range(n), n // 2)
        def physical(a, b):
            separated = 36 <= tick % 72 < 45 and (a < n // 2) != (b < n // 2)
            return online[a] and online[b] and not separated

        def usable(a, b):
            return physical(a, b) and (min(a,b), max(a,b)) not in congested

        requests = [(i, targets[i][tick // 12 % 2]) for i in schedule if online[i]]
        yield NetworkTick(graph, online, unreliable, capacity, invalid, permitted, physical, usable, requests)


def simulate(kind, seed, reuse, n=96, ticks=96, *, audit=False, rotate=False):
    stats = Counter()
    state = [Node() for _ in range(n)]
    for tick, world in enumerate(network(kind, seed, n, ticks, audit)):
        graph, online, unreliable = world.graph, world.online, world.unreliable
        capacity, invalid = world.capacity.copy(), world.invalid
        permitted, physical, usable = world.permitted, world.physical, world.usable

        def prove(path):
            stats["challenge_hop_attempts"] += len(path) - 1
            return all(usable(a,b) for a,b in zip(path, path[1:])) and not any(unreliable[x] for x in path[1:-1])

        for origin, target in world.requests:
            stats["searches"] += 1
            first = [x for x in graph[origin] if usable(origin,x) and x not in invalid]
            if audit:
                eligible = online[target] and distance(graph, origin, target, physical, permitted, 3) is not None
                if eligible:
                    stats["oracle_eligible"] += 1
                available_at_start = capacity.copy()
                first = [x for x in first if x == target or permitted(x)]
            local = state[origin]
            age, cached = local.cache.get(target, (-100, []))
            # A tick represents two seconds. First-hop replacement invalidates the pair.
            if reuse and tick - age <= 5 and len(cached) == 2 and all(path[1] in first for path in cached):
                if all(prove(path) for path in cached):
                    local.cache[target] = tick, cached
                    stats.update(("success", "backup", "reuse"))
                    if audit:
                        assert eligible
                    continue
                stats["stale_pair"] += 1
            found = []
            def lookup(path, deep):
                last = path[-1]
                if capacity[last] < 1:
                    stats["capacity_refusal"] += 1
                    return
                capacity[last] -= 1
                if last == target:
                    candidate = path
                elif target in graph[last] and usable(last, target):
                    candidate = path + [target]
                elif deep and len(path) < 3:
                    onward = [p for p in graph[last] if p not in path and p not in invalid and usable(last,p)]
                    if audit:
                        onward = [p for p in onward if p == target or permitted(p)]
                    if onward:
                        hop = onward[state[last].cursor % len(onward)]
                        state[last].cursor += 1
                        stats["query_hops"] += 1
                        lookup(path + [hop], False)
                    return
                else:
                    return
                # A permitted but uncooperative relay may return stale metadata.
                # False paths still need an end-to-end proof at the origin.
                stats["reply_hops"] += len(path) - 1
                if candidate not in found:
                    found.append(candidate)
            primary = first
            if rotate and first:
                start = local.primary_cursor % len(first)
                local.primary_cursor += min(4, len(first))
                primary = first[start:] + first[:start]
                if target in primary:
                    primary = [target] + [peer for peer in primary if peer != target]
            for x in primary[:4]:
                stats["query_hops"] += 1
                lookup([origin, x], False)
            if len(found) < 2 and first:
                start = local.cursor % len(first)
                local.cursor += 2
                for x in (first[start:] + first[:start])[:2]:
                    stats["query_hops"] += 1
                    lookup([origin, x], True)
            candidates = []
            for path in sorted(found, key=len):
                if not any(path[1] == prior[1] for prior in candidates):
                    candidates.append(path)
                if len(candidates) == 2:
                    break
            pair = [path for path in candidates if prove(path)]
            if pair:
                stats["success"] += 1
            if audit:
                if pair:
                    assert all(len(path) <= 4 and all(permitted(p) for p in path[1:-1]) for path in pair)
                    assert eligible
                else:
                    reason = classify(graph, origin, target, online, physical, permitted, usable,
                                      unreliable, invalid, available_at_start)
                    stats["miss_" + reason] += 1
                    assert eligible == (reason not in ("destination_offline", "no_physical_path", "policy_partition", "beyond_search_radius"))
            if len(pair) == 2:
                stats["backup"] += 1
            local.cache[target] = tick, pair
    stats["discovery_hops"] = stats["query_hops"] + stats["reply_hops"]
    return dict(sorted(stats.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", nargs="+", type=int, default=[17, 83, 419, 877])
    parser.add_argument("--oracle", action="store_true", help="measure recall against a policy-aware three-edge graph oracle")
    parser.add_argument("--nodes", nargs="+", type=int, default=[96, 384])
    args = parser.parse_args()
    if args.oracle:
        rows = []
        for n in args.nodes:
            if n < 16 or n > 1024 or n % 8:
                parser.error("--nodes must be multiples of eight in 16..1024")
            for kind in ("regional", "chordal"):
                for seed in args.seeds:
                    row = dict(topology=kind, nodes=n, seed=seed, ticks=96)
                    for name, rotate in (("current", False), ("rotating", True)):
                        sample = simulate(kind, seed, True, n, audit=True, rotate=rotate)
                        missed = sum(v for k, v in sample.items() if k.startswith("miss_"))
                        assert sample["success"] + missed == sample["searches"]
                        row[name] = sample
                    assert row["current"]["oracle_eligible"] == row["rotating"]["oracle_eligible"]
                    rows.append(row)
        print(json.dumps(rows, indent=2))
        return
    print(json.dumps([
        {"topology": kind, "seed": seed, "nodes": 96, "ticks": 96,
         "full": simulate(kind, seed, False), "reuse": simulate(kind, seed, True)}
        for kind in ("regional", "chordal") for seed in args.seeds
    ], indent=2))


if __name__ == "__main__":
    main()
