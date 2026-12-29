import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import CoWriterHomePage from "@/app/(workspace)/co-writer/page";
import { initI18n } from "@/i18n/init";

const { push } = vi.hoisted(() => ({ push: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
}));

initI18n("en");

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/documents")) {
        return Response.json({
          documents: [
            {
              id: "note-one",
              title: "First note",
              preview: "First body",
              revision: 1,
              icon: "",
              pinned: false,
              created_at: 1,
              updated_at: 1,
            },
            {
              id: "note-two",
              title: "Second note",
              preview: "Second body",
              revision: 1,
              icon: "",
              pinned: false,
              created_at: 1,
              updated_at: 2,
            },
          ],
        });
      }
      return Response.json({});
    }),
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  push.mockReset();
});

it("renders every note as a flat sibling in the notebook list", async () => {
  const { container } = render(<CoWriterHomePage />);
  await waitFor(() => expect(screen.getByRole("link", { name: "First note" })).toBeTruthy());
  expect(screen.getByRole("link", { name: "Second note" })).toBeTruthy();
  const cards = container.querySelectorAll(".dt-notes-grid > article.dt-notes-card");
  expect(cards).toHaveLength(2);
  expect(cards[0].parentElement).toBe(cards[1].parentElement);
});
