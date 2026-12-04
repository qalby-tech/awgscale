"use client";

/** An exit's role: an exit only, or an exit that is also an entry abroad (an edge). */
import { useState, type ReactNode } from "react";

import { ExitRole, JobKind, JobState, type EdgeName, type Exit, type ExitsRegistry } from "@/lib/types";
import { exitNode, exitRole, jobRunning, openRole, setExitRole, useExits } from "@/store/exits";
import { Dot, DotKind, IconButton } from "@/ui/controls";
import { IconName } from "@/ui/Icon";

const NONE = "—";

export const ROLES: ReadonlyArray<readonly [ExitRole, string]> = [
  [ExitRole.Exit, "Выход"],
  [ExitRole.Edge, "Вход ЕС"],
];

/** Where the edges' name points, for this exit. */
export enum DnsState {
  None = "none",
  Here = "here",
  Elsewhere = "elsewhere",
}

export function dnsState(edge: EdgeName | undefined, address: string | undefined): DnsState {
  if (!edge?.host) return DnsState.None;
  return address && edge.addresses?.includes(address) ? DnsState.Here : DnsState.Elsewhere;
}

const DNS_TEXT: Record<DnsState, string> = {
  [DnsState.None]: NONE,
  [DnsState.Here]: "отдаётся",
  [DnsState.Elsewhere]: "не отдаётся",
};

/** A role job on this exit that stopped half way: the same role may be applied again, the job goes on. */
const roleJobFailed = (registry: ExitsRegistry | null, index: number): boolean =>
  registry?.job?.kind === JobKind.Role && registry.job.index === index && registry.job.state === JobState.Failed;

function Row({ label, children, bad = false }: { label: string; children: ReactNode; bad?: boolean }) {
  return (
    <div className="kv">
      <span>{label}</span>
      <b className={bad ? "bad" : undefined}>{children}</b>
    </div>
  );
}

function Dns({ state }: { state: DnsState }) {
  if (state === DnsState.None) return <>{NONE}</>;
  return (
    <span className="st" id="roleDns">
      <Dot kind={state === DnsState.Here ? DotKind.Good : DotKind.Crit} />
      {DNS_TEXT[state]}
    </span>
  );
}

export function RoleForm({ exit }: { exit: Exit }) {
  const registry = useExits(state => state.registry);
  const current = exitRole(registry, exit.index);
  const [chosen, setChosen] = useState(current);
  const edge = registry?.edge;
  const dns = dnsState(edge, exitNode(registry, exit.index)?.address);
  const busy = jobRunning(registry);
  const noHost = chosen === ExitRole.Edge && !edge?.host;
  return (
    <div className="agent-form">
      <div className="agent-head">
        <h2 className="card-title">{"Роль · " + exit.name}</h2>
        <IconButton icon={IconName.X} label="Закрыть" onClick={() => openRole(null)} />
      </div>
      <div className="agent-field">
        <span className="agent-label">Роль</span>
        <div className="seg mode" id="roleChoice" role="group" aria-label="Роль">
          {ROLES.map(([role, text]) => (
            <button key={role} type="button" aria-pressed={role === chosen} onClick={() => setChosen(role)}>
              {text}
            </button>
          ))}
        </div>
      </div>
      <div className="agent-kvs">
        <Row label="Имя">
          <span className="mono">{edge?.name || edge?.host || NONE}</span>
        </Row>
        <Row label="DNS" bad={dns === DnsState.Elsewhere}>
          <Dns state={dns} />
        </Row>
        <Row label="Порт">{edge?.port ? edge.port + "/udp" : NONE}</Row>
      </div>
      <div className="row">
        <button type="button" className="btn" onClick={() => openRole(null)}>
          Отмена
        </button>
        <button
          type="button"
          className="btn primary"
          id="roleApply"
          disabled={(chosen === current && !roleJobFailed(registry, exit.index)) || busy || noHost}
          onClick={() => setExitRole(exit, chosen)}
        >
          Применить
        </button>
      </div>
    </div>
  );
}
