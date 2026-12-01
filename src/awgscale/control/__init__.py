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
  * a compile that fails keeps the last good state.

    python -m awgscale.control                 the service (HTTPS with client certificates)
    python -m awgscale.control ca-init         make the CA and the service's own certificate
    python -m awgscale.control sign <csr>      sign a node's request; the certificate goes to standard output
"""
