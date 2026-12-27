// Modified by the Gradus project, 2026.
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";

initI18n("en");

const routeState = vi.hoisted(() => ({
  docId: "doc-alpha" as string | string[],
  push: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useParams: () => ({ docId: routeState.docId }),
  useRouter: () => ({ push: routeState.push }),
}));

vi.mock("@/components/editor/MarkdownEditor", () => ({
  MarkdownEditor: ({
    value,
    onChange,
    ariaLabel,
  }: {
    value: string;
    onChange: (value: string) => void;
    ariaLabel: string;
  }) => (
    <textarea
      aria-label={ariaLabel}
      value={value}
      onChange={(event) => onChange(event.target.value)}
    />
  ),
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
          parent_id: null,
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
            parent_id: null,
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
    const editor = (await screen.findByRole("textbox", {
      name: "Note content",
    })) as HTMLTextAreaElement;
    expect(editor.value).toBe("Basis vectors");

    routeState.docId = ["doc-beta"];
    rerender(<CoWriterPage />);
    await waitFor(() => {
      const updated = screen.getByRole("textbox", {
        name: "Note content",
      }) as HTMLTextAreaElement;
      expect(updated.value).toBe("Limits and continuity");
    });
  });
});
