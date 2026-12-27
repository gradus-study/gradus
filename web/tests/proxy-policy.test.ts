// Modified by the Gradus project, 2026.
import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { NextRequest } from "next/server";
import { unstable_doesMiddlewareMatch } from "next/experimental/testing/server";
import { config as proxyConfig, proxy } from "../proxy";

// Unit tests for the pure middleware routing policy (web/lib/proxy-policy.ts).
// The policy is deliberately decoupled from `next/server`, so it can be
// exercised here without booting the Next runtime. proxy.ts itself is a thin
// adapter that maps these decisions onto NextResponse.

import {
  CODEX_CALLBACK_API_PATH,
  CODEX_CALLBACK_PATH,
  COOKIE_NAME,
  classifyToken,
  isAuthExempt,
  isBackendPath,
  isCodexCallbackPath,
  isRetiredPagePath,
  isWebSocketPath,
} from "../lib/proxy-policy";
import { prepareBackendForwardHeaders } from "../lib/backend-forward";

function makeToken(payload: Record<string, unknown>): string {
  const encode = (value: unknown) =>
    Buffer.from(JSON.stringify(value)).toString("base64url");
  return `${encode({ alg: "HS256" })}.${encode(payload)}.signature`;
}

test("isBackendPath matches /api and /ws paths only", () => {
  assert.equal(isBackendPath("/api/knowledge-bases"), true);
  assert.equal(isBackendPath("/ws/chat"), true);
  assert.equal(isBackendPath("/chat"), false);
  assert.equal(isBackendPath("/apidocs"), false); // no trailing slash → not backend
  assert.equal(isBackendPath("/logo.png"), false);
  assert.equal(isWebSocketPath("/ws"), true);
  assert.equal(isWebSocketPath("/ws/mastery-paths"), true);
  assert.equal(isWebSocketPath("/ws-extra"), false);
});

test("large knowledge uploads bypass the buffering proxy", () => {
  const matches = (url: string) =>
    unstable_doesMiddlewareMatch({ config: proxyConfig, url });

  assert.equal(matches("http://localhost/api/knowledge-bases"), false);
  assert.equal(matches("http://localhost/api/knowledge-bases/list"), true);
  // One file goes through its streaming route; asking about it or removing it does not.
  assert.equal(matches("http://localhost/files/uploads?filename=a.pdf"), false);
  assert.equal(matches("http://localhost/files/uploads/u1/content"), true);
  assert.equal(matches("http://localhost/files/attachments/s1/u1/a.pdf"), true);
  assert.equal(
    matches("http://localhost/api/knowledge-bases/my%20kb/upload"),
    false,
  );
  assert.equal(
    matches("http://localhost/api/knowledge-bases/my%20kb/files"),
    true,
  );
  assert.equal(matches("http://localhost/chat"), true);
});

test("backend proxy allows long-running agent requests", () => {
  const nextConfig = require(path.resolve(process.cwd(), "next.config.js")) as {
    experimental?: { proxyTimeout?: number };
  };
  assert.ok(
    (nextConfig.experimental?.proxyTimeout ?? 0) >= 30 * 60 * 1000,
    "proxyTimeout must accommodate long knowledge indexing and notebook requests",
  );
});

test("isCodexCallbackPath matches only the exact public callback path", () => {
  assert.equal(CODEX_CALLBACK_PATH, "/auth/callback");
  assert.equal(CODEX_CALLBACK_API_PATH, "/api/auth/openai-codex/callback");
  assert.equal(isCodexCallbackPath("/auth/callback"), true);
  assert.equal(isCodexCallbackPath("/auth/callback/"), false);
  assert.equal(isCodexCallbackPath("/auth/callback/extra"), false);
  assert.equal(isCodexCallbackPath("/auth/callback-near"), false);
  assert.equal(isCodexCallbackPath("/Auth/callback"), false);
});

test("retired pages cannot fall through to colliding dynamic routes", () => {
  assert.equal(isRetiredPagePath("/partners/groups"), true);
  assert.equal(isRetiredPagePath("/partners/groups/new"), false);
  assert.equal(isRetiredPagePath("/partners/groups/group-1"), false);
  assert.equal(isRetiredPagePath("/partners/group-1"), false);
});

test("proxy rewrites the exact callback before backend routing and auth gating", () => {
  const response = proxy(
    new NextRequest("http://localhost/auth/callback?code=abc&state=xyz"),
  );
  const rewrite = response.headers.get("x-middleware-rewrite");
  assert.ok(rewrite, "expected callback request to be rewritten");
  const rewritten = new URL(rewrite);
  assert.equal(rewritten.pathname, CODEX_CALLBACK_API_PATH);
  assert.equal(rewritten.search, "?code=abc&state=xyz");
  assert.equal(response.headers.get("location"), null);
});

test("proxy login gate cannot be disabled by a deployment toggle", () => {
  const prevAuthEnabled = process.env.AUTH_ENABLED;
  process.env.AUTH_ENABLED = "false";
  try {
    const unauthenticated = proxy(new NextRequest("http://localhost/chat?tab=1"));
    assert.equal(unauthenticated.status, 307);
    const redirectLocation = new URL(
      unauthenticated.headers.get("location") ?? "",
      "http://localhost",
    );
    assert.equal(redirectLocation.pathname, "/login");
    assert.equal(redirectLocation.searchParams.get("next"), "/chat?tab=1");

    const invalidCookie = proxy(
      new NextRequest("http://localhost/chat", {
        headers: { cookie: `${COOKIE_NAME}=not-a-jwt` },
      }),
    );
    assert.equal(invalidCookie.status, 307);
    assert.match(
      invalidCookie.headers.get("set-cookie") ?? "",
      new RegExp(`${COOKIE_NAME}=;`),
    );

    const validToken = makeToken({ exp: Math.floor(Date.now() / 1000) + 3600 });
    const authenticated = proxy(
      new NextRequest("http://localhost/chat", {
        headers: { cookie: `${COOKIE_NAME}=${validToken}` },
      }),
    );
    assert.equal(authenticated.headers.get("x-middleware-next"), "1");
    assert.equal(authenticated.headers.get("location"), null);
  } finally {
    if (prevAuthEnabled === undefined) {
      delete process.env.AUTH_ENABLED;
    } else {
      process.env.AUTH_ENABLED = prevAuthEnabled;
    }
  }
});

test("isAuthExempt allows public static assets through the auth gate (issue #599)", () => {
  // The Next image optimizer re-fetches these over a cookie-less loopback; if
  // the gate blocked them the sidebar logo/banner would render broken.
  assert.equal(isAuthExempt("/brand/icon.svg"), true);
  assert.equal(isAuthExempt("/brand/icon-32.png"), true);
  assert.equal(isAuthExempt("/brand/apple-touch-icon.png"), true);
  assert.equal(isAuthExempt("/provider-icons/openai.svg"), true);
  assert.equal(isAuthExempt("/pdfjs/wasm/openjpeg.wasm"), true);
});

test("isAuthExempt allows auth pages and Next internals", () => {
  assert.equal(isAuthExempt("/login"), true);
  assert.equal(isAuthExempt("/_next/data/build/chat.json"), true);
  assert.equal(isAuthExempt("/favicon-32x32.png"), true);
});

test("backend forwarding replaces client identity headers with frontend host", () => {
  const headers = prepareBackendForwardHeaders(
    new Headers({
      connection: "keep-alive, x-remove-me",
      cookie: "dt_token=session",
      forwarded: "for=1.2.3.4;host=attacker.example",
      host: "app.example",
      "x-forwarded-for": "1.2.3.4",
      "x-forwarded-host": "attacker.example",
      "x-forwarded-proto": "https",
      "x-real-ip": "1.2.3.4",
      "x-deeptutor-frontend-host": "attacker.example",
      "x-remove-me": "hop-by-hop",
    }),
  );

  assert.equal(headers.get("x-deeptutor-frontend-host"), "app.example");
  assert.equal(headers.get("cookie"), "dt_token=session");
  for (const name of [
    "connection",
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
    "x-remove-me",
  ]) {
    assert.equal(headers.has(name), false, name);
  }
});

test("backend forwarding does not invent a frontend host from the Next URL", () => {
  const headers = prepareBackendForwardHeaders(new Headers({
    "x-forwarded-host": "app.example",
    "x-deeptutor-frontend-host": "app.example",
  }));
  assert.equal(headers.has("x-deeptutor-frontend-host"), false);
});

test("backend forwarding preserves only a valid WebSocket upgrade on /ws", () => {
  const source = new Headers({
    connection: "keep-alive, Upgrade, x-remove-me",
    upgrade: "websocket",
    host: "app.example",
    "sec-websocket-key": "test-key",
    "x-forwarded-for": "1.2.3.4",
    "x-remove-me": "hop-by-hop",
  });
  const websocket = prepareBackendForwardHeaders(source, {
    allowWebSocketUpgrade: true,
  });
  assert.equal(websocket.get("connection"), "Upgrade");
  assert.equal(websocket.get("upgrade"), "websocket");
  assert.equal(websocket.get("sec-websocket-key"), "test-key");
  assert.equal(websocket.get("x-deeptutor-frontend-host"), "app.example");
  assert.equal(websocket.has("x-forwarded-for"), false);
  assert.equal(websocket.has("x-remove-me"), false);

  const http = prepareBackendForwardHeaders(source);
  assert.equal(http.has("connection"), false);
  assert.equal(http.has("upgrade"), false);

  const invalid = prepareBackendForwardHeaders(
    new Headers({ connection: "Upgrade", upgrade: "h2c" }),
    { allowWebSocketUpgrade: true },
  );
  assert.equal(invalid.has("connection"), false);
  assert.equal(invalid.has("upgrade"), false);
});

test("isAuthExempt does NOT exempt protected app routes", () => {
  assert.equal(isAuthExempt("/chat"), false);
  assert.equal(isAuthExempt("/dashboard"), false);
  assert.equal(isAuthExempt("/space/agents"), false);
  assert.equal(isAuthExempt("/knowledge-bases"), false);
});

test("classifyToken reports missing for absent or empty cookie", () => {
  const now = 1_000_000_000_000;
  assert.equal(classifyToken(undefined, now), "missing");
  assert.equal(classifyToken("", now), "missing");
});

test("classifyToken reports malformed for non-JWT shapes", () => {
  const now = 1_000_000_000_000;
  assert.equal(classifyToken("a.b", now), "malformed"); // 2 segments
  assert.equal(classifyToken("a.b.c.d", now), "malformed"); // 4 segments
  // Valid 3-segment shape but the payload is not JSON → malformed.
  const notJson = `h.${Buffer.from("not-json").toString("base64url")}.s`;
  assert.equal(classifyToken(notJson, now), "malformed");
});

test("classifyToken honors expiry and accepts unexpired / expiry-less tokens", () => {
  const now = 1_000_000_000_000; // ms
  const nowSec = now / 1000;
  assert.equal(classifyToken(makeToken({ exp: nowSec + 3600 }), now), "valid");
  assert.equal(classifyToken(makeToken({ exp: nowSec - 1 }), now), "expired");
  assert.equal(classifyToken(makeToken({}), now), "valid"); // no exp claim
});
