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
