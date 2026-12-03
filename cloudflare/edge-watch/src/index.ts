// The watch over the edges' name, run by Cloudflare once a minute (wrangler.toml).
import { Dns } from "./cloudflare";
import { answers } from "./probe";
import { type Health, healthOf, plan } from "./plan";

enum Flag {
  On = "1",
}

export interface Env {
  EDGE_HOST: string;
  ZONE_ID: string;
  DNS_TOKEN: string;
  DRY_RUN?: string;
}

async function watch(env: Env): Promise<void> {
  const dns = new Dns(env.ZONE_ID, env.DNS_TOKEN, env.EDGE_HOST);
  const entries = await dns.entries();
  const addresses = [...new Set(entries.map(entry => entry.address))];
  const checked = await Promise.all(
    addresses.map(async (address): Promise<[string, Health]> => [address, healthOf(await answers(address))]),
  );
  const health = new Map(checked);
  const actions = plan(entries, health);
  const dryRun = env.DRY_RUN === Flag.On;
  console.log(
    JSON.stringify({
      health: Object.fromEntries(health),
      actions: actions.map(action => `${action.step} ${action.entry.address}`),
      dryRun,
    }),
  );
  if (dryRun) {
    return;
  }
  for (const action of actions) {
    await dns.apply(action);
  }
}

export default {
  async scheduled(_controller: ScheduledController, env: Env): Promise<void> {
    await watch(env);
  },
} satisfies ExportedHandler<Env>;
