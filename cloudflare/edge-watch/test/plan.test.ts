import assert from "node:assert/strict";
import { test } from "node:test";
import { type Entry, Health, Place, Step, TTL_SECONDS, healthOf, plan } from "../src/plan.js";

const FIRST = "192.0.2.1";
const SECOND = "192.0.2.2";

const live = (address: string, ttl = TTL_SECONDS): Entry => ({ id: `live-${address}`, address, place: Place.Live, ttl });
const parked = (address: string): Entry => ({ id: `parked-${address}`, address, place: Place.Parked, ttl: TTL_SECONDS });
const steps = (entries: Entry[], health: [string, Health][]): string[] =>
  plan(entries, new Map(health)).map(action => `${action.step} ${action.entry.id}`);

test("health from the attempts", () => {
  assert.equal(healthOf([true, true, true]), Health.Up);
  assert.equal(healthOf([false, false, false]), Health.Down);
  assert.equal(healthOf([true, false, true]), Health.Unsure);
});

test("all up: nothing changes", () => {
  assert.deepEqual(steps([live(FIRST), live(SECOND)], [[FIRST, Health.Up], [SECOND, Health.Up]]), []);
});

test("one down: parked, the other stays", () => {
  assert.deepEqual(steps([live(FIRST), live(SECOND)], [[FIRST, Health.Down], [SECOND, Health.Up]]), [
    `${Step.Park} live-${FIRST}`,
  ]);
});

test("all down: nothing changes, the name is never emptied", () => {
  assert.deepEqual(steps([live(FIRST), live(SECOND)], [[FIRST, Health.Down], [SECOND, Health.Down]]), []);
  assert.deepEqual(steps([live(FIRST)], [[FIRST, Health.Down]]), []);
});

test("unsure: left as it is", () => {
  assert.deepEqual(steps([live(FIRST), live(SECOND)], [[FIRST, Health.Unsure], [SECOND, Health.Up]]), []);
});

test("parked answers again: restored", () => {
  assert.deepEqual(steps([live(SECOND), parked(FIRST)], [[FIRST, Health.Up], [SECOND, Health.Up]]), [
    `${Step.Restore} parked-${FIRST}`,
  ]);
});

test("the only live one dies while the parked one is back: swapped", () => {
  assert.deepEqual(steps([live(SECOND), parked(FIRST)], [[FIRST, Health.Up], [SECOND, Health.Down]]), [
    `${Step.Restore} parked-${FIRST}`,
    `${Step.Park} live-${SECOND}`,
  ]);
});

test("parked, still down: stays parked", () => {
  assert.deepEqual(steps([live(SECOND), parked(FIRST)], [[FIRST, Health.Down], [SECOND, Health.Up]]), []);
});

test("a parked address also live is not restored twice", () => {
  assert.deepEqual(steps([live(FIRST), parked(FIRST)], [[FIRST, Health.Up]]), []);
});

test("a live record on another TTL is tuned", () => {
  assert.deepEqual(steps([live(FIRST, 300), live(SECOND)], [[FIRST, Health.Up], [SECOND, Health.Up]]), [
    `${Step.Tune} live-${FIRST}`,
  ]);
});
