// MIT-licensed project file (not derived from DeepTutor sources).
// The PDF part without any framework, on a page whose layout this file plays.
import { expect, test, vi } from "vitest";

import { showPdf } from "@/page-view/pdf-view";
import {
  GAP, VIEW, canvas, gate, page, pagesOf, pageView, pdf, px, rectOf, scrollTo, settle, show,
} from "@/tests/helpers/page-view";

vi.mock("@/page-view/pdfjs", async () => {
  const { pdfjsModule } = await import("@/tests/helpers/page-view");
  return pdfjsModule();
});

const box = pageView.box;

/** The pages that have a picture in memory now. */
const inMemory = () => pagesOf().filter((one) => (one.querySelector("canvas")?.width ?? 0) > 0)
  .map((one) => Number(one.dataset.readerUnit));

test("a file that cannot be opened is failed, and says why in the console", async () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
  pdf.fails = true;
  const view = await show({ page: 3 });
  expect(view.state.get()).toMatchObject({ is: "failed", page: 3, pageCount: null });
  expect(warn).toHaveBeenCalledWith("[pdf] The document could not be opened",
    expect.objectContaining({ message: "not a PDF" }));
});

test("nothing is left once it is destroyed, also when the file comes later", async () => {
  const opening = gate();
  pdf.opening = opening.promise;
  const view = await show();
  const told = vi.fn();
  view.state.subscribe(told);
  view.destroy();
  opening.open();
  await settle();
  expect([told.mock.calls.length, box.childElementCount, pdf.destroyed]).toEqual([0, 0, 1]);
  // Destroyed before pdf.js itself was there.
  showPdf(box, { url: "/other.pdf", page: 1 }).destroy();
  await settle();
  expect(pdf.asked).toHaveLength(1);
});

test("while the file is on its way the picture of the page stands in, then for each page until it is drawn", async () => {
  const opening = gate();
  pdf.opening = opening.promise;
  const second = gate();
  pdf.held.set(7, second.promise);
  const view = await show({ page: 7, pageImage: (number) => `/images/${number}` });
  const images = () => [...box.querySelectorAll("img")].map((image) => image.getAttribute("src"));
  expect([view.state.get().is, images()]).toEqual(["loading", ["/images/7"]]);
  view.goTo(8);
  expect(images()).toEqual(["/images/8"]);
  view.goTo(7);
  opening.open();
  await settle();
  expect(view.state.get()).toMatchObject({ is: "ready", page: 7, pageCount: 40, pageIs: "drawing" });
  expect(images()).toEqual(["/images/6", "/images/7", "/images/8"]);
  second.open();
  await settle();
  expect(view.state.get().pageIs).toBe("drawn");
});

test("a picture that takes its time is shown when it comes, but not over a page that is drawn", async () => {
  const second = gate();
  pdf.held.set(2, second.promise);
  const comes = [gate(), gate()];
  await show({ pageImage: (number) => comes[number - 1].promise.then(() => `/images/${number}`) });
  comes.forEach((one) => one.open());
  await settle();
  expect([page(1).querySelector("img"), page(2).querySelector("img")?.getAttribute("src")]).toEqual([null, "/images/2"]);
  second.open();
  await settle();
  expect(canvas(2).style.visibility).toBe("");
});

test("only the pages near the one being read are drawn, and the far ones are given back", async () => {
  const view = await show();
  expect(pagesOf()).toHaveLength(40);
  expect([pdf.drawn, inMemory()]).toEqual([[1, 2], [1, 2]]);
  view.goTo(20);
  await settle();
  expect(inMemory()).toEqual([19, 20, 21]);
  expect(pdf.drawn).not.toContain(10);
  expect(new Set(pdf.cleaned)).toEqual(new Set([1, 2]));
  // Two pages on, what was read of a page is kept, so it is only drawn again.
  pdf.cleaned.length = 0;
  view.goTo(22);
  await settle();
  expect([inMemory(), pdf.cleaned]).toEqual([[21, 22, 23], []]);
});

test("scrolling says which page is read: the one that fills most of the view", async () => {
  const view = await show();
  const height = px(page(1).style.height);
  await scrollTo(2 * (height + GAP));
  expect(view.state.get().page).toBe(3);
  await scrollTo(3 * (height + GAP) - 600);
  expect(view.state.get().page).toBe(3);
  await scrollTo(3 * (height + GAP) - 100);
  expect(view.state.get().page).toBe(4);
});

test("a page that was asked for stays the current one although others are in view too", async () => {
  // Slides: several fit into the view, and the last ones cannot reach its top.
  for (let number = 1; number <= 40; number += 1) pdf.tall.set(number, 300);
  const view = await show();
  let top = 0;
  Object.defineProperty(box, "scrollTop", {
    configurable: true, get: () => top,
    set: (wanted: number) => { top = Math.min(wanted, 40 * (360 + GAP) - VIEW); },
  });
  for (const number of [39, 40]) {
    view.goTo(number);
    box.dispatchEvent(new Event("scroll"));
    await settle();
    expect(view.state.get().page).toBe(number);
  }
  await scrollTo(top - 400);
  expect(view.state.get().page).toBe(38);
});

test("a page past the end is the last one, and one asked for before the file is there waits", async () => {
  const opening = gate();
  pdf.opening = opening.promise;
  const view = await show({ page: 90 });
  view.goTo(70);
  opening.open();
  await settle();
  expect(view.state.get()).toMatchObject({ page: 40, pageCount: 40 });
  view.goTo(-3);
  expect(view.state.get().page).toBe(1);
});

test("zooming draws again at the new size and keeps the place", async () => {
  const view = await show({ page: 5 });
  expect([page(5).style.width, canvas(5).width]).toEqual(["600px", 1200]);
  await scrollTo(box.scrollTop + 300 + GAP);
  const into = () => -rectOf(page(5)).top / rectOf(page(5)).height;
  const before = into();
  pdf.drawn.length = 0;
  view.zoomTo(1.5);
  await settle();
  expect([page(5).style.width, canvas(5).width, canvas(5).style.width]).toEqual(["900px", 1800, "900px"]);
  expect(into()).toBeCloseTo(before, 3);
  expect(view.state.get()).toMatchObject({ zoom: 1.5, page: 5 });
  expect(pdf.drawn).toEqual([4, 5, 6]);
  view.zoomTo(99);
  expect(view.state.get().zoom).toBe(3);
  view.zoomTo(0);
  expect(view.state.get().zoom).toBe(0.5);
  view.zoomTo(Number.NaN);
  expect(view.state.get().zoom).toBe(0.5);
});

test("a drawing that is out of date is cancelled and does not count", async () => {
  const slow = gate();
  pdf.held.set(1, slow.promise);
  const view = await show();
  pdf.held.set(1, gate().promise);
  view.zoomTo(2);
  await settle();
  expect(pdf.cancelled).toBeGreaterThan(0);
  slow.open();
  await settle();
  expect(view.state.get().pageIs).toBe("drawing");
});

test("a narrower box makes the pages narrower and keeps the place", async () => {
  const view = await show({ page: 5, maxPageWidth: 500 });
  expect(page(5).style.width).toBe("500px");
  await scrollTo(box.scrollTop + 250 + GAP);
  const before = -rectOf(page(5)).top / rectOf(page(5)).height;
  pageView.boxWidth = 300;
  pageView.resized();
  await settle();
  expect(page(5).style.width).toBe("300px");
  expect(-rectOf(page(5)).top / rectOf(page(5)).height).toBeCloseTo(before, 3);
  expect(view.state.get().page).toBe(5);
});

test("a page above that turns out to be taller does not push away what is read", async () => {
  pdf.tall.set(4, 2000);
  await show({ page: 5 });
  expect(page(4).style.height).toBe("2400px");
  expect(rectOf(page(5)).top).toBe(GAP);
});

test("a page that cannot be drawn says so, and the others go on", async () => {
  pdf.broken.add(2);
  const view = await show({ failedText: "No picture" });
  expect([view.state.get().pageIs, page(2).textContent]).toEqual(["drawn", expect.stringContaining("No picture")]);
  view.goTo(2);
  await settle();
  expect(view.state.get().pageIs).toBe("failed");
  view.goTo(3);
  await settle();
  expect(view.state.get().pageIs).toBe("drawn");
});

test("a scanned page has no text to select", async () => {
  pdf.scans.add(2);
  const view = await show();
  expect(view.state.get().canSelectText).toBe(true);
  view.goTo(2);
  await settle();
  expect(view.state.get().canSelectText).toBe(false);
});

test("a jump with a place marks it and brings it into view", async () => {
  const view = await show();
  const rect = { x0: 0.1, y0: 0.8, x1: 0.5, y1: 0.9 };
  view.goTo(6, [rect]);
  await settle();
  const mark = page(6).querySelector<HTMLElement>(".page-view-mark")!;
  expect([mark.style.left, mark.style.top, mark.style.width]).toEqual(["10%", "80%", "40%"]);
  const top = rectOf(page(6)).top + 0.8 * rectOf(page(6)).height;
  expect(top).toBeGreaterThan(0);
  expect(top).toBeLessThan(VIEW / 2);
  view.goTo(7);
  expect(box.querySelector(".page-view-mark")).toBeNull();
});

test("an image that comes late is not covered by a sheet that pdf.js has not finished, or never will", async () => {
  const [slow, late] = [gate(), gate()];
  pdf.held.set(1, slow.promise);
  pdf.broken.add(2);
  const view = await show({ pageImage: (number) => late.promise.then(() => `/images/${number}`) });
  late.open();
  await settle();
  for (const number of [1, 2]) {
    expect(page(number).querySelector("img")).not.toBeNull();
    expect(canvas(number).style.visibility).toBe("hidden");
  }
  slow.open();
  await settle();
  expect([view.state.get().pageIs, canvas(1).style.visibility]).toEqual(["drawn", ""]);
});
