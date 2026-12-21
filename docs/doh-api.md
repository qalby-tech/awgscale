# DoH codes API (for the shop)

The panel serves `/api/doh/…` to the world (Traefik, 30 requests a minute). Every request carries the
key from `/opt/vpn-stack/panel-data/.doh-key` (made on the panel's first start):

    Authorization: Bearer <key>

Through this API only the codes made through it are seen; the admin's codes from the panel are not
there (404). A refusal is `{"ok": false, "error": "…"}`: 400 for a request that does not fit,
401 without the key, 404 for a code that is not the shop's, 400 when the server refuses a change
(a name already taken, say), 502 when the list cannot be read.

| Method and path | Body | Does |
|---|---|---|
| `GET /api/doh/codes[?customer=tg:42]` | | The shop's codes (all, or one buyer's) |
| `GET /api/doh/codes/{name}` | | One code |
| `POST /api/doh/issue` | `{"name", "customer"?, "days"? \| "expires"?, "ip_limit"?}` | A new code; the answer has `token` and `doh_url` |
| `PATCH /api/doh/codes/{name}` | any of `{"customer", "expires" \| "extend_days", "ip_limit"}` | Only the keys sent change; `null` clears (for ever, nobody, any number) |
| `POST /api/doh/codes/{name}/close` | | Stops working at once; the record and its counters stay |
| `POST /api/doh/codes/{name}/open` | | Works again |
| `POST /api/doh/codes/{name}/extend` | `{"days"}` | Days added to the end; from now when it is already over |
| `GET /api/doh/codes/{name}/usage` | | Use by day (UTC), the last 90 days |
| `DELETE /api/doh/codes/{name}` | | Removed with its counters |

Fields:

* `name`: latin letters, digits, `_` and `-`, up to 32, unique among all codes.
* `customer`: the shop's own reference, `[A-Za-z0-9_.:@-]{1,64}` (e.g. `tg:123456789`).
* `days` 1–3660, or `expires`: a moment with its time zone (`2027-03-21T00:00:00+03:00`).
* `ip_limit` 1–100: how many addresses may use the code within the gate's admission window
  (6 hours); one more is refused until an address falls out of the window. None: any.
  Phones change addresses between Wi-Fi and mobile data, and carriers share addresses between
  subscribers: a limit of 2–3 per device is the sensible floor.

A code in the list: `name`, `token`, `doh_url`, `state` (`active` · `closed` · `expired`), `closed`,
`expires`, `customer`, `ip_limit`, `created` (Unix seconds), `last` (Unix seconds of the last
request), `queries` (all time), `ips` (how many addresses within the window),
`admitted` (the proxy lets its address through now), `up`, `down` (bytes the proxy carried).

`up` and `down` are approximate: the proxy sees only an address, and an address shared by two codes
counts for the one that used it last. A closed or expired code, or one more address than
`ip_limit` allows, is answered as by a plain resolver: names resolve, nothing is unblocked, and
the addresses it had admitted to the proxy lose that for new connections at once (a connection
already open runs on until it closes). Only a code that does not exist gets 404.

Android's built-in "Private DNS" takes a host name (DoT), not a DoH address with a code in its path:
on Android the code needs an app that speaks DoH (Intra, Chrome, our app).
