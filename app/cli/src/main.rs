//! qalby-client — the network's side of the command line. `qalby` (app/qalby) keeps the
//! service's own commands and hands these to it as they are:
//!
//! ```text
//! qalby join <link | vpn://key | file | -> [--name <device>]
//! qalby up | down | status | net | forget
//! qalby location [auto | <number> | <name> | <country>]
//! qalby protect [auto | std | off | kids | pro | proplus | ultimate]
//! qalby route [smart | all]
//! qalby autostart [on | off]
//!
//! the owner of the network:
//! qalby exits | exit <exit> on|off
//! qalby people [<group>] | pause <name>… | resume <name>… | remove <name>… --yes
//! qalby invite [--group <group>] [--uses <1–10>] [--days <1–30>]
//! qalby mode [list | foreign] | rules | rule <rule> exit|direct|block|off | journal
//! ```
//!
//! `--json` anywhere: the answer as JSON on stdout, for a program. A failure is one line on
//! stderr and exit code 1; a command it does not know, 2. Everything is done through
//! `awgscale_client::device::Device`, as the apps do it.

mod output;

use std::io::Read;
use std::process::ExitCode;

use awgscale_client::api::{Destination, Exit, Filter, FilterWish, Route};
use awgscale_client::device::Device;
use awgscale_client::invite::is_device_name;
use awgscale_client::lang::{self, say, Language};
use awgscale_client::owner::{InvitationWish, Mode, Network, OwnerExit, RuleChange, Way};
use awgscale_client::profile::NetworkKind;
use awgscale_client::Error;

use output::Output;

const JSON_FLAG: &str = "--json";
const NAME_FLAG: &str = "--name";
const GROUP_FLAG: &str = "--group";
const USES_FLAG: &str = "--uses";
const DAYS_FLAG: &str = "--days";
const YES_FLAG: &str = "--yes";
/// How many devices an invitation lets in, and for how many days, unless told.
const USUAL_USES: u32 = 1;
const USUAL_DAYS: u32 = 7;
const USES_LIMIT: u32 = 10;
const DAYS_LIMIT: u32 = 30;
/// The people in no group, as the server names them.
const NO_GROUP: &str = "none";
const STDIN: &str = "-";
const AUTO: &str = "auto";
const ON: &str = "on";
const OFF: &str = "off";
const INPUT_LIMIT: u64 = 64 * 1024;
const USAGE_CODE: u8 = 2;
const FAILED_CODE: u8 = 1;
/// The unit that brings the network up when the machine starts (app/shell/packaging).
const CONNECT_UNIT: &str = "awgscale-connect.service";
const HOSTNAME_FILE: &str = "/proc/sys/kernel/hostname";
const FALLBACK_DEVICE_NAME: &str = "computer";
const DEVICE_NAME_LIMIT: usize = 32;
const RUSSIAN_PREFIX: &str = "ru";
const LANGUAGE_VARIABLES: [&str; 3] = ["LC_ALL", "LC_MESSAGES", "LANG"];

enum Command {
    Join { given: String, name: Option<String> },
    Up,
    Down,
    Status,
    Net,
    Location(Option<String>),
    Protect(Option<String>),
    Route(Option<String>),
    Autostart(Option<bool>),
    Forget,
    Exits,
    SwitchExit { exit: String, on: bool },
    People(Option<String>),
    Pause { names: Vec<String>, on: bool },
    Remove(Vec<String>),
    Invite { group: Option<String>, uses: u32, days: u32 },
    Mode(Option<Mode>),
    Rules,
    Rule { rule: String, way: Way },
    Journal,
}

/// The flags a command may be given, taken out of its words.
struct Flags {
    name: Option<String>,
    group: Option<String>,
    uses: Option<String>,
    days: Option<String>,
    yes: bool,
}

impl Flags {
    fn take(arguments: &mut Vec<String>) -> Option<Self> {
        let yes = take_flag(arguments, YES_FLAG);
        Some(Self {
            name: take_value(arguments, NAME_FLAG)?,
            group: take_value(arguments, GROUP_FLAG)?,
            uses: take_value(arguments, USES_FLAG)?,
            days: take_value(arguments, DAYS_FLAG)?,
            yes,
        })
    }

    fn none(&self) -> bool {
        self.name.is_none() && self.group.is_none() && self.uses.is_none() && self.days.is_none() && !self.yes
    }
}

/// A whole number within 1..=limit, or what is usual when not given.
fn count(given: Option<String>, usual: u32, limit: u32) -> Option<u32> {
    match given {
        None => Some(usual),
        Some(text) => text.parse::<u32>().ok().filter(|value| (1..=limit).contains(value)),
    }
}

fn word<T: serde::de::DeserializeOwned>(text: &str) -> Option<T> {
    serde_json::from_value(serde_json::Value::String(text.to_ascii_lowercase())).ok()
}

enum Failure {
    Usage,
    Failed(Error),
}

impl From<Error> for Failure {
    fn from(error: Error) -> Self {
        Self::Failed(error)
    }
}

fn main() -> ExitCode {
    lang::set(language_of_environment());
    let mut arguments: Vec<String> = std::env::args().skip(1).collect();
    let json = take_flag(&mut arguments, JSON_FLAG);
    let output = Output::new(json);
    let command = match parse(arguments) {
        Some(command) => command,
        None => return usage(),
    };
    let runtime = match tokio::runtime::Builder::new_current_thread().enable_all().build() {
        Ok(runtime) => runtime,
        Err(_) => return failed(&Error::Refused("сбой".to_owned())),
    };
    match runtime.block_on(run(command, &output)) {
        Ok(()) => ExitCode::SUCCESS,
        Err(Failure::Usage) => usage(),
        Err(Failure::Failed(error)) => failed(&error),
    }
}

fn language_of_environment() -> Language {
    let named = LANGUAGE_VARIABLES.iter().find_map(|variable| std::env::var(variable).ok().filter(|value| !value.is_empty()));
    match named {
        Some(value) if value.to_ascii_lowercase().starts_with(RUSSIAN_PREFIX) => Language::Russian,
        _ => Language::English,
    }
}

fn take_flag(arguments: &mut Vec<String>, flag: &str) -> bool {
    let before = arguments.len();
    arguments.retain(|argument| argument != flag);
    arguments.len() != before
}

fn take_value(arguments: &mut Vec<String>, flag: &str) -> Option<Option<String>> {
    let Some(place) = arguments.iter().position(|argument| argument == flag) else {
        return Some(None);
    };
    if place + 1 >= arguments.len() {
        return None;
    }
    let value = arguments.remove(place + 1);
    arguments.remove(place);
    Some(Some(value))
}

fn parse(mut arguments: Vec<String>) -> Option<Command> {
    if arguments.is_empty() {
        return None;
    }
    let flags = Flags::take(&mut arguments)?;
    if arguments.is_empty() {
        return None;
    }
    let verb = arguments.remove(0);
    if verb != "join" && verb != "invite" && verb != "remove" && !flags.none() {
        return None;
    }
    let name = flags.name.clone();
    let one = |arguments: Vec<String>| -> Option<Option<String>> {
        match arguments.len() {
            0 => Some(None),
            1 => arguments.into_iter().next().map(Some),
            _ => None,
        }
    };
    let bare = |arguments: &Vec<String>, name: &Option<String>| arguments.is_empty() && name.is_none();
    match verb.as_str() {
        "join" if arguments.len() == 1 => Some(Command::Join { given: arguments.remove(0), name }),
        "up" if bare(&arguments, &name) => Some(Command::Up),
        "down" if bare(&arguments, &name) => Some(Command::Down),
        "status" if bare(&arguments, &name) => Some(Command::Status),
        "net" if bare(&arguments, &name) => Some(Command::Net),
        "forget" if bare(&arguments, &name) => Some(Command::Forget),
        "location" if name.is_none() => one(arguments).map(Command::Location),
        "protect" if name.is_none() => one(arguments).map(Command::Protect),
        "route" if name.is_none() => one(arguments).map(Command::Route),
        "autostart" if name.is_none() => match one(arguments)? {
            None => Some(Command::Autostart(None)),
            Some(word) if word == ON => Some(Command::Autostart(Some(true))),
            Some(word) if word == OFF => Some(Command::Autostart(Some(false))),
            Some(_) => None,
        },
        "exits" if arguments.is_empty() => Some(Command::Exits),
        "exit" if arguments.len() == 2 => {
            let on = match arguments[1].as_str() {
                ON => true,
                OFF => false,
                _ => return None,
            };
            Some(Command::SwitchExit { exit: arguments.remove(0), on })
        }
        "people" => one(arguments).map(Command::People),
        "pause" | "resume" if !arguments.is_empty() => Some(Command::Pause { names: arguments, on: verb == "pause" }),
        "remove" if !arguments.is_empty() && flags.yes && flags.name.is_none() && flags.group.is_none() => Some(Command::Remove(arguments)),
        "invite" if arguments.is_empty() && flags.name.is_none() && !flags.yes => Some(Command::Invite {
            group: flags.group,
            uses: count(flags.uses, USUAL_USES, USES_LIMIT)?,
            days: count(flags.days, USUAL_DAYS, DAYS_LIMIT)?,
        }),
        "mode" => match one(arguments)? {
            None => Some(Command::Mode(None)),
            Some(text) if text.eq_ignore_ascii_case("list") => Some(Command::Mode(Some(Mode::List))),
            Some(text) if text.eq_ignore_ascii_case("foreign") => Some(Command::Mode(Some(Mode::Foreign))),
            Some(_) => None,
        },
        "rules" if arguments.is_empty() => Some(Command::Rules),
        "rule" if arguments.len() == 2 => {
            let way = word(&arguments[1])?;
            Some(Command::Rule { rule: arguments.remove(0), way })
        }
        "journal" if arguments.is_empty() => Some(Command::Journal),
        _ => None,
    }
}

fn usage() -> ExitCode {
    eprintln!(
        "usage: qalby join <link | vpn://key | file | -> [--name <device>] | up | down | status | net\n             \
         | location [auto | <exit>] | protect [auto | <level>] | route [smart | all]\n             \
         | autostart [on | off] | forget\n       \
         qalby exits | exit <exit> on|off | people [<group>] | pause|resume <name>...\n             \
         | remove <name>... --yes | invite [--group <group>] [--uses <n>] [--days <n>]\n             \
         | mode [list | foreign] | rules | rule <rule> exit|direct|block|off | journal   [--json]"
    );
    ExitCode::from(USAGE_CODE)
}

fn failed(error: &Error) -> ExitCode {
    eprintln!("qalby: {error}");
    ExitCode::from(FAILED_CODE)
}

async fn run(command: Command, output: &Output) -> Result<(), Failure> {
    let device = Device::on_computer(Device::usual_directory()?);
    match command {
        Command::Join { given, name } => join(&device, &given, name, output).await,
        Command::Up => up(device, output).await,
        Command::Down => {
            let report = blocking(move || device.down()).await?;
            output.tunnel(&report);
            Ok(())
        }
        Command::Status => {
            let profile = device.profile()?.map(|profile| profile.shown());
            let report = blocking(move || Ok(device.report())).await?;
            output.status(profile.as_ref(), &report);
            Ok(())
        }
        Command::Net => {
            let me = device.me().await?;
            output.me(&me);
            Ok(())
        }
        Command::Location(None) => {
            let exits = device.exits().await?;
            let me = device.me().await?;
            output.exits(&exits, &me.exit);
            Ok(())
        }
        Command::Location(Some(wanted)) => {
            let destination = destination(&wanted, &device.exits().await?)?;
            device.choose(destination).await?;
            output.done(&say("Выход выбран", "Exit chosen"));
            Ok(())
        }
        Command::Protect(None) => {
            let me = device.me().await?;
            output.filter(me.filter.as_ref());
            Ok(())
        }
        Command::Protect(Some(wanted)) => protect(&device, &wanted, output).await,
        Command::Route(None) => {
            let me = device.me().await?;
            output.route(me.route.as_ref());
            Ok(())
        }
        Command::Route(Some(wanted)) => route(&device, &wanted, output).await,
        Command::Autostart(wanted) => autostart(&device, wanted, output),
        Command::Forget => {
            blocking(move || device.forget()).await?;
            output.done(&say("Устройство вышло из сети", "The device left the network"));
            Ok(())
        }
        Command::Exits => {
            output.owner_exits(&device.network().await?);
            Ok(())
        }
        Command::SwitchExit { exit, on } => {
            let index = owner_exit(&exit, &device.network().await?.exits)?;
            device.switch_exit(index, on).await?;
            output.done(&if on {
                say("Выход включён", "The exit is on")
            } else {
                say("Выход выключен", "The exit is off")
            });
            Ok(())
        }
        Command::People(group) => {
            let group = match group {
                Some(group) => Some(group_id(&group, &device.network().await?)?),
                None => None,
            };
            output.people(&device.people(group.as_deref()).await?);
            Ok(())
        }
        Command::Pause { names, on } => {
            device.pause(&names, on).await?;
            output.done(&if on { say("Приостановлено", "Paused") } else { say("Возобновлено", "Resumed") });
            Ok(())
        }
        Command::Remove(names) => {
            device.remove(&names).await?;
            output.done(&say("Удалено", "Removed"));
            Ok(())
        }
        Command::Invite { group, uses, days } => {
            let group = match group {
                Some(group) => Some(group_id(&group, &device.network().await?)?).filter(|id| id != NO_GROUP),
                None => None,
            };
            let invitation = device.invite(&InvitationWish { group, uses, days }).await?;
            output.invitation(&invitation);
            Ok(())
        }
        Command::Mode(None) => {
            output.mode(device.network().await?.mode);
            Ok(())
        }
        Command::Mode(Some(mode)) => {
            device.set_mode(mode).await?;
            output.done(&say("Режим выбран", "Mode chosen"));
            Ok(())
        }
        Command::Rules => {
            output.rules(&device.network().await?);
            Ok(())
        }
        Command::Rule { rule, way } => {
            let network = device.network().await?;
            let id = rule_id(&rule, &network)?;
            device.route_rules(&[RuleChange { rule: id, route: Some(way), groups: None }], &network.rules_v).await?;
            output.done(&say("Правило изменено", "Rule changed"));
            Ok(())
        }
        Command::Journal => {
            output.journal(&device.journal().await?);
            Ok(())
        }
    }
}

/// An exit of the owner's list named by its number or its name.
fn owner_exit(wanted: &str, exits: &[OwnerExit]) -> Result<u32, Error> {
    exits
        .iter()
        .find(|exit| wanted.parse::<u32>().is_ok_and(|index| index == exit.index) || exit.name.eq_ignore_ascii_case(wanted))
        .map(|exit| exit.index)
        .ok_or_else(|| Error::Refused(say("Такого выхода нет: ", "No such exit: ") + wanted))
}

/// A group named by its name or its id; "none" is the people in no group.
fn group_id(wanted: &str, network: &Network) -> Result<String, Error> {
    if wanted.eq_ignore_ascii_case(NO_GROUP) {
        return Ok(NO_GROUP.to_owned());
    }
    network
        .groups
        .iter()
        .filter_map(|group| group.id.as_ref().map(|id| (id, &group.name)))
        .find(|(id, name)| id.as_str() == wanted || name.eq_ignore_ascii_case(wanted))
        .map(|(id, _)| id.clone())
        .ok_or_else(|| Error::Refused(say("Такой группы нет: ", "No such group: ") + wanted))
}

/// A rule named by its name or its id.
fn rule_id(wanted: &str, network: &Network) -> Result<String, Error> {
    network
        .rules
        .iter()
        .find(|rule| rule.id == wanted || rule.name.eq_ignore_ascii_case(wanted))
        .map(|rule| rule.id.clone())
        .ok_or_else(|| Error::Refused(say("Такого правила нет: ", "No such rule: ") + wanted))
}

/// The tunnel's service may take up to a minute (it waits for the server).
async fn blocking<T: Send + 'static>(work: impl FnOnce() -> Result<T, Error> + Send + 'static) -> Result<T, Error> {
    tokio::task::spawn_blocking(work).await.map_err(|_| Error::Refused("сбой".to_owned()))?
}

async fn join(device: &Device, given: &str, name: Option<String>, output: &Output) -> Result<(), Failure> {
    let text = read_given(given)?;
    let name = match name {
        Some(name) if is_device_name(&name) => name,
        Some(_) => {
            return Err(Error::Refused(say(
                "Имя устройства: латинские буквы, цифры, _ и -, до 32 знаков",
                "The device's name: Latin letters, digits, _ and -, up to 32 characters",
            ))
            .into())
        }
        None => usual_device_name(),
    };
    let profile = device.join(&text, &name).await?;
    output.joined(&profile.shown());
    Ok(())
}

/// What `join` was given: `-` is the standard input, a file that exists is read, anything else is the
/// link or the key itself.
fn read_given(given: &str) -> Result<String, Error> {
    let mut text = String::new();
    if given == STDIN {
        std::io::stdin().take(INPUT_LIMIT).read_to_string(&mut text).map_err(|_| Error::NotAConnection)?;
        return Ok(text);
    }
    let path = std::path::Path::new(given);
    if path.is_file() {
        std::fs::File::open(path).and_then(|file| file.take(INPUT_LIMIT).read_to_string(&mut text)).map_err(|_| Error::NotAConnection)?;
        return Ok(text);
    }
    Ok(given.to_owned())
}

/// The machine's name, as the panel takes a user's name; a name it would not take becomes "computer".
fn usual_device_name() -> String {
    let hostname = std::fs::read_to_string(HOSTNAME_FILE).unwrap_or_default();
    let cleaned: String = hostname
        .trim()
        .chars()
        .map(|character| if character.is_ascii_alphanumeric() || character == '-' || character == '_' { character } else { '-' })
        .take(DEVICE_NAME_LIMIT)
        .collect();
    if is_device_name(&cleaned) {
        cleaned
    } else {
        FALLBACK_DEVICE_NAME.to_owned()
    }
}

async fn up(device: Device, output: &Output) -> Result<(), Failure> {
    let device = std::sync::Arc::new(device);
    let held = std::sync::Arc::clone(&device);
    let report = blocking(move || held.up()).await?;
    // a connection given by hand: whether an awgscale network answers behind it (kept once found)
    if device.saved()?.kind == NetworkKind::Manual {
        let _ = device.discover(false).await;
    }
    output.tunnel(&report);
    Ok(())
}

/// The exit a word names: auto, its number, its name, or its country when only one exit is there.
fn destination(wanted: &str, exits: &[Exit]) -> Result<Destination, Error> {
    if wanted.eq_ignore_ascii_case(AUTO) {
        return Ok(Destination::Auto);
    }
    if let Ok(index) = wanted.parse::<u32>() {
        return exits
            .iter()
            .find(|exit| exit.index == index)
            .map(|exit| Destination::Exit(exit.index))
            .ok_or_else(|| Error::Refused(say("Такого выхода нет: ", "No such exit: ") + wanted));
    }
    if let Some(exit) = exits.iter().find(|exit| exit.name.eq_ignore_ascii_case(wanted)) {
        return Ok(Destination::Exit(exit.index));
    }
    let in_country: Vec<&Exit> =
        exits.iter().filter(|exit| exit.country.as_deref().is_some_and(|country| country.eq_ignore_ascii_case(wanted))).collect();
    match in_country.as_slice() {
        [only] => Ok(Destination::Exit(only.index)),
        [] => Err(Error::Refused(say("Такого выхода нет: ", "No such exit: ") + wanted)),
        several => {
            let names: Vec<String> = several.iter().map(|exit| format!("{} ({})", exit.name, exit.index)).collect();
            Err(Error::Refused(
                say("В этой стране несколько выходов, назовите один: ", "This country has several exits, name one: ") + &names.join(", "),
            ))
        }
    }
}

async fn protect(device: &Device, wanted: &str, output: &Output) -> Result<(), Failure> {
    let wish = if wanted.eq_ignore_ascii_case(AUTO) {
        FilterWish::Auto
    } else {
        let level: Filter = serde_json::from_value(serde_json::Value::String(wanted.to_ascii_lowercase())).map_err(|_| Failure::Usage)?;
        FilterWish::Level(level)
    };
    if device.me().await?.filter.is_some_and(|choice| choice.locked) {
        return Err(Error::Refused(say("Защиту этого устройства задаёт его группа", "This device's protection is set by its group")).into());
    }
    device.choose_filter(wish).await?;
    output.done(&say("Защита выбрана", "Protection chosen"));
    Ok(())
}

async fn route(device: &Device, wanted: &str, output: &Output) -> Result<(), Failure> {
    let route: Route = serde_json::from_value(serde_json::Value::String(wanted.to_ascii_lowercase())).map_err(|_| Failure::Usage)?;
    if device.me().await?.route.is_some_and(|choice| !choice.available) {
        return Err(Error::Refused(say("Маршрут в этой сети не выбирается", "The route cannot be chosen in this network")).into());
    }
    device.choose_route(route).await?;
    output.done(&say("Маршрут выбран", "Route chosen"));
    Ok(())
}

/// Bringing the network up when the machine starts: the package's unit runs `qalby up` as root, with
/// root's network. It is switched by systemctl, so only root may switch it.
fn autostart(device: &Device, wanted: Option<bool>, output: &Output) -> Result<(), Failure> {
    match wanted {
        None => {
            let enabled = systemctl(&["is-enabled", "--quiet", CONNECT_UNIT]).is_ok();
            output.autostart(enabled);
            Ok(())
        }
        Some(true) => {
            device.saved()?;
            systemctl(&["enable", CONNECT_UNIT])?;
            output.autostart(true);
            Ok(())
        }
        Some(false) => {
            systemctl(&["disable", CONNECT_UNIT])?;
            output.autostart(false);
            Ok(())
        }
    }
}

fn systemctl(arguments: &[&str]) -> Result<(), Error> {
    let status = std::process::Command::new("systemctl")
        .args(arguments)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .map_err(|_| Error::Refused(say("Нет systemd: автозапуск недоступен", "No systemd: autostart is not available")))?;
    if status.success() {
        Ok(())
    } else {
        Err(Error::Refused(say("systemctl не справился — нужен root (sudo)", "systemctl failed — root is needed (sudo)")))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn exit(index: u32, name: &str, country: &str) -> Exit {
        Exit {
            index,
            name: name.to_owned(),
            up: true,
            share: 0,
            address: String::new(),
            country: Some(country.to_owned()),
            users: 0,
            online: 0,
        }
    }

    fn exits() -> Vec<Exit> {
        vec![exit(1, "exit1-nl", "NL"), exit(2, "exit2-nl", "NL"), exit(4, "exit3-de", "DE")]
    }

    #[test]
    fn an_exit_is_named_by_number_name_or_its_only_country() {
        assert_eq!(destination("auto", &exits()).unwrap(), Destination::Auto);
        assert_eq!(destination("2", &exits()).unwrap(), Destination::Exit(2));
        assert_eq!(destination("EXIT1-nl", &exits()).unwrap(), Destination::Exit(1));
        assert_eq!(destination("de", &exits()).unwrap(), Destination::Exit(4));
    }

    #[test]
    fn a_country_of_several_exits_or_an_unknown_one_is_refused() {
        lang::set(Language::English);
        let several = destination("nl", &exits()).unwrap_err().to_string();
        assert!(several.contains("exit1-nl (1)") && several.contains("exit2-nl (2)"), "{several}");
        assert!(destination("3", &exits()).is_err());
        assert!(destination("fr", &exits()).is_err());
    }

    #[test]
    fn the_arguments_make_commands() {
        let words = |text: &str| text.split_whitespace().map(str::to_owned).collect::<Vec<_>>();
        assert!(matches!(parse(words("join vpn://x --name box-1")), Some(Command::Join { name: Some(name), .. }) if name == "box-1"));
        assert!(matches!(parse(words("up")), Some(Command::Up)));
        assert!(matches!(parse(words("location")), Some(Command::Location(None))));
        assert!(matches!(parse(words("location de")), Some(Command::Location(Some(_)))));
        assert!(matches!(parse(words("autostart on")), Some(Command::Autostart(Some(true)))));
        assert!(parse(words("autostart maybe")).is_none());
        assert!(parse(words("up now")).is_none());
        assert!(parse(words("join")).is_none());
        assert!(parse(words("join x --name")).is_none());
        assert!(parse(words("fly")).is_none());
    }

    #[test]
    fn the_owners_arguments_make_commands() {
        let words = |text: &str| text.split_whitespace().map(str::to_owned).collect::<Vec<_>>();
        assert!(matches!(parse(words("exits")), Some(Command::Exits)));
        assert!(matches!(parse(words("exit 2 off")), Some(Command::SwitchExit { on: false, .. })));
        assert!(parse(words("exit 2 maybe")).is_none());
        assert!(matches!(parse(words("people Kids")), Some(Command::People(Some(_)))));
        assert!(matches!(parse(words("resume a b")), Some(Command::Pause { on: false, names }) if names.len() == 2));
        assert!(parse(words("remove a")).is_none(), "removing asks for --yes");
        assert!(matches!(parse(words("remove a --yes")), Some(Command::Remove(_))));
        assert!(matches!(
            parse(words("invite --uses 3 --group Kids")),
            Some(Command::Invite { uses: 3, days: USUAL_DAYS, group: Some(_) })
        ));
        assert!(parse(words("invite --uses 11")).is_none());
        assert!(parse(words("invite --days 0")).is_none());
        assert!(matches!(parse(words("mode foreign")), Some(Command::Mode(Some(Mode::Foreign)))));
        assert!(matches!(parse(words("rule YouTube direct")), Some(Command::Rule { way: Way::Direct, .. })));
        assert!(parse(words("rule YouTube sideways")).is_none());
        assert!(parse(words("up --yes")).is_none());
        assert!(parse(words("--yes")).is_none());
    }

    #[test]
    fn the_machine_name_becomes_a_device_name() {
        assert!(is_device_name(&usual_device_name()));
    }
}
