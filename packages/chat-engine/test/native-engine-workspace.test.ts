// Modified by the Gradus project, 2026.
// Covers workspace admission, dispatcher ordering, truncation, and cancellation.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { runNative } from "../src/native/session.js";
import type { EngineEvent, JsonRecord } from "../src/native/types.js";
import { workspaceTool } from "../src/tools/workspace.js";
import { answer, frame, input, server } from "./native-engine-support.js";

test("native workspace tool and ask_user execute, pause and resume with no Python tool dispatch", async () => {
  const root = await mkdtemp(join(tmpdir(), "native-tool-"));
  await writeFile(join(root, "fixture.txt"), "hello");
  const fixture = await server((body, response, count) => {
    if (count === 1) {
      frame(
        response,
        {
          tool_calls: [
            {
              index: 0,
              id: "list",
              function: { name: "workspace_list", arguments: "{}" },
            },
            {
              index: 1,
              id: "ask",
              function: {
                name: "ask_user",
                arguments: JSON.stringify({
                  questions: [
                    { id: "topic", prompt: "Topic?", options: ["Math"] },
                  ],
                }),
              },
            },
          ],
        },
        "tool_calls",
      );
      response.end("data: [DONE]\n\n");
    } else {
      const messages = body.messages as JsonRecord[];
      assert.match(
        String(messages.find((m) => m.tool_call_id === "list")?.content),
        /fixture.txt/,
      );
      assert.equal(
        messages.find((m) => m.tool_call_id === "ask")?.content,
        "User answered: Math",
      );
      answer(response);
    }
  });
  try {
    const value = input(fixture.endpoint);
    value.workspace = { root, id: "owner-a" };
    value.tools = ["workspace_list", "ask_user"].map((name) => ({
      schema: { type: "function", function: { name, parameters: {} } },
      native: true,
      sensitive: [],
    }));
    const output = await runNative(
      value,
      async (op) => {
        if (["event", "checkpoint"].includes(op)) return null;
        if (op === "wait_for_reply")
          return { resumed: true, content: "User answered: Math" };
        if (op === "after_tools") return {};
        throw new Error(`Unexpected legacy effect ${op}`);
      },
      new AbortController().signal,
    );
    assert.equal(output.nativeToolCalls, 2);
    assert.equal(output.legacyToolCalls, 0);
    assert.equal(output.state.rounds, 2);
  } finally {
    await fixture.close();
    await rm(root, { recursive: true });
  }
});

test("tool dispatcher rejects unadmitted names and deduplicates side effects", async () => {
  const fixture = await server((_body, response, count) => {
    if (count > 1) {
      answer(response);
      return;
    }
    frame(
      response,
      {
        tool_calls: ["a", "b", "c"].map((id, index) => ({
          index,
          id,
          function: {
            name: index < 2 ? "write_fixture" : "not_admitted",
            arguments: '{"value":1,"_workspace_id":"attacker"}',
          },
        })),
      },
      "tool_calls",
    );
    response.end("data: [DONE]\n\n");
  });
  let effects = 0;
  try {
    const value = input(fixture.endpoint);
    value.tools = [
      {
        schema: {
          type: "function",
          function: {
            name: "write_fixture",
            parameters: { required: ["value"] },
          },
        },
        native: false,
        sensitive: ["value"],
      },
    ];
    const output = await runNative(
      value,
      async (op, args) => {
        if (["checkpoint", "event"].includes(op)) {
          if (
            op === "event" &&
            (args.event as EngineEvent).type === "tool_call" &&
            (args.event as EngineEvent).metadata.tool_name === "write_fixture"
          )
            assert.equal(
              ((args.event as EngineEvent).metadata.args as JsonRecord).value,
              undefined,
            );
          return null;
        }
        if (op === "after_tools") return {};
        assert.equal(op, "legacy_tool");
        assert.equal(args.name, "write_fixture");
        assert.equal((args.args as JsonRecord)._workspace_id, undefined);
        effects++;
        return {
          content: "written",
          success: true,
          metadata: {},
          sources: [],
          pause: null,
          terminate: false,
          modelMessage: null,
        };
      },
      new AbortController().signal,
    );
    assert.equal(effects, 1);
    assert.equal(output.legacyToolCalls, 1);
    const messages = fixture.requests[1]!.messages as JsonRecord[];
    assert.equal(messages.filter((m) => m.role === "tool").length, 3);
  } finally {
    await fixture.close();
  }
});

test("native reads reject traversal, internal state and symlinks outside the admitted root", async () => {
  const root = await mkdtemp(join(tmpdir(), "native-root-")),
    outside = await mkdtemp(join(tmpdir(), "native-outside-"));
  await writeFile(join(outside, "secret.txt"), "not visible");
  await symlink(join(outside, "secret.txt"), join(root, "escape"));
  const value = input("http://fixture");
  value.workspace = { root, id: "owner-a" };
  try {
    for (const path of ["../secret.txt", ".deeptutor/settings.json", "escape"])
      await assert.rejects(
        workspaceTool(
          "workspace_read",
          { path },
          value,
          new AbortController().signal,
        ),
      );
    await writeFile(join(root, "unicode.txt"), "A😀中文B");
    const page = await workspaceTool(
      "workspace_read",
      { path: "unicode.txt", offset: 1, limit: 2 },
      value,
      new AbortController().signal,
    );
    assert.equal(page.content, "😀中");
  } finally {
    await rm(root, { recursive: true });
    await rm(outside, { recursive: true });
  }
});

test("truncated tool batches never execute even syntactically complete calls", async () => {
  const fixture = await server((body, response, count) => {
    if (count > 1) {
      const results = (body.messages as JsonRecord[]).filter(
        (m) => m.role === "tool",
      );
      assert.equal(results.length, 2);
      assert.ok(results.every((m) => /truncated/.test(String(m.content))));
      answer(response, "Recovered safely");
      return;
    }
    frame(
      response,
      {
        tool_calls: [
          {
            index: 0,
            id: "complete",
            function: { name: "write_fixture", arguments: '{"value":1}' },
          },
          {
            index: 1,
            id: "partial",
            function: { name: "write_fixture", arguments: '{"value":' },
          },
        ],
      },
      "length",
    );
    response.end("data: [DONE]\n\n");
  });
  try {
    const value = input(fixture.endpoint);
    value.tools = [
      {
        schema: {
          type: "function",
          function: { name: "write_fixture", parameters: {} },
        },
        native: false,
        sensitive: [],
      },
    ];
    const output = await runNative(
      value,
      async (op) => {
        if (["event", "checkpoint"].includes(op)) return null;
        if (op === "after_tools") return {};
        assert.fail(`Truncated output must not execute ${op}`);
      },
      new AbortController().signal,
    );
    assert.equal(output.response, "Recovered safely");
    assert.equal(output.nativeToolCalls + output.legacyToolCalls, 0);
    assert.equal(fixture.requests.length, 2);
  } finally {
    await fixture.close();
  }
});

test("parallel tools publish completed results promptly and keep source order in model history", async () => {
  const { ToolDispatcher } = await import("../src/tools/dispatcher.js");
  let release!: () => void;
  const slow = new Promise<void>((resolve) => {
    release = resolve;
  });
  const published: string[] = [];
  const value = input("http://fixture");
  value.tools = ["slow", "fast"].map((name) => ({
    schema: { type: "function" as const, function: { name, parameters: {} } },
    native: false,
    sensitive: [],
  }));
  const dispatcher = new ToolDispatcher(
    value,
    async (_op, args) => {
      if (args.name === "slow") await slow;
      return {
        content: args.name,
        success: true,
        metadata: {},
        sources: [],
        pause: null,
        terminate: false,
        modelMessage: null,
      };
    },
    async (event) => {
      if (event.type === "tool_result") {
        published.push(event.content);
        if (event.content === "fast") release();
      }
    },
    new AbortController().signal,
  );
  const result = await dispatcher.run(
    [
      { id: "first", name: "slow", arguments: "{}" },
      { id: "second", name: "fast", arguments: "{}" },
    ],
    value.tools,
    1,
  );
  assert.deepEqual(published, ["fast", "slow"]);
  assert.deepEqual(
    result.messages.map((m) => m.tool_call_id),
    ["first", "second"],
  );
});
