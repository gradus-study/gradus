import { test as nodeTest, type TestContext } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { oneShot } from "../src/providers/one-shot.js";
import { serviceCall } from "../src/providers/service-call.js";
import { ProviderFailure } from "../src/providers/chat-completions.js";
import type { ProviderConfig } from "../src/native/types.js";

const test = (name: string, fn: (t: TestContext) => void | Promise<void>) =>
  nodeTest(name, { timeout: 10_000 }, fn);

function provider(endpoint: string): ProviderConfig {
  return {
    endpoint,
    apiKey: "synthetic-secret-value",
    headers: {},
    model: "fixture",
    format: "chat_completions",
    completion: {},
    stream: false,
    maxConcurrency: 1,
    requestsPerMinute: 600,
    retryDelaysMs: [],
  };
}

async function server(
  handler: (response: import("node:http").ServerResponse) => void,
) {
  const instance = createServer((_request, response) => handler(response));
  await new Promise<void>((resolve) =>
    instance.listen(0, "127.0.0.1", resolve),
  );
  const address = instance.address();
  assert.ok(address && typeof address !== "string");
  return {
    endpoint: `http://127.0.0.1:${address.port}/completion`,
    async close() {
      instance.closeAllConnections();
      await new Promise<void>((resolve, reject) =>
        instance.close((error) => (error ? reject(error) : resolve())),
      );
    },
  };
}

function success(response: import("node:http").ServerResponse) {
  response.writeHead(200, { "content-type": "application/json" });
  response.end(
    JSON.stringify({
      choices: [
        {
          message: { content: "<think>private thought</think>你好" },
          finish_reason: "stop",
        },
      ],
    }),
  );
}

test("one-shot returns visible text with provider result fields", async () => {
  const fixture = await server(success);
  try {
    const result = await oneShot(
      {
        provider: provider(fixture.endpoint),
        messages: [{ role: "user", content: "你好" }],
      },
      new AbortController().signal,
    );
    assert.equal(result.text, "你好");
    assert.equal(result.finishReason, "stop");
    assert.deepEqual(result.calls, []);
  } finally {
    await fixture.close();
  }
});

test("service call returns completion and publishes its requested event", async () => {
  const fixture = await server(success);
  const events: unknown[] = [];
  try {
    const result = await serviceCall(
      {
        provider: provider(fixture.endpoint),
        messages: [{ role: "user", content: "你好" }],
        emit: true,
      },
      async (operation, input) => {
        assert.equal(operation, "event");
        events.push(input.event);
      },
      new AbortController().signal,
    );
    assert.equal(result.text, "<think>private thought</think>你好");
    assert.deepEqual(events, [
      {
        type: "content",
        content: "<think>private thought</think>你好",
        metadata: {},
      },
    ]);
  } finally {
    await fixture.close();
  }
});

test("provider HTTP errors keep credentials and echoed response bodies private", async () => {
  const fixture = await server((response) => {
    response.writeHead(401, { "content-type": "application/json" });
    response.end("request rejected synthetic-secret-value");
  });
  try {
    await assert.rejects(
      oneShot(
        {
          provider: provider(fixture.endpoint),
          messages: [{ role: "user", content: "fixture" }],
        },
        new AbortController().signal,
      ),
      (error: unknown) => {
        assert.ok(error instanceof ProviderFailure);
        assert.equal(error.message, "Model provider returned HTTP 401");
        assert.equal(error.message.includes("synthetic-secret-value"), false);
        return true;
      },
    );
  } finally {
    await fixture.close();
  }
});

test("aborting an in-flight one-shot call propagates the caller reason", async () => {
  let entered!: () => void;
  const requested = new Promise<void>((resolve) => {
    entered = resolve;
  });
  const fixture = await server((response) => {
    entered();
    response.on("close", () => {});
  });
  const controller = new AbortController();
  const reason = new Error("caller interrupted completion");
  try {
    const pending = oneShot(
      {
        provider: provider(fixture.endpoint),
        messages: [{ role: "user", content: "fixture" }],
      },
      controller.signal,
    );
    await requested;
    controller.abort(reason);
    await assert.rejects(pending, (error: unknown) => error === reason);
  } finally {
    await fixture.close();
  }
});

for (const [label, invoke, message] of [
  ["one-shot", oneShot, "Model emitted tools in a tool-free request"],
  [
    "service call",
    (input: Parameters<typeof oneShot>[0], signal: AbortSignal) =>
      serviceCall(
        input,
        async () => assert.fail("Unexpected host event"),
        signal,
      ),
    "Unexpected service tool call",
  ],
] as const) {
  test(`${label} rejects a provider tool call`, async () => {
    const fixture = await server((response) => {
      response.writeHead(200, { "content-type": "application/json" });
      response.end(
        JSON.stringify({
          choices: [
            {
              message: {
                content: "",
                // Empty arguments also exercise service validation after completion.
                tool_calls: [
                  {
                    id: "call-1",
                    type: "function",
                    function: { name: "unexpected_tool", arguments: "" },
                  },
                ],
              },
              finish_reason: "tool_calls",
            },
          ],
        }),
      );
    });
    try {
      await assert.rejects(
        invoke(
          {
            provider: provider(fixture.endpoint),
            messages: [{ role: "user", content: "fixture" }],
          },
          new AbortController().signal,
        ),
        { name: "Error", message },
      );
    } finally {
      await fixture.close();
    }
  });
}

for (const [label, messages] of [
  ["non-array", {}],
  ["invalid role", [{ role: "tool", content: "fixture" }]],
  ["non-text content", [{ role: "user", content: 7 }]],
] as const) {
  test(`service call rejects ${label} messages before contacting the provider`, async () => {
    let requests = 0;
    const fixture = await server((response) => {
      requests++;
      success(response);
    });
    try {
      await assert.rejects(
        serviceCall(
          { provider: provider(fixture.endpoint), messages },
          async () => assert.fail("Unexpected host event"),
          new AbortController().signal,
        ),
        { name: "Error", message: "Invalid text service messages" },
      );
      assert.equal(requests, 0);
    } finally {
      await fixture.close();
    }
  });
}

test("one-shot times out after 90 seconds without provider response headers", async (t) => {
  let entered!: () => void;
  const requested = new Promise<void>((resolve) => {
    entered = resolve;
  });
  const fixture = await server(() => entered());
  const controller = new AbortController();
  t.after(async () => {
    controller.abort();
    t.mock.timers.reset();
    await fixture.close();
  });
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const pending = oneShot(
    {
      provider: provider(fixture.endpoint),
      messages: [{ role: "user", content: "fixture" }],
    },
    controller.signal,
  );
  let settled = false;
  void pending.then(
    () => {
      settled = true;
    },
    () => {
      settled = true;
    },
  );
  await requested;
  t.mock.timers.tick(89_999);
  // Let socket errors and promise continuations run without advancing the clock.
  await new Promise<void>((resolve) => setImmediate(resolve));
  assert.equal(settled, false);
  const rejected = assert.rejects(pending, (error: unknown) => {
    assert.ok(error instanceof ProviderFailure);
    assert.equal(error.message, "The operation was aborted");
    assert.equal(error.partialResponse, false);
    assert.equal(error.message.includes("synthetic-secret-value"), false);
    return true;
  });
  t.mock.timers.tick(1);
  await rejected;
});
