// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import test from "node:test";

import {
  buildSshForwardCommand,
  CodexOAuthApiError,
  codexRemoteGuidance,
  codexErrorMessageKey,
  codexStatusMessageKey,
  isLoopbackHostname,
  requestCodex,
  setCodexReasoningEffort,
  shouldPollCodexStatus,
  type CodexLoginStart,
  type CodexOAuthStatus,
} from "../lib/codex-oauth";

function status(overrides: Partial<CodexOAuthStatus> = {}): CodexOAuthStatus {
  return {
    connection: "disconnected",
    operation_id: null,
    operation_state: null,
    authorize_url: null,
    expires_in: null,
    callback_port: null,
    callback_forward_port: null,
    redirect_uri: null,
    model_count: 0,
    catalog_source: null,
    catalog_fetched_at: null,
    active_model: null,
    models: [],
    activated: false,
    error_code: null,
    ...overrides,
  };
}

function waitingStatus(
  overrides: Partial<CodexOAuthStatus> = {},
): CodexOAuthStatus {
  return status({
    operation_id: "operation-1",
    operation_state: "waiting",
    authorize_url: "https://auth.example.com",
    expires_in: 275,
    callback_port: 1457,
    callback_forward_port: 4782,
    redirect_uri: "http://localhost:1457/auth/callback",
    ...overrides,
  });
}

test("Codex OAuth response types expose remote-login guidance", () => {
  const login: CodexLoginStart = {
    operation_id: "operation-1",
    authorize_url: "https://auth.example.com",
    expires_in: 300,
    callback_port: 1457,
    callback_forward_port: 4782,
    redirect_uri: "http://localhost:1457/auth/callback",
    ssh_forward_command:
      "ssh -N -L 1457:127.0.0.1:4782 <ssh-user>@deeptutor.example.com",
  };
  const current = waitingStatus();

  assert.equal(login.callback_port, 1457);
  assert.equal(login.callback_forward_port, 4782);
  assert.equal(
    login.ssh_forward_command,
    "ssh -N -L 1457:127.0.0.1:4782 <ssh-user>@deeptutor.example.com",
  );
  assert.equal(current.callback_forward_port, 4782);
  assert.equal(current.redirect_uri, "http://localhost:1457/auth/callback");
  assert.equal(current.authorize_url, "https://auth.example.com");
  assert.equal(current.expires_in, 275);
});

test("Codex remote guidance recovers from a complete waiting status", () => {
  const guidance = codexRemoteGuidance(waitingStatus(), null);

  assert.deepEqual(guidance, {
    operation_id: "operation-1",
    authorize_url: "https://auth.example.com",
    expires_in: 275,
    callback_port: 1457,
    callback_forward_port: 4782,
    redirect_uri: "http://localhost:1457/auth/callback",
  });
});

test("Codex remote guidance requires waiting state and complete operation fields", () => {
  const complete = waitingStatus();

  for (const operation_state of [
    null,
    "exchanging",
    "fetching_models",
    "completed",
    "cancelled",
    "expired",
    "failed",
  ] as const) {
    assert.equal(
      codexRemoteGuidance({ ...complete, operation_state }, null),
      null,
    );
  }
  for (const field of [
    "operation_id",
    "authorize_url",
    "expires_in",
    "callback_port",
    "callback_forward_port",
    "redirect_uri",
  ] as const) {
    assert.equal(
      codexRemoteGuidance({ ...complete, [field]: null }, null),
      null,
    );
  }
});

test("Codex remote guidance prefers status expiry and only falls back to the matching start", () => {
  const login: CodexLoginStart = {
    operation_id: "operation-1",
    authorize_url: "https://auth.example.com",
    expires_in: 300,
    callback_port: 1457,
    callback_forward_port: 4782,
    redirect_uri: "http://localhost:1457/auth/callback",
    ssh_forward_command:
      "ssh -N -L 1457:127.0.0.1:4782 <ssh-user>@deeptutor.example.com",
  };
  const waiting = waitingStatus({ expires_in: 42 });

  assert.equal(codexRemoteGuidance(waiting, login)?.expires_in, 42);
  assert.equal(
    codexRemoteGuidance({ ...waiting, expires_in: null }, login)?.expires_in,
    300,
  );
  assert.equal(
    codexRemoteGuidance(
      { ...waiting, expires_in: null },
      { ...login, operation_id: "stale-operation" },
    ),
    null,
  );
});

test("Codex OAuth recognizes loopback hostnames", () => {
  for (const hostname of [
    "localhost",
    "localhost.",
    "app.localhost",
    "app.localhost.",
    "127.0.0.1",
    "127.12.34.56",
    "::1",
    "[::1]",
  ]) {
    assert.equal(isLoopbackHostname(hostname), true, hostname);
  }

  for (const hostname of [
    "192.168.1.10",
    "deeptutor.example.com",
    "deeptutor.example.com.",
    "localhost..",
    "app.localhost..",
    "10.0.0.8",
    "127.0.0.256",
    "127.12.999.56",
    "127.1.2.-1",
    "127.1.2",
    "127.1.2.3.4",
  ]) {
    assert.equal(isLoopbackHostname(hostname), false, hostname);
  }
});

test("Codex OAuth builds SSH forwarding guidance for the current server", () => {
  assert.equal(
    buildSshForwardCommand(1457, "deeptutor.example.com", 4782),
    "ssh -N -L 1457:127.0.0.1:4782 <ssh-user>@deeptutor.example.com",
  );
  assert.equal(
    buildSshForwardCommand(1457, "", 4782),
    "ssh -N -L 1457:127.0.0.1:4782 <ssh-user>@<server-host>",
  );
});

test("Codex OAuth reports a stable error for an invalid successful response", async () => {
  const responseBody = "<!doctype html><title>Proxy error</title>";
  const fetchImpl = async (): Promise<Response> =>
    new Response(responseBody, {
      status: 200,
      headers: { "content-type": "text/html; charset=utf-8" },
    });

  await assert.rejects(
    requestCodex("/oauth/status", "GET", fetchImpl),
    (error: unknown) => {
      assert.ok(error instanceof CodexOAuthApiError);
      assert.equal(error.code, "invalid_response");
      assert.equal(
        error.message,
        "Gradus returned an invalid Codex OAuth response.",
      );
      assert.equal(error.message.includes(responseBody), false);
      assert.equal(error.message.includes("text/html"), false);
      return true;
    },
  );
});

test("Codex OAuth preserves structured errors from non-successful responses", async () => {
  const fetchImpl = async (): Promise<Response> =>
    new Response(
      JSON.stringify({
        detail: { code: "login_timeout", message: "Login timed out." },
      }),
      {
        status: 408,
        headers: { "content-type": "application/json" },
      },
    );

  await assert.rejects(
    requestCodex("/oauth/status", "GET", fetchImpl),
    (error: unknown) => {
      assert.ok(error instanceof CodexOAuthApiError);
      assert.equal(error.code, "login_timeout");
      assert.equal(error.message, "Login timed out.");
      return true;
    },
  );
});

test("ordinary users send a scoped Codex reasoning effort update", async () => {
  let capturedUrl = "";
  let capturedInit: RequestInit | undefined;
  const fetchImpl = async (
    input: RequestInfo | URL,
    init?: RequestInit,
  ): Promise<Response> => {
    capturedUrl = String(input);
    capturedInit = init;
    return Response.json(status({ connection: "connected" }));
  };

  await setCodexReasoningEffort("gpt-5.6-sol", "high", fetchImpl);

  assert.match(
    capturedUrl,
    /\/providers\/openai-codex\/models\/reasoning-effort\?dt_workspace=$/,
  );
  assert.equal(capturedInit?.method, "POST");
  assert.equal(
    capturedInit?.headers &&
      new Headers(capturedInit.headers).get("content-type"),
    "application/json",
  );
  assert.equal(
    capturedInit?.body,
    JSON.stringify({ model: "gpt-5.6-sol", reasoning_effort: "high" }),
  );
});

test("Codex terminal operation states stop polling", () => {
  for (const operation_state of [
    "completed",
    "cancelled",
    "expired",
    "failed",
  ] as const) {
    assert.equal(shouldPollCodexStatus(status({ operation_state })), false);
  }
  for (const operation_state of [
    "waiting",
    "exchanging",
    "fetching_models",
  ] as const) {
    assert.equal(shouldPollCodexStatus(status({ operation_state })), true);
  }
});

test("A connected account reports connected regardless of which models it has", () => {
  assert.equal(
    codexStatusMessageKey(status({ connection: "connected" })),
    "codex.oauth.connected",
  );
  assert.equal(
    codexStatusMessageKey(
      status({
        connection: "connected",
        activated: true,
        active_model: "gpt-5.6-sol",
      }),
    ),
    "codex.oauth.activated",
  );
});

test("Codex error codes map to stable translation keys", () => {
  assert.equal(
    codexStatusMessageKey(
      status({
        connection: "error",
        operation_state: "failed",
        error_code: "catalog_unavailable",
      }),
    ),
    "codex.oauth.catalogFailed",
  );
  assert.equal(
    codexStatusMessageKey(status({ error_code: "inference_in_progress" })),
    "codex.oauth.inferenceActive",
  );
  assert.equal(
    codexErrorMessageKey("login_timeout"),
    "codex.oauth.callbackMissing",
  );
  assert.equal(
    codexErrorMessageKey("callback_unavailable"),
    "codex.oauth.callbackUnavailable",
  );
  assert.equal(
    codexErrorMessageKey("invalid_response"),
    "codex.oauth.invalidResponse",
  );
  assert.equal(
    codexErrorMessageKey("reasoning_effort_unsupported"),
    "codex.oauth.reasoningUnsupported",
  );
  for (const code of ["codex_model_not_found", "codex_catalog_unavailable"]) {
    assert.equal(
      codexErrorMessageKey(code),
      "codex.oauth.reasoningCatalogChanged",
    );
  }
});
