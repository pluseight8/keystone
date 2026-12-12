"""Portable direct-exit settings. No keys, commands or local paths."""

import argparse
import ipaddress
import re


class WrongDevice(ValueError):
    """The operator assigned this profile to another device."""


def numeric_address(text):
    """Unscoped numeric unicast address for an operator-supplied code."""
    address = ipaddress.ip_address(text)
    if ("%" in text or address.is_loopback or address.is_unspecified or address.is_link_local
            or address.is_multicast or (address.version == 6 and address.ipv4_mapped is not None)):
        raise ValueError("invalid address")
    return address


def parse(code, device_id):
    """Translate only network fields. A code is neither a command nor an approval."""
    code = code.strip()
    if not code.isascii() or len(code) > 320:
        raise ValueError()
    version, client, pin, host, port, v4, v6, dns = code.split("|")
    if (version != "KNP1" or client == pin or
            not all(re.fullmatch("[0-9a-f]{64}", value) for value in (client, pin))
            or not re.fullmatch("[1-9][0-9]{0,4}", port) or int(port) > 65535):
        raise ValueError()
    numeric_address(host)
    assigned = (numeric_address(v4), numeric_address(v6))
    if assigned[0].version != 4 or assigned[1].version != 6 or numeric_address(dns) in assigned:
        raise ValueError()
    if client != device_id:
        raise WrongDevice()
    return dict(pin=pin, host=host, port=port, v4=v4, v6=v6, dns=dns)


def encode(client, pin, host, port, v4, v6, dns):
    code = "|".join(("KNP1", client, pin, host, str(port), v4, v6, dns))
    parse(code, client)
    return code


def main():
    parser = argparse.ArgumentParser(description="Prepare one direct TLS exit code for an enrolled device.")
    parser.add_argument("--client", required=True, help="public NodeId of the admitted client")
    parser.add_argument("--exit", required=True, dest="pin", help="public NodeId of the selected exit")
    parser.add_argument("--host", required=True, help="numeric TLS address without brackets")
    parser.add_argument("--port", required=True, help="TLS port")
    parser.add_argument("--v4", required=True, help="assigned client IPv4")
    parser.add_argument("--v6", required=True, help="assigned client IPv6")
    parser.add_argument("--dns", required=True, help="numeric resolver address")
    try:
        print(encode(**vars(parser.parse_args())))
    except ValueError:
        parser.error("check both public IDs, TLS endpoint, assignments and resolver")


if __name__ == "__main__":
    main()
