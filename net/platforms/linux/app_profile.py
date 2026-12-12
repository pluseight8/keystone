"""Private local profiles for the Linux namespace launcher."""
import ipaddress
import json
import os
import re
import stat
import tempfile
from pathlib import Path

LIMIT = 32768
PIN = re.compile(r"[0-9a-fA-F]{64}")
FIELDS = {"schema", "state_dir", "exit_id", "assigned", "dns", "contact", "invite",
          "discovery_pin", "introduction"}


def json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate profile field")
        result[key] = value
    return result


def validate(profile):
    if (not isinstance(profile, dict) or set(profile) != FIELDS or
            type(profile["schema"]) is not int or profile["schema"] != 1):
        raise ValueError("unrecognized scope profile")
    if not isinstance(profile["state_dir"], str) or not Path(profile["state_dir"]).is_absolute() or any(
        ord(c) < 32 for c in profile["state_dir"]
    ):
        raise ValueError("state_dir must be an absolute path")
    if not isinstance(profile["exit_id"], str) or not PIN.fullmatch(profile["exit_id"]):
        raise ValueError("a full independently confirmed exit pin is required")
    for field, limit in (("assigned", 2), ("dns", 3), ("contact", 8), ("invite", 8),
                         ("discovery_pin", 32), ("introduction", 16)):
        items = profile[field]
        if (not isinstance(items, list) or len(items) > limit or
                not all(isinstance(s, str) and s and not s.startswith("-") and
                        not any(ord(c) < 32 for c in s) for s in items)):
            raise ValueError(f"invalid {field} list")
    if not profile["contact"] and not profile["invite"]:
        raise ValueError("supply at least one pinned contact or signed invitation")
    if len(profile["contact"]) + len(profile["invite"]) > 8:
        raise ValueError("the worker supports at most eight pinned bootstrap contacts")
    if len(set(pin.lower() for pin in profile["discovery_pin"])) != len(profile["discovery_pin"]):
        raise ValueError("discovery pins must be distinct")
    if any(not PIN.fullmatch(pin) for pin in profile["discovery_pin"]):
        raise ValueError("invalid discovery pin")
    for field in ("contact", "invite"):
        for entry in profile[field]:
            pin, separator, value = entry.partition("@")
            if not PIN.fullmatch(pin) or not separator or not value:
                raise ValueError(f"invalid pinned {field}")
            if field == "invite" and not Path(value).is_absolute():
                raise ValueError("invitation path must be absolute")
    try:
        assigned = [ipaddress.ip_address(s) for s in profile["assigned"]]
        dns = [ipaddress.ip_address(s) for s in profile["dns"]]
    except ValueError:
        raise ValueError("invalid assigned or DNS address") from None
    if len(assigned) != 2 or {a.version for a in assigned} != {4, 6} or not dns or any(
        ip.is_unspecified or ip.is_loopback or ip.is_multicast for ip in (*assigned, *dns)
    ):
        raise ValueError("supply one IPv4 and one IPv6 assignment and one to three resolvers")
    return profile


def collect(args):
    invites = []
    for value in args.invite:
        pin, sep, path = value.partition("@")
        if not sep or not path:
            raise ValueError("supply an independently pinned invitation path")
        invites.append(f"{pin}@{Path(path).absolute()}")
    return validate({"schema": 1, "state_dir": str(args.state_dir.absolute()),
                     "exit_id": args.exit_id, "assigned": list(map(str, args.assigned)),
                     "dns": list(map(str, args.dns)), "contact": args.contact, "invite": invites,
                     "discovery_pin": args.discovery_pin, "introduction": args.introduction})


def save(path, profile):
    data = (json.dumps(profile, indent=2) + "\n").encode()
    if len(data) > LIMIT:
        raise ValueError("profile exceeds 32 KiB")
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        # Publish a complete mode-0600 file only if the name is still unused.
        os.link(tmp.name, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def load(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or
                metadata.st_mode & 0o077):
            raise ValueError("scope profile requires an owner-only regular file")
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("profile exceeds 32 KiB")
    try:
        return validate(json.loads(data, object_pairs_hook=json_object))
    except RecursionError:
        raise ValueError("profile nesting is too deep") from None


def has_device_key(state_dir):
    """Preflight metadata only. The worker opens and validates the seed on every start."""
    try:
        directory = state_dir.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or directory.st_mode & 0o077):
            return False
        key = (state_dir / "identity.seed").lstat()
        return (stat.S_ISREG(key.st_mode) and key.st_uid == os.getuid()
                and not key.st_mode & 0o077 and bool(key.st_mode & stat.S_IRUSR)
                and key.st_size == 32)
    except OSError:
        return False
