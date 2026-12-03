// What the watch does with the name's records, given how each address answered: pure, so it is tested on its own.

export enum Health {
  Up = "up", // every attempt got the SSH banner
  Down = "down", // no attempt got it
  Unsure = "unsure", // some did: left as it is
}

export enum Place {
  Live = "live", // an A record of the edges' name: users are sent there
  Parked = "parked", // taken out by the watch, kept under the parked name until it answers again
}

export enum Step {
  Park = "park",
  Restore = "restore",
  Tune = "tune", // a live record whose TTL is not the watch's own
}

export interface Entry {
  id: string;
  address: string;
  place: Place;
  ttl: number;
}

export interface Action {
  step: Step;
  entry: Entry;
}

export const TTL_SECONDS = 60;

export function healthOf(answers: readonly boolean[]): Health {
  if (answers.length > 0 && answers.every(answered => answered)) {
    return Health.Up;
  }
  if (answers.every(answered => !answered)) {
    return Health.Down;
  }
  return Health.Unsure;
}

/** Nobody up: the watch's own network is the likelier fault, nothing changes. Somebody up: the name keeps at
 * least that one, so it is never left empty. A parked address that is also live is left parked. */
export function plan(entries: readonly Entry[], health: ReadonlyMap<string, Health>): Action[] {
  const isUp = (entry: Entry): boolean => health.get(entry.address) === Health.Up;
  if (!entries.some(isUp)) {
    return [];
  }
  const live = entries.filter(entry => entry.place === Place.Live);
  const liveAddresses = new Set(live.map(entry => entry.address));
  const restored = new Set<string>();
  const actions: Action[] = [];
  for (const entry of entries) {
    if (entry.place === Place.Parked && isUp(entry) && !liveAddresses.has(entry.address) && !restored.has(entry.address)) {
      restored.add(entry.address);
      actions.push({ step: Step.Restore, entry });
    }
  }
  for (const entry of live) {
    if (health.get(entry.address) === Health.Down) {
      actions.push({ step: Step.Park, entry });
    } else if (entry.ttl !== TTL_SECONDS) {
      actions.push({ step: Step.Tune, entry });
    }
  }
  return actions;
}
