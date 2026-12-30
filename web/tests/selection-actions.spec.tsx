// MIT-licensed project file (not derived from DeepTutor sources).
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import SelectionActions, {
  type SelectionAnchor,
} from "@/features/chat/components/SelectionActions";
import { initI18n } from "@/i18n/init";

initI18n("en");

afterEach(cleanup);

function renderBar(anchor: SelectionAnchor) {
  const onAddToChat = vi.fn();
  const onAsk = vi.fn();
  const onDismiss = vi.fn();
  render(
    <SelectionActions
      anchor={anchor}
      onAddToChat={onAddToChat}
      onAsk={onAsk}
      onDismiss={onDismiss}
    />,
  );
  return { onAddToChat, onAsk, onDismiss, bar: screen.getByRole("toolbar") };
}

it("asks Dito about the passage straight away, with no one else to pick", () => {
  const { onAsk, onAddToChat } = renderBar({ left: 100, right: 400, top: 100, bottom: 120 });

  fireEvent.click(screen.getByRole("button", { name: "Ask Dito" }));

  expect(onAsk).toHaveBeenCalledTimes(1);
  expect(onAddToChat).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Ask someone else" })).toBeNull();
  expect(screen.queryByRole("menu")).toBeNull();
});

it("closes on Escape", () => {
  const { onDismiss } = renderBar({ left: 100, right: 400, top: 100, bottom: 120 });

  fireEvent.keyDown(document, { key: "Escape" });
  fireEvent.keyDown(document, { key: "Enter" });

  expect(onDismiss).toHaveBeenCalledTimes(1);
});

it("sits below the selection when the bar fits there, above it near the bottom edge", () => {
  const height = window.innerHeight;
  const first = renderBar({ left: 100, right: 400, top: 100, bottom: 120 });
  expect(first.bar.style.top).toBe("128px");
  cleanup();

  const second = renderBar({
    left: 100,
    right: 400,
    top: height - 40,
    bottom: height - 20,
  });
  expect(second.bar.style.top).toBe(`${height - 40 - 36 - 8}px`);
});
