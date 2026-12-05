# Multi-entry: every server an entry, an exit, or both

Status: stage 1 done (2026-12-02): every exit runs its node agent in apply mode. Today's layout is in [architecture.md](architecture.md).

## Target

* **Roles, one code.** Each server runs the same agent and has a role: `entry-home` (in the home
  country, only entry), `edge` (abroad: entry for people abroad and exit) or `exit`.
* **Steering.** People are spread over the entries by weight (load) and latency: the app by its API
  and a live endpoint switch, Clash/Mihomo by a subscription, stock AmneziaVPN/WireGuard clients by a
  DNS name per entry group (`home`, `abroad`) whose entries share one server key.
* **Control.** The control plane stays in the home country. Postgres runs under Patroni with etcd on
  three servers (home entry 1, two edges); the panel, the controller and the bot hold no data and run
  on several servers. pgBackRest (daily full, continuous WAL) keeps a repository on every server.
* **Keys.** The users' private keys are kept on every server (owner's decision: a QR or a `vpn://`
  link can always be shown again; a broken server exposes every key).
* **Not used:** Kubernetes, Tailscale, a load balancer, BGP/anycast.

## Problems found against today's code

1. **An entry switch breaks connections.** The entry masquerades into the exit link
   (`watch/rules.py:nat_rules`) and into its own WAN for direct traffic. After a switch the exit sees
   another source and the direct traffic another public address: every connection reopens.
   Keeping connections that leave through an exit needs the entries to stop masquerading into the
   links and the exits to route each user's tunnel address back to the entry that holds it now
   (a route per user, moved on handshake). Direct traffic reopens in any case.
   **Decision for now:** a switch takes 2–4 s and connections reopen. Routing by user address is a
   later step, if the reopen is a problem in practice.
2. **Fail-closed after a switch.** `force_exit` is filled from the DNS answers of the entry that
   answered. A device that switched keeps the answer in its cache; the new entry does not have the
   address in its set and would send it direct.
   **Decision:** the entries share what they add to `force_exit` (each agent publishes additions with
   their timeout; the others add them). Until that works an entry is not given people from another
   entry.
3. **Exits are closed to everyone but the entry today** (one peer, a firewall that answers only the
   entry, configured by `exits` over SSH, no agent). An `edge` opens its user port and runs the full
   entry stack; an `exit` keeps today's model but gets an agent so that the controller does not need
   SSH to change it.
4. **The app API lives on one entry** (`172.16.17.1:8088`, the user by tunnel address). Every entry
   answers on the same address; its Traefik forwards to the panel over the mesh, adding the entry's
   name, so the user is still known by tunnel address. The tunnel address of a user is the same on
   every entry.
5. **Home sites for people abroad when the home link is down.** Default: they go direct from the edge
   (the person is abroad already, nothing leaks). The owner can choose to block instead.

## Stage 1: a node agent on every exit, state pulled from the entry (~2 weeks)

Today an exit has no agent: `exits` changes it over SSH (link `awgc`, `exit-firewall.conf`, the stats
container), and nothing on the entry is reachable from an exit. The entry's own state (the files in
`VPN_CASCADE_DIR`, AdGuard over its API, peers by `users`) already works without the database; it
becomes a node of its own in stage 2, when edges need the same stack. Stage 1 therefore starts on the
exits, where it removes day-to-day SSH.

Names: `control` (new service on the entry: compiles and serves each node's state), `node` (new
service on every server: pulls, applies, reports). Not "bundle": `watch/bundle.py` is the boot gate.

### The state of an exit (`NodeState`, role `exit`)

* `version`: sha256 of the canonical JSON of everything below; `schema`: an integer.
* `link`: interface `awgc`, address `10.77.N.1/30`, listen port, MTU, the peers (public key, allowed
  IPs). The exit's private key, PSK and obfuscation params never leave the exit; the node reads them
  from `/etc/amnezia/amneziawg/awgc.{key,psk,params}`.
* `firewall`: TCP ports, UDP ports, extra IPv4 rules (today's `/etc/exit-firewall.conf`).
* `stats`: address and port of the stats service.

`control` compiles it from Postgres (`exitnodes`, the cascade's `EXITS`) and the entry's link files
(`awgkN.conf`: the entry's public key). A change of any input gives a new version.

### Transport and identity

* `control` listens on `:8794`; ufw opens it on `awgk+` only. A node reaches it over its own link
  (`10.77.N.2`), so the link already proves which exit is asking.
* mTLS on top (needed later on the mesh): `control` keeps a small CA; the `exits` service makes the
  node's key on the exit, sends the CSR, and installs the certificate `control` signs (CN = exit index).
* `GET /v1/state?since=<version>`: long poll (returns at once when the version differs, else after
  60 s with 304). `POST /v1/report`: applied version, error, link handshake age, bytes, load.

### The node agent on an exit

* One container (`awgscale-node`, host network, `NET_ADMIN`), shipped by `exits` like the stats one.
* Keeps the last state in `/var/lib/awgscale-node/state.json`; on start it applies that first, so an
  exit comes back without the entry.
* Applies idempotently: `awgc.conf` rendered and changed by `awg syncconf` (no restart, no dropped
  link); `exit-firewall.conf` written and `exit-firewall.sh apply`. A firewall change is kept only if
  the node reaches `control` again within 120 s; else the previous one is put back (today's arm/keep).
* Mode `observe` first: computes and reports what it would change, applies nothing. Then `apply`.

### Slices

1. Models, `control` compile for the exit role, its API with mTLS; golden tests. Nothing deployed.
2. `node` agent: observe and apply for the exit role, cache, rollback; tests in a sealed container
   with a real kernel (`tests/kernel.sh` style).
3. `exits`: a `node` step in ADD and UPDATE (ship image, CSR, certificate, start); compose service
   `control`; ufw on `awgk+`.
4. Panel: each server's applied version and last report. Then exit2 in observe → apply → the others;
   after that the firewall and link steps of `exits` go through the state instead of SSH.

Done: an UPDATE of an exit whose agent applies no longer writes the firewall over SSH; its firewall
step waits (`EXITS_NODE_SYNC_SECONDS`) for a report that the agent runs the version control compiled.
The link's peers, port and MTU were the agent's already. SSH stays for what is installed: packages,
the module, the stats service, the agent itself, and the first link and firewall of an ADD (the agent
reaches control only over the link).

Tests: compile per role (golden JSON), long poll and 304, a node that starts with no entry, a firewall
change that cuts the link and is rolled back, a two-exit `tests/stack.sh` run with `control` stopped.

## Stage 2: `edge`, an exit that is also an entry for people abroad (~1 week)

Decisions (owner, 2026-12-02): DNS of people on an edge is the home entry's AdGuard, over the link;
home sites go through the home entry; when the home entry is away they go direct from the edge;
the stock-client name of the edges is `eu.<domain>`.

### What an edge does

* **The users' interface** `awg0`, no address of its own (only the route `172.16.17.0/24 dev awg0`,
  so `172.16.17.1` is never local on the edge and its DNS and API go into the link): the same server key, port and obfuscation
  params as the home entry's, and the same peers (public key, PSK, tunnel address). A user's config
  for an edge differs only in `Endpoint` (`eu.<domain>`), so the app can switch by changing that one
  line (stage 3). The edge gets no user's private key: they are for showing configs, on the panel.
* **Routing.** From `awg0`: home networks (the `ru` set and the home sites' addresses) into `awgc`,
  to the home entry, with the user's own source address (no masquerade: AdGuard and the app API
  know a user by it); everything else out of the edge's WAN, masqueraded. When the link is down the
  home part goes direct as well (decision above).
* **DNS and the app API.** `172.16.17.1:53` and `:8088` on the edge are forwarded into `awgc` to the
  same address on the home entry, the user's source kept. When the link is down, DNS falls to a
  public resolver (no ad blocking meanwhile) and the app API does not answer.
* **Firewall.** The users' UDP port opens to everyone; the rest stays as on an exit.

### What the home entry does for an edge

* Packets that come in on `awgkN` from `172.16.17.0/24` are marked by their connection (connmark
  `0x300+N`; `0x200` is the groups' "direct" mark); the replies get it as their packet mark and are
  routed back into `awgkN` by it (`ip rule fwmark 0x300+N to 172.16.17.0/24 lookup 200+N`, the exit's
  own table: its blackhole holds them while the link is gone), not to the local `awg0` that owns
  the subnet. Home traffic from an edge leaves through the entry's WAN (masqueraded, as now), DNS
  and the app API answer as for a local user. `rp_filter` is loose already (2). The watch service
  puts this in only for the exits marked as edges (`role: "edge"` in the cascade settings, `:edge` as
  the sixth field of the exit in `cascade.conf`; chains `CASCADE-EDGE`, `CASCADE-EDGE-BACK`,
  `CASCADE-EDGE-IN`, `CASCADE-EDGE-FWD`); a packet from `172.16.17.0/24` on any other link is dropped
  in mangle before routing, so a plain exit cannot speak as a user. A connection that moved from an
  edge home (to `awg0`) gets the "direct" mark, so its replies stop going into the link. These
  packets never reach `CASCADE` (hooked on `awg0` only).
* The link's peer on the edge side gets `AllowedIPs = 0.0.0.0/0` with `Table = off`: the edge sends
  only what its rules mark into the link.

### The state

`NodeState` role `edge` = the exit's (link, firewall, stats) plus `users` (port, params, the peers;
the server's private key is put on the edge once by `exits` over SSH, like the link's own key) and
`routing` (the home sets' sources, the link's index). `control` compiles the peers from Postgres
(`users`), so a new user reaches the edges within one compile.

### Slices

1. `control`: the edge state, golden tests.
2. `node`: `awg0` by `awg syncconf`, the rules (marks, NAT, the forwards to the entry, the fall-back
   when the link is down); kernel tests with a stand-in entry.
3. `watch` on the entry: the connmark and the routes back for each edge link; kernel tests.
4. `exits`: role per exit (exit | edge), the server key on the edge; panel: role on the Servers page,
   the "Заграница" config for a user (panel, bot, app). `eu.<domain>`: A records by hand for now.
5. exit3-de as edge with the owner's device only; then everyone who asks; then exit1.
6. `cloudflare/edge-watch`: a Worker run once a minute reads the SSH banner of each A record of the
   edges' name (3 attempts); one that never answers is renamed to `edge-parked.<name>` and renamed back
   once it answers every attempt. Nobody answering changes nothing, so the name is never emptied; records
   it did not park are never touched; TTL 60. It proves the server is up, not its `awg0`: a client moves
   on its next connect (resolved anew), not mid-session. Removed with slice 5 of stage 2b (2026-12-05):
   `geodns` answers `eu.<domain>` with the edges that answer.

## Stage 2b: one name for every entry, answered by country (geo DNS)

Decisions (owner, 2026-12-04): the users' one name (`DOMAIN`) is answered by our own DNS servers, by
the asker's country; the config abroad (`eu.<domain>`, the panel's and the bot's «Вход») goes away;
the Cloudflare Worker (`cloudflare/edge-watch`) goes away once the name is ours.

* **Who answers.** `DOMAIN` is delegated (NS records in the parent zone) to the entry and to every
  edge. Each runs the same responder, `awgscale.geodns`: on the entry its own container (host
  network, the entry's public address, port 53 UDP and TCP), on an edge inside the node agent.
  Authoritative only: REFUSED outside the zones, SOA and NS at the apex, an empty NOERROR for a type
  it has nothing of, NXDOMAIN for a name it does not know; TTL 60.
* **The answer.** The asker is the EDNS client subnet when the resolver sends one, else the
  resolver's address. In the home networks (the `ru` set, as the edges' routing has it) → the home
  entry's address. Elsewhere → the edges that answer, or the home entry when none does (it works
  from abroad, slower; an edge from home may not work at all). `eu.<domain>` → the edges that answer
  (the configs abroad already handed out). The client subnet is echoed back with its scope.
* **Whether an edge answers.** Each responder asks every edge's SSH port for its banner itself, a
  few times a minute: down after 3 failures in a row, up after 2 answers. Nobody up: the edges are
  all given anyway, as if all were up (the asker's own network is the likelier fault).
* **Everything else on `DOMAIN`** (the panel, the smart DNS over HTTPS, the app API, Let's Encrypt's
  HTTP-01 check from abroad) lives on the home entry only: an edge passes TCP 80 and 443 to the home
  entry's public address as they are, with a PROXY protocol v1 header, and Traefik trusts that
  header from the edges' addresses only (`EDGE_ADDRESSES` of `site.env`), so the panel's allow-list
  still sees the asker.
* **The state.** `control` compiles `DnsState` (the zones, the home entry's address, the edges and
  their SSH ports, the name servers' names): an edge gets it as `NodeState.dns`, the entry's
  responder asks the entry's own door for it (with the home networks). No `GEODNS_NAMESERVERS`:
  no `dns` part, nothing changes.

### Slices

1. `control`: `DnsState`; `geodns`: the responder (answers, health, UDP and TCP), the entry's
   service; tests on recorded queries with a home and a foreign client subnet.
2. `node`: an edge answers DNS and passes 80/443 home with PROXY v1; its firewall opens 53, 80, 443.
3. Stack: the `geodns` container, UFW 53, Traefik's `proxyProtocol.trustedIPs`; `dig` against
   each server before any delegation; a test zone delegated first.
4. Delegate `DOMAIN` (Cloudflare: NS records, the A record removed). Rollback: the A record back.
5. One config for everyone: the choice of the entry goes from the panel, the bot and the API
   (`?entry=eu`, `UserEntry`). `eu.<domain>` stays answered by `geodns` (the edges that answer) for
   the configs made before; `EXITS_EDGE_HOST` stays as the name the panel resolves to show an
   edge as handed out. Then the Worker and the `eu.<domain>` records in Cloudflare go (done 2026-12-05);
   `ops/switch-entry.sh` moves the A record of the name server that is the entry instead of the
   name's own (each entry answers its own address as home).

## Later stages

2. `edge` role on exit1 and exit3 (~1 week).
3. Load reports, weights, app live switch, shared `force_exit` (~1.5 weeks).
4. Second home entry; Patroni + etcd; pgBackRest; panel on three servers (~1 week).
5. DNS names per entry group with health checks; Mihomo subscription (~4 days).

## Open

* A second server in the home country (needed for stage 4 and for any home-entry failover).
* A DNS provider with health checks and an API.
* Mihomo with AmneziaWG obfuscation, tried in practice before stage 5.
* etcd has 2 of 3 members abroad: when the home country is cut off, the primary moves abroad and the
  panel at home cannot write. A second home server as the third etcd member keeps it home.
