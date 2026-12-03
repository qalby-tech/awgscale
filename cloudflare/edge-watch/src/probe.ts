// Whether a server answers: its SSH banner read over TCP (the users' UDP cannot be asked from a Worker).
import { connect } from "cloudflare:sockets";

const SSH_PORT = 22;
const BANNER = "SSH-";
const WAIT_MILLISECONDS = 5000;
const ATTEMPTS = 3;
const GAP_MILLISECONDS = 4000;

const pause = (milliseconds: number): Promise<null> => new Promise(resolve => setTimeout(() => resolve(null), milliseconds));

async function bannerOnce(address: string): Promise<boolean> {
  const socket = connect({ hostname: address, port: SSH_PORT });
  try {
    const reading = socket.readable
      .getReader()
      .read()
      .catch(() => null);
    const first = await Promise.race([reading, pause(WAIT_MILLISECONDS)]);
    return first !== null && !first.done && new TextDecoder().decode(first.value).startsWith(BANNER);
  } catch {
    return false;
  } finally {
    socket.close().catch(() => undefined);
  }
}

/** One answer per attempt, a few seconds apart. */
export async function answers(address: string): Promise<boolean[]> {
  const result: boolean[] = [];
  for (let attempt = 0; attempt < ATTEMPTS; attempt++) {
    if (attempt > 0) {
      await pause(GAP_MILLISECONDS);
    }
    result.push(await bannerOnce(address));
  }
  return result;
}
