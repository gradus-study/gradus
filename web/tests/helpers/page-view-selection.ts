// MIT-licensed project file (not derived from DeepTutor sources).
// Pointer and text-selection events used by the PDF reader tests.

/** Select from the words of one page to those of another. */
export function selectPageWords(
  from: number,
  to: number,
  page: (number: number) => HTMLElement,
  rectOf: (element: Element) => DOMRect,
) {
  const [first, last] = [from, to].map((number) =>
    page(number).querySelector(".textLayer span")!.firstChild!,
  );
  const range = document.createRange();
  range.setStart(first, 0);
  range.setEnd(last, last.textContent!.length);
  const { left, top } = rectOf(page(from));
  range.getClientRects = () =>
    [new DOMRect(left + 60, top + 120, 300, 24)] as unknown as DOMRectList;
  const selection = document.getSelection()!;
  selection.removeAllRanges();
  selection.addRange(range);
  document.dispatchEvent(new Event("selectionchange"));
}

export const pointerPoint = (
  type: string,
  x: number,
  y: number,
  over: PointerEventInit = {},
) => {
  const event = new MouseEvent(type, {
    clientX: x,
    clientY: y,
    bubbles: true,
    cancelable: true,
  });
  return Object.assign(event, {
    pointerId: 1,
    isPrimary: true,
    pointerType: "touch",
    ...over,
  });
};

export function dragSelection(
  from: [number, number],
  to: [number, number],
  box: HTMLElement,
  on: Element = box,
) {
  on.dispatchEvent(pointerPoint("pointerdown", ...from));
  box.dispatchEvent(pointerPoint("pointermove", ...to));
  box.dispatchEvent(pointerPoint("pointerup", ...to));
}

export const touchEvent = (type: string, ...at: [number, number][]) =>
  Object.assign(
    new Event(type, { bubbles: true, cancelable: true }),
    { touches: at.map(([clientX, clientY]) => ({ clientX, clientY })) },
  );
