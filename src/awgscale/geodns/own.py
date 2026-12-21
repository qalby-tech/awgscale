"""A zone the entry answers alone (delegated to it only): the smart-DNS codes' host names for Android's
Private DNS. Every <label>.<zone> is the entry itself, where DNS-over-TLS for that code is ended; the
zone's own name gets NS and SOA; _acme-challenge.<zone> carries the TXT values Traefik is proving the
zone's wildcard certificate with (handed over at the challenge door, kept only for the challenge).

    3f9c0a1b2c4d5e6f7a8b.dns.example.net  A    → the entry
    _acme-challenge.dns.example.net        TXT  → what Traefik put there just now
"""
from __future__ import annotations

import re
from ipaddress import IPv4Address

from dnslib import NS, QTYPE, RCODE, RR, SOA, TXT, A, DNSRecord

TTL_SECONDS = 3600              # the codes' names point at this entry, which does not change
CHALLENGE_TTL_SECONDS = 10
CHALLENGE_LABEL = "_acme-challenge"
HOSTMASTER = "hostmaster"
SOA_TIMES = (1, 3600, 600, 86400, TTL_SECONDS)
# a code's label (awgscale.core.dnshost):   3f9c0a1b2c4d5e6f7a8b
LABEL_RE = re.compile(
    r"""
    ^[0-9a-f]{20}\Z      # 3f9c0a1b2c4d5e6f7a8b
    """,
    re.VERBOSE,
)


class Challenges:
    """The TXT values of the zone's ACME challenge, as Traefik presents and cleans them up."""

    def __init__(self) -> None:
        self.__values: list[str] = []

    @property
    def values(self) -> list[str]:
        return list(self.__values)

    def present(self, value: str) -> None:
        if value not in self.__values:
            self.__values.append(value)

    def cleanup(self, value: str) -> None:
        self.__values = [held for held in self.__values if held != value]


class OwnZone:
    def __init__(self, zone: str, address: IPv4Address, nameserver: str, challenges: Challenges) -> None:
        self.__zone = zone.lower().strip(".")
        self.__address = address
        self.__nameserver = nameserver.lower().strip(".")
        self.__challenges = challenges

    def covers(self, name: str) -> bool:
        return name == self.__zone or name.endswith("." + self.__zone)

    def __soa(self) -> RR:
        return RR(self.__zone, QTYPE.SOA, ttl=TTL_SECONDS, rdata=SOA(self.__nameserver, f"{HOSTMASTER}.{self.__zone}", SOA_TIMES))

    def fill(self, reply: DNSRecord, name: str, qname: object, qtype: int) -> None:
        """Puts this zone's answer for `name` (lower case, no final dot) in `reply`."""
        label = name[: -len(self.__zone)].rstrip(".")
        if label == "":
            if qtype in (QTYPE.NS, QTYPE.ANY):
                reply.add_answer(RR(qname, QTYPE.NS, ttl=TTL_SECONDS, rdata=NS(self.__nameserver)))
            elif qtype == QTYPE.SOA:
                reply.add_answer(self.__soa())
            else:
                reply.add_auth(self.__soa())
            return
        if label == CHALLENGE_LABEL:
            if qtype in (QTYPE.TXT, QTYPE.ANY):
                for value in self.__challenges.values:
                    reply.add_answer(RR(qname, QTYPE.TXT, ttl=CHALLENGE_TTL_SECONDS, rdata=TXT(value)))
            if not reply.rr:
                reply.add_auth(self.__soa())
            return
        if not LABEL_RE.match(label):
            reply.header.rcode = RCODE.NXDOMAIN
            reply.add_auth(self.__soa())
            return
        if qtype in (QTYPE.A, QTYPE.ANY):
            reply.add_answer(RR(qname, QTYPE.A, ttl=TTL_SECONDS, rdata=A(str(self.__address))))
            return
        reply.add_auth(self.__soa())          # the name is there, not this type: NOERROR, nothing
