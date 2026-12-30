// MIT-licensed project file (not derived from DeepTutor sources).
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SPACE_MCP_SURFACE } from "@/components/mcp/surface";
import { useMcpServers } from "@/hooks/useMcpServers";
import type { McpServerConfig, McpStoreState } from "@/lib/mcp-api";

const surfaceApi = vi.hoisted(() => ({
  deleteMcpSurfaceServer: vi.fn(),
  loadMcpSurface: vi.fn(),
  writeMcpSurface: vi.fn(),
}));

vi.mock("@/components/mcp/surface", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/mcp/surface")>()),
  ...surfaceApi,
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, values?: Record<string, string>) =>
      key.replace("{{name}}", values?.name ?? "{{name}}"),
  }),
}));

const server: McpServerConfig = {
  type: "streamableHttp",
  command: "",
  args: [],
  env: {},
  cwd: "",
  url: "https://tools.example.test/mcp",
  headers: {},
  tool_timeout: 30,
  enabled_tools: [],
  disabled_tools: [],
  enabled: true,
  auth: "",
  catalog_entry: "",
};

const initial: McpStoreState = {
  servers: { research: server },
  status: [],
  user: null,
};

const empty: McpStoreState = { servers: {}, status: [], user: null };

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useMcpServers deletion confirmation", () => {
  it("leaves the server configured when the person declines confirmation", async () => {
    surfaceApi.loadMcpSurface.mockResolvedValue(initial);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const { result } = renderHook(() => useMcpServers(SPACE_MCP_SURFACE));

    await waitFor(() => expect(result.current.servers).toEqual(initial.servers));
    await act(async () => result.current.remove("research"));

    expect(confirm).toHaveBeenCalledWith('Delete MCP server "research"?');
    expect(result.current.servers).toEqual(initial.servers);
    expect(surfaceApi.deleteMcpSurfaceServer).not.toHaveBeenCalled();
    expect(surfaceApi.writeMcpSurface).not.toHaveBeenCalled();
  });

  it("removes the server from the visible state after confirmed deletion", async () => {
    surfaceApi.loadMcpSurface.mockResolvedValue(initial);
    surfaceApi.writeMcpSurface.mockResolvedValue(empty);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const { result } = renderHook(() => useMcpServers(SPACE_MCP_SURFACE));

    await waitFor(() => expect(result.current.servers).toEqual(initial.servers));
    await act(async () => result.current.remove("research"));

    expect(surfaceApi.writeMcpSurface).toHaveBeenCalledWith(
      SPACE_MCP_SURFACE,
      initial.servers,
      {},
    );
    expect(surfaceApi.deleteMcpSurfaceServer).not.toHaveBeenCalled();
    expect(result.current.saveError).toBeNull();
  });
});
