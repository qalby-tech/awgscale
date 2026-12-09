/**
 * The exits as servers: a rented server becomes an exit, an exit is renamed,
 * told where it is, updated, removed. The work on the server is a job of the exits service; the
 * page shows its steps and never waits for it.
 */
import { create } from "zustand";

import { api, ApiError, post } from "@/lib/api";
import {
  ExitRole,
  JobState,
  NodeMode,
  Route,
  type Exit,
  type ExitAgent,
  type ExitAgents,
  type ExitNode,
  type ExitsRegistry,
} from "@/lib/types";
import type { MenuItem } from "@/ui/menu";
import { fail, toast } from "@/ui/toast";

import { exitsOf, isLocked, Lock, navigate, refreshState, useCore, withLock } from "./core";

interface ExitsState {
  registry: ExitsRegistry | null;
  /** Each exit's node agent, as control last heard from it. */
  agents: ExitAgents | null;
  /** The exit whose agent form is open. */
  agentOpen: number | null;
  /** The exit whose role form is open. */
  roleOpen: number | null;
  /** The «new exit» form is open (the map opens it too). */
  formOpen: boolean;
  sharesOpen: boolean;
}

export const useExits = create<ExitsState>(() => ({
  registry: null,
  agents: null,
  agentOpen: null,
  roleOpen: null,
  formOpen: false,
  sharesOpen: false,
}));

const set = useExits.setState;

/** The server's own copy of the state is a few seconds old: ask again then. */
const SETTLE_MS = 6000;
export function refreshSoon(): void {
  void refreshState();
  setTimeout(() => void refreshState(), SETTLE_MS);
}

export async function loadExits(): Promise<void> {
  try {
    set({ registry: await api<ExitsRegistry>("/api/exits") });
  } catch {
    /* the table works without it */
  }
}

export async function loadAgents(): Promise<void> {
  try {
    set({ agents: await api<ExitAgents>("/api/exits/agents") });
  } catch {
    /* the table works without it */
  }
}

export const openAgent = (index: number | null): void => set({ agentOpen: index });
export const openRole = (index: number | null): void => set({ roleOpen: index });

/** The role form is on the page of the servers: the map's menu goes there with it. */
function showRole(index: number): void {
  openRole(index);
  navigate(Route.Servers);
}

export const exitAgent = (agents: ExitAgents | null, index: number): ExitAgent | null =>
  agents?.agents?.[index] ?? null;

/** The node agent of an exit installed anew in another mode; applying is asked about first. */
export function setExitMode(exit: Exit, mode: NodeMode): void {
  if (mode === NodeMode.Apply && !confirm("Перевести агента «" + exit.name + "» в применение?")) return;
  exitCall("/api/exits/mode", { index: exit.index, mode }, exit.name + ": смена режима начата")
    .catch(fail)
    .finally(() => void loadAgents());
}

/** An exit made an entry abroad too, or an exit only again: a job of the exits service, shown like any other. */
export function setExitRole(exit: Exit, role: ExitRole): void {
  exitCall("/api/exits/role", { index: exit.index, role }, exit.name + ": смена роли начата")
    .then(started => {
      if (started) openRole(null);
    })
    .catch(fail);
}

export const openExitForm = (open: boolean): void => set({ formOpen: open });
export const openShares = (open: boolean): void => set({ sharesOpen: open });

export const exitNode = (registry: ExitsRegistry | null, index: number): ExitNode | null =>
  registry?.nodes?.[index] ?? null;
/** What the server behind an exit is; a record from before the roles is an exit. */
export const exitRole = (registry: ExitsRegistry | null, index: number): ExitRole =>
  exitNode(registry, index)?.role ?? ExitRole.Exit;
/** Where an exit is (ISO 3166 code, lower case); null while the server does not know. */
export const exitCountry = (registry: ExitsRegistry | null, index: number): string | null =>
  registry?.countries?.[index] ?? null;
/** The country stored for an exit; null while it is only guessed from the name (or unknown). */
export const storedCountry = (registry: ExitsRegistry | null, index: number): string | null =>
  registry?.stored?.[index] ?? null;

/** What the admin may answer instead of a code: the server finds the country again by the exit's address. */
export enum CountryChoice {
  Auto = "auto",
}

export const jobRunning = (registry: ExitsRegistry | null): boolean => registry?.job?.state === JobState.Running;

/** The shares of the exits in percent: whole numbers that add up to 100 (the largest takes what rounding leaves) — the same sum the server makes. */
export function sharesOf(exits: Exit[]): number[] {
  const weights = exits.map(exit => exit.weight || 0);
  const total = weights.reduce((sum, x) => sum + x, 0);
  if (!total) return weights.map(() => 0);
  const percents = weights.map(x => Math.round((100 * x) / total));
  percents[weights.indexOf(Math.max(...weights))] += 100 - percents.reduce((sum, x) => sum + x, 0);
  return percents;
}

/** All of the users, in percent: the shares of the exits add up to it. */
export const WHOLE_SHARE = 100;

/** A share as typed: a whole percent from 0 (the exit is off) to 100; an empty field is not 0. */
export const isShare = (text: string): boolean =>
  text.trim().length > 0 && Number.isInteger(Number(text)) && Number(text) >= 0 && Number(text) <= WHOLE_SHARE;

/** Shares as typed that can be saved: every one a share, adding up to 100. */
export const sharesAddUp = (texts: string[]): boolean =>
  texts.every(isShare) && texts.reduce((sum, text) => sum + Number(text), 0) === WHOLE_SHARE;

/**
 * New shares of the exits, in percent, for `base` (the exits as the page showed them: the server refuses a change made
 * on older numbers). → whether they were saved; a refusal is shown.
 */
export async function saveShares(base: Exit[], percents: number[], okText = "Доли сохранены"): Promise<boolean> {
  const weights = Object.fromEntries(base.map((exit, index) => [exit.index, percents[index]]));
  const shown = Object.fromEntries(base.map(exit => [exit.index, exit.weight ?? 0]));
  try {
    return await exitCall("/api/exits/weights", { weights, base: shown }, okText);
  } catch (error) {
    fail(error);
    return false;
  }
}

/** What an exit switched back on takes from the largest share, in percent (the app takes the same step). */
export const SHARE_STEP = 5;

/**
 * An exit switched off or back on, the sum kept at 100: off, its share goes to the exit with the largest share; back
 * on, it takes one step from that exit. Unchanged when no other exit could give or take.
 */
export function toggledOff(shares: number[], index: number): number[] {
  const others = shares.map((share, position) => (position === index ? -1 : share));
  const largest = others.indexOf(Math.max(...others));
  if (largest < 0 || others[largest] <= 0) return shares;
  const next = shares.slice();
  if (shares[index] > 0) {
    next[largest] += shares[index];
    next[index] = 0;
    return next;
  }
  const taken = Math.min(SHARE_STEP, shares[largest]);
  next[largest] -= taken;
  next[index] = taken;
  return next;
}

/** An exit taken out of the rotation (its users go to the others) or put back. */
export async function switchExit(exit: Exit): Promise<void> {
  const exits = exitsOf(useCore.getState().state);
  const position = exits.findIndex(other => other.index === exit.index);
  if (position < 0) return;
  const shares = sharesOf(exits);
  const off = shares[position] > 0;
  const next = toggledOff(shares, position);
  if (next === shares) {
    toast("Другого включённого выхода нет");
    return;
  }
  if (off && !confirm("Выключить выход «" + exit.name + "»? Его пользователи перейдут на другие выходы.")) return;
  await saveShares(exits, next, off ? "Выход выключен" : "Выход включён");
}

/** One change of the exits; throws what the server refused. False when another change is still running. */
export async function exitCall(path: string, body: unknown, okText?: string): Promise<boolean> {
  if (isLocked(Lock.Users)) return false;
  try {
    await withLock(Lock.Users, () => post(path, body));
    if (okText) toast(okText);
    return true;
  } finally {
    void loadExits();
    refreshSoon();
  }
}

export function renameExit(exit: Exit): void {
  const value = prompt("Новое имя выхода (латиница, цифры, точка, дефис)", exit.name)?.trim();
  if (!value || value === exit.name) return;
  exitCall("/api/exits/rename", { index: exit.index, name: value }, "Выход переименован").catch(fail);
}

export async function setExitCountry(exit: Exit): Promise<void> {
  // the network page asks too: the registry is loaded first, so a known country is never offered as «auto»
  if (!useExits.getState().registry) await loadExits();
  const registry = useExits.getState().registry;
  if (!registry) {
    fail(new Error("Страна выхода сейчас неизвестна — попробуйте ещё раз"));
    return;
  }
  const stored = storedCountry(registry, exit.index);
  const shown = exitCountry(registry, exit.index);
  const value = prompt(
    "Страна выхода: код из двух латинских букв (nl, de, fi…) или auto — найти по адресу сервера",
    stored ?? shown ?? CountryChoice.Auto,
  )
    ?.trim()
    .toLowerCase();
  if (!value || value === stored) return;
  setCountry(exit.index, value).catch(fail);
}

interface CountryAnswer {
  kept?: boolean;
  note?: string;
}

async function setCountry(index: number, country: string): Promise<void> {
  if (isLocked(Lock.Users)) return;
  try {
    const answer = await withLock(Lock.Users, () => post<CountryAnswer>("/api/exits/country", { index, country }));
    toast(
      answer.kept
        ? (answer.note ?? "Страна по адресу сервера не найдена — оставлена прежняя")
        : "Страна выхода сохранена",
    );
  } finally {
    void loadExits();
    refreshSoon();
  }
}

export function updateExit(exit: Exit, reboot: boolean): void {
  if (
    reboot &&
    !confirm(
      "Обновить и перезагрузить «" + exit.name + "»? Его пользователи на несколько минут перейдут на другие выходы.",
    )
  )
    return;
  exitCall("/api/exits/update", { index: exit.index, reboot }, exit.name + ": обновление начато").catch(fail);
}

export async function removeExit(exit: Exit, force = false): Promise<void> {
  if (!force && !confirm("Удалить выход «" + exit.name + "»? Его пользователи перейдут на другие выходы.")) return;
  try {
    await exitCall("/api/exits/remove", { index: exit.index, force }, "Выход удалён");
  } catch (error) {
    const needsConfirm = error instanceof ApiError && (error.data as { confirm?: boolean } | null)?.confirm;
    if (needsConfirm && confirm(error.message + ". Всё равно удалить?")) return removeExit(exit, true);
    fail(error);
  }
}

/** What can be done with an exit: the same list on the map and in the table. */
export function exitItems(exit: Exit): MenuItem[] {
  const managed = !!exitNode(useExits.getState().registry, exit.index)?.managed;
  return [
    { label: "Переименовать", run: () => renameExit(exit) },
    { label: "Страна", run: () => void setExitCountry(exit) },
    ...(exitsOf(useCore.getState().state).length > 1
      ? [{ label: (exit.weight ?? 0) > 0 ? "Выключить" : "Включить", run: () => void switchExit(exit) }]
      : []),
    ...(managed
      ? [
          { label: "Роль", run: () => showRole(exit.index) },
          { label: "Обновить", sub: "пакеты и настройки", run: () => updateExit(exit, false) },
          { label: "Обновить и перезагрузить", run: () => updateExit(exit, true) },
        ]
      : []),
    { label: "Удалить", danger: true, run: () => void removeExit(exit) },
  ];
}
