// MIT-licensed project file (not derived from DeepTutor sources).
import React from "react";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { invalidateKnowledgeCaches } from "@/features/knowledge/api/client";
import EngineDetail from "@/features/knowledge/components/engines/EngineDetail";
import {
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

vi.mock("next/navigation", () => ({
  usePathname: () => "/knowledge-bases",
  useRouter: () => ({ push: vi.fn() }),
}));

let isAdmin = false;
let calls: RecordedFetch[] = [];

beforeEach(() => {
  invalidateAuthStatusCache();
  invalidateKnowledgeCaches();
  isAdmin = false;
  ({ calls } = stubFetch((req) => {
    if (req.pathname === "/api/auth/status") {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        role: isAdmin ? "admin" : "user",
        username: isAdmin ? "admin" : "learner",
      });
    }
    if (req.pathname === "/api/knowledge-bases/rag-pipelines/model-options") {
      return jsonResponse({});
    }
    if (req.pathname === "/api/knowledge-bases/rag-pipelines/lightrag-server/config") {
      return jsonResponse({ server_url: "", api_key_set: false, configured: false });
    }
    if (req.pathname === "/api/knowledge-bases/rag-pipelines/ima/config") {
      return jsonResponse({
        client_id: "",
        api_key_set: false,
        configured: false,
      });
    }
    if (req.pathname.endsWith("/preflight")) {
      return jsonResponse({ ok: true, checks: [] });
    }
    return undefined;
  }));
});
afterEach(cleanup);

it.each([
  ["lightrag-server", "Connection defaults", true],
  ["lightrag-server", "Connection defaults", false],
  ["ima", "Credentials", true],
  ["ima", "Credentials", false],
])("%s settings follow the role (%s, admin: %s)", async (id, section, admin) => {
  isAdmin = admin;
  render(
    <EngineDetail
      provider={{
        id,
        name: id,
        description: "",
        modes: id === "lightrag-server" ? ["local"] : [],
        default_mode: "local",
      }}
      kbs={[]}
      onBack={vi.fn()}
      onOpenKb={vi.fn()}
      onSelectMode={vi.fn()}
      onChanged={vi.fn()}
      onError={vi.fn()}
    />,
  );
  expect(await screen.findByText(/Knowledge bases/)).toBeTruthy();
  await waitFor(() =>
    expect(calls.some((c) => c.pathname === "/api/auth/status")).toBe(true),
  );
  if (admin) {
    expect(await screen.findByText(section)).toBeTruthy();
    expect(screen.getByText("Requirements & environment")).toBeTruthy();
  } else {
    await act(async () => {});
    expect(screen.queryByText(section)).toBeNull();
    expect(screen.queryByText("Requirements & environment")).toBeNull();
  }
  if (id === "lightrag-server") {
    expect(screen.getByText("Retrieval mode")).toBeTruthy();
  }
});
