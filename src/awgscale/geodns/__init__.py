"""The geo DNS: the users' one name answered by the asker's country (docs/multi-entry.md, stage 2b).

  * `answer` — what a query gets: the home entry at home (or when the country is not known), the edges that answer
    abroad; authoritative only, REFUSED outside its zones;
  * `health` — whether each edge is up, asked of its SSH port by this responder itself;
  * `server` — the responder on UDP and TCP port 53;
  * the entry's own service (`python -m awgscale.geodns`) takes the name from control's own door; an edge's node
    agent runs the same responder from its state.
"""
