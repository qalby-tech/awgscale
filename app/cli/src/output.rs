//! What the commands print: short lines for a person, or with `--json` one JSON value for a program.
//! Never the config or a key.

use awgscale_client::api::{Exit, ExitChoice, FilterChoice, Me, RouteChoice};
use awgscale_client::lang::say;
use awgscale_client::owner::{Invitation, Mode, Network, Note, People, Way};
use awgscale_client::profile::ProfileShown;
use awgscale_client::tunnel::{TunnelReport, TunnelState};
use serde::Serialize;
use serde_json::json;

const CURRENT_MARK: &str = "*";
const NOTHING: &str = "—";

pub struct Output {
    json: bool,
}

impl Output {
    pub fn new(json: bool) -> Self {
        Self { json }
    }

    fn print_json(&self, value: &impl Serialize) {
        println!("{}", serde_json::to_string(value).unwrap_or_default());
    }

    pub fn done(&self, text: &str) {
        if self.json {
            self.print_json(&json!({ "ok": true }));
        } else {
            println!("{text}");
        }
    }

    pub fn joined(&self, profile: &ProfileShown) {
        if self.json {
            self.print_json(profile);
        } else {
            println!("{}{} ({}, {})", say("В сети ", "Joined "), profile.host, profile.name, profile.address);
            println!("{}", say("Включить: qalby up", "Bring it up: qalby up"));
        }
    }

    pub fn tunnel(&self, report: &TunnelReport) {
        if self.json {
            self.print_json(report);
            return;
        }
        println!("{}", state_word(report.state));
        if let Some(warning) = &report.warning {
            println!("{warning}");
        }
    }

    pub fn status(&self, profile: Option<&ProfileShown>, report: &TunnelReport) {
        if self.json {
            self.print_json(&json!({ "network": profile, "tunnel": report }));
            return;
        }
        match profile {
            Some(profile) => println!("{}: {} ({}, {})", say("Сеть", "Network"), profile.host, profile.name, profile.address),
            None => println!("{}", say("Устройство ещё не в сети: qalby join <ссылка>", "Not in a network yet: qalby join <link>")),
        }
        println!("VPN: {}", state_word(report.state));
        if let Some(warning) = &report.warning {
            println!("{warning}");
        }
    }

    pub fn me(&self, me: &Me) {
        if self.json {
            self.print_json(me);
            return;
        }
        println!("{}: {}", say("Имя", "Name"), me.name);
        println!("{}: {}", say("Адрес", "Address"), me.address);
        if me.owner {
            println!("{}", say("Владелец сети", "Network owner"));
        }
        println!("{}: {}", say("Выход", "Exit"), exit_choice(&me.exit));
        if let Some(group) = me.group.as_ref().and_then(|group| group.name.as_deref()) {
            println!("{}: {group}", say("Группа", "Group"));
        }
        if let Some(filter) = &me.filter {
            println!("{}: {}", say("Защита", "Protection"), filter_words(filter));
        }
        if let Some(route) = &me.route {
            println!("{}: {}", say("Маршрут", "Route"), route_word(route));
        }
    }

    pub fn exits(&self, exits: &[Exit], choice: &ExitChoice) {
        if self.json {
            self.print_json(&json!({ "exits": exits, "choice": choice }));
            return;
        }
        let width = exits.iter().map(|exit| exit.name.len()).max().unwrap_or(0);
        for exit in exits {
            let current =
                choice.pinned == Some(exit.index) || (choice.pinned.is_none() && choice.name.as_deref() == Some(exit.name.as_str()));
            let state = if exit.up { say("работает", "up") } else { say("не работает", "down") };
            println!(
                "{} {:>2}  {:<width$}  {:<2}  {}",
                if current { CURRENT_MARK } else { " " },
                exit.index,
                exit.name,
                exit.country.as_deref().unwrap_or(NOTHING),
                state,
            );
        }
        println!("{}: {}", say("Выход", "Exit"), exit_choice(choice));
    }

    pub fn filter(&self, filter: Option<&FilterChoice>) {
        if self.json {
            self.print_json(&filter);
            return;
        }
        match filter {
            Some(filter) => println!("{}", filter_words(filter)),
            None => println!("{}", say("Сервер сети не говорит о защите", "The network's server says nothing of protection")),
        }
        println!("{}: auto, std, off, kids, pro, proplus, ultimate", say("Уровни", "Levels"));
    }

    pub fn route(&self, route: Option<&RouteChoice>) {
        if self.json {
            self.print_json(&route);
            return;
        }
        match route {
            Some(route) => println!("{}", route_word(route)),
            None => println!("{}", say("Сервер сети не говорит о маршруте", "The network's server says nothing of the route")),
        }
    }

    pub fn autostart(&self, enabled: bool) {
        if self.json {
            self.print_json(&json!({ "autostart": enabled }));
        } else {
            println!("{}: {}", say("Автозапуск", "Autostart"), if enabled { say("вкл", "on") } else { say("выкл", "off") });
        }
    }

    pub fn owner_exits(&self, network: &Network) {
        if self.json {
            self.print_json(&network.exits);
            return;
        }
        let width = network.exits.iter().map(|exit| exit.name.len()).max().unwrap_or(0);
        for exit in &network.exits {
            let share = if exit.off { say("выкл", "off") } else { format!("{}%", exit.share) };
            println!(
                "{:>2}  {:<width$}  {:<2}  {:<4}  {:<11}  {} / {}",
                exit.index,
                exit.name,
                exit.country.as_deref().unwrap_or(NOTHING).to_uppercase(),
                share,
                exit_state(&exit.state),
                exit.online,
                exit.users,
            );
        }
    }

    pub fn people(&self, people: &People) {
        if self.json {
            self.print_json(people);
            return;
        }
        let width = people.people.iter().map(|person| person.name.len()).max().unwrap_or(0);
        for person in &people.people {
            let state = if person.paused {
                say("приостановлен", "paused")
            } else if person.online {
                say("в сети", "online")
            } else {
                say("не в сети", "offline")
            };
            let exit = person.exit.map(|index| index.to_string()).unwrap_or_else(|| NOTHING.to_owned());
            let mark = if person.owner { say("  владелец", "  owner") } else { String::new() };
            println!("{:<width$}  {:<13}  {}{mark}", person.name, state, say("выход ", "exit ") + &exit);
        }
        println!("{}: {}", say("Всего", "Total"), people.total);
    }

    pub fn invitation(&self, invitation: &Invitation) {
        if self.json {
            self.print_json(&json!({ "link": invitation.link }));
        } else {
            println!("{}", invitation.link);
        }
    }

    pub fn mode(&self, mode: Mode) {
        if self.json {
            self.print_json(&json!({ "mode": mode }));
        } else {
            println!("{}", mode_word(mode));
        }
    }

    pub fn rules(&self, network: &Network) {
        if self.json {
            self.print_json(&network.rules);
            return;
        }
        let width = network.rules.iter().map(|rule| rule.name.chars().count()).max().unwrap_or(0);
        for rule in &network.rules {
            let whom = if rule.groups.is_empty() { say("все", "everybody") } else { rule.groups.join(", ") };
            println!("{:<width$}  {:<7}  {whom}", rule.name, way_word(rule.route));
        }
        println!("{}: {}", say("Режим", "Mode"), mode_word(network.mode));
    }

    pub fn journal(&self, notes: &[Note]) {
        if self.json {
            self.print_json(&notes);
            return;
        }
        for note in notes {
            let who = match (&note.who, &note.device) {
                (Some(who), Some(device)) => format!(" ({who}, {device})"),
                (Some(who), None) => format!(" ({who})"),
                _ => String::new(),
            };
            println!("{}  {}{}{who}", utc_minute(note.t), if note.bad { "! " } else { "" }, note.text);
        }
    }
}

fn state_word(state: TunnelState) -> String {
    match state {
        TunnelState::Up => say("включён", "up"),
        TunnelState::Connecting => say("подключается", "connecting"),
        TunnelState::Down => say("выключен", "down"),
    }
}

fn exit_choice(choice: &ExitChoice) -> String {
    let name = choice.name.clone().unwrap_or_else(|| NOTHING.to_owned());
    match choice.pinned {
        Some(_) => format!("{name} ({})", say("закреплён", "pinned")),
        None => format!("{name} ({})", say("авто", "auto")),
    }
}

fn filter_level(filter: awgscale_client::api::Filter) -> String {
    serde_json::to_value(filter).ok().and_then(|value| value.as_str().map(str::to_owned)).unwrap_or_default()
}

fn filter_words(filter: &FilterChoice) -> String {
    let whose = match (filter.locked, filter.own) {
        (true, _) => say("задана группой", "set by the group"),
        (false, Some(_)) => say("своя", "own"),
        (false, None) => say("как у группы", "as the group's"),
    };
    format!("{} ({whose})", filter_level(filter.applies))
}

fn route_word(route: &RouteChoice) -> String {
    let word = if route.all { say("весь трафик (all)", "all traffic (all)") } else { say("умный (smart)", "smart (smart)") };
    if route.available {
        word
    } else {
        word + &say(", не выбирается", ", cannot be chosen")
    }
}

fn exit_state(state: &str) -> String {
    match state {
        "up" => say("работает", "up"),
        "down" => say("не работает", "down"),
        _ => say("неизвестно", "unknown"),
    }
}

fn mode_word(mode: Mode) -> String {
    match mode {
        Mode::List => say("за границу — только сайты из правил (list)", "abroad: only the rules' sites (list)"),
        Mode::Foreign => say("за границу — всё зарубежное (foreign)", "abroad: everything foreign (foreign)"),
    }
}

fn way_word(way: Way) -> &'static str {
    match way {
        Way::Exit => "exit",
        Way::Direct => "direct",
        Way::Block => "block",
        Way::Off => "off",
    }
}

const SECONDS_IN_DAY: i64 = 86_400;

/// Unix seconds → "YYYY-MM-DD HH:MM UTC" (days to a civil date: H. Hinnant's algorithm).
fn utc_minute(seconds: f64) -> String {
    let whole = seconds as i64;
    let days = whole.div_euclid(SECONDS_IN_DAY);
    let of_day = whole.rem_euclid(SECONDS_IN_DAY);
    let shifted = days + 719_468;
    let era = shifted.div_euclid(146_097);
    let of_era = shifted - era * 146_097;
    let year_of_era = (of_era - of_era / 1460 + of_era / 36_524 - of_era / 146_096) / 365;
    let day_of_year = of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_index = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_index + 2) / 5 + 1;
    let month = if month_index < 10 { month_index + 3 } else { month_index - 9 };
    let year = year_of_era + era * 400 + i64::from(month <= 2);
    format!("{year:04}-{month:02}-{day:02} {:02}:{:02} UTC", of_day / 3600, of_day % 3600 / 60)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unix_seconds_read_as_a_date() {
        assert_eq!(utc_minute(0.0), "1970-01-01 00:00 UTC");
        assert_eq!(utc_minute(1_764_000_100.0), "2025-11-24 16:01 UTC");
        assert_eq!(utc_minute(951_782_400.0), "2000-02-29 00:00 UTC");
    }
}
