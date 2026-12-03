"""The heap's free pages given back to the kernel. An older glibc (22.04's) keeps what it freed, fragmented, so the
process grows without holding more; the node's container has a hard memory limit."""
from __future__ import annotations

import ctypes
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
    trim = _trim()
    if trim is not None:
        trim(KEEP_BYTES)
