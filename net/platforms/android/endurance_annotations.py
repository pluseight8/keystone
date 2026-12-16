# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Publish or replay the validated four-hour Android counters in job annotations."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from emulator_endurance import read_report, require, summarize
from idle_counters import unique_fields

TITLE = "Android endurance samples"
BATCH = 16  # Eight notices in a separate workflow step, including the header.


def canonical(data):
    return json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":"))


def notices(report):
    summary = summarize(report)  # Exact allowlist, bounded integers and fixed strings.
    require(report["package"] == "org.keystone.net" and report["android_api"] == 35
            and report["duration_seconds"] == 14400 and report["interval_seconds"] == 120
            and report["webview"] == "passed" and summary["cpu_seconds"] > 0,
            "Expected the four-hour Android document trial")
    fingerprint = hashlib.sha256(canonical(report).encode("ascii")).hexdigest()
    rows = report["samples"]
    result = []
    for first in range(0, len(rows), BATCH):
        batch = dict(sha256=fingerprint, first=first, samples=rows[first:first + BATCH])
        if first == 0:
            batch["header"] = {k: v for k, v in report.items() if k != "samples"}
        text = canonical(batch)
        require(len(text) <= 4000 and "%" not in text and "\\" not in text, "Unexpected Android notice")
        result.append(text)
    return result


def replay(annotations):
    """Consume a single check run, ignoring unrelated notices and any ordering."""
    def messages(title):
        return [row["message"] for row in annotations
                if row.get("annotation_level") == "notice" and row.get("title") == title]

    samples = messages(TITLE)
    resources = messages("Android resources")
    require(len(samples) == 8 and len(resources) == 1, "Missing or duplicate Android notices")
    batches = [json.loads(message, object_pairs_hook=unique_fields) for message in samples]
    require(all(isinstance(b, dict) and type(b.get("first")) is int and isinstance(b.get("samples"), list)
                for b in batches), "Invalid Android batch")
    batches.sort(key=lambda b: b["first"])
    header = batches[0].get("header")
    require(isinstance(header, dict) and "samples" not in header, "Missing Android metadata")
    report = dict(header, samples=[row for batch in batches for row in batch["samples"]])
    # Regenerate every byte, including header, offsets and digest, from validated
    # measurements. A missing, repeated, changed or mixed block cannot pass.
    require(sorted(samples) == sorted(notices(report)), "Inconsistent Android batches")
    resource = json.loads(resources[0], object_pairs_hook=unique_fields)
    counts = dict(duration_seconds=report["duration_seconds"], probe_sha256=report["probe_sha256"],
                  **summarize(report))
    require(resource.get("exit_suites") == 123 and resource.get("apk_sha256") == report["apk_sha256"]
            and resource.get("binary_sha256") == report["worker_sha256"] and resource.get("endurance") == counts,
            "Android counters differ from resource summary")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Validated counters or one GitHub check's JSON annotations")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--emit", action="store_true")
    action.add_argument("--restore", type=Path, help="Write the checked counters to a new file")
    args = parser.parse_args()
    source = read_report(args.source)
    if args.emit:
        for message in notices(source):
            print(f"::notice title={TITLE}::{message}")
    else:
        report = replay(source)
        with args.restore.open("x") as output:
            json.dump(report, output, indent=2, allow_nan=False)
            output.write("\n")
        print(json.dumps(summarize(report), allow_nan=False))


if __name__ == "__main__":
    main()
