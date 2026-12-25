// MIT-licensed project file (not derived from DeepTutor sources).
// A socket and a browser for tests that run turns without a page.
import { afterEach, beforeEach, mock } from "node:test";

import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";
import type { SessionMessage } from "../../core/turn/session-message";

export type Json = Record<string, unknown>;

export class Socket extends EventTarget {
  static all: Socket[] = [];
  static reachable = true;
  readyState = 0;
  commands: Json[] = [];
  constructor() {
    super();
    Socket.all.push(this);
    queueMicrotask(() => {
      if (!Socket.reachable) return this.drop();
      this.readyState = 1;
      this.dispatchEvent(new Event("open"));
    });
  }
  send(raw: string) {
    this.commands.push(JSON.parse(raw));
  }
  close() {
    this.readyState = 3;
  }
  drop() {
    this.readyState = 3;
    this.dispatchEvent(new Event("close"));
  }
  receive(seq: number, type: string, metadata: Json = {}, content = "", over: Json = {}) {
    const data = JSON.stringify({
      protocol_version: "8.0", type, source: "chat", stage: "", content, metadata,
      session_id: "s1", turn_id: "t1", seq, timestamp: seq, ...over,
    });
    this.dispatchEvent(new MessageEvent("message", { data }));
  }
}

export const saved = (
  id: number, role: "user" | "assistant", content: string, parent: number | null,
): SessionMessage => ({
  id, session_id: "s1", role, content, events: [], attachments: [], created_at: id,
  parent_message_id: parent,
});

/** Let time go by, and everything that was waiting for it. */
export async function pass(ms: number) {
  for (let left = ms; left >= 0; left -= 100) {
    mock.timers.tick(Math.min(left, 100));
    for (let turns = 0; turns < 10; turns += 1) await Promise.resolve();
  }
}
/** The connection opened last. */
export const last = () => Socket.all.at(-1)!;

// The browser's storage, where a message is kept until it has arrived.
const memory = () => {
  const items = new Map<string, string>();
  return {
    get length() { return items.size; },
    key: (index: number) => [...items.keys()][index] ?? null,
    getItem: (key: string) => items.get(key) ?? null,
    setItem: (key: string, value: string) => void items.set(key, value),
    removeItem: (key: string) => void items.delete(key),
  };
};

/** Before each test of the file that calls this: a new browser, and time that only `pass` moves. */
export function standInBrowser(): void {
  const realSocket = globalThis.WebSocket;
  beforeEach(() => {
    globalThis.window = Object.assign(new EventTarget(), {
      localStorage: memory(), sessionStorage: memory(), location: new URL("http://localhost/"),
    }) as unknown as typeof globalThis.window;
    mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: 1_000_000 });
    updateRecoveryPrincipal({ enabled: false, authenticated: true });
    Socket.all = [];
    Socket.reachable = true;
    globalThis.WebSocket = Socket as unknown as typeof WebSocket;
  });
  afterEach(() => {
    mock.timers.reset();
    globalThis.WebSocket = realSocket;
  });
}
