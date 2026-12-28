// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The browser's picture decoder and canvas, which jsdom lacks, so photos go
 * through the real `preparePhoto`.
 *
 * - `cannotDecodePhotos()`: a browser that opens no picture; the page then
 *   sends a photo the server can read as it is, and refuses any other.
 * - `decodePhotos(w, h)`: every picture decodes at w×h once the test calls
 *   `decoded(count)`, unless its file name is listed in `undecodable`, and redraws
 *   into a small JPEG holding the bytes "small".
 */
import { act, waitFor } from "@testing-library/react";
import { expect, vi } from "vitest";

const decoder = {
  width: 800,
  height: 600,
  waiting: [] as Array<() => void>,
  undecodable: new Set<string>(),
};
const names = new Map<string, string>();

class UndecodableImage {
  onerror: (() => void) | null = null;
  set src(_url: string) {
    queueMicrotask(() => this.onerror?.());
  }
}

class SlowImage {
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  naturalWidth = 0;
  naturalHeight = 0;
  set src(url: string) {
    decoder.waiting.push(() => {
      if (decoder.undecodable.has(names.get(url) ?? "")) {
        this.onerror?.();
        return;
      }
      this.naturalWidth = decoder.width;
      this.naturalHeight = decoder.height;
      this.onload?.();
    });
  }
}

/** Object URLs that remember which file they stand for. */
function objectUrls() {
  let next = 0;
  vi.spyOn(URL, "createObjectURL").mockImplementation((blob) => {
    const url = `blob:photo-${(next += 1)}`;
    if (blob instanceof File) names.set(url, blob.name);
    return url;
  });
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => undefined);
}

export function cannotDecodePhotos() {
  vi.stubGlobal("Image", UndecodableImage);
}

export function decodePhotos(width: number, height: number, undecodable: string[] = []) {
  Object.assign(decoder, { width, height, waiting: [], undecodable: new Set(undecodable) });
  names.clear();
  URL.createObjectURL ??= () => "";
  URL.revokeObjectURL ??= () => undefined;
  objectUrls();
  vi.stubGlobal("Image", SlowImage);
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
    fillRect: () => undefined,
    drawImage: () => undefined,
    getImageData: () => ({ data: new Uint8ClampedArray([0]) }),
  } as never);
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((done) =>
    done(new Blob(["small"], { type: "image/jpeg" })),
  );
}

/**
 * The decoder finishes `count` pictures, each once the page has handed it
 * over: photos are read before they reach the decoder.
 */
export async function decoded(count = 1) {
  for (let done = 0; done < count; ) {
    await waitFor(() => expect(decoder.waiting.length).toBeGreaterThan(0));
    await act(async () => {
      const ready = decoder.waiting.splice(0);
      done += ready.length;
      for (const finish of ready) finish();
    });
  }
}
