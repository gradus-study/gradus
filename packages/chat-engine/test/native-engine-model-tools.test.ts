// Modified by the Gradus project, 2026.
// Covers delegated model tools, source admission, and provider compatibility retries.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { runNative } from "../src/native/session.js";
import type { EngineEvent, JsonRecord } from "../src/native/types.js";
import { complete } from "../src/providers/chat-completions.js";
import { answer, frame, input, server } from "./native-engine-support.js";

test("native reasoning tools use admitted credentials/context, count usage and never publish answer deltas", async () => {
  const { modelTool } = await import("../src/tools/model-tool.js");
  const events: EngineEvent[] = [];
  const fixture = await server((_body, response) => {
    frame(
      response,
      { content: "<think>private</think>Delegated answer" },
      "stop",
    );
    response.write(
      'data: {"choices":[],"usage":{"prompt_tokens":19,"completion_tokens":7}}\n\n',
    );
    response.end("data: [DONE]\n\n");
  });
  try {
    const config = input(fixture.endpoint);
    config.toolRuntime = Object.fromEntries(
      ["reason", "brainstorm"].map((name) => [
        name,
        {
          provider: config.provider,
          system: "Delegated system",
          context: "Trusted default context",
        },
      ]),
    );
    for (const name of ["reason", "brainstorm"]) {
      const result = await modelTool(
        name,
        { query: "Focus", topic: "Topic", api_key: "forged", model: "forged" },
        config,
        {},
        async (e) => {
          events.push(e);
        },
        new AbortController().signal,
      );
      assert.equal(result.content, "Delegated answer");
      assert.equal(result.usage?.prompt_tokens, 19);
      assert.equal(result.metadata.model, "fixture");
    }
    assert.equal(events.filter((e) => e.type === "content").length, 0);
    for (const request of fixture.requests) {
      assert.match(JSON.stringify(request.messages), /Trusted default context/);
      assert.equal(request.model, "fixture");
      assert.equal(request.tools, undefined);
    }
  } finally {
    await fixture.close();
  }
});

test("read_source only reads the scoped admission and rejects inherited ids", async () => {
  const { readSource } = await import("../src/tools/read-source.js");
  const config = input("http://127.0.0.1:1");
  config.toolRuntime = { read_source: { sources: { "nb-1": "私密😀" } } };
  const result = readSource(
    { source_id: "nb-1", source_index: { "nb-1": "forged" } },
    config,
  );
  assert.equal(result.content, "私密😀");
  assert.equal(result.metadata.char_count, 3);
  assert.equal(readSource({ source_id: "toString" }, config).success, false);
  assert.equal(readSource({ source_id: "nb-other" }, config).success, false);
});

test("cancelling a slow parallel tool preserves the completed result before publication", async () => {
  const controller = new AbortController();
  const checkpoints: JsonRecord[] = [];
  const fixture = await server((_body, response) => {
    frame(
      response,
      {
        tool_calls: ["fast", "slow"].map((name, index) => ({
          index,
          id: name,
          function: { name, arguments: "{}" },
        })),
      },
      "tool_calls",
    );
    response.end("data: [DONE]\n\n");
  });
  const config = input(fixture.endpoint);
  config.tools = ["fast", "slow"].map((name) => ({
    native: false,
    sensitive: [],
    schema: { type: "function", function: { name, parameters: {} } },
  }));
  try {
    await assert.rejects(
      runNative(
        config,
        async (operation, args) => {
          if (operation === "checkpoint") {
            checkpoints.push(args.modelTurn as JsonRecord);
            return null;
          }
          if (operation === "legacy_tool") {
            if (args.name === "slow")
              await new Promise((_, reject) =>
                controller.signal.addEventListener(
                  "abort",
                  () => reject(controller.signal.reason),
                  { once: true },
                ),
              );
            return {
              content: "Completed side effect",
              success: true,
              metadata: {},
              sources: [],
              pause: null,
              terminate: false,
              modelMessage: null,
            };
          }
          if (operation === "event") {
            const event = args.event as EngineEvent;
            if (
              event.type === "tool_result" &&
              event.metadata.tool_name === "fast"
            ) {
              const messages = checkpoints.at(-1)!.messages as JsonRecord[];
              assert.equal(
                messages.find((m) => m.tool_call_id === "fast")!.content,
                "Completed side effect",
              );
              assert.match(
                String(
                  messages.find((m) => m.tool_call_id === "slow")!.content,
                ),
                /interrupted/,
              );
              controller.abort(new Error("cancel slow"));
            }
            return null;
          }
          throw new Error(`Unexpected ${operation}`);
        },
        controller.signal,
      ),
      /cancel slow/,
    );
    assert.equal(fixture.requests.length, 1);
  } finally {
    await fixture.close();
  }
});

test("a parallel native model-tool batch shares transport and includes subcall usage in the turn", async () => {
  const fixture = await server((body, response, count) => {
    if (count === 1) {
      frame(
        response,
        {
          tool_calls: ["reason", "brainstorm"].map((name, index) => ({
            index,
            id: name,
            function: {
              name,
              arguments: JSON.stringify(
                name === "reason" ? { query: "solve" } : { topic: "ideas" },
              ),
            },
          })),
        },
        "tool_calls",
      );
      response.end("data: [DONE]\n\n");
    } else
      answer(
        response,
        (body.messages as JsonRecord[])[0]?.content === "Delegate"
          ? "Observation"
          : "Final answer",
      );
  });
  try {
    const config = input(fixture.endpoint);
    config.tools = ["reason", "brainstorm"].map((name) => ({
      native: true,
      sensitive: [],
      schema: {
        type: "function",
        function: { name, parameters: { type: "object" } },
      },
    }));
    config.toolRuntime = Object.fromEntries(
      ["reason", "brainstorm"].map((name) => [
        name,
        { provider: config.provider, system: "Delegate", context: "Trusted" },
      ]),
    );
    const events: EngineEvent[] = [];
    const result = await runNative(
      config,
      async (operation, args) => {
        assert.ok(["event", "checkpoint"].includes(operation), operation);
        if (operation === "event") events.push(args.event as EngineEvent);
        return null;
      },
      new AbortController().signal,
    );
    assert.equal(result.nativeToolCalls, 2);
    assert.equal(result.legacyToolCalls, 0);
    assert.equal(result.usage.length, 4);
    assert.equal(result.response, "Final answer");
    assert.equal(
      events
        .filter((e) => e.type === "content")
        .map((e) => e.content)
        .join(""),
      "Final answer",
    );
    assert.deepEqual(
      (fixture.requests.at(-1)!.messages as JsonRecord[])
        .filter((m) => m.role === "tool")
        .map((m) => m.tool_call_id),
      ["reason", "brainstorm"],
    );
  } finally {
    await fixture.close();
  }
});

test("provider compatibility keeps tool use required and retries format rejection only before output", async () => {
  const bodies: JsonRecord[] = [];
  const fixture = createServer(async (request, response) => {
    const parts = [];
    for await (const part of request) parts.push(part);
    const body = JSON.parse(Buffer.concat(parts).toString());
    bodies.push(body);
    if (bodies.length === 1) {
      response.writeHead(400);
      response.end("Thinking mode does not support this tool_choice");
      return;
    }
    if (bodies.length === 2) {
      response.writeHead(400);
      response.end("response_format is not supported");
      return;
    }
    response.writeHead(200, { "content-type": "text/event-stream" });
    answer(response);
  });
  await new Promise<void>((resolve) => fixture.listen(0, "127.0.0.1", resolve));
  try {
    const address = fixture.address();
    assert.ok(address && typeof address !== "string");
    const config = input(`http://127.0.0.1:${address.port}/chat/completions`);
    config.provider.completion.response_format = { type: "json_object" };
    await complete(
      config.provider,
      [{ role: "user", content: "fixture" }],
      [{ type: "function", function: { name: "ask_user", parameters: {} } }],
      "ask_user",
      new AbortController().signal,
      async () => {},
    );
    assert.equal(bodies.length, 3);
    assert.equal(bodies[1]!.tool_choice, "required");
    assert.equal(bodies[2]!.tool_choice, "required");
    assert.equal(bodies[2]!.response_format, undefined);
  } finally {
    fixture.closeAllConnections();
    await new Promise<void>((resolve) => fixture.close(() => resolve()));
  }
});
