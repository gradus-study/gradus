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
    if (req.pathname.endsWith("/preflight")) {
      return jsonResponse({ ok: true, checks: [] });
    }
    return undefined;
  }));
});
afterEach(cleanup);

it.each([true, false])("engine environment settings follow the role (admin: %s)", async (admin) => {
  const id = "library_search";
  isAdmin = admin;
  render(
    <EngineDetail
      provider={{
        id,
        name: id,
        description: "",
        modes: [],
        default_mode: "local",
      }}
      kbs={[]}
      onBack={vi.fn()}
      onOpenKb={vi.fn()}
      onSelectMode={vi.fn()}
      onError={vi.fn()}
    />,
  );
  expect(await screen.findByText(/Knowledge bases/)).toBeTruthy();
  await waitFor(() =>
    expect(calls.some((c) => c.pathname === "/api/auth/status")).toBe(true),
  );
  if (admin) {
    expect(screen.getByText("Requirements & environment")).toBeTruthy();
  } else {
    await act(async () => {});
    expect(screen.queryByText("Requirements & environment")).toBeNull();
  }
});
