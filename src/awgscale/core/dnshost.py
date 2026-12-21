"""The host name of a smart-DNS code, for clients that take a server's name and not an address with
the code in it (Android's Private DNS, DNS-over-TLS): one lowercase label made from the code, under
the zone of such names. Derived, never stored: the gate and the bot each work it out the same way.

    host_label("aB3_-x…")  →  "3f9c0a1b2c4d5e6f7a8b"      host_label(…) + ".dns.example.net"
"""
from __future__ import annotations

import hashlib

HOST_LABEL_LENGTH = 20          # hex digits: 80 bits, one DNS label, the same in any letter case


def host_label(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()[:HOST_LABEL_LENGTH]


def host_name(code: str, zone: str) -> str:
    return f"{host_label(code)}.{zone}"
