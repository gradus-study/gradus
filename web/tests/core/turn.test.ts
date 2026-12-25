import assert from "node:assert/strict";
import test from "node:test";

import { SOCKET_CONNECTING, SOCKET_OPEN, type TurnSocket } from "../../core/turn/socket";
import { TurnRuntimeClient } from "../../core/turn/TurnRuntimeClient";

type Listener = Parameters<TurnSocket["addEventListener"]>[1];

class FakeSocket implements TurnSocket {
  readyState = SOCKET_CONNECTING;
  sent: Record<string, unknown>[] = [];
  private listeners: Array<[string, Listener]> = [];

  addEventListener(type: string, listener: Listener): void {
    this.listeners.push([type, listener]);
  }

  send(data: string): void {
    this.sent.push(JSON.parse(data));
  }

  close(): void {
    this.readyState = 3;
    this.emit("close");
  }

  open(): void {
    this.readyState = SOCKET_OPEN;
    this.emit("open");
  }

  receive(seq: number, type: string, content = ""): void {
    this.emit("message", {
      protocol_version: "8.0",
      type,
      turn_id: "turn-1",
      session_id: "session-1",
      seq,
      timestamp: seq,
      content,
      metadata: {},
    });
  }

  private emit(type: string, message?: unknown): void {
    for (const [name, listener] of this.listeners) {
      if (name === type) listener({ data: JSON.stringify(message) });
    }
  }
}

function connected() {
  const sockets: FakeSocket[] = [];
  const timers = new Map<number, () => void>();
  let lastTimer = 0;
  const events: Array<{ type: string; content?: string }> = [];
  const states: string[] = [];
  const client = new TurnRuntimeClient({
    url: "ws://test/ws",
    socketFactory: () => {
      const socket = new FakeSocket();
      sockets.push(socket);
      return socket;
    },
    scheduler: {
      setTimeout: (callback) => {
        timers.set((lastTimer += 1), callback);
        return lastTimer;
      },
      clearTimeout: (handle) => void timers.delete(handle as number),
    },
    onEvent: (event) => events.push(event as { type: string; content?: string }),
    onStateChange: (state) => states.push(state),
  });
  client.connect();
  sockets[0].open();
  const runTimers = () => {
    const due = [...timers.values()];
    timers.clear();
    due.forEach((callback) => callback());
  };
  const answer = () =>
    events.filter(({ type }) => type === "content").map(({ content }) => content).join("");
  return { answer, client, events, runTimers, sockets, states, timers };
}

test("a whole turn arrives without a browser", () => {
  const { answer, client, events, sockets, states, timers } = connected();
  sockets[0].receive(1, "content", "A limit ");
  sockets[0].receive(2, "content", "is a promise.");
  sockets[0].receive(3, "done");

  assert.equal(answer(), "A limit is a promise.");
  assert.equal(events.at(-1)?.type, "done");
  assert.equal(timers.size, 0);
  client.stop();
  assert.deepEqual(states, ["connecting", "connected", "stopped"]);
});

test("a turn cut off half way goes on from the last event after reconnecting", () => {
  const { answer, events, runTimers, sockets, states } = connected();
  sockets[0].receive(1, "content", "A limit ");
  sockets[0].close();
  assert.equal(states.at(-1), "recovering");

  runTimers();
  assert.equal(sockets.length, 2);
  sockets[1].open();
  const [resume] = sockets[1].sent;
  assert.deepEqual([resume.type, resume.turn_id, resume.seq], ["resume_from", "turn-1", 1]);

  sockets[1].receive(1, "content", "A limit ");
  sockets[1].receive(2, "content", "is a promise.");
  sockets[1].receive(3, "done");
  assert.equal(answer(), "A limit is a promise.");
  assert.equal(events.filter(({ type }) => type === "done").length, 1);
});
