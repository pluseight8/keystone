#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Compare the pilot and complete relay inflight matrices offline, one JSONL per build."""

import argparse
import json
from pathlib import Path
from statistics import median


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    rows = {}
    builds = set()
    formats = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        builds.add(row["binary_sha256"])
        formats.add("transit_inflight" in row)
        rate, seed = row["rate_per_transit_client"], row["seed"]
        a, b = row["transit"]
        cap = a["inflight_limit"]
        require(row.get("transit_inflight", cap) == cap, "inconsistent transit limit")
        require((row["mode"], row["hops"], row["profile"], row["seconds"], row["transit_schedule"],
                 row["transit_cap_Bps"], row["transit_effective_Bps"]) ==
                ("quic", 1, "burst", 16, "aligned", 10485760, 1572864), "unexpected fixture")
        for index, flow in enumerate((row["own"], a, b)):
            payload, offered, limit = (768, rate * 16, cap) if index else (96, 800, 96)
            require((flow["payload_bytes"], flow["offered"], flow["inflight_limit"]) ==
                    (payload, offered, limit), "wrong offer or inflight limit")
            verified, attempted = flow["verified"], flow["attempted"]
            require(0 < flow["peak_inflight"] <= min(limit, attempted)
                    and 0 <= flow["by_due_plus_150ms"] <= verified <= attempted <= offered
                    and verified + flow["request_failed"] + flow["timed_out"] == attempted
                    and attempted + flow["skipped_at_capacity"] + flow["skipped_after_end"] == offered
                    and min(flow[k] for k in ("request_failed", "timed_out", "skipped_at_capacity",
                                             "skipped_after_end")) >= 0
                    and 0 <= flow["returned_bytes_in_window"] <= payload * verified
                    and flow["returned_bytes_in_window"] % payload == 0, "inconsistent flow totals")
        x, y = (f["returned_bytes_in_window"] // 768 for f in (a, b))
        require(x + y > 0 and round((x + y)**2 / (2 * (x*x + y*y)), 5) == row["transit_fairness"],
                "inconsistent fairness")
        key = rate, seed, cap
        require(key not in rows, "duplicate trial")
        rows[key] = row
    require(len(builds) == len(formats) == 1, "expected one build and format per file")
    full = formats.pop()
    expected = {(rate, seed, limit) for rate in (120, 300) for seed in (311, 71, 137, 509)
                for limit in (32, 64, 96) if full or rate != 120 or limit != 64 or seed == 311}
    require(rows.keys() == expected, "missing or unexpected trials")
    print("#", path.name, builds.pop(), len(rows), "trials")
    return rows


def timely(row):
    return row["own"]["by_due_plus_150ms"]


def transit(row):
    return [f["returned_bytes_in_window"] // 768 for f in row["transit"]]


def win(test, base):
    return timely(test) > timely(base) and all(100*x >= 95*y for x, y in zip(transit(test), transit(base)))


def report(label, batches):
    for rate in (300, 120):
        for limit in (96, 64, 32):
            # Match every trial to the same seed and build, including the pilot-only cell.
            pairs = [(row, batch[r, seed, 96]) for batch in batches
                     for (r, seed, cap), row in batch.items() if (r, cap) == (rate, limit)]
            tests, controls = zip(*pairs)
            count = sum(sum(transit(row)) for row in tests)
            baseline = sum(sum(transit(row)) for row in controls)
            wins = sum(win(*pair) for pair in pairs) if limit != 96 else "-"
            print(label, rate, limit, len(tests), 800 * len(tests), sum(map(timely, tests)),
                  sum(map(timely, controls)), count, baseline, round(100 * count / baseline, 2),
                  min(row["transit_fairness"] for row in tests),
                  round(median(row["own"]["rtt_us"]["p95"] for row in tests) / 1000, 2), wins)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    batches = [read(path) for path in args.files]
    require(len({next(iter(batch.values()))["binary_sha256"] for batch in batches}) == len(batches),
            "repeated build in pooled results")
    print("series rate cap trials offers timely control transit control_transit transit_pct min_jain p95_ms wins")
    for path, batch in zip(args.files, batches):
        report(path.stem, [batch])
    if len(batches) > 1:
        report("pooled", batches)


if __name__ == "__main__":
    main()
