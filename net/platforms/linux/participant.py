"""Unprivileged KNP participant for the GTK client. No TUN or system routing."""

import ipaddress
import json
import os
import re
import selectors
import signal
import socket
import stat
import subprocess
import tempfile
import time
from pathlib import Path


class IdentityError(Exception):
    """The saved device or the previously approved contact needs attention."""


class WorkerError(Exception):
    """The participant stopped or failed to report its current neighbors."""


_PIN = re.compile("[0-9a-f]{64}")
_HEARTBEAT_TIMEOUT = 12
_CONTACT_TIMEOUT = 12
_MAX_CONTACTS = 8
_LAN = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def link_address(link):
    """Validate the same fixed-port private endpoint as the Linux --link-peer option."""
    if not isinstance(link, str) or not re.fullmatch(r"[a-f0-9]{64}@[0-9.]{7,15}:45718", link):
        raise ValueError("expected ID@IPv4:45718")
    address = ipaddress.IPv4Address(link[65:-6])
    if not any(address in net for net in _LAN) or address.packed[-1] in (0, 255):
        raise ValueError("private host required")
    return str(address)


def _local_address():
    # Match the worker's route selection without sending a datagram.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect(("239.255.75.78", 1))
        return sock.getsockname()[0]


def local_link(state_dir):
    """Read the public ID from a previous enrollment. Never provision a key here."""
    record = _registered(state_dir)
    if not record:
        raise IdentityError()
    link = f"{record['node']}@{_local_address()}:45718"
    link_address(link)
    return link


def parse_contact(text):
    """Return a full NodeId, an unbracketed numeric address and a TLS port."""
    if not isinstance(text, str) or len(text) > 129 or not text.isascii():
        raise ValueError("invalid contact")
    text = text.removesuffix("\n")
    if len(text) > 128:
        raise ValueError("invalid contact")
    if text.startswith("KNPPEER1|"):  # Previously saved contacts
        _, peer, host, port = text.split("|")
    else:
        peer, endpoint = text.split("@")
        host, port = endpoint.rsplit(":", 1)
        if ":" in host:
            if not (host.startswith("[") and host.endswith("]")):
                raise ValueError("IPv6 requires brackets")
            host = host[1:-1]
    if not _PIN.fullmatch(peer) or not re.fullmatch("[1-9][0-9]{0,4}", port) or int(port) > 65535:
        raise ValueError("invalid peer or port")
    if "%" in host:
        raise ValueError("scoped address")
    address = ipaddress.ip_address(host)
    if (address.is_unspecified or address.is_loopback or address.is_multicast or
            address.is_link_local or (address.version == 6 and address.ipv4_mapped)):
        raise ValueError("invalid peer address")
    return peer, str(address), int(port)


def parse_contacts(text):
    """Parse an ordered set of one to eight numeric pinned contacts."""
    if not isinstance(text, str) or len(text) > 129 * _MAX_CONTACTS:
        raise ValueError("invalid contact list")
    lines = text.removesuffix("\n").split("\n")
    if len(lines) > _MAX_CONTACTS:
        raise ValueError("too many contacts")
    contacts = [parse_contact(line) for line in lines]
    if len(set(contacts)) != len(contacts):
        raise ValueError("duplicate contact")
    return contacts


def _arguments(peer, host, port):
    endpoint = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    return ["--contact", f"{peer}@-,{endpoint}"]


def _record_path(state):
    # Keep this outside the device directory so moving the device aside cannot
    # turn a subsequent Connect into permission to generate a replacement.
    return state.with_name(state.name + ".enrollment")


def _private(meta):
    return meta.st_uid == os.geteuid() and not meta.st_mode & 0o077


def _load(state):
    if not state.is_absolute() or not state.name:
        raise IdentityError()
    path = _record_path(state)
    try:
        meta = state.lstat()
    except FileNotFoundError:
        if os.path.lexists(path):
            raise IdentityError()
        return None
    if not stat.S_ISDIR(meta.st_mode) or not _private(meta):
        raise IdentityError()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or not _private(meta) or meta.st_size > 8192:
            raise IdentityError()
        record = json.loads(stream.read(8193))
    if (not isinstance(record, dict) or set(record) != {"node", "peer", "device"}
            or not _PIN.fullmatch(record["node"])
            or (record["peer"] is not None and not _PIN.fullmatch(record["peer"]))
            or not Path(record["device"]).is_absolute()):
        raise IdentityError()
    return record


def _registered(state_dir):
    try:
        return _load(Path(state_dir))
    except (OSError, ValueError, TypeError, RecursionError):
        raise IdentityError() from None


def registered_peer(state_dir):
    """Last approved contact, or None for a new or local-only participant."""
    record = _registered(state_dir)
    return record["peer"] if record else None


def registered_device(state_dir):
    """Directory from the private registration. The CLI rechecks the ID on use."""
    record = _registered(state_dir)
    return Path(record["device"]) if record else None


def _save(state, record, first):
    path = _record_path(state)
    data = json.dumps(record).encode()
    if len(data) > 8192:
        raise IdentityError()
    with tempfile.NamedTemporaryFile(dir=state.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            if first:
                os.link(tmp.name, path)
            else:
                os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    parent = os.open(state.parent, os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


def _device(binary, command, folder):
    result = subprocess.run([binary, command, "--state-dir", folder], timeout=8,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=True)
    node = json.loads(result.stdout)["node_id"]
    if not _PIN.fullmatch(node):
        raise IdentityError()
    return node


def _enroll(binary, state, peer, replace_peer, existing_device):
    old = _load(state)
    approved = old["peer"] if old else None
    if peer and approved and peer != approved and replace_peer != approved:
        raise IdentityError()
    if replace_peer is not None and replace_peer != approved:
        raise IdentityError()
    source = Path(existing_device) if existing_device is not None else (
        Path(old["device"]) if old else state)
    if not source.is_absolute():
        raise IdentityError()
    # An explicitly selected device is always read-only. Only a brand new,
    # dedicated directory authorizes keygen, exactly once.
    if not old and existing_device is None:
        state.mkdir(mode=0o700, parents=True)
        expected = _device(binary, "keygen", state)
    else:
        expected = old["node"] if old else None
    node = _device(binary, "device-id", source)
    if (expected is not None and node != expected) or node == peer:
        raise IdentityError()
    if not old and existing_device is not None:
        state.mkdir(mode=0o700, parents=True)
    record = {"node": node, "peer": peer or approved, "device": str(source)}
    if record != old:
        _save(state, record, old is None)
    return source


def _status(line):
    try:
        record = json.loads(line)
        state, count = record["state"], record["neighbors"]
        if (set(record) == {"state", "neighbors"} and type(count) is int and
                ((state == "connected" and count > 0) or
                 (state in ("connecting", "reconnecting") and count == 0))):
            return state, count
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    raise WorkerError("invalid participant status")


def _observe(proc, stop, deliver, vpn=None, *, first_timeout=None):
    if vpn:
        import vpn_underlay
    previous = None
    buffer = b""
    deadline = time.monotonic() + _HEARTBEAT_TIMEOUT
    first = time.monotonic() + first_timeout if first_timeout is not None else None
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        while not stop.is_set():
            if vpn and not vpn_underlay.alive(vpn):
                raise vpn_underlay.Unavailable()
            if proc.poll() is not None or time.monotonic() >= deadline:
                raise WorkerError("participant unavailable")
            if first is not None and time.monotonic() >= first:
                raise WorkerError("contact did not connect")
            if not selector.select(0.2):
                continue
            chunk = os.read(proc.stdout.fileno(), 1024)
            if not chunk:
                raise WorkerError("participant disconnected")
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                status = _status(line)
                deadline = time.monotonic() + _HEARTBEAT_TIMEOUT
                if status[0] == "connected":
                    first = None
                if status != previous and not stop.is_set():
                    deliver(*status)
                    previous = status
            if len(buffer) > 1024:
                raise WorkerError("oversized participant status")


def _join(binary, source, args, stop, deliver, vpn=None, *, first_timeout=None):
    if stop.is_set():
        return
    if vpn:
        import vpn_underlay
        if not vpn_underlay.alive(vpn):
            raise vpn_underlay.Unavailable()
    try:
        with subprocess.Popen([binary, "join", "--state-dir", source, *args], start_new_session=True,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                _observe(proc, stop, deliver, vpn, first_timeout=first_timeout)
            finally:
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)
                    try:
                        proc.wait(3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
    except OSError:
        raise WorkerError("participant unavailable") from None


def _prepare(binary, state, peer, replace_peer, existing_device):
    try:
        return _enroll(binary, state, peer, replace_peer, existing_device)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, RecursionError):
        raise IdentityError() from None


def _run_vpn(binary, state, contacts, stop, deliver, vpn, replace_peer, existing_device):
    import vpn_underlay

    record = _registered(state)
    previous = record["peer"] if record else None
    if replace_peer is not None and replace_peer != previous:
        raise IdentityError()
    if previous and previous != replace_peer and not any(pin == previous for pin, _, _ in contacts):
        raise IdentityError()

    key = vpn_underlay.detect(vpn, required=True)
    source = None
    timeout = _CONTACT_TIMEOUT if len(contacts) > 1 else None
    for peer, host, port in contacts:
        if stop.is_set():
            return
        if not vpn_underlay.alive(key):
            raise vpn_underlay.Unavailable()
        try:
            vpn_underlay.require_route(key, host)
        except vpn_underlay.Unavailable:
            continue
        if stop.is_set():
            return
        if _registered(state) != record:
            raise IdentityError()
        # Enroll only once a candidate has a usable route. Keep the existing
        # peer until the pinned worker confirms its authenticated neighbor.
        source = _prepare(binary, state, None, replace_peer, source or existing_device)
        record = _registered(state)
        if not record or peer == record["node"]:
            raise IdentityError()
        if not vpn_underlay.alive(key):
            raise vpn_underlay.Unavailable()
        confirmed = False

        def report(status, count):
            nonlocal confirmed
            if status == "connected" and not confirmed:
                confirmed = True
                vpn_underlay.require_route(key, host)
                if not vpn_underlay.alive(key):
                    raise vpn_underlay.Unavailable()
                if stop.is_set():
                    return
                if _registered(state) != record:
                    raise IdentityError()
                if record["peer"] != peer:
                    try:
                        _save(state, {**record, "peer": peer}, False)
                    except OSError:
                        raise IdentityError() from None
            deliver(status, count)

        try:
            args = [*_arguments(peer, host, port), "--vpn-interface", key]
            _join(binary, source, args, stop, report, key, first_timeout=timeout)
            return
        except WorkerError:
            if confirmed or timeout is None:
                raise
    if stop.is_set():
        return
    if source is None or not vpn_underlay.alive(key):
        raise vpn_underlay.Unavailable()
    raise WorkerError("none of the approved contacts connected")


def run(binary, state_dir, contact, stop, deliver, *, replace_peer=None, existing_device=None,
        link_peer=None, expected_link=None, vpn=None, approved_contacts=None, ephemeral=False):
    """Run on a background thread until stop.set(). Deliver (state, count) changes.

    Pass the old peer as replace_peer only after confirming a new pin. Local
    discovery (None or "") preserves the last pin. An external device directory
    must be explicitly selected at enrollment and is never provisioned here.
    A reciprocal private link applies to this invocation only. Pass expected_link
    to check the local contact the user reviewed before starting the worker.
    For multiple VPN contacts, pass tuple(parse_contacts(reviewed_text)) as
    approved_contacts. A previous pin outside that set requires replace_peer.
    Only the first authenticated contact is used until disconnect.
    """
    binary = Path(binary)
    state = Path(state_dir)
    if not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
        raise WorkerError("missing participant worker")
    if ephemeral and vpn is not None:
        import vpn_underlay
        if any(value is not None for value in (contact, link_peer, expected_link, approved_contacts, replace_peer)):
            raise ValueError("VPN discovery cannot replace an approved peer")
        if registered_peer(state) is not None:
            raise IdentityError()
        key = vpn_underlay.detect(vpn, required=True)
        vpn_underlay.require_route(key, "239.255.75.78")
        if not stop.is_set():
            _join(binary, state, ["--ephemeral", "--vpn-discovery", key], stop, deliver, key)
        return
    if ephemeral and (contact or link_peer is not None):
        raise ValueError("session keys require unpinned LAN discovery")
    if vpn is not None:
        if link_peer is not None or expected_link is not None:
            raise ValueError("VPN participation requires personal contacts")
        contacts = parse_contacts(contact)
        if (len(contacts) > 1 or approved_contacts is not None) and approved_contacts != tuple(contacts):
            raise IdentityError()
        if not stop.is_set():
            _run_vpn(binary, state, contacts, stop, deliver, vpn, replace_peer, existing_device)
        return
    if approved_contacts is not None:
        raise ValueError("contact lists require a VPN")
    peer, args = None, []
    if contact is not None and contact != "":
        peer, host, port = parse_contact(contact)
        args = _arguments(peer, host, port)
    if stop.is_set():
        return
    if link_peer is not None:
        if args or replace_peer is not None:
            raise ValueError("a private link requires local discovery")
        remote = link_address(link_peer)
        local = local_link(state)
        if expected_link is not None and local != expected_link:
            raise ValueError("local contact changed")
        if remote == link_address(local) or local[:64] == link_peer[:64]:
            raise ValueError("a different device is required")
        args = ["--link-peer", link_peer]
    elif expected_link is not None:
        raise ValueError("missing private link")
    source = _prepare(binary, state, peer, replace_peer, existing_device)
    _join(binary, source, ["--ephemeral"] if ephemeral else args, stop, deliver)
