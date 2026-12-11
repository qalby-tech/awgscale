# Status: what is done, what is planned

Updated 2026-12-11. The design of the multi-entry work is in [multi-entry.md](multi-entry.md), today's
layout in [architecture.md](architecture.md). Server addresses and names stay out of this file.

## Live today

* **Cascade.** One entry in the home country, two edges abroad (an exit and an entry for people
  abroad). The third exit, the exit-only server, is out of the rotation since 12-11 — its server
  stopped answering on 12-10 and the question of giving it up is open. Every exit runs its node agent
  in apply mode (stage 1 of multi-entry).
* **One config for everyone** (stage 2b). The users' one name is answered by geo DNS on three
  responders (the entry and the two edges). An asker in the home country gets the entry, anyone else
  gets the edges. The entry's own /24 counts as home. The Cloudflare Worker edge-watch is gone; the
  edges answer for themselves.
* **Panel.** New look (Geist, tabs in the top bar), the «Сеть» canvas with ordered rules (exit, direct,
  block, off), the Servers page with each exit's agent and role.
* **Per user.** Own protection level, own route (smart or all traffic) with its own DNS upstreams, a
  pinned exit or auto.
* **Blocking.** A block group for the voice assistant and the data collection of a large home-country
  vendor (its assistant, ad and metrics hosts). The AI group for one vendor gained the hosts its
  assistant now uses.
* **Apps.** 0.1.18: Windows installer and Android APK from CI (prerelease `app-latest`); iOS builds
  for the simulator only.

## Done since 2026-12-04 (branch app-client)

| Date | What |
|---|---|
| 12-04 | Geo DNS: responder, control state, edge DNS part, the geodns container; one config for everyone |
| 12-05 | `ops/switch-entry.sh` moves the entry's name-server record once the name is delegated |
| 12-05 | edge-watch Worker and its records removed |
| 12-05 | Geo DNS: the home entry's own /24 counts as home (deployed) |
| 12-08 | Linux SDK: `device::Device` in `app/core` is the entry point (README, example) |
| 12-08 | `qalby-client` (`app/cli`): join, up, down, status, net, location, protect, route, autostart, forget, `--json` |
| 12-08 | The tunnel answers inbound connections around itself: SSH survives a full tunnel, kill switch too |
| 12-08 | `awgscale-cli` .deb without a window (`app/build.sh cli`), `awgscale-connect.service` for autostart |
| 12-09 | Panel: «Выключить / Включить» in an exit's menu takes it out of the rotation |
| 12-09 | `qalby` owner commands: exits, exit on/off, people, pause, resume, remove --yes, invite, mode, rules, rule, journal |
| 12-09 | `qalby-client.exe` in the Windows installer; data directory per platform (%APPDATA% on Windows) |
| 12-09 | `app/tests/deb.sh`: the headless .deb under real systemd (14 checks); upgrade keeps autostart, removal leaves systemd clean |
| 12-11 | Panel with «Выключить / Включить» deployed (only the panel container switched; the server's code had not changed since 12-05) |
| 12-11 | The exit-only server taken out of the rotation (weights 67/0/33, its share to the largest exit): its server stopped answering on 12-10 03:14 MSK — tunnel, SSH and the node agent all silent; the self-test checked to not depend on it |

Tests at the last commit: app tunnel 55/55, app deb 14/14, app core 70, app UI 58, panel browser
130/130.

## Load (week to 2026-12-09)

* All users together: p95 14 Mbit/s, peak 140 Mbit/s, 420 GB a week.
* Load average p95: entry 2.7 (2 CPU, mostly panel and database), exits 1.3, 1.2 and 0.15.
* Conclusion: the two edges carry everything without the exit-only server. The open question is the
  hosting plans' monthly traffic (about +1 TB a month on the remaining two).

## Planned

### Waiting for the owner's yes

* The exit-only server is out of the rotation (taken off 12-11, reversible). Ask the hoster what
  happened to it (it stopped answering on 12-10), then decide: give it up or keep it as a cold spare.
  It still holds an old standalone AmneziaWG container; the self-test does not depend on it.

### SDK and apps

* First Windows CI run with `qalby-client.exe` in the installer.
* `qalby join <invitation link>` is not covered by a test: the stand-in cannot issue invitations.
* Upgrading from 0.1.18 turns autostart off once (the old package's prerm).
* Windows: IPv6 without the kill switch goes around the tunnel; a full tunnel to a remote server is
  proven only on the owner's VM.
* iOS: simulator only, no store account (owner's choice).

### Network

* A second entry in the home country (multi-entry stage 3: shared `force_exit`, Patroni, pgBackRest
  on every server).
* Widen the users' tunnel subnet from /24 to /22.
* Rules for some groups only (stage 3 D): AdGuard `$client` for block, per-rule sets in watch for exit
  and direct; needs a watch deploy.
* The model-hub site list: abroad or not, still undecided.
* Per-exit throughput history in Prometheus (today only per-user bytes and load).

### Panel

* Mobile panel (step 4).
* Drag-to-connect edits on the canvas.
