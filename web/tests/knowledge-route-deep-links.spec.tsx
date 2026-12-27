// MIT-licensed project file (not derived from DeepTutor sources).
/** Knowledge page deep links preserve document keys and distinguish library routes. */
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";
import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { rawCatalog, rawLibrary } from "./knowledge-fixtures";
import { nav, resetRouteState } from "./helpers/knowledge-route";

vi.mock("next/navigation", async () => (await import("./helpers/knowledge-route")).navigationModule());
vi.mock("@/hooks/useAuthStatus", async () => (await import("./helpers/knowledge-route")).authModule());
vi.mock("@/hooks/useDevice", async () => (await import("./helpers/knowledge-route")).deviceModule());
vi.mock("@/features/knowledge/api/ocrQueue", async () => (await import("./helpers/knowledge-route")).queueModule());

describe("the knowledge page route", () => {
  beforeEach(() => resetRouteState());

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("writes the opened book's document key into the address bar", async () => {
    const user = userEvent.setup();
    render(<TmKnowledgePage />);

    await user.click(
      await screen.findByRole("button", { name: /Automatic Control/ }),
    );
    expect(nav.replace).toHaveBeenCalledWith(
      "/knowledge-bases?book=books%2Fcontrol.pdf",
      { scroll: false },
    );
  });

  it("keeps three purely non-Latin libraries distinct, and routes each tab to its own id", async () => {
    const ids = [
      "user:kb:我的资料",
      "user:kb:课堂笔记",
      "user:kb:错题本",
    ];
    const names = ["我的资料", "课堂笔记", "错题本"];
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({
        total: 0,
        libraries: ids.map((kb_id, index) =>
          rawLibrary({
            kb_id,
            name: names[index],
            source: "user",
            read_only: false,
          }),
        ),
      }),
    );
    const messages: string[] = [];
    vi.spyOn(console, "error").mockImplementation((...args) => {
      messages.push(args.map(String).join(" "));
    });
    vi.spyOn(console, "warn").mockImplementation((...args) => {
      messages.push(args.map(String).join(" "));
    });

    render(<TmKnowledgePage />);

    const tabs = await screen.findAllByRole("tab");
    expect(tabs).toHaveLength(4);
    const domIds = tabs.map((tab) => tab.id);
    expect(new Set(domIds).size).toBe(domIds.length);
    expect(domIds.some((id) => id.endsWith("user-kb-"))).toBe(false);
    for (const id of ids) {
      expect(domIds.some((domId) => domId.includes(encodeURIComponent(id)))).toBe(
        true,
      );
    }
    const controls = tabs.map((tab) => tab.getAttribute("aria-controls"));
    expect(controls.every(Boolean)).toBe(true);
    expect(new Set(controls).size).toBe(controls.length);

    for (const [index, name] of names.entries()) {
      nav.replace.mockClear();
      await userEvent.click(screen.getByRole("tab", { name: new RegExp(name) }));
      await waitFor(() =>
        expect(nav.replace).toHaveBeenCalledWith(
          `/knowledge-bases?kb=${encodeURIComponent(ids[index])}`,
          { scroll: false },
        ),
      );
    }
    expect(messages).toEqual([]);
  });
});
