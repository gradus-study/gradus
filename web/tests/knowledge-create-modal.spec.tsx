// MIT-licensed project file (not derived from DeepTutor sources).
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import CreateKbModal from "@/components/knowledge/CreateKbModal";
import KnowledgePage from "@/components/knowledge/KnowledgePage";
import { initI18n } from "@/i18n/init";
import { DEFAULT_UPLOAD_POLICY } from "@/lib/knowledge-helpers";

const probeLinkedFolder = vi.hoisted(() => vi.fn());
const route = vi.hoisted(() => ({
  kbName: undefined as string | undefined,
  engine: null as string | null,
}));
const knowledgeState = vi.hoisted(() => ({
  kbs: [] as unknown[],
  providers: [
    {
      id: "library_search",
      name: "Library search",
      description: "Local search",
      configured: true,
      linkable: true,
      modes: [],
    },
  ],
}));

vi.mock("@/features/knowledge/api/catalog", async () => {
  const actual = await vi.importActual<
    typeof import("@/features/knowledge/api/catalog")
  >("@/features/knowledge/api/catalog");
  return { ...actual, probeLinkedFolder };
});

vi.mock("@/hooks/useKnowledgeBases", () => ({
  useKnowledgeBases: () => ({
    kbs: knowledgeState.kbs,
    providers: knowledgeState.providers,
    uploadPolicy: DEFAULT_UPLOAD_POLICY,
    loading: false,
    error: null,
    setError: vi.fn(),
    tasksByKb: {},
    historyByKb: {},
    clearHistory: vi.fn(),
    refresh: vi.fn(async () => {}),
    createKb: vi.fn(async () => ({ id: "created" })),
    uploadFiles: vi.fn(async () => {}),
    setDefault: vi.fn(async () => {}),
    reindex: vi.fn(async () => {}),
    retry: vi.fn(async () => {}),
    deleteKb: vi.fn(async () => {}),
    connectLinkedFolder: vi.fn(async () => {}),
    linkFolder: vi.fn(async () => ({})),
    unlinkFolder: vi.fn(async () => {}),
    syncLinkedFolder: vi.fn(async () => ({})),
  }),
}));

vi.mock("@/components/knowledge/KnowledgeHome", () => ({
  default: ({ onCreate }: { onCreate: () => void }) => (
    <button type="button" onClick={onCreate}>
      New knowledge base
    </button>
  ),
}));

vi.mock("@/components/knowledge/KnowledgeBaseDetail", () => ({
  default: ({ onCreate }: { onCreate: () => void }) => (
    <button type="button" onClick={onCreate}>
      Create your first knowledge base
    </button>
  ),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () =>
    route.kbName ? `/knowledge-bases/${route.kbName}` : "/knowledge-bases",
  useSearchParams: () =>
    new URLSearchParams(route.engine ? `engine=${route.engine}` : ""),
  useParams: () => ({ kbName: route.kbName }),
}));

initI18n("en");

const provider = knowledgeState.providers[0];

function renderModal(
  overrides: Partial<React.ComponentProps<typeof CreateKbModal>> = {},
) {
  return render(
    <CreateKbModal
      isOpen
      onClose={vi.fn()}
      providers={knowledgeState.providers as never}
      uploadPolicy={DEFAULT_UPLOAD_POLICY}
      onCreate={vi.fn(async () => {})}
      onConnectLinkedFolder={vi.fn(async () => {})}
      {...overrides}
    />,
  );
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  route.kbName = undefined;
  route.engine = null;
  knowledgeState.kbs = [];
  knowledgeState.providers = [provider];
});

describe("CreateKbModal", () => {
  it("creates a named knowledge base and closes after the request succeeds", async () => {
    const user = userEvent.setup();
    const onCreate = vi.fn(async () => {});
    const onClose = vi.fn();
    renderModal({ onCreate, onClose });

    await user.type(screen.getAllByRole("textbox")[0], " papers ");
    await user.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() =>
      expect(onCreate).toHaveBeenCalledWith(
        expect.objectContaining({
          name: "papers",
          provider: "library_search",
          files: [],
        }),
      ),
    );
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("requires a successful folder probe before linking and reports probe failures", async () => {
    const user = userEvent.setup();
    const onConnectLinkedFolder = vi.fn(async () => {});
    probeLinkedFolder
      .mockRejectedValueOnce(new Error("folder is not readable"))
      .mockResolvedValueOnce({
        ok: true,
        version: "v1",
        doc_count: 3,
        warnings: ["one document is stale"],
      });
    renderModal({ onConnectLinkedFolder });

    await user.click(
      screen.getByRole("button", { name: /Link existing/ }),
    );
    await user.type(screen.getAllByRole("textbox")[0], "papers");
    const path = screen.getAllByRole("textbox")[1];
    await user.type(path, "/tmp/index");
    const dialog = screen.getByRole("dialog");
    const link = within(dialog).getByRole("button", { name: "Link" });
    expect(link).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Check folder" }));
    expect(await screen.findByText("folder is not readable")).toBeVisible();
    expect(link).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Check folder" }));
    expect(await screen.findByText("Ready index found")).toBeVisible();
    expect(screen.getByText("3 documents")).toBeVisible();
    expect(screen.getByText("one document is stale")).toBeVisible();
    await user.click(link);

    await waitFor(() =>
      expect(onConnectLinkedFolder).toHaveBeenCalledWith({
        name: "papers",
        folderPath: "/tmp/index",
        provider: "library_search",
      }),
    );
  });
});

describe("KnowledgePage create entry points", () => {
  beforeEach(() => {
    knowledgeState.kbs = [];
  });

  it.each([
    ["the overview", undefined, null],
    ["the fallback overview when its engine disappeared", undefined, "missing"],
    ["the empty knowledge-base detail", "missing", null],
  ])("opens the create modal from %s", async (_label, kbName, engine) => {
    const user = userEvent.setup();
    route.kbName = kbName;
    route.engine = engine;
    render(<KnowledgePage />);

    const trigger =
      kbName === "missing"
        ? await screen.findByRole("button", {
            name: "Create your first knowledge base",
          })
        : await screen.findByRole("button", { name: "New knowledge base" });
    await user.click(trigger);

    expect(await screen.findByRole("dialog")).toBeVisible();
  });
});
