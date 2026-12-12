# SPDX-License-Identifier: Apache-2.0 OR MIT
"""Count atomic replacements of usage.json inside the disposable full IP fixture."""

from contextlib import contextmanager
import ctypes
import os
import struct

MOVED_TO = 0x80
HEADER = struct.Struct("iIII")


@contextmanager
def observe(work):
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "inotify unavailable")
    try:
        watches = {}
        counts = dict.fromkeys(("gateway", "relay0", "relay1", "client"), 0)
        for name in counts:
            wd = libc.inotify_add_watch(fd, os.fsencode(work / name), MOVED_TO)
            if wd < 0:
                raise OSError(ctypes.get_errno(), "unable to observe test directory")
            watches[wd] = name
        yield counts
        while True:
            try:
                events = os.read(fd, 1 << 20)
            except BlockingIOError:
                break
            if not events:
                raise RuntimeError("ledger observation ended early")
            pos = 0
            while pos < len(events):
                wd, mask, _, size = HEADER.unpack_from(events, pos)
                pos += HEADER.size
                if wd not in watches or mask != MOVED_TO or pos + size > len(events):
                    raise RuntimeError("incomplete ledger observation or inotify overflow")
                if events[pos:pos + size].rstrip(b"\0") == b"usage.json":
                    counts[watches[wd]] += 1
                pos += size
        if not counts["gateway"] or not (counts["relay0"] or counts["relay1"]):
            raise RuntimeError("no gateway or relay ledger replacements observed")
    finally:
        os.close(fd)
