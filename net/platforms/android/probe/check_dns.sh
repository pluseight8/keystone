#!/usr/bin/env bash
set -euo pipefail
src=$(cd -- "$(dirname -- "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
javac --release 8 -d "$work" "$src"/{DnsProbe,DnsProbeCheck}.java
python3 -IB - "$src/../../linux" "$work" <<'PY'
from pathlib import Path
import struct
import sys

sys.path.insert(0, sys.argv[1])
from internet_fixture import dns_answer

work = Path(sys.argv[2])
for family, txid, qtype in (("v4", 7, 1), ("v6", 8, 28)):
    query = (struct.pack("!HHHHHH", txid, 0x100, 1, 0, 0, 0)
             + b"\x02" + family.encode("ascii") + b"\x03knp\x04test\x00"
             + struct.pack("!HH", qtype, 1))
    (work / (family + ".query")).write_bytes(query)
    (work / (family + ".answer")).write_bytes(dns_answer(query))
PY
java -classpath "$work" org.keystone.net.probe.DnsProbeCheck "$work"
