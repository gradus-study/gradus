// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The course draft card is a summary that opens the draft page, while its menus hold
 * create and abandon actions.
 *
 * The body opens on click, Enter, or Space; the ⋯ menu and its items do not. Abandon asks first,
 * then removes the card.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { CourseDraftCard } from "@/components/space/learning/CourseDraftCard";
import { initI18n } from "@/i18n/init";
import {
  mocks, draft, card, cardBody, dialog, renderCard, openPanel, resetCourseDraftMenuApi,
} from "./helpers/course-draft-menu";

vi.mock("@/lib/course-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/course-api")>();
  const helper = await import("./helpers/course-draft-menu-mocks");
  return helper.withCourseDraftMenuApi(actual);
});

initI18n("zh");

beforeEach(() => resetCourseDraftMenuApi());

describe("the draft card opens the draft", () => {
  it("opens on a body click and on Enter or Space, and the primary button opens it too", async () => {
    const user = userEvent.setup();
    await renderCard();
    fireEvent.click(cardBody());
    expect(dialog()).toBeInTheDocument();
    fireEvent.click(within(dialog()).getByRole("button", { name: "关闭课程草案" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    cardBody().focus();
    await user.keyboard("{Enter}");
    expect(dialog()).toBeInTheDocument();
    fireEvent.click(within(dialog()).getByRole("button", { name: "关闭课程草案" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    cardBody().focus();
    await user.keyboard(" ");
    expect(dialog()).toBeInTheDocument();
    fireEvent.click(within(dialog()).getByRole("button", { name: "关闭课程草案" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: "打开草案" }));
    expect(dialog()).toBeInTheDocument();
    await act(async () => {});
  });

  it("keeps the body a real button with no focusable element nested inside it", async () => {
    await renderCard();
    expect(card()).not.toHaveAttribute("role", "button");
    expect(cardBody()).toBeInTheDocument();
    expect(cardBody().querySelector("button, a, input, select, textarea, [tabindex]")).toBeNull();
  });

  it("the ⋯ trigger and its items never open the draft", async () => {
    await renderCard();
    fireEvent.click(screen.getByRole("button", { name: "草案选项" }));
    expect(screen.getByRole("menu")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();

    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "放弃规划" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
  });

  it("disables confirm and abandon while the tutor is streaming", async () => {
    mocks.fetchDraft.mockResolvedValue(draft());
    render(<CourseDraftCard pathId="path_1" revision={1} sessionId="sess_1" streaming />);
    await waitFor(() => expect(card()).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "草案选项" }));
    const menu = screen.getByRole("menu");
    expect(within(menu).getByRole("menuitem", { name: "确认创建" })).toBeDisabled();
    expect(within(menu).getByRole("menuitem", { name: "放弃规划" })).toBeDisabled();
  });
});

describe("the card's ⋯ menu", () => {
  it("confirms creation from the menu", async () => {
    await renderCard();
    fireEvent.click(screen.getByRole("button", { name: "草案选项" }));
    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "确认创建" }));
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledWith("crs_1"));
  });

  it("asks before abandoning, then removes the card and tells the conversation", async () => {
    const events: CustomEvent[] = [];
    const listener = (event: Event) => events.push(event as CustomEvent);
    window.addEventListener("dt:course-draft-changed", listener);
    await renderCard();

    fireEvent.click(screen.getByRole("button", { name: "草案选项" }));
    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "放弃规划" }));
    const confirm = screen.getByRole("alertdialog");
    expect(within(confirm).getByText("放弃规划？")).toBeInTheDocument();
    fireEvent.click(within(confirm).getByRole("button", { name: "放弃规划" }));

    await waitFor(() => expect(mocks.abandon).toHaveBeenCalledWith("path_1", "sess_1"));
    await waitFor(() => expect(document.querySelector("[data-course-draft-card]")).toBeNull());
    expect(events.map((event) => event.detail)).toContainEqual(
      expect.objectContaining({ pathId: "path_1", kind: "abandoned" }),
    );
    window.removeEventListener("dt:course-draft-changed", listener);
  });
});

describe("the draft page's ⋯ menu", () => {
  it("holds abandon and version history", async () => {
    const panel = await openPanel();
    fireEvent.click(within(panel).getByRole("button", { name: "草案选项" }));
    const menu = within(panel).getByRole("menu");
    expect(within(menu).getByRole("menuitem", { name: "版本记录" })).toBeInTheDocument();
    expect(within(menu).getByRole("menuitem", { name: "放弃规划" })).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "确认创建" })).toBeInTheDocument();
  });
});
