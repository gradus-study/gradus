// MIT-licensed project file (not derived from DeepTutor sources).

import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import type { ReaderGalleryImage } from "@/lib/reader";

import {
  clampPanOffset,
  defaultImageScale,
  ReaderImageViewer,
} from "@/features/ui-layout/tm/reader/ReaderImageViewer";

initI18n("en");

function galleryImage(key: string, src: string): ReaderGalleryImage {
  return { key, src, alt: key, pageId: key };
}

function props(images: ReaderGalleryImage[], activeKey: string) {
  return {
    images,
    activeKey,
    onSelect: () => {},
    onClose: () => {},
    fileNameFor: () => "page.png",
    onMessage: () => {},
  };
}

function measureImage(
  image: HTMLImageElement,
  natural: { width: number; height: number },
  frame: { width: number; height: number },
) {
  const stage = image.closest<HTMLElement>("[data-reader-image-stage]");
  Object.defineProperties(image, {
    naturalWidth: { configurable: true, value: natural.width },
    naturalHeight: { configurable: true, value: natural.height },
    offsetWidth: { configurable: true, value: frame.width },
    offsetHeight: { configurable: true, value: frame.height },
  });
  if (stage) {
    Object.defineProperties(stage, {
      clientWidth: { configurable: true, value: frame.width },
      clientHeight: { configurable: true, value: frame.height },
      offsetWidth: { configurable: true, value: frame.width },
      offsetHeight: { configurable: true, value: frame.height },
    });
  }
  fireEvent.load(image);
}

describe("ReaderImageViewer image binding", () => {
  it("sizes a small image from the viewer frame", () => {
    const image = galleryImage("small", "data:image/webp;base64,AAAA");
    render(<ReaderImageViewer {...props([image], image.key)} />);

    expect(screen.getByRole("img", { name: image.alt })).toHaveClass(
      "h-full",
      "w-full",
      "object-contain",
    );
  });

  it("clamps dragging to the fitted image bounds", () => {
    const frame = { width: 1000, height: 800 };
    const natural = { width: 100, height: 50 };

    expect(clampPanOffset(9999, -9999, 1, frame, natural)).toEqual({
      x: 0,
      y: 0,
    });
    // At 2x the fitted 100x50 image draws 2000x1000, leaving 500px of
    // horizontal and 100px of vertical panning room around the centre.
    expect(clampPanOffset(9999, -9999, 2, frame, natural)).toEqual({
      x: 500,
      y: -100,
    });
    // A matched-shape default is 0.78 of the fit; at 2x zoom it draws 1.56x
    // the fit, so only the horizontal side has panning room.
    const matchedDefault = clampPanOffset(
      9999,
      -9999,
      0.78 * 2,
      frame,
      natural,
    );
    expect(matchedDefault.x).toBeCloseTo(280);
    expect(matchedDefault.y).toBeCloseTo(0);
  });

  it("leaves a margin around a picture that matches the frame shape", () => {
    const image = galleryImage("wide", "data:image/webp;base64,AAAA");
    render(<ReaderImageViewer {...props([image], image.key)} />);
    const picture = screen.getByRole("img", {
      name: image.alt,
    }) as HTMLImageElement;

    // Nothing is painted until both the natural and the frame size are known.
    expect(picture.style.opacity).toBe("0");
    expect(picture.style.transition).toBe("none");

    // 16:9 artwork in a nearly 16:9 frame uses 78% of its fitted size.
    measureImage(
      picture,
      { width: 1600, height: 900 },
      { width: 1000, height: 560 },
    );

    expect(picture.style.opacity).toBe("1");
    expect(picture.style.transform).toBe("translate(0px, 0px) scale(0.78)");
    // The first measured frame is final; only a user zoom may animate.
    expect(picture.style.transition).toBe("none");
    expect(
      defaultImageScale(
        { width: 1600, height: 900 },
        { width: 1000, height: 560 },
      ),
    ).toBe(0.78);

    // A deliberate zoom keeps the existing animated transition.
    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(picture.style.transition).toBe("transform 120ms ease-out");
  });

  it("uses the full fit for a portrait picture on a wide frame", () => {
    expect(
      defaultImageScale(
        { width: 800, height: 1131 },
        { width: 1600, height: 700 },
      ),
    ).toBe(1);
  });

  it("measures the default size against the stage instead of the image box", () => {
    const image = galleryImage("stage", "data:image/webp;base64,AAAA");
    render(<ReaderImageViewer {...props([image], image.key)} />);
    const picture = screen.getByRole("img", {
      name: image.alt,
    }) as HTMLImageElement;
    const stage = picture.closest<HTMLElement>("[data-reader-image-stage]");
    if (!stage) throw new Error("Image stage is not rendered");

    Object.defineProperties(picture, {
      naturalWidth: { configurable: true, value: 1600 },
      naturalHeight: { configurable: true, value: 900 },
      // The element box is deliberately a different shape from the stage.
      offsetWidth: { configurable: true, value: 300 },
      offsetHeight: { configurable: true, value: 200 },
    });
    Object.defineProperties(stage, {
      clientWidth: { configurable: true, value: 1000 },
      clientHeight: { configurable: true, value: 560 },
    });
    fireEvent.load(picture);

    expect(picture.style.transform).toBe("translate(0px, 0px) scale(0.78)");
  });

  it("keeps every control outside the clipping stage at maximum zoom", () => {
    const first = galleryImage("first", "data:image/webp;base64,AAAA");
    const second = galleryImage("second", "data:image/webp;base64,BBBB");
    render(<ReaderImageViewer {...props([first, second], first.key)} />);

    const dialog = screen.getByRole("dialog", { name: "Image viewer" });
    const toolbar = dialog.querySelector("[data-reader-viewer-toolbar]");
    const body = dialog.querySelector("[data-reader-viewer-body]");
    const stage = dialog.querySelector("[data-reader-image-stage]");
    const controls = dialog.querySelector("[data-reader-viewer-controls]");
    const picture = within(dialog).getByRole("img");
    const previous = within(dialog).getByRole("button", {
      name: "Previous image",
    });
    const next = within(dialog).getByRole("button", { name: "Next image" });

    expect(toolbar).not.toBeNull();
    expect(body).not.toBeNull();
    expect(stage).not.toBeNull();
    expect(controls).not.toBeNull();
    expect(picture.parentElement).toBe(stage);
    expect(stage).toHaveClass(
      "overflow-hidden",
      "border-[color:var(--viewer-stage-border)]",
    );
    expect(stage?.contains(picture)).toBe(true);
    expect(stage?.contains(toolbar)).toBe(false);
    expect(stage?.contains(controls)).toBe(false);
    expect(stage?.contains(previous)).toBe(false);
    expect(stage?.contains(next)).toBe(false);
    expect(toolbar).toHaveClass("z-20", "bg-black");
    expect(controls).toHaveClass("z-20", "bg-black");
    expect(previous).toHaveClass("z-30", "bg-black/80");
    expect(next).toHaveClass("z-30", "bg-black/80");

    for (let step = 0; step < 20; step += 1) {
      fireEvent.click(within(dialog).getByRole("button", { name: "Zoom in" }));
    }

    expect(within(dialog).getByText("600%")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Close" })).toBeVisible();
    expect(within(dialog).getByText("600%")).toBeVisible();
    expect(previous).toBeVisible();
    expect(next).toBeVisible();
    expect(stage?.contains(picture)).toBe(true);
  });

  it("renders no navigation buttons or side gutters for a single image", () => {
    const image = galleryImage("only", "data:image/webp;base64,AAAA");
    render(<ReaderImageViewer {...props([image], image.key)} />);

    expect(
      screen.queryByRole("button", { name: "Previous image" }),
    ).toBeNull();
    expect(screen.queryByRole("button", { name: "Next image" })).toBeNull();
    expect(
      document.querySelector("[data-reader-viewer-body]"),
    ).not.toHaveClass("md:px-16");
  });

  it("measures an already-decoded cached image without a load event", () => {
    vi.spyOn(HTMLImageElement.prototype, "complete", "get").mockReturnValue(
      true,
    );
    vi.spyOn(HTMLImageElement.prototype, "naturalWidth", "get").mockReturnValue(
      1600,
    );
    vi.spyOn(HTMLImageElement.prototype, "naturalHeight", "get").mockReturnValue(
      900,
    );
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(1000);
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(560);

    const image = galleryImage("cached", "data:image/webp;base64,AAAA");
    render(<ReaderImageViewer {...props([image], image.key)} />);
    const picture = screen.getByRole("img", {
      name: image.alt,
    }) as HTMLImageElement;

    expect(picture.style.opacity).toBe("1");
    expect(picture.style.transform).toBe("translate(0px, 0px) scale(0.78)");
    expect(picture.style.transition).toBe("none");
  });

  it("hides a switched-to image until its own size is measured", () => {
    const first = galleryImage("first", "data:image/webp;base64,AAAA");
    const second = galleryImage("second", "data:image/webp;base64,BBBB");
    const view = render(
      <ReaderImageViewer {...props([first, second], first.key)} />,
    );
    const firstPicture = screen.getByRole("img", {
      name: first.alt,
    }) as HTMLImageElement;
    measureImage(
      firstPicture,
      { width: 1600, height: 900 },
      { width: 1000, height: 560 },
    );
    expect(firstPicture.style.opacity).toBe("1");

    view.rerender(
      <ReaderImageViewer {...props([first, second], second.key)} />,
    );
    const secondPicture = screen.getByRole("img", {
      name: second.alt,
    }) as HTMLImageElement;
    expect(secondPicture.style.opacity).toBe("0");

    measureImage(
      secondPicture,
      { width: 800, height: 1131 },
      { width: 1000, height: 560 },
    );
    expect(secondPicture.style.opacity).toBe("1");
    expect(secondPicture.style.transform).toBe(
      "translate(0px, 0px) scale(1)",
    );
    expect(secondPicture.style.transition).toBe("none");
  });

  it("does not render an image counter", () => {
    const first = galleryImage("first", "data:image/webp;base64,AAAA");
    const second = galleryImage("second", "data:image/webp;base64,BBBB");
    render(<ReaderImageViewer {...props([first, second], first.key)} />);

    expect(screen.queryByText("1 / 2")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Next image" }),
    ).toBeInTheDocument();
  });

  it("mounts as a modal dialog on body above the shell", () => {
    const image = galleryImage("portal", "data:image/webp;base64,AAAA");
    const showModal = vi.fn(function (this: HTMLDialogElement) {
      this.setAttribute("open", "");
    });
    Object.defineProperty(HTMLDialogElement.prototype, "showModal", {
      configurable: true,
      value: showModal,
    });

    try {
      render(<ReaderImageViewer {...props([image], image.key)} />);

      const dialog = screen.getByRole("dialog", { name: "Image viewer" });
      expect(dialog.tagName).toBe("DIALOG");
      expect(dialog).toHaveAttribute("open");
      expect(showModal).toHaveBeenCalledTimes(1);
      expect(dialog.parentElement).toBe(document.body);
      expect(dialog).toHaveClass("fixed", "inset-0");
      // Fallback for browsers without top-layer dialogs.
      expect(dialog).toHaveStyle({ zIndex: "10000" });
    } finally {
      delete (
        HTMLDialogElement.prototype as unknown as { showModal?: unknown }
      ).showModal;
    }
  });

  it("copies the picture on screen after the gallery empties and refills", async () => {
    // The copy button redraws the bound picture into a canvas and hands it to
    // the clipboard; both are the browser's, so record what reaches them.
    const drawn: HTMLImageElement[] = [];
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
      drawImage: (source: HTMLImageElement) => void drawn.push(source),
    } as unknown as CanvasRenderingContext2D);
    vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((done) =>
      done(new Blob(["png"], { type: "image/png" })),
    );
    const write = vi.fn(async () => undefined);
    vi.stubGlobal("navigator", { ...navigator, clipboard: { write } });
    vi.stubGlobal(
      "ClipboardItem",
      class {
        constructor(readonly items: Record<string, unknown>) {}
      },
    );
    try {
      const first = galleryImage("first", "data:image/webp;base64,AAAA");
      const second = galleryImage("second", "data:image/webp;base64,BBBB");
      const view = render(<ReaderImageViewer {...props([first], first.key)} />);
      expect(screen.getByRole("button", { name: "Copy image" })).toBeEnabled();

      // No image: the viewer and its <img> unmount. Copying afterwards must use
      // the new picture, never the detached one.
      view.rerender(<ReaderImageViewer {...props([], first.key)} />);
      expect(screen.queryByRole("button", { name: "Copy image" })).toBeNull();

      view.rerender(<ReaderImageViewer {...props([second], second.key)} />);
      measureImage(
        screen.getByRole("img", { name: second.alt }) as HTMLImageElement,
        { width: 1600, height: 900 },
        { width: 1000, height: 560 },
      );
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Copy image" }));
      });

      expect(write).toHaveBeenCalledOnce();
      expect(drawn).toHaveLength(1);
      expect(drawn[0].isConnected).toBe(true);
      expect(drawn[0].getAttribute("src")).toBe(second.src);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
