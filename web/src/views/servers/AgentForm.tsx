"use client";

/** An exit's node agent: its mode, and what it last reported. */
import type { ReactNode } from "react";

import { ago, fmtBytes, num } from "@/lib/format";
import { type Exit, type ExitAgent, NodeMode } from "@/lib/types";
import { jobRunning, openAgent, setExitMode, useExits } from "@/store/exits";
import { Dot, IconButton } from "@/ui/controls";
import { IconName } from "@/ui/Icon";

import { isBad, MODES, STATUS_DOT, STATUS_TEXT } from "./agent";

const NONE = "—";

function Row({ label, children, bad = false }: { label: string; children: ReactNode; bad?: boolean }) {
  return (
    <div className="kv">
      <span>{label}</span>
      <b className={bad ? "bad" : undefined}>{children}</b>
    </div>
  );
}

function stats(answers: boolean | null): string {
  if (answers === null) return NONE;
  return answers ? "отвечает" : "не отвечает";
}

function ModeChoice({ exit, agent }: { exit: Exit; agent: ExitAgent }) {
  const busy = useExits(state => jobRunning(state.registry));
  const pick = (mode: NodeMode) => {
    if (mode !== agent.mode) setExitMode(exit, mode);
  };
  return (
    <div className="seg mode" id="agentMode" role="group" aria-label="Режим">
      {MODES.map(([mode, text]) => (
        <button
          key={mode}
          type="button"
          aria-pressed={mode === agent.mode}
          disabled={!agent.managed || busy}
          onClick={() => pick(mode)}
        >
          {text}
        </button>
      ))}
    </div>
  );
}

interface AgentFormProps {
  exit: Exit;
  agent: ExitAgent;
  /** Why control could not be asked, if it could not. */
  control: string | null;
  now: number;
}

export function AgentForm({ exit, agent, control, now }: AgentFormProps) {
  const error = agent.error ?? control;
  return (
    <div className="agent-form">
      <div className="agent-head">
        <h2 className="card-title">{"Агент · " + exit.name}</h2>
        <IconButton icon={IconName.X} label="Закрыть" onClick={() => openAgent(null)} />
      </div>
      <div className="agent-field">
        <span className="agent-label">Режим</span>
        <ModeChoice exit={exit} agent={agent} />
      </div>
      <div className="agent-kvs">
        <Row label="Статус" bad={isBad(agent.status)}>
          <span className="st">
            <Dot kind={STATUS_DOT[agent.status]} />
            {STATUS_TEXT[agent.status]}
          </span>
        </Row>
        <Row label="Версия">
          <span className="mono">{agent.version ?? NONE}</span>
        </Row>
        <Row label="Применена">
          <span className="mono">{agent.applied ?? NONE}</span>
        </Row>
        <Row label="Отчёт">{agent.reported ? ago(agent.reported, now) : NONE}</Row>
        <Row label="Связь">
          {agent.handshake_age_seconds === null ? NONE : ago(now - agent.handshake_age_seconds, now)}
        </Row>
        <Row label="Трафик">{"↓ " + fmtBytes(agent.received_bytes) + "  ↑ " + fmtBytes(agent.sent_bytes)}</Row>
        <Row label="Нагрузка">{agent.load === null ? NONE : num(agent.load, 2)}</Row>
        <Row label="Мониторинг" bad={agent.stats_answers === false}>
          {stats(agent.stats_answers)}
        </Row>
        {agent.trial ? <Row label="Файрвол">на проверке</Row> : null}
      </div>
      <div className="agent-field">
        <span className="agent-label">{agent.mode === NodeMode.Apply ? "Применено" : "Изменения"}</span>
        {agent.pending.length ? (
          <ul className="agent-pending" id="agentPending">
            {agent.pending.map(change => (
              <li key={change}>{change}</li>
            ))}
          </ul>
        ) : (
          <span className="muted">{NONE}</span>
        )}
      </div>
      {error ? (
        <div className="agent-field">
          <span className="agent-label">Ошибка</span>
          <span className="err" id="agentError">
            {error}
          </span>
        </div>
      ) : null}
    </div>
  );
}
