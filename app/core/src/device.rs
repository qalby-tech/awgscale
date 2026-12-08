//! This device in its network: what every app does with it, in one place. It is the
//! SDK's entry point: the desktop and phone apps and the command line (app/cli) all
//! go through it.
//!
//! ```no_run
//! # async fn example() -> Result<(), awgscale_client::Error> {
//! use awgscale_client::api::Destination;
//! use awgscale_client::device::Device;
//!
//! let device = Device::on_computer(Device::usual_directory()?);
//! device.join("https://vpn.example.net/i/AbCdEf123456", "build-server").await?;
//! device.up()?;                                  // blocks until the server answers
//! for exit in device.exits().await? {
//!     println!("{} {} {}", exit.index, exit.name, if exit.up { "up" } else { "down" });
//! }
//! device.choose(Destination::Exit(2)).await?;
//! # Ok(()) }
//! ```
//!
//! The tunnel calls (`up`, `down`, `report`) block, up to a minute: an async program runs
//! them on a blocking thread.

use std::path::PathBuf;
use std::sync::Arc;

use crate::api::{AppClient, Destination, Exit, FilterWish, Me, Route};
use crate::error::Error;
use crate::invite::InvitationClient;
use crate::join::JoinLink;
use crate::profile::{FileStore, NetworkKind, Profile, ProfileStore};
use crate::service::ServiceTunnel;
use crate::settings::{DeviceSettings, SettingsFile};
use crate::tunnel::{Tunnel, TunnelReport, TunnelState};

/// The app's identifier: its data directory on a computer is named after it (Tauri's app data directory).
pub const APP_IDENTIFIER: &str = "tech.qalby.awgscale";
/// Another data directory, given by the person (a server's root may keep its network in /var/lib/awgscale).
pub const DIRECTORY_VARIABLE: &str = "AWGSCALE_DIR";

/// A device: where its network is kept, its settings, and its tunnel.
pub struct Device {
    store: FileStore,
    settings: SettingsFile,
    tunnel: Arc<dyn Tunnel>,
}

impl Device {
    /// `directory` holds the network (the profile, with the device's private key) and the settings.
    pub fn new(directory: PathBuf, tunnel: Arc<dyn Tunnel>) -> Self {
        Self { store: FileStore::new(directory.clone()), settings: SettingsFile::new(directory), tunnel }
    }

    /// A computer's device: the service `qalby daemon` holds the tunnel.
    pub fn on_computer(directory: PathBuf) -> Self {
        Self::new(directory, Arc::new(ServiceTunnel::usual()))
    }

    /// The directory the desktop app uses for this person ($XDG_DATA_HOME or ~/.local/share, then the
    /// app's identifier), unless AWGSCALE_DIR names another: the window and the command line share it.
    pub fn usual_directory() -> Result<PathBuf, Error> {
        if let Some(given) = std::env::var_os(DIRECTORY_VARIABLE).filter(|given| !given.is_empty()) {
            return Ok(PathBuf::from(given));
        }
        let data = std::env::var_os("XDG_DATA_HOME")
            .filter(|data| !data.is_empty())
            .map(PathBuf::from)
            .or_else(|| std::env::var_os("HOME").filter(|home| !home.is_empty()).map(|home| PathBuf::from(home).join(".local/share")))
            .ok_or(Error::Storage)?;
        Ok(data.join(APP_IDENTIFIER))
    }

    pub fn tunnel(&self) -> Arc<dyn Tunnel> {
        Arc::clone(&self.tunnel)
    }

    pub fn store(&self) -> &dyn ProfileStore {
        &self.store
    }

    /// The network this device is in, if any.
    pub fn profile(&self) -> Result<Option<Profile>, Error> {
        self.store.load()
    }

    /// The network this device is in; refused when it is in none.
    pub fn saved(&self) -> Result<Profile, Error> {
        self.store.load()?.ok_or(Error::Refused("Устройство ещё не в сети".to_owned()))
    }

    /// Joins by what the person gave: an invitation link becomes a user of its own named `device_name`;
    /// anything else is taken as a connection given by hand (an Amnezia key, an AmneziaWG config).
    pub async fn join(&self, given: &str, device_name: &str) -> Result<Profile, Error> {
        match JoinLink::parse(given.trim()) {
            Ok(link) => {
                let client = InvitationClient::new(&link)?;
                crate::join(&client, &link, device_name, &self.store).await
            }
            Err(Error::BadLink) => crate::import(given, &self.store),
            Err(other) => Err(other),
        }
    }

    /// Leaves the network on this device: the tunnel goes down and the profile, with its key, is removed.
    pub fn forget(&self) -> Result<(), Error> {
        self.tunnel.down()?;
        self.store.forget()
    }

    pub fn settings(&self) -> DeviceSettings {
        self.settings.load()
    }

    pub fn save_settings(&self, settings: &DeviceSettings) -> Result<(), Error> {
        self.settings.save(settings)
    }

    /// Brings the network's tunnel up with the device's settings; blocks until the server answered.
    pub fn up(&self) -> Result<TunnelReport, Error> {
        let profile = self.saved()?;
        self.tunnel.up(&profile.conf, self.settings.load().tunnel_options())?;
        Ok(self.tunnel.report())
    }

    pub fn down(&self) -> Result<TunnelReport, Error> {
        self.tunnel.down()?;
        Ok(self.tunnel.report())
    }

    pub fn report(&self) -> TunnelReport {
        self.tunnel.report()
    }

    /// The network's app API: a connection given by hand has one only once its server answered as an
    /// awgscale network (`discover`).
    pub fn api(&self) -> Result<AppClient, Error> {
        let profile = self.saved()?;
        AppClient::at(profile.api_base().ok_or(Error::NoPanel)?)
    }

    /// A request to the app API that found nobody: outside the tunnel that is expected; inside it the
    /// server does not have the app API yet, and the person is told that, not to connect.
    pub fn asked<T>(&self, answer: Result<T, Error>) -> Result<T, Error> {
        match answer {
            Err(Error::OutsideTunnel) if self.tunnel.state() == TunnelState::Up => Err(Error::NoAppApi),
            other => other,
        }
    }

    pub async fn me(&self) -> Result<Me, Error> {
        let client = self.api()?;
        self.asked(client.me().await)
    }

    pub async fn exits(&self) -> Result<Vec<Exit>, Error> {
        let client = self.api()?;
        self.asked(client.exits().await)
    }

    pub async fn choose(&self, destination: Destination) -> Result<(), Error> {
        let client = self.api()?;
        self.asked(client.choose(destination).await)
    }

    pub async fn choose_filter(&self, wish: FilterWish) -> Result<(), Error> {
        let client = self.api()?;
        self.asked(client.choose_filter(wish).await)
    }

    pub async fn choose_route(&self, route: Route) -> Result<(), Error> {
        let client = self.api()?;
        self.asked(client.choose_route(route).await)
    }

    /// A connection given by hand, its tunnel up: does an awgscale network answer behind it? What is found
    /// is kept, and a network once found stays (a slow link or a server being updated must not take it
    /// away); only what answers updates it. The profile as it is now comes back.
    pub async fn discover(&self, loopback: bool) -> Result<Profile, Error> {
        let asked = self.saved()?;
        if asked.kind != NetworkKind::Manual || self.tunnel.state() != TunnelState::Up {
            return Ok(asked);
        }
        let found = crate::discover(&asked, loopback).await;
        // the person may have removed the connection, or given another, while the server was asked
        let mut now = self.saved()?;
        if let Some(found) = found.filter(|found| now == asked && now.panel.as_ref() != Some(found)) {
            now.panel = Some(found);
            self.store.save(&now)?;
        }
        Ok(now)
    }
}
