// MIT-licensed project file (not derived from DeepTutor sources).
import React from "react";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { invalidateKnowledgeCaches } from "@/features/knowledge/api/client";
import ConnectedAgents from "@/components/agents/ConnectedAgents";
import SubagentTabBody from "@/components/chat/home/SubagentTabBody";
import EngineDetail from "@/features/knowledge/components/engines/EngineDetail";
import {
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

vi.mock("next/navigation", () => ({
  usePathname: () => "/agents",
  useRouter: () => ({ push: vi.fn() }),
}));

let isAdmin = false;
let connections: { name: string; agent_kind: string; cwd: string }[] = [];
let calls: RecordedFetch[] = [];

beforeEach(() => {
  invalidateAuthStatusCache();
  invalidateKnowledgeCaches();
  isAdmin = false;
  connections = [];
  ({ calls } = stubFetch((req) => {
    if (req.pathname === "/api/auth/status") {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        role: isAdmin ? "admin" : "user",
        username: isAdmin ? "admin" : "learner",
      });
    }
    if (req.pathname === "/api/subagents/detect") {
      return jsonResponse({
        backends: [
          {
            kind: "codex",
            display_name: "Codex",
            available: true,
            version: "1.0",
            detail: "",
          },
        ],
      });
    }
    if (req.pathname === "/api/subagents/connections") {
      return jsonResponse({ connections });
    }
    if (req.pathname === "/api/knowledge-bases/rag-pipelines/model-options") {
      return jsonResponse({});
    }
    if (req.pathname === "/api/knowledge-bases/rag-pipelines/graphrag/config") {
      return jsonResponse({
        version: 1,
        response_type: "Multiple Paragraphs",
        community_level: 2,
        dynamic_community_selection: false,
      });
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

it("offers agents to administrators", async () => {
  isAdmin = true;
  render(<ConnectedAgents />);
  expect(await screen.findByText("Connect agent")).toBeTruthy();
});

it("shows an ordinary account nothing when it has no old connection", async () => {
  const { container } = render(<ConnectedAgents />);
  await waitFor(() =>
    expect(
      calls.some((c) => c.pathname === "/api/subagents/connections"),
    ).toBe(true),
  );
  await waitFor(() => expect(container.textContent).toBe(""));
  expect(calls.some((c) => c.pathname === "/api/subagents/detect")).toBe(false);
});

it("lets an ordinary account remove an old connection only", async () => {
  connections = [{ name: "Old", agent_kind: "codex", cwd: "" }];
  render(<ConnectedAgents />);
  expect(await screen.findByText("Old")).toBeTruthy();
  expect(screen.getByLabelText("Disconnect")).toBeTruthy();
  expect(screen.queryByText("Connect agent")).toBeNull();
  expect(calls.some((c) => c.pathname === "/api/subagents/detect")).toBe(false);
});

it.each([true, false])("agent tab input follows the role (admin: %s)", async (admin) => {
  isAdmin = admin;
  render(<SubagentTabBody tabEvents={[]} sessionId="s" />);
  await waitFor(() =>
    expect(calls.some((c) => c.pathname === "/api/auth/status")).toBe(true),
  );
  if (admin) {
    expect(await screen.findByRole("textbox")).toBeTruthy();
    expect(screen.getByLabelText("Send")).toBeTruthy();
  } else {
    await act(async () => {});
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByLabelText("Send")).toBeNull();
  }
  expect(screen.getByText("…")).toBeTruthy();
});

it.each([
  ["graphrag", "Retrieval parameters", true],
  ["graphrag", "Retrieval parameters", false],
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
        modes: id === "graphrag" ? ["local"] : [],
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
  if (id === "graphrag") {
    expect(screen.getByText("Retrieval mode")).toBeTruthy();
    expect(screen.queryByText("Models") !== null).toBe(admin);
    expect(
      calls.some(
        (c) => c.pathname === "/api/knowledge-bases/rag-pipelines/model-options",
      ),
    ).toBe(admin);
  }
});
