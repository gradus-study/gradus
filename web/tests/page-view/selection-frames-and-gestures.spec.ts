// MIT-licensed project file (not derived from DeepTutor sources).
// Area selection frames and touch gestures.
import { expect, test, vi } from "vitest";

import {
  dragSelection, page, pageView, pdf, pointerPoint, rectOf, scrollTo, settle, show,
} from "@/tests/helpers/page-view";

vi.mock("@/page-view/pdfjs", async () => {
  const { pdfjsModule } = await import("@/tests/helpers/page-view");
  return pdfjsModule();
});

const drag = (from: [number, number], to: [number, number], on: Element = box) =>
  dragSelection(from, to, box, on);
const point = pointerPoint;
const touch = (type: string, ...at: [number, number][]) => Object.assign(
  new Event(type, { bubbles: true, cancelable: true }),
  { touches: at.map(([clientX, clientY]) => ({ clientX, clientY })) },
);

const box = pageView.box;

test("a frame is drawn only after it was turned on, and its corners can be moved", async () => {
  const view = await show();
  drag([60, 120], [300, 600], page(1));
  expect(view.selection.get()).toBeNull();
  view.selectArea(true);
  expect(view.state.get().isSelectingArea).toBe(true);
  drag([300, 600], [60, 120], page(1));
  expect(view.selection.get()).toMatchObject({
    page: 1, text: null, rects: [{ x0: 0.1, y0: 0.1, x1: 0.5, y1: 0.5 }],
  });
  expect(view.selection.get()!.on).toMatchObject({ left: 60, top: 120, width: 240, height: 480 });
  const corner = box.querySelector('[data-corner="se"]')!;
  drag([300, 600], [360, 720], corner);
  expect(view.selection.get()!.rects).toEqual([{ x0: 0.1, y0: 0.1, x1: 0.6, y1: 0.6 }]);
  // It stays where it is on the page.
  view.zoomTo(2);
  expect(view.selection.get()!.rects[0].x1).toBe(0.6);
  view.selectArea(false);
  expect([view.selection.get(), box.querySelector(".page-view-frame")]).toEqual([null, null]);
});

test("a frame ends at the edge of its page, and a tap is not one", async () => {
  const view = await show();
  view.selectArea(true);
  drag([300, 600], [900, 5_000], page(1));
  expect(view.selection.get()!.rects[0]).toMatchObject({ x0: 0.5, y0: 0.5, x1: 1, y1: 1 });
  view.clearSelection();
  drag([300, 600], [301, 601], page(1));
  expect([view.selection.get(), box.querySelector(".page-view-frame")]).toEqual([null, null]);
});

test("a tap elsewhere, also on another page, leaves the frame as it is", async () => {
  const view = await show();
  view.selectArea(true);
  drag([60, 120], [300, 600], page(1));
  const before = view.selection.get();
  await scrollTo(800);
  const [there] = view.selection.get()!.rects;
  drag([200, 700], [200, 700], page(2));
  drag([200, 700], [203, 702], page(2));
  expect(view.selection.get()).toMatchObject({ page: 1, rects: [there] });
  expect(there).toEqual(before!.rects[0]);
  expect(page(1).querySelector(".page-view-frame")).not.toBeNull();
  // Drawn there, it belongs there.
  drag([200, 750], [400, 790], page(2));
  expect(view.selection.get()!.page).toBe(2);
  expect(page(2).querySelector(".page-view-frame")).not.toBeNull();
});

test("a second finger gives up only the drag, and the frame from before is back", async () => {
  const view = await show();
  view.selectArea(true);
  const second = () => page(1).dispatchEvent(point("pointerdown", 400, 400, { pointerId: 2, isPrimary: false }));
  const start = (x: number, y: number, on: Element = page(1)) => {
    on.dispatchEvent(point("pointerdown", x, y));
    box.dispatchEvent(point("pointermove", 200, 300));
    second();
    box.dispatchEvent(point("pointerup", 200, 300));
  };
  start(60, 120);
  expect([view.selection.get(), box.querySelector(".page-view-frame")]).toEqual([null, null]);
  drag([60, 120], [300, 600], page(1));
  const before = view.selection.get();
  start(500, 700);
  expect(view.selection.get()).toEqual(before);
  start(300, 600, box.querySelector('[data-corner="se"]')!);
  expect(view.selection.get()).toEqual(before);
  expect(box.querySelector<HTMLElement>(".page-view-frame")!.style.width).toBe("40%");
  // At rest it is not touched either.
  second();
  expect(view.selection.get()).toEqual(before);
});

test("two fingers zoom around the point between them, and it is drawn when they leave", async () => {
  const view = await show();
  pdf.drawn.length = 0;
  box.dispatchEvent(touch("touchstart", [200, 400], [400, 400]));
  const at = (400 - rectOf(page(1)).top) / rectOf(page(1)).height;
  const move = touch("touchmove", [100, 400], [500, 400]);
  box.dispatchEvent(move);
  expect([move.defaultPrevented, view.state.get().zoom, page(1).style.width]).toEqual([true, 2, "1200px"]);
  expect((400 - rectOf(page(1)).top) / rectOf(page(1)).height).toBeCloseTo(at, 3);
  await settle();
  expect(pdf.drawn).toEqual([]);
  box.dispatchEvent(touch("touchend", [100, 400]));
  await settle();
  expect(pdf.drawn).toContain(1);
  // One finger scrolls as ever.
  const one = touch("touchmove", [100, 300]);
  box.dispatchEvent(one);
  expect(one.defaultPrevented).toBe(false);
});

test("two fingers zoom again although the words below them were laid anew meanwhile", async () => {
  const view = await show();
  const zoom = async (from: number, to: number) => {
    const at = page(1).querySelector(".textLayer span")!;
    // A finger goes on telling the element where it came down, also after that has left the page.
    at.dispatchEvent(touch("touchstart", [200, 400], [200 + from, 400]));
    await settle();
    at.dispatchEvent(touch("touchmove", [200, 400], [200 + to, 400]));
    at.dispatchEvent(touch("touchend", [200, 400]));
    at.dispatchEvent(touch("touchend"));
  };
  await zoom(100, 150);
  // Down again before the first drawing at the new size is done.
  await zoom(100, 120);
  await settle();
  expect(view.state.get()).toMatchObject({ zoom: expect.closeTo(1.8, 5), pageIs: "drawn" });
  await zoom(100, 50);
  await settle();
  expect(view.state.get()).toMatchObject({ zoom: expect.closeTo(0.9, 5), pageIs: "drawn" });
});
