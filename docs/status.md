# Status: what is done, what is planned

Updated 2026-12-11. The design of the multi-entry work is in [multi-entry.md](multi-entry.md), today's
layout in [architecture.md](architecture.md). Server addresses and names stay out of this file.

## Live today

* **Cascade.** One entry in the home country, two edges abroad (an exit and an entry for people
  abroad). The third exit, the exit-only server, was removed on 12-11: its server stopped answering on
  12-10 and the owner stopped paying for it, so it is no longer part of the cascade. Every remaining
  exit runs its node agent in apply mode (stage 1 of multi-entry).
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
| 12-11 | The exit-only server removed from the cascade entirely: its server stopped answering on 12-10 03:14 MSK and the owner stopped paying for it; its share went to the edges (now 67/33), the self-test checked to not depend on it |
| 12-11 | Agent: the exit-line regex reads the edge role, so edge exits now count in the working-check, the shares view and group pinning (they were invisible to all three before) |
| 12-18 | The site probe sees edge exits too (same regex fix); deployed with the agent. Rule group «Авиакомпании» (abroad) on the live server: an airline's check-in refuses the entry's hosting address |
| 12-21 | Android's Private DNS: each code's host name <label>.<DOT_ZONE>, DNS-over-TLS on 853 ended by the gate; the zone is delegated once to the entry's name server alone and answered by geodns, which also takes Traefik's DNS-01 values (httpreq): the wildcard certificate needs no DNS provider's token. Shop page /shop/ (also the bot's Mini App), step pictures, shorter setup texts. Deployed 12-21, DoT checked end to end from outside with a throwaway code (open, closed, deleted); no real Android phone yet |
| 12-21 | Shop: a QR code of the wallet with each USDT order; a transfer counts only when a second node (another operator) sees it too; Telegram Stars (XTR invoices, pre-checkout check, /paysupport, /terms). Deployed 12-21; no real payment yet |
| 12-21 | DoH codes API for a shop (`docs/doh-api.md`): close, reopen, end date, extend, buyer, address limit, use by day; the shop sees only its own codes. Deployed (agent, smartdns, panel), checked end to end with a throwaway code |
| 12-21 | A closed, expired or over-limit code gets plain DNS answers (no unblocking) instead of 404. Deployed |
| 12-21 | The shop in the admin's bot: everyone but the admin who writes to it privately may buy a smart-DNS code for USDT (BEP-20) on BNB Smart Chain; orders in Postgres (`shop_orders`), an exact amount per order, payments found on the chain after 15 confirmations, the code issued or extended in the same transaction; `/shop`, `/paid` for the admin. Deployed 12-21 as «Тут и там» (name, texts, setup per device incl. routers); `SHOP_WALLET` lives in `site.env` (the deploy writes the stack's .env anew). No real purchase yet |
| 12-23 | USDT: every buyer pays to an address of their own from the till contract (`contracts/src/Till.sol`; no owner, no upgrade, pays only the shop's wallet), so any number may pay the same round sum at once; what a buyer sends adds up, 0.5 USDT may be missing; `/collect` and `/shop/till` gather the money by a transaction signed in the admin's wallet. `SHOP_SECRET` (site.env) must never change. Codes stay locked until a payment commits: two payments at once could lose a code before. Run end to end on a local chain with the real USDT code; the contract is neither published nor audited, nothing of this is deployed |

Tests at the last commit: app tunnel 55/55, app deb 14/14, app core 70, app UI 58, panel browser
130/130.

## Load (week to 2026-12-09)

* All users together: p95 14 Mbit/s, peak 140 Mbit/s, 420 GB a week.
* Load average p95: entry 2.7 (2 CPU, mostly panel and database), exits 1.3, 1.2 and 0.15.
* Conclusion: the two edges carry everything without the exit-only server. The open question is the
  hosting plans' monthly traffic (about +1 TB a month on the remaining two).

### Sites: what goes by a group

* Every group of «Сайты» is marked VPN, DNS or both (no mark stored: both). `side` in the stored rule.
* The DNS without VPN has a list of its own (`lists/domains-exit.txt`, `Routing.share`): the groups that are
  not only the VPN's. A change of it alone never restarts the VPN's resolver.
* Live; the groups not meant for the DNS are marked VPN only.

### Netflix over IPv6

* Netflix takes both exits' IPv4 for a proxy and hides licensed titles; the first exit's IPv6 it does not (its
  catalogue there is the German one).
* For the groups in `NETFLIX_RELAY_GROUPS` the blocker answers Netflix's names with the relay's address
  (`agent/block`); «Сайты» sends that address abroad; the relay (`stack/netflix-relay`) goes on over IPv6.
* Keep it to a few people: many accounts on one address is what gets it marked.

## Planned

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
