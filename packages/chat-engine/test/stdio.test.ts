import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { createServer } from "node:http";
import { once } from "node:events";
import { fileURLToPath } from "node:url";

type Frame = Record<string, unknown>;

const entry = fileURLToPath(
  new URL("../src/transport/stdio.js", import.meta.url),
);

async function providerServer() {
  let requests = 0;
  const questions: unknown[] = [];
  const server = createServer(async (request, response) => {
    const chunks: Buffer[] = [];
    for await (const chunk of request) chunks.push(chunk as Buffer);
    questions.push(
      JSON.parse(Buffer.concat(chunks).toString()).messages[0].content,
    );
    requests++;
    response.writeHead(200, { "content-type": "application/json" });
    response.end(
      JSON.stringify({
        choices: [
          {
            message: { content: `答复-${requests}` },
            finish_reason: "stop",
          },
        ],
      }),
    );
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  assert.ok(address && typeof address !== "string");
  return {
    endpoint: `http://127.0.0.1:${address.port}/completion`,
    questions,
    get requests() {
      return requests;
    },
    async close() {
      server.closeAllConnections();
      await new Promise<void>((resolve, reject) =>
        server.close((error) => (error ? reject(error) : resolve())),
      );
    },
  };
}

function completion(runId: string, endpoint: string): Frame {
  return {
    v: 1,
    kind: "completion",
    runId,
    input: {
      provider: {
        endpoint,
        apiKey: "synthetic-provider-key",
        headers: {},
        model: "fixture",
        format: "chat_completions",
        completion: {},
        stream: false,
        maxConcurrency: 1,
        requestsPerMinute: 600,
        retryDelaysMs: [],
      },
      messages: [{ role: "user", content: "你好" }],
    },
  };
}

function startEngine() {
  const child = spawn(process.execPath, [entry], {
    stdio: ["pipe", "pipe", "pipe"],
  });
  const lines = createInterface({ input: child.stdout });
  const frames: Frame[] = [];
  const waiters: Array<(frame: Frame) => void> = [];
  let stderr = "";
  lines.on("line", (line) => {
    const frame = JSON.parse(line) as Frame;
    const waiter = waiters.shift();
    if (waiter) waiter(frame);
    else frames.push(frame);
  });
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (chunk: string) => {
    stderr += chunk;
  });
  return {
    child,
    get stderr() {
      return stderr;
    },
    nextFrame(): Promise<Frame> {
      const frame = frames.shift();
      if (frame) return Promise.resolve(frame);
      return new Promise((resolve) => waiters.push(resolve));
    },
    send(frame: Frame) {
      child.stdin.write(`${JSON.stringify(frame)}\n`);
    },
    async close() {
      if (child.exitCode === null && child.signalCode === null) {
        child.stdin.end();
        await once(child, "exit");
      }
      lines.close();
    },
  };
}

test("a request split inside a character and requests sent together all complete", async () => {
  const provider = await providerServer();
  const engine = startEngine();
  try {
    const whole = `${JSON.stringify(completion("whole", provider.endpoint))}\n`;
    const split = Buffer.from(
      `${JSON.stringify(completion("split", provider.endpoint))}\n`,
    );
    const character = split.indexOf(Buffer.from("你"));
    assert.ok(character > 0);
    engine.child.stdin.write(
      Buffer.concat([Buffer.from(whole), split.subarray(0, character + 1)]),
    );
    // Its answer shows that the engine has already read the first half of the next request.
    assert.equal((await engine.nextFrame()).runId, "whole");
    engine.child.stdin.write(split.subarray(character + 1));
    const answered = await engine.nextFrame();
    assert.deepEqual([answered.kind, answered.runId], ["complete", "split"]);
    assert.equal((answered.state as Frame).text, "答复-2");
    assert.deepEqual(provider.questions, ["你好", "你好"]);

    engine.child.stdin.write(
      `${JSON.stringify(completion("joined-a", provider.endpoint))}\n` +
        `${JSON.stringify(completion("joined-b", provider.endpoint))}\n`,
    );
    const joined = [await engine.nextFrame(), await engine.nextFrame()];
    assert.deepEqual(joined.map((frame) => frame.runId).sort(), [
      "joined-a",
      "joined-b",
    ]);
  } finally {
    await engine.close();
    await provider.close();
  }
});

test("a missing run config returns a failed frame and leaves the worker usable", async () => {
  const provider = await providerServer();
  const engine = startEngine();
  try {
    engine.send({ v: 1, kind: "run", runId: "missing-config" });
    const failed = await engine.nextFrame();
    assert.equal(failed.kind, "failed");
    assert.equal(failed.runId, "missing-config");
    assert.equal(failed.message, "Missing loop config");

    engine.send(completion("after-invalid-request", provider.endpoint));
    const complete = await engine.nextFrame();
    assert.equal(complete.kind, "complete");
    assert.equal(complete.runId, "after-invalid-request");
    assert.equal(provider.requests, 1);
  } finally {
    await engine.close();
    await provider.close();
  }
});

for (const [label, input] of [
  ["malformed JSON", '{"v":1,"kind":\n'],
  ["unknown method", '{"v":1,"kind":"mystery","runId":"bad"}\n'],
  ["missing run identity", '{"v":1,"kind":"cancel"}\n'],
] as const) {
  test(`${label} fails the worker closed`, async () => {
    const engine = startEngine();
    try {
      engine.child.stdin.write(input);
      // "close" comes after stderr has been read to its end; "exit" may not.
      const [code] = (await once(engine.child, "close")) as [number | null];
      assert.equal(code, 1);
      assert.match(engine.stderr, /Invalid chat engine protocol frame/);
      assert.equal(engine.child.stdout.readableEnded, true);
    } finally {
      await engine.close();
    }
  });
}

test("cancelling a pending host call clears it and a later request completes", async () => {
  const provider = await providerServer();
  const engine = startEngine();
  try {
    engine.send({
      v: 1,
      kind: "service",
      runId: "cancelled",
      input: {
        provider: (
          completion("unused", provider.endpoint).input as Record<
            string,
            unknown
          >
        ).provider,
        messages: [{ role: "user", content: "wait for host" }],
        emit: true,
      },
    });
    const call = await engine.nextFrame();
    assert.equal(call.kind, "call");
    assert.equal(call.runId, "cancelled");
    engine.send({ v: 1, kind: "cancel", runId: "cancelled" });
    engine.send({
      v: 1,
      kind: "reply",
      runId: "cancelled",
      callId: call.callId,
      ok: true,
      result: null,
    });

    engine.send(completion("survivor", provider.endpoint));
    const result = await engine.nextFrame();
    assert.equal(result.kind, "complete");
    assert.equal(result.runId, "survivor");
    assert.equal(provider.requests, 2);
  } finally {
    await engine.close();
    await provider.close();
  }
});

test(
  "input EOF aborts a pending host call and lets the worker exit",
  { timeout: 15_000 },
  async () => {
    const provider = await providerServer();
    const engine = startEngine();
    try {
      engine.send({
        v: 1,
        kind: "service",
        runId: "half-closed",
        input: {
          provider: (
            completion("unused", provider.endpoint).input as Record<
              string,
              unknown
            >
          ).provider,
          messages: [{ role: "user", content: "wait for host" }],
          emit: true,
        },
      });
      assert.equal((await engine.nextFrame()).kind, "call");
      const exited = once(engine.child, "exit");
      engine.child.stdin.end();
      const [code] = (await exited) as [number | null];
      assert.equal(code, 0);
    } finally {
      await engine.close();
      await provider.close();
    }
  },
);

test(
  "stdout failure terminates the worker instead of retaining a pending run",
  { timeout: 15_000 },
  async () => {
    const engine = startEngine();
    try {
      const closed = once(engine.child.stdout, "close");
      engine.child.stdout.destroy();
      await closed;
      const exited = once(engine.child, "exit");
      engine.send({ v: 1, kind: "run", runId: "unwritable-output" });
      const [code] = (await exited) as [number | null];
      assert.equal(code, 1);
    } finally {
      await engine.close();
    }
  },
);
