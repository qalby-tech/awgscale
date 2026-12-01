"""The control service: compiles the state of every node (today: the exits) and
serves it to the node agents over their own links, with mutual TLS.

It holds no state of its own beyond the nodes' last reports: a node's state is
compiled from what the stack already keeps — the exits' servers (the database's
`exitnodes`), the cascade's EXITS (cascade.conf) and the entry's link files
(awgk<N>.conf). The same inputs give the same version.

Rules it keeps:
  * a node is the exit whose number is its certificate's name, asking from that
    exit's own link address; anything else is refused;
  * no private key, preshared key or masking parameter of a link is in a state;
    the node reads its own from its disk;
  * a compile that fails keeps the last good state;
  * a report that says a firewall is on trial is answered `verified` only when the exit's SSH takes a connection
    from here on its public address: the node keeps the change only on that yes;
  * the CA's key is in control's volume alone: the exits service has a node's request signed through the entry's
    own door (loopback, a token), for the node it names and no other.

    python -m awgscale.control                 the service (HTTPS with client certificates; the entry's own door on loopback)
    python -m awgscale.control ca-init         make the CA and the service's own certificate
    python -m awgscale.control sign <csr>      sign a node's request; the certificate goes to standard output
"""
