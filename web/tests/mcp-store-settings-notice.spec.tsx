import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import McpStoreSection from "@/components/space/McpStoreSection";
import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

initI18n("en");

const settingsNotice =
  "Your MCP settings file could not be read. It was treated as empty.";
let rejected: { name: string; reason: string }[];
let notice: string | null;
let requests: ReturnType<typeof stubFetch>["calls"];

beforeEach(() => {
  invalidateAuthStatusCache();
  rejected = [];
  notice = settingsNotice;
  ({ calls: requests } = stubFetch((request) => {
    if (request.pathname === "/api/auth/status") {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        role: "user",
        user_id: "u_student",
      });
    }
    if (
      request.pathname === "/api/space/mcp/servers/settings" &&
      request.method === "DELETE"
    ) {
      rejected = [];
    }
    if (request.pathname.startsWith("/api/space/mcp/servers")) {
      return jsonResponse({
        servers: {},
        status: [],
        configured_secrets: {},
        rejected,
        settings_notice: notice,
        deployment: { servers: [], status: [] },
        oauth: {},
        limits: { max_servers: 8 },
      });
    }
    return undefined;
  }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  invalidateAuthStatusCache();
});

it("shows a file-level settings notice without a server removal button", async () => {
  render(<McpStoreSection />);

  expect(await screen.findByRole("alert")).toHaveTextContent(settingsNotice);
  expect(
    screen.queryByRole("heading", { name: "Not connected" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Remove" }),
  ).not.toBeInTheDocument();
  expect(requests.filter((request) => request.method === "DELETE")).toEqual([]);
});

it("keeps removal available for a rejected server actually named settings", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  notice = null;
  rejected = [{ name: "settings", reason: "stdio is administrator-only" }];
  const user = userEvent.setup();
  render(<McpStoreSection />);

  expect(await screen.findByText("settings")).toBeInTheDocument();
  expect(screen.getByText("stdio is administrator-only")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Remove" }));

  expect(
    requests
      .filter((request) => request.method === "DELETE")
      .map((request) => request.pathname),
  ).toEqual(["/api/space/mcp/servers/settings"]);
  expect(screen.queryByText("settings")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Remove" }),
  ).not.toBeInTheDocument();
});
