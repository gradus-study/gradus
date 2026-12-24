// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * Reader image export.
 *
 * Copying and saving always export PNG, whatever format the displayed
 * image was served in. The picture on screen is redrawn into a canvas at its
 * natural size and exported as `image/png`. A WebP reader crop is decoded by
 * the browser's `drawImage` and re-encoded by the canvas, so the served format
 * never leaks into the saved file.
 *
 * Both paths can fail for reasons the reader cannot fix: a cross-origin image
 * taints the canvas, and the browser may refuse clipboard access. Every
 * failure is reported as a typed error so the UI can show one short message
 * instead of crashing.
 */
export type ReaderImageExportFailure = "canvas" | "clipboard" | "save";

export class ReaderImageExportError extends Error {
  constructor(
    readonly reason: ReaderImageExportFailure,
    message?: string,
  ) {
    super(message ?? reason);
    this.name = "ReaderImageExportError";
  }
}

export class ReaderImagePng {
  static readonly MIME = "image/png";

  /** Redraw the displayed image at its natural size and return a PNG blob. */
  static async blob(image: HTMLImageElement): Promise<Blob> {
    const width = image.naturalWidth || image.width;
    const height = image.naturalHeight || image.height;
    if (!width || !height) {
      throw new ReaderImageExportError("canvas", "The image has no size yet.");
    }
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context) {
      throw new ReaderImageExportError("canvas", "No 2D canvas is available.");
    }
    try {
      context.drawImage(image, 0, 0, width, height);
    } catch (error) {
      // A cross-origin image without CORS headers throws here.
      throw new ReaderImageExportError("canvas", ReaderImagePng.reason(error));
    }
    return new Promise<Blob>((resolve, reject) => {
      try {
        canvas.toBlob(
          (blob) =>
            blob
              ? resolve(blob)
              : reject(new ReaderImageExportError("canvas", "No PNG was produced.")),
          ReaderImagePng.MIME,
        );
      } catch (error) {
        // A tainted canvas throws on export rather than on draw.
        reject(new ReaderImageExportError("canvas", ReaderImagePng.reason(error)));
      }
    });
  }

  /** Write the picture to the clipboard as a PNG ClipboardItem. */
  static async copy(image: HTMLImageElement): Promise<void> {
    const clipboard =
      typeof navigator === "undefined" ? undefined : navigator.clipboard;
    const Item =
      typeof ClipboardItem === "undefined" ? undefined : ClipboardItem;
    if (!clipboard?.write || !Item) {
      throw new ReaderImageExportError(
        "clipboard",
        "This browser cannot copy images.",
      );
    }
    // The conversion is handed to the clipboard as a promise, and `write` runs
    // before the first `await`. Safari and Firefox only allow a clipboard write
    // while the click's user activation is live, and converting a large page
    // image outlives it; awaiting the blob first made both browsers refuse.
    const blob = ReaderImagePng.blob(image);
    // A refused write returns before the conversion does, and that rejection
    // must not surface as an unhandled error.
    blob.catch(() => undefined);
    let written: Promise<void>;
    try {
      written = clipboard.write([new Item({ [ReaderImagePng.MIME]: blob })]);
    } catch {
      // An older ClipboardItem only accepts Blob values and throws when it is
      // handed a promise; there is no activation left to save, so settle the
      // conversion and try again.
      let resolved: Blob;
      try {
        resolved = await blob;
      } catch (error) {
        // The conversion failed; the reader reports that, not the clipboard.
        throw error instanceof ReaderImageExportError
          ? error
          : new ReaderImageExportError("canvas", ReaderImagePng.reason(error));
      }
      try {
        written = clipboard.write([new Item({ [ReaderImagePng.MIME]: resolved })]);
      } catch (error) {
        throw new ReaderImageExportError(
          "clipboard",
          ReaderImagePng.reason(error),
        );
      }
    }
    try {
      await written;
    } catch (error) {
      throw new ReaderImageExportError("clipboard", ReaderImagePng.reason(error));
    }
  }

  /** Download the picture under the name `fileName()` produced. */
  static async save(
    image: HTMLImageElement,
    fileName: string,
  ): Promise<void> {
    const blob = await ReaderImagePng.blob(image);
    const href = URL.createObjectURL(blob);
    try {
      const anchor = document.createElement("a");
      anchor.href = href;
      anchor.download = fileName;
      anchor.rel = "noopener";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
    } catch (error) {
      throw new ReaderImageExportError("save", ReaderImagePng.reason(error));
    } finally {
      window.setTimeout(() => URL.revokeObjectURL(href), 1000);
    }
  }

  /** `<book>-p<page>.png`, with path separators and reserved characters gone. */
  static fileName(book: string, page: string | number): string {
    const base = ReaderImagePng.clean(book) || "reader";
    const pagePart = ReaderImagePng.clean(String(page)) || "page";
    return `${base}-p${pagePart}.png`;
  }

  private static clean(value: string): string {
    return String(value ?? "")
      .normalize("NFKC")
      .replace(/[\\/:*?"<>|\u0000-\u001f]+/g, " ")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 60)
      .replace(/[. ]+$/g, "");
  }

  private static reason(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
  }
}
