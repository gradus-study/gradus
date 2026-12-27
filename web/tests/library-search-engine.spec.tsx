// MIT-licensed project file (not derived from DeepTutor sources).
import { createRef } from "react";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import KnowledgeHome from "@/components/knowledge/KnowledgeHome";
import { invalidateKnowledgeCaches } from "@/features/knowledge/api/catalog";
import { listRagProviders } from "@/features/knowledge/api/client";
import { TmNewLibraryDialog } from "@/features/ui-layout/tm/knowledge/TmNewLibraryDialog";
import { initI18n } from "@/i18n/init";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

initI18n("zh");

// The engine as GET /api/knowledge-bases/rag-providers lists it: English text, translated by the page.
const LIBRARY_SEARCH = {
  id: "library_search",
  name: "Library search",
  description:
    "Finds material in your books and documents: every page goes into a full-text index, the search matches both the words and the meaning, ranks what it finds and checks that it fits the question. Each source points to its page. Needs no other service.",
  configured: true,
  requires_api_key: false,
};

afterEach(() => {
  cleanup();
  invalidateKnowledgeCaches();
  vi.unstubAllGlobals();
});

describe("the library search engine", () => {
  it("shows its name and description in the learner's language on the knowledge home", async () => {
    stubFetch((request) =>
      request.pathname === "/api/knowledge-bases/rag-providers"
        ? jsonResponse({ providers: [LIBRARY_SEARCH] })
        : undefined,
    );
    const providers = await listRagProviders({ force: true });

    render(
      <KnowledgeHome
        kbs={[]}
        providers={providers}
        onOpenKb={vi.fn()}
        onOpenEngine={vi.fn()}
        onOpenSource={vi.fn()}
        onCreate={vi.fn()}
        activeSection="knowledge-engines"
        onSectionChange={vi.fn()}
      />,
    );

    expect(screen.getByText("资料库检索")).toBeTruthy();
    expect(
      screen.getByText(
        "在你的书和资料里找材料：每一页都进全文索引，同时按字面和意思找，排好序再判断是否对题，出处精确到页。不需要另外的服务。",
      ),
    ).toBeTruthy();
    expect(screen.queryByText(LIBRARY_SEARCH.name)).toBeNull();
    expect(screen.queryByText(LIBRARY_SEARCH.description)).toBeNull();
  });

  it("is the engine a new library is created with", async () => {
    const { calls } = stubFetch((request) =>
      request.pathname === "/api/knowledge-bases" && request.method === "POST"
        ? jsonResponse({ id: "user:kb:课堂笔记", task_id: "t1" })
        : undefined,
    );
    const onCreated = vi.fn();

    render(
      <TmNewLibraryDialog
        initialName="课堂笔记"
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onCreated={onCreated}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "创建" }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledWith({ id: "user:kb:课堂笔记", name: "课堂笔记" }));
    const created = calls.find((call) => call.method === "POST");
    expect(created?.body).toBeInstanceOf(FormData);
    const form = created?.body as FormData;
    expect(form.get("name")).toBe("课堂笔记");
    expect(form.get("rag_provider")).toBe("library_search");
  });
});
