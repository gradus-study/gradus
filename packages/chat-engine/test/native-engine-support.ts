// Modified by the Gradus project, 2026.
// A turn request and a local provider server for the native engine tests.
import assert from "node:assert/strict";
import { createServer, type ServerResponse } from "node:http";
import type {
  JsonRecord,
  NativeInput,
} from "../src/native/types.js";

function input(endpoint: string): NativeInput {
  return {
    config: {
      explorationBudget: 3,
      settlementBudget: 3,
      emptyRecoveryBudget: 2,
    },
    provider: {
      endpoint,
      apiKey: "fixture-secret",
      headers: {},
      model: "fixture",
      format: "chat_completions",
      completion: { max_tokens: 128 },
      stream: true,
      maxConcurrency: 2,
      requestsPerMinute: 600,
    },
    seed: {
      system: "System",
      history: [],
      snapshots: {},
      user: { role: "user", content: "Fixture" },
      contextWindow: 32000,
      outputTokens: 128,
      model: "fixture",
      route: { provider: "fixture", model: "fixture" },
    },
    tools: [],
    source: "chat",
    stage: "responding",
    sessionId: "test",
    workspace: null,
    skillRoots: {},
    rebindingTools: [],
    deferOutput: false,
    policyHooks: false,
    initialToolChoice: null,
    copy: {},
  };
}

function frame(
  response: ServerResponse,
  delta: JsonRecord,
  finish: string | null = null,
) {
  response.write(
    `data: ${JSON.stringify({ choices: [{ delta, finish_reason: finish }] })}\r\n\r\n`,
  );
}

function answer(response: ServerResponse, content = "Fixture answer") {
  frame(response, { content }, "stop");
  response.end("data: [DONE]\n\n");
}

async function server(
  handler: (
    body: JsonRecord,
    response: ServerResponse,
    count: number,
  ) => void | Promise<void>,
) {
  const requests: JsonRecord[] = [];
  const s = createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const body = JSON.parse(Buffer.concat(chunks).toString());
    requests.push(body);
    assert.equal(request.headers.authorization, "Bearer fixture-secret");
    response.writeHead(200, { "content-type": "text/event-stream" });
    try {
      await handler(body, response, requests.length);
    } catch (error) {
      response.destroy(error as Error);
    }
  });
  await new Promise<void>((resolve) => s.listen(0, "127.0.0.1", resolve));
  const address = s.address();
  assert.ok(address && typeof address !== "string");
  return {
    endpoint: `http://127.0.0.1:${address.port}/v1/chat/completions`,
    requests,
    close: async () => {
      s.closeAllConnections();
      await new Promise<void>((resolve) => s.close(() => resolve()));
    },
  };
}

export { answer, frame, input, server };
