// MIT-licensed project file (not derived from DeepTutor sources).
// Canvas sizing, page units, and wheel zoom.
import { expect, test, vi } from "vitest";

import { canvas, page, pageView, pdf, settle, show } from "@/tests/helpers/page-view";

vi.mock("@/page-view/pdfjs", async () => {
  const { pdfjsModule } = await import("@/tests/helpers/page-view");
  return pdfjsModule();
});

const box = pageView.box;


test("a page is drawn with no more pixels than a browser can hold", async () => {
  const view = await show({ zoom: 3 });
  pageView.boxWidth = 1_400;
  pageView.resized();
  await settle();
  const { width, height, style } = canvas(1);
  expect(style.width).toBe("4200px");
  expect(width * height).toBeLessThanOrEqual(16_777_216);
  expect(width / height).toBeCloseTo(0.5, 2);
  view.zoomTo(0.5);
  await settle();
  // Small enough for twice the density.
  expect(canvas(1).width).toBe(1_400);
});

test("words are laid in the unit that the page itself names", async () => {
  pdf.unit.set(1, 2);
  await show();
  const factor = () => page(1).querySelector<HTMLElement>(".textLayer")!.style.getPropertyValue("--total-scale-factor");
  // 600 px for 500 points of twice the size.
  expect(Number(factor())).toBeCloseTo(1.2, 5);
});

test("the wheel zooms with ctrl, unless the interface does that by itself", async () => {
  const wheel = () => new WheelEvent("wheel", { deltaY: -100, ctrlKey: true, bubbles: true, cancelable: true });
  const view = await show();
  box.dispatchEvent(wheel());
  expect(view.state.get().zoom).toBe(1.25);
  box.dispatchEvent(new WheelEvent("wheel", { deltaY: -100, bubbles: true }));
  expect(view.state.get().zoom).toBe(1.25);
  view.destroy();
  const quiet = await show({ hasGestures: false });
  const event = wheel();
  box.dispatchEvent(event);
  expect([quiet.state.get().zoom, event.defaultPrevented]).toEqual([1, false]);
});
