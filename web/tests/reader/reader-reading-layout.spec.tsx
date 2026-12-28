// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, vi } from "vitest";
import { PageTapZoneResolver } from "@/features/ui-layout/tm/reader/PageTapZones";
import { LocalReaderLayoutStore, LocalReaderModeStore } from "@/lib/reader";
import { readerTest as it } from "../helpers/reader";
import {
  ORIGINAL_LABEL,
  PAGED_LABEL,
  REFLOW_LABEL,
  SCROLL_LABEL,
  SYNTH_BOOK,
  flushReaderEffects,
  renderReader,
  setupReaderSurfaceHooks,
  stubTapZoneWidth,
  visualTooltip,
} from "../helpers/minimal-reader";

describe("reader surface", () => {
  setupReaderSurfaceHooks();

  it("switches reflow and original with one click and remembers the choice", async () => {
    const store = new LocalReaderModeStore();
    const first = renderReader("synth-p-1");

    await screen.findByRole("heading", { name: "涨潮之前" });
    fireEvent.click(screen.getByRole("button", { name: REFLOW_LABEL }));
    expect(
      await screen.findByRole("img", { name: "Page 1 of 5" }),
    ).toBeInTheDocument();
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("original");
    expect(
      screen.getByRole("button", { name: ORIGINAL_LABEL }),
    ).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(screen.getByRole("button", { name: ORIGINAL_LABEL }));
    expect(await screen.findByText(/清晨五点/)).toBeInTheDocument();
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("reflow");
    expect(screen.getByRole("button", { name: REFLOW_LABEL })).toHaveAttribute(
      "aria-pressed",
      "false",
    );

    first.unmount();
    renderReader("synth-p-1", { mode: "original" });
    expect(
      await screen.findByRole("img", { name: "Page 1 of 5" }),
    ).toBeInTheDocument();
  });

  it("dismisses the mode hint when the click shifts the button out from under the pointer", async () => {
    renderReader("synth-p-1");
    const trigger = await screen.findByRole("button", { name: REFLOW_LABEL });
    const wrapper = trigger.parentElement!;

    fireEvent.pointerEnter(wrapper, { pointerType: "mouse" });
    await waitFor(() =>
      expect(visualTooltip()).toHaveTextContent(REFLOW_LABEL),
    );

    // A mouse press focuses the button before pointerup; the click then
    // activates it.
    fireEvent.pointerDown(trigger, { pointerType: "mouse" });
    fireEvent.focus(trigger);
    fireEvent.pointerUp(trigger, { pointerType: "mouse" });
    fireEvent.click(trigger);

    // Original mode adds the Fit action to the header row, which shifts the
    // mode button sideways while the pointer stays at its core. The browser
    // gives the leave to whatever moved under the pointer, not to this
    // trigger, so the hint cannot wait for pointerleave to hide.
    expect(
      await screen.findByRole("button", { name: "Fit width" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: ORIGINAL_LABEL })).toBe(trigger);
    expect(visualTooltip()).toBeNull();

    fireEvent.pointerLeave(wrapper, { pointerType: "mouse" });
    expect(visualTooltip()).toBeNull();
  });

  it("shows the mode hint for keyboard focus and hides it on Escape", async () => {
    renderReader("synth-p-1");
    const trigger = await screen.findByRole("button", { name: REFLOW_LABEL });

    fireEvent.focus(trigger);
    await waitFor(() =>
      expect(visualTooltip()).toHaveTextContent(REFLOW_LABEL),
    );

    fireEvent.keyDown(trigger.parentElement!, { key: "Escape" });
    expect(visualTooltip()).toBeNull();
  });

  it("keeps keyboard focus hints after a touch tap", async () => {
    renderReader("synth-p-1");
    const trigger = await screen.findByRole("button", { name: REFLOW_LABEL });
    const wrapper = trigger.parentElement!;

    // A touch tap shows the hint for a few seconds. It must not leave the
    // pointer-origin flag set: pointerleave is ignored for touch, so that flag
    // would otherwise suppress the next Tab focus.
    await act(async () => {
      fireEvent.pointerDown(trigger, { pointerType: "touch" });
      fireEvent.pointerUp(trigger, { pointerType: "touch" });
      fireEvent.click(trigger);
    });
    // The tap activated the mode toggle, so its label is now the original one;
    // what matters is that the touch hint is open and dismissible.
    await waitFor(() => expect(visualTooltip()).toHaveTextContent(ORIGINAL_LABEL));
    fireEvent.keyDown(wrapper, { key: "Escape" });
    expect(visualTooltip()).toBeNull();

    // The tap did not focus the button; the user tabs to it instead.
    await act(async () => undefined);
    fireEvent.focus(trigger);
    await waitFor(() =>
      expect(visualTooltip()).toHaveTextContent(ORIGINAL_LABEL),
    );
  });

  it("keeps keyboard focus hints after a press that never clicks", async () => {
    renderReader("synth-p-1");
    const trigger = await screen.findByRole("button", { name: REFLOW_LABEL });

    // A drag or a cancelled press still ends in pointerup, and the focus it
    // caused is pointer-origin focus rather than keyboard focus.
    fireEvent.pointerDown(trigger, { pointerType: "mouse" });
    fireEvent.pointerUp(trigger, { pointerType: "mouse" });
    await act(async () => undefined);

    fireEvent.focus(trigger);
    await waitFor(() =>
      expect(visualTooltip()).toHaveTextContent(REFLOW_LABEL),
    );
  });

  it("switches between scroll and paged layouts and remembers the choice", async () => {
    const store = new LocalReaderLayoutStore();
    const first = renderReader("synth-p-1");

    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(5);
    fireEvent.click(screen.getByRole("button", { name: SCROLL_LABEL }));

    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(1);
    expect(screen.getByRole("button", { name: PAGED_LABEL })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("paged");
    expect(screen.getByTitle("Page 1 of 5")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: PAGED_LABEL }));
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(5);
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("scroll");

    first.unmount();
    renderReader("synth-p-1", { layout: "paged" });
    expect(
      await screen.findByRole("heading", { name: "涨潮之前" }),
    ).toBeInTheDocument();
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(1);
  });

  it("turns pages from the left, right, and middle tap zones in paged mode", async () => {
    const onPageChange = vi.fn();
    renderReader("synth-p-2", { layout: "paged", onPageChange });
    await screen.findByRole("heading", { name: "风从海上来" });
    // The stored layout is applied in a layout effect after the first commit.
    // Until paged mode owns the column (one slot) the tap zones are disabled,
    // so clicking earlier would be a silent no-op and the next assertion
    // would blame the page turn for the layout not being ready yet.
    await waitFor(() =>
      expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(
        1,
      ),
    );
    await flushReaderEffects();

    const zones = document.querySelector(
      "[data-reader-tap-zones]",
    ) as HTMLElement;
    stubTapZoneWidth(zones, 400);

    fireEvent.click(zones, { clientX: 200 });
    expect(screen.getByTitle("Page 2 of 5")).toBeInTheDocument();
    expect(onPageChange).not.toHaveBeenCalled();

    fireEvent.click(zones, { clientX: 50 });
    expect(
      await screen.findByRole("heading", { name: "涨潮之前" }),
    ).toBeInTheDocument();
    expect(screen.getByTitle("Page 1 of 5")).toBeInTheDocument();
    expect(onPageChange).toHaveBeenLastCalledWith("synth-p-1");

    fireEvent.click(zones, { clientX: 350 });
    expect(
      await screen.findByRole("heading", { name: "风从海上来" }),
    ).toBeInTheDocument();
    expect(screen.getByTitle("Page 2 of 5")).toBeInTheDocument();
    expect(onPageChange).toHaveBeenLastCalledWith("synth-p-2");
  });

  it("leaves taps on controls and text selections alone", () => {
    const rect = { left: 0, width: 400 };
    const button = document.createElement("button");
    expect(
      PageTapZoneResolver.resolve({
        target: button,
        clientX: 10,
        rect,
        hasSelection: false,
      }),
    ).toBeNull();
    expect(
      PageTapZoneResolver.resolve({
        target: document.body,
        clientX: 10,
        rect,
        hasSelection: true,
      }),
    ).toBeNull();
    expect(
      PageTapZoneResolver.resolve({
        target: document.body,
        clientX: 200,
        rect,
        hasSelection: false,
      }),
    ).toBe("center");
    expect(
      PageTapZoneResolver.resolve({
        target: document.body,
        clientX: 10,
        rect,
        hasSelection: false,
      }),
    ).toBe("previous");
    expect(
      PageTapZoneResolver.resolve({
        target: document.body,
        clientX: 390,
        rect,
        hasSelection: false,
      }),
    ).toBe("next");
  });

  it("turns pages from the keyboard in paged mode", async () => {
    renderReader("synth-p-1", { layout: "paged" });
    await screen.findByRole("heading", { name: "涨潮之前" });
    // The layout choice is hydrated after the first render; paged mode keeps
    // one slot in the column, so wait for it before relying on the key map.
    await waitFor(() =>
      expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(
        1,
      ),
    );
    // The key map is a document listener attached in a passive effect; flush
    // that effect instead of assuming the column's commit ran it already.
    await flushReaderEffects();

    fireEvent.keyDown(document.body, { key: "ArrowRight" });
    expect(
      await screen.findByRole("heading", { name: "风从海上来" }),
    ).toBeInTheDocument();

    fireEvent.keyDown(document.body, { key: "PageDown" });
    expect(
      await screen.findByRole("heading", { name: "夜航记录" }),
    ).toBeInTheDocument();

    fireEvent.keyDown(document.body, { key: "ArrowLeft" });
    expect(
      await screen.findByRole("heading", { name: "风从海上来" }),
    ).toBeInTheDocument();

    fireEvent.keyDown(document.body, { key: "PageUp" });
    expect(
      await screen.findByRole("heading", { name: "涨潮之前" }),
    ).toBeInTheDocument();
  });

  it("leaves arrow keys to the browser in scroll mode", async () => {
    const onPageChange = vi.fn();
    renderReader("synth-p-1", { onPageChange });
    await screen.findByRole("heading", { name: "涨潮之前" });

    expect(fireEvent.keyDown(document.body, { key: "ArrowRight" })).toBe(true);
    expect(fireEvent.keyDown(document.body, { key: "PageDown" })).toBe(true);
    expect(screen.getByTitle("Page 1 of 5")).toBeInTheDocument();
    expect(onPageChange).not.toHaveBeenCalled();
  });
});
