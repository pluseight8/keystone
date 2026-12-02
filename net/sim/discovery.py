#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Compare bounded route discovery on identical synthetic networks; no sockets or external hosts."""
import argparse
from collections import Counter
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
        self.cache = {}  # destination -> (time of last local proof, paths)


def simulate(kind, seed, reuse, n=96, ticks=96):
    rng = random.Random(seed)
    graph = topology(kind, n, rng)
    state = [Node() for _ in graph]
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
    stats = Counter()
    for tick in range(ticks):
        for i in range(n):
            if rng.random() < (0.20 if mobile[i] else 0.025):
                online[i] = not online[i]
        capacity = [max(1, rng.randrange(1, limit + 1)) for limit in service]
        # All randomness is consumed before running either search policy.
        congested = {edge for edge in edges if rng.random() < 0.045}
        invalid = {i for i in range(n) if rng.random() < 0.025}
        schedule = rng.sample(range(n), n // 2)
        def usable(a, b):
            separated = 36 <= tick % 72 < 45 and (a < n // 2) != (b < n // 2)
            return online[a] and online[b] and not separated and (min(a,b), max(a,b)) not in congested

        def prove(path):
            stats["challenge_hop_attempts"] += len(path) - 1
            return all(usable(a,b) for a,b in zip(path, path[1:])) and not any(unreliable[x] for x in path[1:-1])

        for origin in schedule:
            if not online[origin]:
                continue
            target = targets[origin][tick // 12 % 2]
            stats["searches"] += 1
            first = [x for x in graph[origin] if usable(origin,x) and x not in invalid]
            local = state[origin]
            age, cached = local.cache.get(target, (-100, []))
            # A tick represents two seconds. First-hop replacement invalidates the pair.
            if reuse and tick - age <= 5 and len(cached) == 2 and all(path[1] in first for path in cached):
                if all(prove(path) for path in cached):
                    local.cache[target] = tick, cached
                    stats.update(("success", "backup", "reuse"))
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
            for x in first[:4]:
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
            if len(pair) == 2:
                stats["backup"] += 1
            local.cache[target] = tick, pair
    stats["discovery_hops"] = stats["query_hops"] + stats["reply_hops"]
    return dict(sorted(stats.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", nargs="+", type=int, default=[17, 83, 419, 877])
    args = parser.parse_args()
    print(json.dumps([
        {"topology": kind, "seed": seed, "nodes": 96, "ticks": 96,
         "full": simulate(kind, seed, False), "reuse": simulate(kind, seed, True)}
        for kind in ("regional", "chordal") for seed in args.seeds
    ], indent=2))


if __name__ == "__main__":
    main()
