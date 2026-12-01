/** The words and marks of an exit's node agent: the same in its table cell and in its form. */
import { AgentStatus, NodeMode } from "@/lib/types";
import { DotKind } from "@/ui/controls";

export const STATUS_TEXT: Record<AgentStatus, string> = {
  [AgentStatus.Synced]: "Синхронизирован",
  [AgentStatus.Observe]: "Наблюдение",
  [AgentStatus.Applying]: "Применяется",
  [AgentStatus.Error]: "Ошибка",
  [AgentStatus.Silent]: "Нет связи",
};

export const STATUS_DOT: Record<AgentStatus, DotKind> = {
  [AgentStatus.Synced]: DotKind.Good,
  [AgentStatus.Observe]: DotKind.Off,
  [AgentStatus.Applying]: DotKind.Off,
  [AgentStatus.Error]: DotKind.Crit,
  [AgentStatus.Silent]: DotKind.Crit,
};

/** Is this status bad news. */
export const isBad = (status: AgentStatus): boolean => STATUS_DOT[status] === DotKind.Crit;

export const MODES: ReadonlyArray<readonly [NodeMode, string]> = [
  [NodeMode.Observe, "Наблюдение"],
  [NodeMode.Apply, "Применение"],
];
