import { test as nodeTest, type TestContext } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { createServer } from "node:http";
import { once } from "node:events";
import { fileURLToPath } from "node:url";

type Frame = Record<string, unknown>;
const test = (name: string, fn: (t: TestContext) => void | Promise<void>) =>
  nodeTest(name, { timeout: 10_000 }, fn);

const entry = fileURLToPath(
  new URL("../src/transport/stdio.js", import.meta.url),
);

async function providerServer(hold = false) {
  let requests = 0;
  let entered!: () => void;
  const requested = new Promise<void>((resolve) => {
    entered = resolve;
  });
  const questions: unknown[] = [];
  const server = createServer(async (request, response) => {
    const chunks: Buffer[] = [];
    for await (const chunk of request) chunks.push(chunk as Buffer);
    questions.push(
      JSON.parse(Buffer.concat(chunks).toString()).messages[0].content,
    );
    requests++;
    entered();
    if (hold) return;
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
    requested,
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
  const waiters: Array<{
    resolve: (frame: Frame) => void;
    reject: (error: Error) => void;
  }> = [];
  let stderr = "";
  let stopped: Error | undefined;
  lines.on("line", (line) => {
    const frame = JSON.parse(line) as Frame;
    const waiter = waiters.shift();
    if (waiter) waiter.resolve(frame);
    else frames.push(frame);
  });
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (chunk: string) => {
    stderr += chunk;
  });
  const exited = new Promise<number | null>((resolve) => {
    child.on("close", (code, signal) => {
      stopped = new Error(
        `Engine closed (code=${code}, signal=${signal}); stderr: ${stderr}`,
      );
      for (const waiter of waiters.splice(0)) waiter.reject(stopped);
      resolve(code);
    });
  });
  return {
    child,
    exited,
    get stderr() {
      return stderr;
    },
    nextFrame(): Promise<Frame> {
      const frame = frames.shift();
      if (frame) return Promise.resolve(frame);
      if (stopped) return Promise.reject(stopped);
      return new Promise((resolve, reject) =>
        waiters.push({ resolve, reject }),
      );
    },
    send(frame: Frame) {
      child.stdin.write(`${JSON.stringify(frame)}\n`);
    },
    async close() {
      child.stdin.end();
      const timer = setTimeout(() => child.kill("SIGKILL"), 2_000);
      try {
        return await exited;
      } finally {
        clearTimeout(timer);
        lines.close();
      }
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
    // A response to the following line proves the late reply was consumed.
    engine.send({ v: 1, kind: "run", runId: "reply-barrier" });
    assert.deepEqual(await engine.nextFrame(), {
      v: 1,
      kind: "failed",
      runId: "reply-barrier",
      partialResponse: false,
      message: "Missing loop config",
    });
    engine.send(completion("survivor", provider.endpoint));
    const result = await engine.nextFrame();
    assert.equal(result.kind, "complete");
    assert.equal(result.runId, "survivor");
    assert.equal(provider.requests, 2);
    assert.equal(await engine.close(), 0);
    assert.equal(engine.stderr, "");
  } finally {
    await engine.close();
    await provider.close();
  }
});

test("input EOF aborts an in-flight model request and promptly exits", async () => {
  const provider = await providerServer(true);
  const engine = startEngine();
  try {
    engine.send(completion("half-closed", provider.endpoint));
    await provider.requested;
    engine.child.stdin.end();
    const [code] = await once(engine.child, "close", {
      signal: AbortSignal.timeout(2_000),
    });
    assert.equal(code, 0);
    assert.equal(engine.stderr, "");
  } finally {
    await engine.close();
    await provider.close();
  }
});

test("stdout failure terminates the worker instead of retaining a pending run", async () => {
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
});

test("a failed host reply preserves call identity, partial output and error", async () => {
  const engine = startEngine();
  try {
    engine.send({
      v: 1,
      kind: "run",
      runId: "host-failure",
      config: {
        explorationBudget: 2,
        settlementBudget: 1,
        emptyRecoveryBudget: 1,
      },
    });
    const call = await engine.nextFrame();
    assert.equal(call.kind, "call");
    assert.equal(call.operation, "call_round");
    assert.equal(typeof call.callId, "string");
    engine.send({
      v: 1,
      kind: "reply",
      runId: "host-failure",
      callId: call.callId,
      ok: false,
      error: { message: "host could not publish", partialResponse: true },
    });
    assert.deepEqual(await engine.nextFrame(), {
      v: 1,
      kind: "failed",
      runId: "host-failure",
      callId: call.callId,
      partialResponse: true,
      message: "host could not publish",
    });
  } finally {
    await engine.close();
  }
});

test("a duplicate active runId is rejected while the original can complete", async () => {
  const provider = await providerServer();
  const engine = startEngine();
  try {
    const request = completion("duplicate", provider.endpoint);
    request.kind = "service";
    (request.input as Frame).emit = true;
    engine.send(request);
    const call = await engine.nextFrame();
    assert.equal(call.kind, "call");
    engine.send(request);
    assert.deepEqual(await engine.nextFrame(), {
      v: 1,
      kind: "failed",
      runId: "duplicate",
      message: "Chat engine capacity or duplicate run",
    });
    engine.send({
      v: 1,
      kind: "reply",
      runId: "duplicate",
      callId: call.callId,
      ok: true,
      result: null,
    });
    const result = await engine.nextFrame();
    assert.equal(result.kind, "complete");
    assert.equal(result.runId, "duplicate");
    assert.equal(provider.requests, 1);
  } finally {
    await engine.close();
    await provider.close();
  }
});

test("a completed runId can be reused for another completion", async () => {
  const provider = await providerServer();
  const engine = startEngine();
  try {
    for (const text of ["答复-1", "答复-2"]) {
      engine.send(completion("reusable", provider.endpoint));
      const result = await engine.nextFrame();
      assert.equal(result.kind, "complete");
      assert.equal(result.runId, "reusable");
      assert.equal((result.state as Frame).text, text);
    }
    assert.equal(provider.requests, 2);
  } finally {
    await engine.close();
    await provider.close();
  }
});
