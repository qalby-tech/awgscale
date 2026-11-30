# Multi-entry: every server an entry, an exit, or both

Status: approved design (2026-11-30), not started. Today's layout is in [architecture.md](architecture.md).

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

## Stage 1: agents and desired state (~2 weeks)

The agent already compiles the settings into files that the kernel side reads without the database
(`cascade.conf`, the lists, the pins). That set, versioned, is the desired state; no new mechanism.

1. **State bundle.** The controller (today's agent on the home entry) compiles, per server, a bundle:
   the compiled files for that server's role plus a version (hash of the content) and the schema
   version. Stored in Postgres; the last good bundle per server is kept.
2. **Node agent.** A small agent on every server (one image, role from its settings): pulls its
   bundle over the mesh (mTLS, a certificate per server issued by the controller), writes the files
   atomically, runs the same apply code as `watch`, reports the applied version, health and load.
   It keeps the last bundle on disk and works from it when the controller is unreachable.
3. **Exits under agents.** `exits` keeps SSH only for installing a new server (install the agent,
   issue its certificate). Day-to-day changes to an exit go through its agent.
4. **Controller API.** `GET /v1/bundle/<server>?since=<version>` (long poll), `POST /v1/report`.
   The panel shows each server's applied version and the time of its last report.
5. **Rollout.** One server at a time with a check after each (`ops/reboot-entry.sh check` grows a
   per-server variant); the home entry first runs the node agent beside the old path in read-only
   mode and compares results before it takes over.

Tests: bundle compile per role (golden files), node agent apply/idempotence/offline start in a
container, a two-exit staging stack (`tests/stack.sh`) with the controller stopped mid-run.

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
