// Modified by the Gradus project, 2026.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { composerText } from "@/tests/helpers/composer-editor";

initI18n("en");

const routeState = vi.hoisted(() => ({
  docId: "doc-alpha" as string | string[],
  push: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useParams: () => ({ docId: routeState.docId }),
  useRouter: () => ({ push: routeState.push }),
}));

import CoWriterPage from "@/app/(workspace)/co-writer/[docId]/page";

const DOCS: Record<string, { id: string; title: string; content: string; revision: number }> = {
  "doc-alpha": { id: "doc-alpha", title: "Linear Algebra", content: "Basis vectors", revision: 1 },
  "doc-beta": { id: "doc-beta", title: "Calculus", content: "Limits and continuity", revision: 2 },
};

beforeEach(() => {
  routeState.docId = "doc-alpha";
  routeState.push.mockReset();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/auth/status")) {
        return Response.json({ enabled: false, authenticated: false });
      }
      if (url.includes("/backlinks")) {
        return Response.json({ pages: [] });
      }
      const match = url.match(/\/api\/documents\/([^/?]+)/);
      if (match && DOCS[match[1]]) {
        const doc = DOCS[match[1]];
        return Response.json({
          ...doc,
          icon: "",
          cover: "",
          pinned: false,
          created_at: 1,
          updated_at: 1,
        });
      }
      if (url.includes("/api/documents")) {
        return Response.json({
          documents: Object.values(DOCS).map((doc) => ({
            ...doc,
            preview: doc.content,
            icon: "",
            cover: "",
            pinned: false,
            created_at: 1,
            updated_at: 1,
          })),
        });
      }
      return Response.json({});
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("co-writer route integration", () => {
  it("loads the document named by the route param and remounts on docId changes", async () => {
    const { rerender } = render(<CoWriterPage />);
    await waitFor(
      () => expect(composerText(screen.getByRole("textbox", { name: "Note content" }))).toBe("Basis vectors"),
      { timeout: 5000 },
    );

    routeState.docId = ["doc-beta"];
    rerender(<CoWriterPage />);
    await waitFor(() =>
      expect(composerText(screen.getByRole("textbox", { name: "Note content" }))).toBe(
        "Limits and continuity",
      ),
    );
  });

  it("does not offer sub-page or parent-level controls on a note page", async () => {
    render(<CoWriterPage />);
    await screen.findByRole("textbox", { name: "Note content" });
    fireEvent.click(screen.getByRole("button", { name: "More note actions" }));
    expect(screen.queryByRole("menuitem", { name: /subpage|top level/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /subpage/i })).toBeNull();
  });
});
