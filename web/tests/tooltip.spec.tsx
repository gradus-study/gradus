// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import Tooltip, { placeTooltip } from "@/shared/ui/Tooltip";

afterEach(() => {
  vi.useRealTimers();
});

function visualTooltip(): HTMLElement | null {
  return document.body.querySelector('[role="tooltip"].fixed');
}

it("keeps an accessible description connected before the visual hint opens", () => {
  render(
    <Tooltip label="Open settings">
      <button type="button">Settings</button>
    </Tooltip>,
  );
  const button = screen.getByRole("button", { name: "Settings" });
  const describedBy = button.getAttribute("aria-describedby");
  expect(describedBy).toBeTruthy();
  expect(document.getElementById(describedBy!)).toHaveTextContent("Open settings");
});

it("renders through a body portal and keeps keyboard focus visible", async () => {
  const { container } = render(
    <div className="overflow-hidden">
      <Tooltip label="A long keyboard hint" side="top">
        <button type="button">Action</button>
      </Tooltip>
    </div>,
  );
  const button = screen.getByRole("button", { name: "Action" });
  fireEvent.focus(button);
  await waitFor(() =>
    expect(visualTooltip()?.parentElement).toBe(document.body),
  );

  fireEvent.pointerLeave(button.parentElement!, { pointerType: "mouse" });
  expect(visualTooltip()).toBeInTheDocument();
  expect(container.querySelector('[role="tooltip"].fixed')).toBeNull();

  fireEvent.keyDown(button.parentElement!, { key: "Escape" });
  expect(visualTooltip()).toBeNull();
});

it("shows on touch and on hover over a disabled trigger", async () => {
  vi.useFakeTimers();
  render(
    <Tooltip label="Unavailable because setup is incomplete" delay={20}>
      <button type="button" disabled>
        Disabled
      </button>
    </Tooltip>,
  );
  const wrapper = screen.getByRole("button", { name: "Disabled" }).parentElement!;
  fireEvent.pointerEnter(wrapper, { pointerType: "mouse" });
  await act(async () => {
    vi.advanceTimersByTime(20);
    await import("@/shared/ui/TooltipLayer");
  });
  expect(visualTooltip()).toHaveTextContent("Unavailable because setup is incomplete");

  fireEvent.pointerLeave(wrapper, { pointerType: "mouse" });
  expect(visualTooltip()).toBeNull();
  fireEvent.pointerDown(wrapper, { pointerType: "touch" });
  expect(visualTooltip()).toHaveTextContent("Unavailable because setup is incomplete");
});

it("keeps list cards as list items while exposing focus and touch hints", async () => {
  render(
    <ul>
      <Tooltip label="View details" as="li">
        <div role="button" tabIndex={0} aria-label="View details: Example">
          Example
          <button type="button">Edit</button>
        </div>
      </Tooltip>
    </ul>,
  );

  const card = screen.getByRole("button", { name: "View details: Example" });
  const list = screen.getByRole("list");
  expect(list.children).toHaveLength(1);
  expect(list.firstElementChild?.tagName).toBe("LI");
  expect(card.getAttribute("aria-describedby")).toBeTruthy();
  expect(document.getElementById(card.getAttribute("aria-describedby")!)).toHaveTextContent(
    "View details",
  );

  fireEvent.focus(card);
  await waitFor(() => expect(visualTooltip()).toHaveTextContent("View details"));
  fireEvent.pointerOver(screen.getByRole("button", { name: "Edit" }), { pointerType: "mouse" });
  expect(visualTooltip()).toBeNull();
  fireEvent.focus(card);
  await waitFor(() => expect(visualTooltip()).toHaveTextContent("View details"));
  fireEvent.blur(card);
  expect(visualTooltip()).toBeNull();

  fireEvent.pointerDown(card, { pointerType: "touch" });
  await waitFor(() => expect(visualTooltip()).toHaveTextContent("View details"));
  fireEvent.pointerDown(screen.getByRole("button", { name: "Edit" }), { pointerType: "touch" });
  expect(visualTooltip()).toBeNull();
});

it("flips and clamps near viewport edges", () => {
  const rect = (values: Partial<DOMRect>): DOMRect =>
    ({
      x: 0,
      y: 0,
      top: 0,
      right: 0,
      bottom: 0,
      left: 0,
      width: 0,
      height: 0,
      toJSON: () => ({}),
      ...values,
    }) as DOMRect;
  const placed = placeTooltip(
    rect({ left: 4, right: 24, top: 40, bottom: 60, width: 20, height: 20 }),
    rect({ width: 180, height: 40 }),
    "left",
    240,
    120,
  );
  expect(placed.side).toBe("right");
  expect(placed.left).toBeGreaterThanOrEqual(8);
  expect(placed.top).toBeGreaterThanOrEqual(8);
  expect(placed.left + 180).toBeLessThanOrEqual(232);
});

it("dismisses on a pointer press before the click can reflow the trigger", async () => {
  render(
    <Tooltip label="Collapse sidebar">
      <button type="button">Collapse</button>
    </Tooltip>,
  );
  const trigger = screen.getByRole("button", { name: "Collapse" });
  const wrapper = trigger.parentElement!;
  fireEvent.pointerEnter(wrapper, {
    pointerType: "mouse",
    clientX: 10,
    clientY: 10,
  });
  await waitFor(() =>
    expect(visualTooltip()).toHaveTextContent("Collapse sidebar"),
  );

  fireEvent.pointerDown(trigger, {
    pointerType: "mouse",
    clientX: 10,
    clientY: 10,
  });
  expect(visualTooltip()).toBeNull();
});

it("keeps the hint dismissed through a press, focus, and click in one activation", async () => {
  render(
    <Tooltip label="Collapse sidebar">
      <button type="button">Collapse</button>
    </Tooltip>,
  );
  const trigger = screen.getByRole("button", { name: "Collapse" });
  const wrapper = trigger.parentElement!;
  fireEvent.pointerEnter(wrapper, {
    pointerType: "mouse",
    clientX: 10,
    clientY: 10,
  });
  await waitFor(() =>
    expect(visualTooltip()).toHaveTextContent("Collapse sidebar"),
  );

  fireEvent.pointerDown(trigger, { pointerType: "mouse" });
  // The browser focuses the button between pointerdown and pointerup; that is
  // pointer-origin focus, not a keyboard request for the hint.
  fireEvent.focus(trigger);
  fireEvent.pointerUp(trigger, { pointerType: "mouse" });
  fireEvent.click(trigger);
  expect(visualTooltip()).toBeNull();

  fireEvent.pointerLeave(wrapper, { pointerType: "mouse" });
  expect(visualTooltip()).toBeNull();
});

it("dismisses on a keyboard activation before the trigger is replaced", async () => {
  render(
    <Tooltip label="Collapse sidebar">
      <button type="button">Collapse</button>
    </Tooltip>,
  );
  const trigger = screen.getByRole("button", { name: "Collapse" });
  const wrapper = trigger.parentElement!;
  fireEvent.pointerEnter(wrapper, { pointerType: "mouse" });
  await waitFor(() =>
    expect(visualTooltip()).toHaveTextContent("Collapse sidebar"),
  );

  fireEvent.keyDown(trigger, { key: "Enter" });
  expect(visualTooltip()).toBeNull();
});

function SidebarLike({ initiallyCollapsed = false }: { initiallyCollapsed?: boolean }) {
  const [collapsed, setCollapsed] = useState(initiallyCollapsed);
  if (collapsed) {
    return (
      <aside>
        <Tooltip label="Expand sidebar" side="right">
          <button type="button" onClick={() => setCollapsed(false)}>
            Expand
          </button>
        </Tooltip>
      </aside>
    );
  }
  return (
    <aside>
      <Tooltip label="Collapse sidebar">
        <button type="button" onClick={() => setCollapsed(true)}>
          Collapse
        </button>
      </Tooltip>
    </aside>
  );
}

it("dismisses the sidebar toggle's hint when the click swaps it for the rail control", async () => {
  render(<SidebarLike />);
  const trigger = screen.getByRole("button", { name: "Collapse" });
  const wrapper = trigger.parentElement!;
  fireEvent.pointerEnter(wrapper, {
    pointerType: "mouse",
    clientX: 10,
    clientY: 10,
  });
  await waitFor(() =>
    expect(visualTooltip()).toHaveTextContent("Collapse sidebar"),
  );

  fireEvent.pointerDown(trigger, { pointerType: "mouse" });
  fireEvent.pointerUp(trigger, { pointerType: "mouse" });
  fireEvent.click(trigger);

  expect(screen.getByRole("button", { name: "Expand" })).toBeInTheDocument();
  expect(visualTooltip()).toBeNull();
  fireEvent.pointerLeave(trigger, { pointerType: "mouse" });
  expect(visualTooltip()).toBeNull();
});

it("dismisses the rail toggle's hint when the click opens the sidebar", async () => {
  render(<SidebarLike initiallyCollapsed />);
  const trigger = screen.getByRole("button", { name: "Expand" });
  const wrapper = trigger.parentElement!;
  fireEvent.pointerEnter(wrapper, {
    pointerType: "mouse",
    clientX: 10,
    clientY: 10,
  });
  await waitFor(() =>
    expect(visualTooltip()).toHaveTextContent("Expand sidebar"),
  );

  fireEvent.pointerDown(trigger, { pointerType: "mouse" });
  fireEvent.pointerUp(trigger, { pointerType: "mouse" });
  fireEvent.click(trigger);

  expect(screen.getByRole("button", { name: "Collapse" })).toBeInTheDocument();
  expect(visualTooltip()).toBeNull();
  // The rail trigger is gone, so the browser can never deliver its
  // pointerleave; that must not be what makes the hint disappear.
  fireEvent.pointerLeave(trigger, { pointerType: "mouse" });
  expect(visualTooltip()).toBeNull();
});

it("dismisses an open tooltip on visibilitychange hidden and window blur", async () => {
  render(
    <Tooltip label="Regenerate">
      <button type="button">Regenerate</button>
    </Tooltip>,
  );
  const trigger = screen.getByRole("button", { name: "Regenerate" });
  const wrapper = trigger.parentElement!;

  fireEvent.pointerEnter(wrapper, { pointerType: "mouse" });
  await waitFor(() =>
    expect(visualTooltip()).toHaveTextContent("Regenerate"),
  );

  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    value: "hidden",
  });
  Object.defineProperty(document, "hidden", {
    configurable: true,
    value: true,
  });
  fireEvent(document, new Event("visibilitychange"));
  expect(visualTooltip()).toBeNull();

  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    value: "visible",
  });
  Object.defineProperty(document, "hidden", {
    configurable: true,
    value: false,
  });
  fireEvent(document, new Event("visibilitychange"));
  expect(visualTooltip()).toBeNull();

  fireEvent.focus(trigger);
  await waitFor(() =>
    expect(visualTooltip()).toHaveTextContent("Regenerate"),
  );
  fireEvent(window, new Event("blur"));
  expect(visualTooltip()).toBeNull();
});

it("blurs a pointer-clicked button so it does not keep stale focus", () => {
  render(
    <Tooltip label="Play aloud">
      <button type="button">Play aloud</button>
    </Tooltip>,
  );
  const trigger = screen.getByRole("button", { name: "Play aloud" });
  fireEvent.pointerDown(trigger, { pointerType: "mouse" });
  trigger.focus();
  expect(trigger).toHaveFocus();
  fireEvent.pointerUp(trigger, { pointerType: "mouse" });
  fireEvent.click(trigger, { detail: 1 });
  expect(trigger).not.toHaveFocus();
  expect(visualTooltip()).toBeNull();
});
