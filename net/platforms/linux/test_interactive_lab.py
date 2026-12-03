"""Verify queue installation and lifetime only inside fresh network namespaces."""
import ipaddress
import json
import os
import subprocess
import sys

from interactive_lab import distribution
from ip_client import configure_client
from ip_gateway import inner_rate


def main():
    if "--private" not in sys.argv:
        os.execvp("unshare", ["unshare", "-Urn", sys.executable, __file__, "--private"])
    assert distribution([])["99"] is None
    assert distribution(range(1, 101))["99"] == 99
    for bad in ("abc", "-1", "127", "50001"):
        try:
            inner_rate(bad)
        except ValueError:
            continue
        raise AssertionError("accepted invalid inner rate")
    for rate in (0, 128, 2600, 50000):
        os.unshare(os.CLONE_NEWNET)
        pair = [ipaddress.ip_address(value) for value in ("10.77.0.2", "fd42:77::2")]
        fd = configure_client(pair, rate)
        try:
            queues = json.loads(subprocess.check_output(["tc", "-j", "qdisc", "show", "dev", "ks0"]))
            kinds = {q["kind"] for q in queues}
            assert ("tbf" in kinds) == bool(rate)
            if rate:
                assert "fq_codel" in kinds
        finally:
            os.close(fd)
        assert "ks0" not in {i["ifname"] for i in json.loads(subprocess.check_output(["ip", "-j", "link"]))}
    print("Optional pacing attached to the private TUN and disappeared on close")


if __name__ == "__main__":
    main()
