// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { preparePhoto, UnreadablePhotoError } from "@/core/composer/photos";

const ascii = (text: string) => [...text].map((char) => char.charCodeAt(0));

/** The start of an ISO media file: box length, "ftyp", main brand, version, further brands. */
function container(brand: string, ...compatible: string[]): Uint8Array<ArrayBuffer> {
  const length = 16 + 4 * compatible.length;
  return new Uint8Array([
    0, 0, 0, length, ...ascii("ftyp"), ...ascii(brand), 0, 0, 0, 0,
    ...compatible.flatMap(ascii),
    // Behind the box: not a brand.
    ...ascii("avif"),
  ]);
}
const JPEG = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0, 16]);

const photo = (content: Uint8Array<ArrayBuffer>, name: string, type: string) =>
  new File([content], name, { type });

/** What the stubbed browser does with a picture; jsdom has neither decoder nor canvas. */
const browser = { decodes: true, blank: false, blob: true, throws: false, width: 1000 };
let canvases: HTMLCanvasElement[] = [];

beforeEach(() => {
  Object.assign(browser, { decodes: true, blank: false, blob: true, throws: false, width: 1000 });
  canvases = [];
  vi.stubGlobal(
    "Image",
    class {
      naturalWidth = browser.width;
      naturalHeight = browser.width * 0.75;
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      set src(_url: string) {
        queueMicrotask(() => (browser.decodes ? this.onload?.() : this.onerror?.()));
      }
    },
  );
  URL.createObjectURL = () => "blob:test";
  URL.revokeObjectURL = () => undefined;
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (
    this: HTMLCanvasElement,
  ) {
    canvases.push(this);
    return {
      fillRect: () => undefined,
      drawImage: () => {
        if (browser.throws) throw new Error("out of memory");
      },
      getImageData: () => ({ data: new Uint8ClampedArray([browser.blank ? 255 : 0]) }),
    } as never;
  });
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation((done) =>
    done(browser.blob ? new Blob(["redrawn"], { type: "image/jpeg" }) : null),
  );
});
afterEach(() => vi.unstubAllGlobals());

describe("the content of a photo decides its format", () => {
  it.each([
    ["heic", container("heic", "mif1")],
    ["heix", container("heix")],
    ["hevc", container("hevc")],
    ["msf1", container("msf1")],
    ["avif", container("avif")],
    ["a general brand first", container("mif1", "miaf", "heic")],
  ])("converts a photo named .jpg that holds %s", async (_name, content) => {
    const result = await preparePhoto(photo(content, "photo.jpg", "image/jpeg"));
    expect(await result.text()).toBe("redrawn");
    expect([result.name, result.type]).toEqual(["photo.jpg", "image/jpeg"]);
  });

  it("refuses such a photo when the browser cannot decode it either", async () => {
    browser.decodes = false;
    const file = photo(container("heic"), "photo.jpg", "image/jpeg");
    await expect(preparePhoto(file)).rejects.toThrow("photo.jpg");
  });

  it.each(["image/heic", ""])("sends a JPEG of type %j under its real type", async (type) => {
    browser.decodes = false;
    const result = await preparePhoto(photo(JPEG, "IMG_1.HEIC", type));
    expect([result.name, result.type, result.size]).toEqual([
      "IMG_1.jpg",
      "image/jpeg",
      JPEG.length,
    ]);
  });

  it("converts a camera raw file, which starts like a TIFF", async () => {
    const start = new Uint8Array([0x49, 0x49, 0x2a, 0]);
    const raw = photo(start, "IMG.dng", "image/x-adobe-dng");
    const sent = await preparePhoto(raw);
    expect([sent.name, sent.type]).toEqual(["IMG.jpg", "image/jpeg"]);
    browser.decodes = false;
    await expect(preparePhoto(raw)).rejects.toThrow(UnreadablePhotoError);
    const tiff = photo(start, "scan.tif", "image/tiff");
    expect(await preparePhoto(tiff)).toBe(tiff);
  });

  it("does not touch an ordinary JPEG, even when this browser cannot open it", async () => {
    const file = photo(JPEG, "photo.jpg", "image/jpeg");
    expect(await preparePhoto(file)).toBe(file);
    browser.decodes = false;
    expect(await preparePhoto(file)).toBe(file);
  });
});

describe("photos that must be small", () => {
  const heavy = photo(new Uint8Array([...JPEG, ...new Uint8Array(100)]), "photo.jpg", "image/jpeg");

  it("shrinks a readable photo over the size the caller allows", async () => {
    expect(await preparePhoto(heavy, heavy.size)).toBe(heavy);
    expect(await (await preparePhoto(heavy, heavy.size - 1)).text()).toBe("redrawn");
  });

  it("keeps the original if redrawing it fails or makes it larger", async () => {
    browser.throws = true;
    expect(await preparePhoto(heavy, 1)).toBe(heavy);
    browser.throws = false;
    const light = photo(JPEG, "photo.jpg", "image/jpeg");
    expect(await preparePhoto(light, 1)).toBe(light);
  });
});

it("shrinks a photo with too many pixels even if its file grows", async () => {
  browser.width = 9000;
  const drawing = photo(JPEG, "plan.jpg", "image/jpeg");
  expect(await (await preparePhoto(drawing)).text()).toBe("redrawn");
});

describe("the canvas gives its memory back", () => {
  it.each([
    ["success", {}],
    ["no blob", { blob: false }],
    ["a blank picture", { blank: true }],
    ["a failed drawing", { throws: true }],
  ])("after %s", async (_name, behaviour) => {
    Object.assign(browser, behaviour);
    await preparePhoto(photo(container("heic"), "a.heic", "image/heic")).catch(() => null);
    expect(canvases.length).toBeGreaterThan(0);
    expect([canvases[0].width, canvases[0].height]).toEqual([0, 0]);
  });
});
