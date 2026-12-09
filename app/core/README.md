# awgscale-client — the SDK

The Rust crate every awgscale app is built on: the desktop and phone apps and the
command line (`qalby`). A program that uses it does what the apps do: joins a
network, brings its tunnel up, asks the network about itself and changes this
device's choices.

| What | Where |
|---|---|
| This device in its network: join, up, down, the exits, the protection, the route | `device::Device` |
| An invitation link and what it is for | `join::JoinLink`, `invite::InvitationClient` |
| A connection given by hand: an Amnezia key `vpn://…`, its QR code, an AmneziaWG config | `manual` |
| The app API inside the tunnel (`http://172.16.17.1:8088/app/api/`) | `api::AppClient` |
| The owner's part of it | `owner` |
| The tunnel of a computer: the service `qalby daemon` | `service::ServiceTunnel` |
| What can go wrong, in words to show (Russian or English: `lang::set`) | `Error` |

## Start

```toml
[dependencies]
awgscale-client = { git = "https://github.com/qalby-tech/awgscale", branch = "app-client" }
tokio = { version = "1", features = ["rt", "macros"] }
```

```rust
use awgscale_client::api::Destination;
use awgscale_client::device::Device;

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), awgscale_client::Error> {
    let device = Device::on_computer(Device::usual_directory()?);
    device.join("https://vpn.example.net/i/AbCdEf123456", "build-server").await?;
    device.up()?; // blocks until the server answers (up to a minute)
    for exit in device.exits().await? {
        println!("{} {}", exit.index, exit.name);
    }
    device.choose(Destination::Exit(2)).await?;
    Ok(())
}
```

`examples/exits.rs` does the same with the network already joined.

## What a program needs on the machine

* The service: the package `awgscale-cli` (no window) or `awgscale` (the app); `qalby daemon`
  runs as root under systemd and holds the tunnel. Its socket `/run/awgscale/control.sock`
  answers root and the group `awgscale`; the package puts the person who installed it in that
  group. `AWGSCALE_SOCKET` names another socket.
* The network is kept in `$XDG_DATA_HOME/tech.qalby.awgscale` (or `~/.local/share/…`),
  `network.json` readable by its user only, the device's private key in it; the app and `qalby`
  of the same person share it. `AWGSCALE_DIR` names another directory.
* The tunnel calls (`Device::up`, `down`, `report`) block: an async program runs them with
  `spawn_blocking`.

## The command line

`qalby` (app/qalby, Go) keeps the service's own commands and hands the network's to
`qalby-client` (app/cli), which is this crate's `Device`:

```
qalby join <link | vpn://key | file | -> [--name <device>]
qalby up | down | status | net | forget
qalby location [auto | <number> | <name> | <country>]
qalby protect [auto | std | off | kids | pro | proplus | ultimate]
qalby route [smart | all]
qalby autostart [on | off]        root: the network joined as root up at boot
```

The owner of the network, from the owner's device:

```
qalby exits | exit <number | name> on|off       off: its people go to the other exits
qalby people [<group> | none] | pause <name>... | resume <name>... | remove <name>... --yes
qalby invite [--group <group>] [--uses 1-10] [--days 1-30]
qalby mode [list | foreign] | rules | rule <rule> exit|direct|block|off | journal
```

`--json` after any of them: the answer as JSON for a program; a failure is one line on
stderr and code 1, a command it does not know code 2. On a server reached by SSH the
tunnel answers connections that came in by another interface the way they came: SSH
stays up when the VPN goes on.
