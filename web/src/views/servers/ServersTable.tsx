"use client";

/** The entry server and every exit, one row each. */
import { countryName } from "@/lib/countries";
import { ago, fmtBps, hostOf, num } from "@/lib/format";
import { ExitRole, ExitState, type Exit, type PanelState, type ServerFacts, type Speed } from "@/lib/types";
import { exitsOf, nowOf, usersOf } from "@/store/core";
import { exitAgent, exitCountry, exitItems, exitRole, openAgent, openShares, sharesOf, useExits } from "@/store/exits";
import { Dot, DotKind, IconButton } from "@/ui/controls";
import { IconName } from "@/ui/Icon";
import { menuButton } from "@/ui/menu";

import { isBad, STATUS_DOT, STATUS_TEXT } from "./agent";
import { ROLES } from "./RoleForm";

const ROLE_TEXT: Record<ExitRole, string> = Object.fromEntries(ROLES) as Record<ExitRole, string>;

const COLUMNS = ["Сервер", "Роль", "Статус", "Агент", "Адрес", "Доля", "Пользователи", "Трафик", "Связь"] as const;
const NUMERIC_COLUMNS: ReadonlySet<string> = new Set(["Доля", "Пользователи"]);

const traffic = (speed: Speed): string => "↓ " + fmtBps(speed.down_bps) + "  ↑ " + fmtBps(speed.up_bps);

/** Load, memory and disk in one line; empty when the server reports none of them. */
function factsOf(facts: ServerFacts): string {
  const parts: string[] = [];
  if (facts.load1 != null) parts.push("нагрузка " + num(facts.load1, 2));
  if (facts.mem_total) parts.push("память " + Math.round((100 * (facts.mem_used ?? 0)) / facts.mem_total) + "%");
  if (facts.disk_pct != null) parts.push("диск " + facts.disk_pct + "%");
  return parts.join(" · ");
}

function Health({ ok, good, bad }: { ok: boolean; good: string; bad: string }) {
  return (
    <span className={"st" + (ok ? "" : " crit")}>
      <Dot kind={ok ? DotKind.Good : DotKind.Crit} />
      {ok ? good : bad}
    </span>
  );
}

function EntryRow({ state }: { state: PanelState }) {
  const entry = state.entry ?? {};
  return (
    <tr>
      <td>
        <span className="uname">Вход</span>
        <small>{factsOf(entry)}</small>
      </td>
      <td className="muted">—</td>
      <td>
        <Health
          ok={!state.stale && entry.client_if_up !== false}
          good="работает"
          bad={state.stale ? "нет связи" : "туннель не поднят"}
        />
      </td>
      <td className="muted">—</td>
      <td className="ink2">{entry.listen_port ? "порт " + entry.listen_port : "—"}</td>
      <td className="num muted">—</td>
      <td className="num">{usersOf(state).users}</td>
      <td>{traffic(state.totals ?? {})}</td>
      <td className="muted">—</td>
    </tr>
  );
}

interface ExitRowProps {
  exit: Exit;
  percent: number;
  alone: boolean;
  now: number;
}

/** Where the exit is, beside its name: its code, the country's name on hover. */
function ExitCountry({ index }: { index: number }) {
  const country = useExits(state => exitCountry(state.registry, index));
  if (!country) return null;
  return (
    <>
      {" "}
      <span className="srv-country" data-k={"c:" + index} title={countryName(country)}>
        {country.toUpperCase()}
      </span>
    </>
  );
}

/** An exit only, or an entry abroad too. */
function RoleCell({ index }: { index: number }) {
  const role = useExits(state => exitRole(state.registry, index));
  return (
    <td>
      <span className={"role-chip" + (role === ExitRole.Edge ? " edge" : "")} data-k={"r:" + index}>
        {ROLE_TEXT[role]}
      </span>
    </td>
  );
}

/** The exit's node agent in a word, its version and its last report; it opens the agent's form. */
function AgentCell({ exit, now }: { exit: Exit; now: number }) {
  const agent = useExits(state => exitAgent(state.agents, exit.index));
  if (!agent || (!agent.managed && !agent.reported)) return <td className="muted">—</td>;
  return (
    <td>
      <button
        type="button"
        className={"agent-cell st" + (isBad(agent.status) ? " crit" : "")}
        data-k={"a:" + exit.index}
        onClick={() => openAgent(exit.index)}
      >
        <Dot kind={STATUS_DOT[agent.status]} />
        {STATUS_TEXT[agent.status]}
      </button>
      <small>
        <span className="mono">{agent.applied ?? agent.version ?? "—"}</span>
        {" · " + ago(agent.reported, now)}
      </small>
    </td>
  );
}

function ExitRow({ exit, percent, alone, now }: ExitRowProps) {
  const up = exit.state === ExitState.Up;
  return (
    <tr>
      <td>
        <IconButton
          icon={IconName.More}
          label={"Действия с выходом " + exit.name}
          className="srv-more"
          {...menuButton(() => exitItems(exit))}
        />
        <span className="uname">{exit.name}</span>
        <ExitCountry index={exit.index} />
        {exit.sys && up ? <small>{factsOf(exit.sys)}</small> : null}
      </td>
      <RoleCell index={exit.index} />
      <td>
        <Health ok={up} good="работает" bad="недоступен" />
      </td>
      <AgentCell exit={exit} now={now} />
      <td className="mono ink2">{hostOf(exit.endpoint)}</td>
      <td className="num">
        {alone ? (
          <span>100%</span>
        ) : (
          <button
            type="button"
            className="btn small"
            data-k={"w:" + exit.index}
            title="Изменить доли выходов"
            onClick={() => openShares(true)}
          >
            {percent ? percent + "%" : "выкл."}
          </button>
        )}
      </td>
      <td className="num">{exit.users ?? 0}</td>
      <td>{traffic(exit)}</td>
      <td className="ink2">{ago(exit.handshake, now)}</td>
    </tr>
  );
}

export function ServersTable({ state }: { state: PanelState | null }) {
  const exits = exitsOf(state);
  const percents = sharesOf(exits);
  return (
    <section className="card table-card" aria-label="Серверы">
      <div className="table-wrap">
        <table className="plain t-srv">
          <thead>
            <tr>
              {COLUMNS.map(title => (
                <th key={title} scope="col" className={NUMERIC_COLUMNS.has(title) ? "num" : ""}>
                  {title}
                </th>
              ))}
            </tr>
          </thead>
          <tbody id="srvBody">
            {state ? (
              <>
                <EntryRow state={state} />
                {exits.map((exit, index) => (
                  <ExitRow
                    key={exit.index}
                    exit={exit}
                    percent={percents[index]}
                    alone={exits.length < 2}
                    now={nowOf(state)}
                  />
                ))}
              </>
            ) : (
              <tr>
                <td colSpan={COLUMNS.length} className="muted">
                  Нет данных
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
