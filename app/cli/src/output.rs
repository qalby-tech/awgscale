//! What the commands print: short lines for a person, or with `--json` one JSON value for a program.
//! Never the config or a key.

use awgscale_client::api::{Exit, ExitChoice, FilterChoice, Me, RouteChoice};
use awgscale_client::lang::say;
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
