// MIT-licensed project file (not derived from DeepTutor sources).
// Text selection across PDF pages.
import { expect, test, vi } from "vitest";

import {
  page, pageView, pointerPoint, rectOf, scrollTo, settle, show,
} from "@/tests/helpers/page-view";

vi.mock("@/page-view/pdfjs", async () => {
  const { pdfjsModule } = await import("@/tests/helpers/page-view");
  return pdfjsModule();
});

const point = pointerPoint;

const box = pageView.box;

/** Select from the words of one page to those of another. */
function selectWords(from: number, to = from) {
  const [first, last] = [from, to].map((number) => page(number).querySelector(".textLayer span")!.firstChild!);
  const range = document.createRange();
  range.setStart(first, 0);
  range.setEnd(last, last.textContent!.length);
  const { left, top } = rectOf(page(from));
  range.getClientRects = () => [new DOMRect(left + 60, top + 120, 300, 24)] as unknown as DOMRectList;
  const selection = document.getSelection()!;
  selection.removeAllRanges();
  selection.addRange(range);
  document.dispatchEvent(new Event("selectionchange"));
}

test("words selected with the mouse are told when the button is let go", async () => {
  const view = await show();
  box.dispatchEvent(point("pointerdown", 60, 120));
  selectWords(1);
  await settle(1_000);
  expect(view.selection.get()).toBeNull();
  window.dispatchEvent(point("pointerup", 360, 140));
  await settle();
  const chosen = view.selection.get()!;
  expect(chosen).toMatchObject({ page: 1, text: "Words of 1", rects: [{ x0: 0.1, y0: 0.1, x1: 0.6 }] });
  expect(chosen.on).toMatchObject({ left: 60, top: 120, width: 300 });
  // The button that stands beside it goes with the page.
  await scrollTo(50);
  expect(view.selection.get()!.on.top).toBe(70);
  document.getSelection()!.removeAllRanges();
  document.dispatchEvent(new Event("selectionchange"));
  expect(view.selection.get()).toBeNull();
});

test("words selected with the handles of a phone are told once they rest", async () => {
  const view = await show();
  box.dispatchEvent(point("pointerdown", 60, 120));
  // The system takes the finger for its own handles.
  box.dispatchEvent(point("pointercancel", 60, 120));
  selectWords(1);
  await vi.advanceTimersByTimeAsync(100);
  expect(view.selection.get()).toBeNull();
  await settle(300);
  expect(view.selection.get()!.text).toBe("Words of 1");
  view.clearSelection();
  expect([view.selection.get(), document.getSelection()!.rangeCount]).toEqual([null, 0]);
});

test("a selection over two pages has all the words and the place on the first", async () => {
  const view = await show();
  selectWords(1, 2);
  await settle(300);
  expect(view.selection.get()).toMatchObject({ page: 1, text: expect.stringMatching(/Words of 1.*Words of 2/) });
});

test("what is selected outside of the book is not told", async () => {
  const view = await show();
  const other = document.createElement("p");
  other.textContent = "Something else";
  document.body.append(other);
  document.getSelection()!.selectAllChildren(other);
  document.dispatchEvent(new Event("selectionchange"));
  await settle(300);
  expect(view.selection.get()).toBeNull();
  view.clearSelection();
  expect(document.getSelection()!.toString()).toBe("Something else");
});
