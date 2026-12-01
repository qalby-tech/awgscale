"""The node agent of an exit: pulls the exit's state from control over its own link (mutual TLS), applies it
and reports back. Today it keeps the exit's side of its link (awgc.conf, changed by `awg syncconf`) and its
firewall (/etc/exit-firewall.conf, `exit-firewall.sh apply`); it only asks whether the stats service answers.

Rules it keeps:
  * observe (the default) changes nothing: it says what it would change and keeps the state it saw apart;
  * at start the state kept is applied before control is asked: an exit comes back without the entry;
  * a firewall change is on trial: kept only when a report reaches control within NODE_ROLLBACK_SECONDS
    and control answers that it reached the exit's SSH from outside (`verified`),
    else the previous firewall and state are put back — also after a restart in the middle;
  * the link's interface is never brought up by the node: awg-quick@awgc on the host does that;
  * the private key, the PSK and the masking parameters of the link never leave the exit.

    python -m awgscale.node
"""
