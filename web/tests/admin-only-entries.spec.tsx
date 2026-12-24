// MIT-licensed project file (not derived from DeepTutor sources).
import React from "react";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import ConnectedAgents from "@/components/agents/ConnectedAgents";
import SubagentTabBody from "@/components/chat/home/SubagentTabBody";
import EngineDetail from "@/features/knowledge/components/engines/EngineDetail";

const state = vi.hoisted(() => ({
  auth: { statusAvailable: true, enabled: true, isAdmin: false, loading: false },
  connections: [] as { name: string; agent_kind: string; cwd: string }[],
  detect: vi.fn(),
  models: vi.fn(),
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: "en" },
  }),
}));
vi.mock("next/navigation", () => ({
  usePathname: () => "/agents",
  useRouter: () => ({ push: vi.fn() }),
}));
vi.mock("@/hooks/useAuthStatus", () => ({ useAuthStatus: () => state.auth }));
vi.mock("@/components/chat/home/SubagentRunTranscript", () => ({
  default: () => <div>transcript</div>,
}));
vi.mock("@/lib/subagents-api", () => ({
  detectSubagents: async () => {
    state.detect();
    return [{ kind: "codex", display_name: "Codex", available: true }];
  },
  listSubagentConnections: async () => state.connections,
  connectSubagent: vi.fn(),
  disconnectSubagent: vi.fn(),
  streamSubagentMessage: vi.fn(),
}));
vi.mock("@/features/knowledge/api/engines", async (original) => ({
  ...(await original<typeof import("@/features/knowledge/api/engines")>()),
  getEngineModelOptions: async () => {
    state.models();
    return {};
  },
  getGraphRagConfig: async () => ({
    response_type: "Multiple Paragraphs",
    community_level: 2,
    dynamic_community_selection: false,
  }),
  getImaConfig: async () => ({
    client_id: "",
    api_key_set: false,
    configured: false,
  }),
}));

beforeEach(() => {
  state.auth.isAdmin = false;
  state.connections = [];
  state.detect.mockClear();
  state.models.mockClear();
});
afterEach(cleanup);

it("offers agents to administrators", async () => {
  state.auth.isAdmin = true;
  render(<ConnectedAgents />);
  expect(await screen.findByText("Connect agent")).toBeTruthy();
});

it("shows an ordinary account nothing when it has no old connection", async () => {
  const { container } = render(<ConnectedAgents />);
  await waitFor(() => expect(container.textContent).toBe(""));
  expect(state.detect).not.toHaveBeenCalled();
});

it("lets an ordinary account remove an old connection only", async () => {
  state.connections = [{ name: "Old", agent_kind: "codex", cwd: "" }];
  render(<ConnectedAgents />);
  expect(await screen.findByText("Old")).toBeTruthy();
  expect(screen.getByLabelText("Disconnect")).toBeTruthy();
  expect(screen.queryByText("Connect agent")).toBeNull();
  expect(state.detect).not.toHaveBeenCalled();
});

it.each([true, false])("agent tab input follows the role (admin: %s)", (admin) => {
  state.auth.isAdmin = admin;
  render(<SubagentTabBody tabEvents={[]} sessionId="s" />);
  expect(screen.getByText("transcript")).toBeTruthy();
  expect(screen.queryByRole("textbox") !== null).toBe(admin);
  expect(screen.queryByLabelText("Send") !== null).toBe(admin);
});

it.each([
  ["graphrag", "Retrieval parameters", true],
  ["graphrag", "Retrieval parameters", false],
  ["ima", "Credentials", true],
  ["ima", "Credentials", false],
])("%s settings follow the role (%s, admin: %s)", async (id, section, admin) => {
  state.auth.isAdmin = admin;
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
  expect(screen.queryByText(section) !== null).toBe(admin);
  expect(screen.queryByText("Requirements & environment") !== null).toBe(admin);
  if (id === "graphrag") {
    expect(screen.getByText("Retrieval mode")).toBeTruthy();
    expect(screen.queryByText("Models") !== null).toBe(admin);
    expect(state.models.mock.calls.length > 0).toBe(admin);
  }
});
