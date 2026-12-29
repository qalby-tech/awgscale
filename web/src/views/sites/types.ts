/** «Через заграницу»: what the server keeps and what the page stages on top of it. */
import type { Conflict, RoutingMode } from "@/lib/types";

/** Which of the two goes by a group. */
export enum Side {
  Both = "both",
  Vpn = "vpn",
  Dns = "dns",
}

export interface SiteGroup {
  id: string;
  name: string;
  on: boolean;
  /** Its entries go directly from the entry server, never abroad (set on the canvas). */
  direct?: boolean;
  /** The groups of people it is for (set on the canvas); absent: everybody. */
  groups?: string[];
  /** Only the VPN or only the DNS without VPN goes by it; absent: both. */
  side?: Side | null;
  items: string[];
  /** A group that also carries networks the server keeps up to date itself. */
  auto?: string | null;
  /** A list by link: its entries are the file's. */
  url?: string | null;
  /** Seconds. */
  updated?: number | null;
  error?: string;
}

export interface Sites extends Conflict {
  v?: string;
  mode?: RoutingMode;
  /** How many entries all groups may hold together. */
  limit?: number;
  max_lists?: number;
  auto?: Record<string, { nets?: number }>;
  groups: SiteGroup[];
  /** Entries a rule above already names: {group id: {entry: that rule's name}} (absent when none). */
  covered?: Record<string, Record<string, string>>;
  /** False when the save changed nothing that had to be applied. */
  applied?: boolean;
}

/** A group as it is being edited; `id` is null until the server has seen it. */
export interface DraftGroup {
  key: string;
  id: string | null;
  name: string;
  on: boolean;
  direct: boolean;
  /** The ids of the groups of people it is for; empty: everybody. The page shows it and never changes it. */
  scope: string[];
  side: Side;
  items: string[];
  auto: string | null;
  url: string | null;
  updated: number | null;
  error: string;
}

export enum ProbeVia {
  Direct = "direct",
  Exit = "exit",
}
/** The one state of a way that means «it opens»; anything else the server names is a failure. */
export const PROBE_OK = "ok";

export interface ProbeWay {
  via: ProbeVia;
  name?: string;
  text: string;
  ms?: number;
  state?: string;
}

/** The check «does this address open», for one host. */
export interface Probe {
  host: string;
  pending: boolean;
  ways?: ProbeWay[];
  error?: string | null;
}
