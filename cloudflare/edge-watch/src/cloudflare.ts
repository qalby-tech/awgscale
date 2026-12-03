// The edges' name in Cloudflare DNS: its A records, and those the watch parked under a name of their own.
import { type Action, type Entry, Place, Step, TTL_SECONDS } from "./plan";

const API = "https://api.cloudflare.com/client/v4";
const PARKED_LABEL = "edge-parked";

interface DnsRecord {
  id: string;
  content: string;
  ttl: number;
}

interface Answer {
  success: boolean;
  errors: { message: string }[];
  result: DnsRecord[] | DnsRecord;
}

export class Dns {
  readonly #zone: string;
  readonly #token: string;
  readonly #host: string;

  constructor(zone: string, token: string, host: string) {
    this.#zone = zone;
    this.#token = token;
    this.#host = host;
  }

  get parkedHost(): string {
    return `${PARKED_LABEL}.${this.#host}`;
  }

  async #ask(method: string, path: string, body?: object): Promise<Answer> {
    const response = await fetch(`${API}/zones/${this.#zone}${path}`, {
      method,
      headers: { authorization: `Bearer ${this.#token}`, "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const answer: Answer = await response.json();
    if (!answer.success) {
      throw new Error(`Cloudflare ${method} ${path}: ${answer.errors.map(error => error.message).join("; ")}`);
    }
    return answer;
  }

  async #records(name: string, place: Place): Promise<Entry[]> {
    const answer = await this.#ask("GET", `/dns_records?type=A&name=${encodeURIComponent(name)}`);
    const records = Array.isArray(answer.result) ? answer.result : [answer.result];
    return records.map(record => ({ id: record.id, address: record.content, place, ttl: record.ttl }));
  }

  async entries(): Promise<Entry[]> {
    const live = await this.#records(this.#host, Place.Live);
    const parked = await this.#records(this.parkedHost, Place.Parked);
    return [...live, ...parked];
  }

  async apply(action: Action): Promise<void> {
    const changes: Record<Step, object> = {
      [Step.Park]: { name: this.parkedHost },
      [Step.Restore]: { name: this.#host, ttl: TTL_SECONDS },
      [Step.Tune]: { ttl: TTL_SECONDS },
    };
    await this.#ask("PATCH", `/dns_records/${action.entry.id}`, changes[action.step]);
  }
}
