// MIT-licensed project file (not derived from DeepTutor sources).

import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { createRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ReaderImageViewer } from "@/features/ui-layout/tm/reader/ReaderImageViewer";
import { ReaderPageView } from "@/features/ui-layout/tm/reader/ReaderPageView";
import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { initI18n } from "@/i18n/init";
import {
  LocalReaderLayoutStore,
  LocalReaderModeStore,
  ReaderImagePng,
  SynthReaderDataSource,
  type ReaderGalleryImage,
  type ReaderPage,
  type ReaderPageRef,
  type ReaderViewMode,
} from "@/lib/reader";
import { readerTest } from "./helpers/reader";

initI18n("en");

function mockPngCanvas() {
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
    drawImage: vi.fn(),
  } as unknown as CanvasRenderingContext2D);
  const toBlob = vi
    .spyOn(HTMLCanvasElement.prototype, "toBlob")
    .mockImplementation((callback: BlobCallback) =>
      callback(new Blob(["png"], { type: "image/png" })),
    );
  return toBlob;
}

function pngImage(width = 900, height = 1200): HTMLImageElement {
  const image = document.createElement("img");
  Object.defineProperty(image, "naturalWidth", { value: width });
  Object.defineProperty(image, "naturalHeight", { value: height });
  return image;
}

class FakeClipboardItem {
  readonly items: Record<string, Blob | Promise<Blob>>;

  constructor(items: Record<string, Blob | Promise<Blob>>) {
    this.items = items;
  }
}

/** A browser whose ClipboardItem predates promise values. */
class LegacyClipboardItem {
  readonly items: Record<string, Blob>;

  constructor(items: Record<string, Blob | Promise<Blob>>) {
    for (const value of Object.values(items)) {
      if (typeof (value as Promise<Blob> | null)?.then === "function") {
        throw new TypeError("ClipboardItem only accepts Blob values.");
      }
    }
    this.items = items as Record<string, Blob>;
  }
}

const originalClipboard = Object.getOwnPropertyDescriptor(
  navigator,
  "clipboard",
);
const originalCreateObjectURL = Object.getOwnPropertyDescriptor(
  URL,
  "createObjectURL",
);
const originalRevokeObjectURL = Object.getOwnPropertyDescriptor(
  URL,
  "revokeObjectURL",
);

/**
 * Put a stubbed browser property back the way this environment had it.
 *
 * `URL.createObjectURL` exists in jsdom and must come back as its original
 * descriptor; `navigator.clipboard` and `URL.revokeObjectURL` are absent, so
 * their stub is removed again.
 */
function restoreProperty(
  target: object,
  key: string,
  descriptor?: PropertyDescriptor,
) {
  if (descriptor) Object.defineProperty(target, key, descriptor);
  else Reflect.deleteProperty(target, key);
}

function stubClipboard(
  write: (items: unknown[]) => Promise<void>,
  Item: typeof FakeClipboardItem = FakeClipboardItem,
) {
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { write },
  });
  vi.stubGlobal("ClipboardItem", Item);
}

beforeEach(() => {
  vi.stubGlobal("ClipboardItem", FakeClipboardItem);
});

afterEach(() => {
  cleanup();
  // Prototype spies (canvas context, toBlob, anchor clicks, matchMedia) must
  // not leak into the next test in this file or the next file in the worker.
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  restoreProperty(navigator, "clipboard", originalClipboard);
  restoreProperty(URL, "createObjectURL", originalCreateObjectURL);
  restoreProperty(URL, "revokeObjectURL", originalRevokeObjectURL);
});

describe("PNG export", () => {
  it("redraws the displayed image as image/png", async () => {
    const toBlob = mockPngCanvas();

    const blob = await ReaderImagePng.blob(pngImage());

    expect(blob.type).toBe("image/png");
    expect(toBlob).toHaveBeenCalledWith(
      expect.any(Function),
      "image/png",
    );
  });

  it("exports a WebP reader crop as PNG", async () => {
    // A real WebP blob, not just a src string: `blob()` only ever sees the
    // decoded <img>, so the test has to feed it the blob the reader displays.
    const webp = new Blob(
      [new Uint8Array([0x52, 0x49, 0x46, 0x46, 0x1a, 0x00, 0x00, 0x00, 0x57, 0x45, 0x42, 0x50])],
      { type: "image/webp" },
    );
    const createObjectURL = vi
      .spyOn(URL, "createObjectURL")
      .mockReturnValue("blob:webp-crop");
    const drawImage = vi.fn();
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
      drawImage,
    } as unknown as CanvasRenderingContext2D);
    const toBlob = vi
      .spyOn(HTMLCanvasElement.prototype, "toBlob")
      .mockImplementation((callback: BlobCallback) =>
        callback(new Blob(["png"], { type: "image/png" })),
      );
    const image = pngImage();
    image.src = createObjectURL(webp)!;

    const blob = await ReaderImagePng.blob(image);

    expect(webp.type).toBe("image/webp");
    expect(image.src).toBe("blob:webp-crop");
    expect(createObjectURL).toHaveBeenCalledWith(webp);
    expect(drawImage).toHaveBeenCalledWith(image, 0, 0, 900, 1200);
    expect(blob.type).toBe("image/png");
    expect(toBlob).toHaveBeenCalledWith(expect.any(Function), "image/png");
  });

  it("copies the PNG through a ClipboardItem", async () => {
    mockPngCanvas();
    const write = vi.fn<(items: unknown[]) => Promise<void>>(async () => undefined);
    stubClipboard(write);

    await ReaderImagePng.copy(pngImage());

    expect(write).toHaveBeenCalledTimes(1);
    const args = write.mock.calls[0][0];
    const item = args[0] as FakeClipboardItem;
    expect(Object.keys(item.items)).toEqual(["image/png"]);
    expect((await item.items["image/png"]).type).toBe("image/png");
  });

  it("writes to the clipboard before the PNG conversion finishes", async () => {
    let finish: BlobCallback | null = null;
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
      drawImage: vi.fn(),
    } as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(
      (callback: BlobCallback) => {
        finish = callback;
      },
    );
    const write = vi.fn<(items: unknown[]) => Promise<void>>(async () => undefined);
    stubClipboard(write);

    const copied = ReaderImagePng.copy(pngImage());

    // The write runs while the click's user activation is still live; Safari
    // and Firefox refuse it once that has expired, so it may not wait for the
    // conversion.
    expect(write).toHaveBeenCalledTimes(1);
    const item = write.mock.calls[0][0][0] as FakeClipboardItem;
    expect(item.items["image/png"]).toBeInstanceOf(Promise);
    expect(finish).not.toBeNull();

    (finish as unknown as BlobCallback)(
      new Blob(["png"], { type: "image/png" }),
    );
    await copied;
    expect((await item.items["image/png"]).type).toBe("image/png");
  });

  it("waits for the PNG when ClipboardItem refuses promise values", async () => {
    mockPngCanvas();
    const write = vi.fn<(items: unknown[]) => Promise<void>>(async () => undefined);
    stubClipboard(write, LegacyClipboardItem);

    await ReaderImagePng.copy(pngImage());

    expect(write).toHaveBeenCalledTimes(1);
    const item = write.mock.calls[0][0][0] as LegacyClipboardItem;
    expect(item.items["image/png"]).toBeInstanceOf(Blob);
  });

  it("names a saved file after the book and page, without path characters", () => {
    expect(ReaderImagePng.fileName("系统/解剖:学", 3)).toBe(
      "系统 解剖 学-p3.png",
    );
  });

  it("downloads the PNG under that name", async () => {
    mockPngCanvas();
    const createObjectURL = vi.fn(() => "blob:png");
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: createObjectURL,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      value: revokeObjectURL,
    });
    const clicked: HTMLAnchorElement[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
      function (this: HTMLAnchorElement) {
        clicked.push(this);
      },
    );

    await ReaderImagePng.save(
      pngImage(),
      ReaderImagePng.fileName("My Book", 3),
    );
    expect(clicked).toHaveLength(1);
    expect(clicked[0].download).toBe("My Book-p3.png");
    expect(clicked[0].href).toBe("blob:png");
  });

  it("reports a refused clipboard to the reader instead of crashing", async () => {
    mockPngCanvas();
    stubClipboard(async () => {
      throw new Error("denied");
    });
    const onMessage = vi.fn();
    const image: ReaderGalleryImage = {
      key: "synth-p-2:page-image",
      src: "data:image/webp;base64,AAAA",
      alt: "Page 2",
      pageId: "synth-p-2",
    };

    render(
      <ReaderImageViewer
        images={[image]}
        activeKey={image.key}
        onSelect={() => {}}
        onClose={() => {}}
        fileNameFor={() => "book-p2.png"}
        onMessage={onMessage}
      />,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Copy image" }));

    await waitFor(() =>
      expect(onMessage).toHaveBeenCalledWith("Could not copy the image."),
    );
  });
});

describe("pictures in the page", () => {
  class FigureFixture {
    static svg(label: string): string {
      return `data:image/svg+xml,${encodeURIComponent(
        `<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300"><text x="20" y="40">${label}</text></svg>`,
      )}`;
    }
  }

  const pageRef: ReaderPageRef = {
    id: "figure-page",
    title: "图注页",
    chapterId: "figure-chapter",
    chapterTitle: "第一章",
    index: 0,
  };

  function figurePage(html: string): ReaderPage {
    return {
      ...pageRef,
      bookId: "figure-book",
      quality: "ok",
      imageUrl: FigureFixture.svg("WHOLE PAGE"),
      blocks: [{ id: "figure-block", html }],
    };
  }

  const oneFigure = figurePage(
    `<p>正文前的句子。</p><img src="${FigureFixture.svg("FIGURE A")}" alt="Figure A"><p>正文后的句子。</p>`,
  );

  /**
   * Render one page inside the reader's chrome. A whole-page image and
   * reflowed figures share the same slot.
   */
  function renderPage({
    mode = "reflow",
    page = oneFigure,
  }: {
    mode?: ReaderViewMode;
    page?: ReaderPage;
  } = {}) {
    render(
      <div className="tm-reader">
        <div data-reader-header>阅读器</div>
        <ReaderPageView
          bookId="figure-book"
          pageRef={pageRef}
          entry={{ status: "ready", page }}
          mode={mode}
          pageNumber={1}
          pageCount={5}
          lazy={false}
          rootRef={createRef<HTMLElement>()}
          onNear={() => {}}
          onOpenImage={() => {}}
        />
      </div>,
    );
  }

  it("offers no copy or save on a whole-page image", async () => {
    renderPage({ mode: "original" });

    const pageImage = await screen.findByRole("img", { name: "Page 1 of 5" });
    const trigger = pageImage.closest("button");
    if (!(trigger instanceof HTMLButtonElement)) {
      throw new Error("the page scan should stay the lightbox trigger");
    }

    // Pointer and focus both land on the scan.
    fireEvent.pointerOver(pageImage);
    fireEvent.pointerOver(trigger, { pointerType: "touch" });
    act(() => trigger.focus());

    expect(screen.queryByRole("group", { name: "Image actions" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy image" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Save image" })).toBeNull();
  });

  it("puts no buttons over a reflowed figure", () => {
    renderPage();

    const figure = screen.getByRole("button", { name: "Figure A" });
    fireEvent.pointerOver(figure);
    fireEvent.pointerOver(figure, { pointerType: "touch" });
    act(() => figure.focus());

    expect(screen.queryByRole("group", { name: "Image actions" })).toBeNull();
    expect(screen.getAllByRole("button")).toEqual([figure]);
  });

  it("leaves the browser's own menu on a figure", () => {
    renderPage();
    const figure = screen.getByRole("button", { name: "Figure A" });
    expect(fireEvent.contextMenu(figure)).toBe(true);
  });

  readerTest("shows no toolbar on a scanned page in the reader", async () => {
    const userId = "learner-1";
    const bookId = "synth-lighthouse-notes";
    new LocalReaderModeStore().save(userId, bookId, "original");
    new LocalReaderLayoutStore().save(userId, bookId, "scroll");
    render(
      <ReaderScreen
        bookId={bookId}
        dataSource={new SynthReaderDataSource()}
        initialPageId="synth-p-1"
        userId={userId}
      />,
    );

    const scan = await screen.findByRole("button", {
      name: "Page 1 of 5. Image viewer",
    });
    fireEvent.pointerOver(scan);
    fireEvent.pointerOver(scan, { pointerType: "touch" });
    act(() => scan.focus());

    expect(screen.queryByRole("group", { name: "Image actions" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy image" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Save image" })).toBeNull();
  });

  it("keeps copy and save in the image viewer", async () => {
    const image: ReaderGalleryImage = {
      key: "synth-p-2:page-image",
      src: "data:image/webp;base64,AAAA",
      alt: "Page 2",
      pageId: "synth-p-2",
    };

    render(
      <ReaderImageViewer
        images={[image]}
        activeKey={image.key}
        onSelect={() => {}}
        onClose={() => {}}
        fileNameFor={() => "book-p2.png"}
        onMessage={() => {}}
      />,
    );

    expect(
      screen.getByRole("button", { name: "Copy image" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Save image" }),
    ).toBeInTheDocument();
  });
});
