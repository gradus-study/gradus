// MIT-licensed project file (not derived from DeepTutor sources).
// The fixture is what the server replays for a turn that stored process log
// lines; tests/services/session/test_stored_raw_logs.py checks it.
import assert from "node:assert/strict";
import test from "node:test";

import { extractMessageSegments } from "../components/chat/home/AskUserOptions";
import type { StreamEvent } from "../features/chat/model/protocol";
import {
  detectStreamingMode,
  groupTraceEvents,
} from "../features/chat/trace/selectors";
import { TurnRuntimeClient } from "../features/chat/transport/TurnRuntimeClient";
import {
  SOCKET_CONNECTING,
  SOCKET_OPEN,
} from "../features/chat/transport/socket";
import type { ProtocolVersion } from "../contracts/generated/turn-protocol";
import replays from "./fixtures/replayed-log-lines.json";

const PROTOCOL_VERSION: ProtocolVersion = "8.0";

function replay(frames: unknown[], resumeAt: number) {
  const listeners = new Map<string, (event: { data: unknown }) => void>();
  const socket = {
    readyState: SOCKET_CONNECTING as number,
    addEventListener: (
      type: string,
      listener: (event: { data: unknown }) => void,
    ) => void listeners.set(type, listener),
    send: (data: string) => void sent.push(JSON.parse(data)),
    close: () => {},
  };
  const sent: { type: string }[] = [];
  const timers = new Set<() => void>();
  const received: StreamEvent[] = [];
  const client = new TurnRuntimeClient({
    url: "ws://test/ws",
    socketFactory: () => socket,
    scheduler: {
      setTimeout: (callback) => {
        timers.add(callback);
        return callback;
      },
      clearTimeout: (handle) => void timers.delete(handle as () => void),
    },
    onEvent: (event) => received.push(event as StreamEvent),
  });
  client.setResumeCursor("turn-1", resumeAt);
  client.connect();
  socket.readyState = SOCKET_OPEN;
  listeners.get("open")?.({ data: undefined });
  for (const frame of frames.slice(resumeAt)) {
    listeners.get("message")?.({
      data: JSON.stringify({
        ...(frame as object),
        protocol_version: PROTOCOL_VERSION,
      }),
    });
  }
  return { received, sent, timers };
}

for (const [name, frames] of Object.entries(replays)) {
  for (const resumeAt of [0, 1]) {
    test(`a ${name} run of blanked log lines replays to done in one request (from ${resumeAt})`, () => {
      const { received, sent, timers } = replay(frames, resumeAt);
      assert.equal(received.at(-1)?.type, "done");
      assert.equal(received.length, frames.length - resumeAt);
      assert.deepEqual(
        sent.map((command) => command.type),
        ["resume_from"],
      );
      // No timer is left that would ask again.
      assert.equal(timers.size, 0);
    });
  }

  test(`a ${name} run of blanked log lines changes nothing on screen`, () => {
    const events = frames as unknown as StreamEvent[];
    const clean = events.filter((item) => item.metadata?.trace_layer !== "raw");
    assert.ok(clean.length < events.length);
    assert.deepEqual(groupTraceEvents(events), groupTraceEvents(clean));

    // Mid-turn the last event is a blank one: status and layout must not move.
    const thinking = {
      ...events[0],
      type: "thinking",
      content: "Considering",
      metadata: { call_id: "r1", call_kind: "agent_loop_round" },
    } as StreamEvent;
    const live = [thinking, ...events.slice(0, -1)];
    const cleanLive = [thinking, ...clean.slice(0, -1)];
    assert.equal(detectStreamingMode(live, false, true), "exploring");
    assert.equal(detectStreamingMode(cleanLive, false, true), "exploring");
    const shown = (items: StreamEvent[]) =>
      extractMessageSegments(items, "", { streaming: true }).map((segment) =>
        segment.kind === "trace"
          ? groupTraceEvents(segment.events)
          : segment.kind,
      );
    assert.deepEqual(shown(live), shown(cleanLive));
  });
}
