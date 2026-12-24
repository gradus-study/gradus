import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import KbKiwixArticlesSection from "@/components/knowledge/KbKiwixArticlesSection";
import type { KnowledgeBase } from "@/lib/knowledge-helpers";

const fixture = vi.hoisted(() => ({
  searchKiwixArticles: vi.fn(),
}));

vi.mock("@/features/knowledge/api/client", () => ({
  searchKiwixArticles: fixture.searchKiwixArticles,
}));

vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

it("displays Kiwix search results without importing articles or navigating", async () => {
  const user = userEvent.setup();
  const kb: KnowledgeBase = {
    id: "account:kb:encyclopedia",
    name: "Encyclopedia",
    metadata: { type: "kiwix", zim_title: "Offline encyclopedia" },
  };
  fixture.searchKiwixArticles.mockResolvedValue([
    {
      title: "Linear algebra",
      article_path: "A/Linear_algebra",
      excerpt: "The study of vector spaces.",
    },
  ]);
  render(<KbKiwixArticlesSection kb={kb} />);

  await user.type(screen.getByRole("textbox", { name: "Search articles" }), "algebra");
  await user.click(screen.getByRole("button", { name: "Search" }));

  const title = await screen.findByText("Linear algebra");
  const result = screen.getByRole("listitem");
  expect(fixture.searchKiwixArticles).toHaveBeenCalledWith(kb.id, "algebra");
  expect(within(result).getByText("The study of vector spaces.")).toBeVisible();
  expect(within(result).queryByRole("button")).not.toBeInTheDocument();
  expect(within(result).queryByRole("link")).not.toBeInTheDocument();
  expect(result.querySelector("[tabindex]")).toBeNull();
  expect(title).toBeVisible();
});
