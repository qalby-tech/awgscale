"""Memory given back after a piece of work: the node agent's report, the exits service's job. The cycles a closed TLS
connection leaves are small to Python but hold OpenSSL's certificates and buffers: the collector, counting objects,
gets to them seldom, and a node agent grew by ~0.8 MB a minute until the container's hard limit. They are collected
here, and the free pages of every heap handed back."""
from __future__ import annotations

import ctypes
import gc
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

GLIBC = "libc.so.6"
KEEP_BYTES = 0                                  # malloc_trim's pad: keep nothing spare at the heap's top
STATUS = Path("/proc/self/status")
KIB = 1024

# the resident memory in /proc/self/status, e.g. "VmRSS:\t  133224 kB"
RSS_RE = re.compile(
    r"""
    ^VmRSS: \s+
    (?P<kib>\d+) \s kB
    """,
    re.VERBOSE | re.MULTILINE,
)


@lru_cache
def _trim() -> Callable[[int], int] | None:
    try:
        return ctypes.CDLL(GLIBC).malloc_trim
    except (OSError, AttributeError):
        log.info("no glibc malloc_trim here: the heap is not trimmed")
        return None


def give_back() -> None:
    gc.collect()
    trim = _trim()
    if trim is not None:
        trim(KEEP_BYTES)


def resident() -> int | None:
    """This process's resident memory in bytes; None where /proc does not say."""
    try:
        found = RSS_RE.search(STATUS.read_text())
    except OSError:
        return None
    return int(found["kib"]) * KIB if found else None
