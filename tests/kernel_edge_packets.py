"""Runs INSIDE the throwaway container of tests/kernel.sh (scenario edge-packets), after the watch
service has put its rules in: a user of an edge (172.16.17.5) whose packets come in on the exit link
awgk1 with their own tunnel address. Frames are written into the far ends of the veths (k1: the link
of the edge, k2: the link of an exit only, c0: the users' own tunnel, w0: the WAN) and read back from them. Prints one line per question:
    OUT src=<address the WAN saw>        BACK iface=k1 dst=172.16.17.5     DNS-BACK …    API-BACK …
Standard library only (python3 -S)."""
import select
import socket
import struct
import sys
import time

EDGE_USER = "172.16.17.5"
OUTSIDE = "198.51.100.20"
TUNNEL = "172.16.17.1"
OTHER_USER = "172.16.17.3"
ETH_P_ALL = 0x0003
ETH_P_IP = 0x0800
PACKET_OUTGOING = 4
UDP = 17
TCP = 6
SYN = 0x02
WAIT = 2.0


def mac(iface):
    with open(f"/sys/class/net/{iface}/address") as file:
        return bytes.fromhex(file.read().strip().replace(":", ""))


def checksum(data):
    if len(data) % 2:
        data += b"\0"
    total = sum(struct.unpack("!%dH" % (len(data) // 2), data))
    total = (total >> 16) + (total & 0xFFFF)
    total += total >> 16
    return ~total & 0xFFFF


def packet(source, destination, protocol, source_port, destination_port, flags=SYN):
    if protocol == UDP:
        body = struct.pack("!HHHH", source_port, destination_port, 8 + 4, 0) + b"ping"
        pseudo = socket.inet_aton(source) + socket.inet_aton(destination) + struct.pack("!BBH", 0, UDP, len(body))
        body = body[:6] + struct.pack("!H", checksum(pseudo + body)) + body[8:]
    else:
        body = struct.pack("!HHIIBBHHH", source_port, destination_port, 1, 0, 5 << 4, flags, 64240, 0, 0)
        pseudo = socket.inet_aton(source) + socket.inet_aton(destination) + struct.pack("!BBH", 0, TCP, len(body))
        body = body[:16] + struct.pack("!H", checksum(pseudo + body)) + body[18:]
    header = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(body), source_port, 0, 64, protocol, 0,
                         socket.inet_aton(source), socket.inet_aton(destination))
    return header[:10] + struct.pack("!H", checksum(header)) + header[12:] + body


class Wire:
    """The far end of a veth: frames written into it arrive on its peer, frames the peer sends are read here."""

    def __init__(self, iface, peer):
        self.iface = iface
        self.peer_mac = mac(peer)
        self.own_mac = mac(iface)
        self.socket = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
        self.socket.bind((iface, 0))

    def send(self, ip):
        self.socket.send(self.peer_mac + self.own_mac + struct.pack("!H", ETH_P_IP) + ip)

    def wait(self, protocol, source_port=None, destination_port=None):
        """→ (source, destination, source port, destination port, tcp flags) of the first IPv4 packet that fits, or None."""
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self.socket], [], [], deadline - time.monotonic())
            if not ready:
                break
            frame, address = self.socket.recvfrom(65535)
            if address[2] == PACKET_OUTGOING or struct.unpack("!H", frame[12:14])[0] != ETH_P_IP:
                continue
            ip = frame[14:]
            if ip[9] != protocol:
                continue
            length = (ip[0] & 0x0F) * 4
            ports = struct.unpack("!HH", ip[length:length + 4])
            flags = ip[length + 13] if protocol == TCP else 0
            if (source_port is None or ports[0] == source_port) and (destination_port is None or ports[1] == destination_port):
                return socket.inet_ntoa(ip[12:16]), socket.inet_ntoa(ip[16:20]), ports[0], ports[1], flags
        return None


def main():
    link = Wire("k1", "awgk1")
    wan = Wire("w0", "eth0")
    dns = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    dns.bind((TUNNEL, 53))
    api = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    api.bind((TUNNEL, 8088))
    api.listen()

    # out to the internet: leaves through the WAN masqueraded, the answer goes back into the link
    link.send(packet(EDGE_USER, OUTSIDE, UDP, 40100, 3478))
    seen = wan.wait(UDP, destination_port=3478)
    print(f"OUT src={seen[0]} dst={seen[1]}" if seen else "OUT none")
    if seen:
        wan.send(packet(OUTSIDE, seen[0], UDP, 3478, seen[2]))
        back = link.wait(UDP, source_port=3478)
        print(f"BACK iface=k1 src={back[0]} dst={back[1]} dport={back[3]}" if back else "BACK none")

    # DNS on the tunnel address: answered back into the link
    link.send(packet(EDGE_USER, TUNNEL, UDP, 40053, 53))
    dns.settimeout(WAIT)
    try:
        query, asker = dns.recvfrom(512)
        dns.sendto(b"pong", asker)
        print(f"DNS-ASKED from={asker[0]}:{asker[1]}")
    except socket.timeout:
        print("DNS-ASKED none")
    back = link.wait(UDP, source_port=53)
    print(f"DNS-BACK iface=k1 src={back[0]} dst={back[1]} dport={back[3]}" if back else "DNS-BACK none")

    # the app API: the kernel's SYN-ACK goes back into the link
    link.send(packet(EDGE_USER, TUNNEL, TCP, 40088, 8088))
    back = link.wait(TCP, source_port=8088)
    print(f"API-BACK iface=k1 src={back[0]} dst={back[1]} flags=0x{back[4]:02x}" if back else "API-BACK none")

    # another user of this server's own tunnel: a private address, never forwarded (counted by the shell)
    link.send(packet(EDGE_USER, OTHER_USER, UDP, 40200, 3478))
    time.sleep(0.3)

    # the same address on the link of an exit that is not an edge: dropped before anything answers
    plain = Wire("k2", "awgk2")
    plain.send(packet(EDGE_USER, OUTSIDE, UDP, 40300, 3480))
    seen = wan.wait(UDP, destination_port=3480)
    print(f"PLAIN-OUT src={seen[0]}" if seen else "PLAIN-OUT none")
    plain.send(packet(EDGE_USER, TUNNEL, UDP, 40353, 53))
    try:
        query, asker = dns.recvfrom(512)
        print(f"PLAIN-DNS-ASKED from={asker[0]}:{asker[1]}")
    except socket.timeout:
        print("PLAIN-DNS-ASKED none")
    back = plain.wait(UDP, source_port=53)
    print(f"PLAIN-DNS-BACK src={back[0]}" if back else "PLAIN-DNS-BACK none")
    plain.send(packet(EDGE_USER, TUNNEL, TCP, 40388, 8088))
    back = plain.wait(TCP, source_port=8088)
    print(f"PLAIN-API-BACK flags=0x{back[4]:02x}" if back else "PLAIN-API-BACK none")

    # a connection begun through the edge goes on from this server's own tunnel (the user came home):
    # its answers come to the users' interface, no longer into the link
    home = Wire("c0", "awg0")
    link.send(packet(EDGE_USER, OUTSIDE, UDP, 40400, 3479))
    seen = wan.wait(UDP, destination_port=3479)
    home.send(packet(EDGE_USER, OUTSIDE, UDP, 40400, 3479))
    again = wan.wait(UDP, destination_port=3479)
    print(f"HOME-OUT src={again[0]}" if again else "HOME-OUT none")
    if seen:
        wan.send(packet(OUTSIDE, seen[0], UDP, 3479, seen[2]))
        back = home.wait(UDP, source_port=3479)
        print(f"HOME-BACK iface=c0 dst={back[1]} dport={back[3]}" if back else "HOME-BACK none")
        stray = link.wait(UDP, source_port=3479)
        print(f"HOME-STRAY iface=k1 dst={stray[1]}" if stray else "HOME-STRAY none")
    return 0


sys.exit(main())
