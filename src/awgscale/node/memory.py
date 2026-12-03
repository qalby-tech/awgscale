"""Memory given back after each report. The cycles a closed TLS connection leaves are small to Python but hold
OpenSSL's certificates and buffers: the collector, counting objects, gets to them seldom, and the process grew by
~0.8 MB a minute until the container's hard limit. They are collected here, and the heap's free pages handed back."""
from __future__ import annotations

import ctypes
import gc
import logging
from functools import lru_cache
from typing import Callable

log = logging.getLogger("awgscale.node")

GLIBC = "libc.so.6"
KEEP_BYTES = 0                                  # malloc_trim's pad: keep nothing spare at the heap's top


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
