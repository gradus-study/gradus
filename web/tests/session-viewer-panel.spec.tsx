// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef } from "react";
import { expect, it, vi } from "vitest";

import SessionViewerPanel, {
  type SessionViewerPanelHandle,
} from "@/components/chat/home/SessionViewerPanel";
import { initI18n } from "@/i18n/init";
import { buildSessionActivity } from "@/lib/session-activity";

vi.mock("@/components/tasks/TaskPanelSection", () => ({
  default: () => null,
}));

initI18n("en");

it("keeps an explicit return to the conversation inside the Activity view", async () => {
  const onClose = vi.fn();

  render(
    <SessionViewerPanel
      open
      sessionId="session-a"
      activity={buildSessionActivity([])}
      onClose={onClose}
      onAutoOpen={() => {}}
    />,
  );

  const back = await screen.findByRole("button", { name: "Back to conversation" });
  expect(back).toBeVisible();
  expect(back.parentElement).toHaveClass("sticky", "top-0");

  fireEvent.click(back);
  expect(onClose).toHaveBeenCalledTimes(1);
});

async function renderWebTab(url: string) {
  const ref = createRef<SessionViewerPanelHandle>();
  const view = render(
    <SessionViewerPanel
      ref={ref}
      open
      sessionId="session-a"
      activity={buildSessionActivity([])}
      onClose={() => {}}
      onAutoOpen={() => {}}
    />,
  );
  act(() => ref.current?.openWebTab(url));
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Open in browser" })).toBeVisible(),
  );
  return view;
}

it.each([
  "http://localhost/chat",
  "http://LOCALHOST:80/chat",
  "http://user:password@localhost/chat",
  " http://localhost/chat",
  "http://local\thost/chat",
  "/chat",
  "chat",
  "//example.com/page",
  "http:example.com",
  "http:/example.com",
])("opens HTTP(S) fallback %j in the browser without an iframe", async (url) => {
  const open = vi.spyOn(window, "open").mockImplementation(() => null);
  const { container } = await renderWebTab(url);

  expect(container.querySelector("iframe")).toBeNull();
  expect(screen.queryByText(/^Loading .*…$/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Open in browser" }));
  expect(open).toHaveBeenCalledWith(
    new URL(url, window.location.href).href,
    "_blank",
    "noopener,noreferrer",
  );
});

it.each([
  "javascript:alert(document.domain)",
  " JavaScript:alert(1)",
  "data:text/html,<script>parent.document.title='changed'</script>",
  "blob:http://localhost/preview",
  "blob:https://example.com/preview",
  "about:blank",
  "file:///preview.html",
  "https://",
  "",
])("never opens or embeds non-HTTP(S) URL %j", async (url) => {
  const open = vi.spyOn(window, "open").mockImplementation(() => null);
  const { container } = await renderWebTab(url);

  expect(container.querySelector("iframe")).toBeNull();
  const button = screen.getByRole("button", { name: "Open in browser" });
  expect(button).toBeDisabled();
  fireEvent.click(button);
  expect(open).not.toHaveBeenCalled();
});

it.each([
  "https://example.com/page",
  "http://example.com/page",
  "https://localhost/chat",
  "http://localhost:3000/chat",
  "http://[::1]/chat",
])("embeds cross-origin HTTP(S) URL %s with the existing sandbox", async (url) => {
  const { container } = await renderWebTab(url);
  const frame = container.querySelector("iframe");

  expect(frame).toHaveAttribute("src", url);
  expect(frame).toHaveAttribute(
    "sandbox",
    "allow-scripts allow-same-origin allow-forms allow-popups",
  );
  expect(frame).toHaveAttribute("referrerpolicy", "no-referrer");
  expect(screen.getByRole("button", { name: "Open in browser" })).toBeVisible();
});

it("marks a tab a page reload would lose, also after switching conversations", async () => {
  const ref = createRef<SessionViewerPanelHandle>();
  const panel = (sessionId: string) => (
    <SessionViewerPanel
      ref={ref}
      open
      sessionId={sessionId}
      activity={buildSessionActivity([])}
      onClose={() => {}}
      onAutoOpen={() => {}}
    />
  );
  const { container, rerender } = render(panel("session-a"));
  const kept = () => container.querySelector("[data-keep-page]");
  await act(async () => ref.current?.openReaderTab({ bookId: "kb1.a.b", pageId: "3" }));
  expect(kept()).toBeNull();
  act(() => ref.current?.openWebTab("https://example.com/page"));
  expect(kept()).not.toBeNull();
  rerender(panel("session-b"));
  expect(kept()).not.toBeNull();
});
