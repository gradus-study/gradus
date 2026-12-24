// MIT-licensed project file (not derived from DeepTutor sources).

import { extOf, isSvgFilename } from "@/lib/doc-attachments";

/** Formats the tutor's picture reader opens (`attachment_images.py`). */
const SERVER_READABLE = new Set([
  "image/jpeg",
  "image/png",
  "image/webp",
  "image/gif",
  "image/bmp",
  "image/tiff",
]);
/** Brands of the containers that phones store HEIC photos in. */
const HEIF_BRANDS = new Set([
  "heic",
  "heix",
  "heim",
  "heis",
  "hevc",
  "hevx",
  "hevm",
  "hevs",
  "mif1",
  "mif2",
  "msf1",
]);
const PHOTO_EXTS = new Set([".heic", ".heif", ".avif"]);

/** Ordinary photos, including 24-megapixel phones, are sent untouched. */
const UNTOUCHED_PIXELS = 25_000_000;
/**
 * An A4 page filling the frame keeps about 270 dots per inch at this length, close to the 300 used
 * for scanning text, and twice the 1600 pixels the tutor sees at once.
 */
const LONG_SIDE = 3200;
/** A long screenshot keeps this width: its text must not shrink with its length. */
const SHORT_SIDE = 1600;
/** iOS Safari returns a blank canvas above 16,777,216 pixels. */
const CANVAS_PIXELS = 16_000_000;
const JPEG_QUALITY = 0.9;

export function isPhotoFile(file: File): boolean {
  if (isSvgFilename(file.name) || file.type === "image/svg+xml") return false;
  return file.type.startsWith("image/") || PHOTO_EXTS.has(extOf(file.name));
}

/** The size a photo is sent at, or null when the original should be sent as it is. */
export function photoUploadSize(
  width: number,
  height: number,
  serverReadable: boolean,
): { width: number; height: number } | null {
  if (serverReadable && width * height <= UNTOUCHED_PIXELS) return null;
  const long = Math.max(width, height);
  const short = Math.min(width, height);
  let scale = Math.min(1, Math.max(LONG_SIDE / long, SHORT_SIDE / short));
  if (serverReadable && scale === 1) return null;
  scale = Math.min(scale, Math.sqrt(CANVAS_PIXELS / (width * height)));
  return {
    width: Math.max(1, Math.round(width * scale)),
    height: Math.max(1, Math.round(height * scale)),
  };
}

/** A photo that neither the server nor this browser can open. */
export class UnreadablePhotoError extends Error {}

/**
 * Shrink a very large photo and turn HEIC into JPEG, so the server never needs the memory or the
 * decoder for them. A photo the server can open is sent unchanged when this browser cannot redraw
 * it; for any other the promise rejects with `UnreadablePhotoError`.
 *
 * A file over `untouchedBytes` is shrunk even if the server could open it as it is, unless that
 * makes it larger.
 */
export async function preparePhoto(file: File, untouchedBytes = Infinity): Promise<File> {
  if (!isPhotoFile(file)) return file;
  const format = (await photoFormat(file)) ?? file.type;
  const serverReadable = SERVER_READABLE.has(format);
  let redrawn: File | null = null;
  try {
    redrawn = await redraw(file, serverReadable, untouchedBytes);
  } catch {
    // Handled below, like a canvas that stayed empty.
  }
  if (redrawn) return redrawn;
  if (!serverReadable) throw new UnreadablePhotoError(file.name);
  // A JPEG that calls itself HEIC, or nothing at all, is sent under its real type.
  return SERVER_READABLE.has(file.type) ? file : renamed([file], file, format);
}

/** Phones and chat apps rename photos without converting them, so the content decides. */
async function photoFormat(file: File): Promise<string | null> {
  let bytes: Uint8Array;
  try {
    bytes = new Uint8Array(await file.slice(0, 256).arrayBuffer());
  } catch {
    return null;
  }
  const text = (start: number, end: number) =>
    String.fromCharCode(...bytes.subarray(start, end));
  if (text(0, 3) === "\xff\xd8\xff") return "image/jpeg";
  if (text(0, 8) === "\x89PNG\r\n\x1a\n") return "image/png";
  if (text(0, 4) === "GIF8") return "image/gif";
  if (text(0, 4) === "RIFF" && text(8, 12) === "WEBP") return "image/webp";
  if (text(0, 4) === "II*\0" || text(0, 4) === "MM\0*") {
    // Camera raw files look the same, and the server would read only their small preview.
    const isTiff = file.type === "image/tiff" || /\.tiff?$/i.test(file.name);
    return isTiff ? "image/tiff" : null;
  }
  if (text(0, 2) === "BM") return "image/bmp";
  if (text(4, 8) !== "ftyp") return null;
  // The main brand, a version number, then every brand the file is compatible with.
  const end = new DataView(bytes.buffer).getUint32(0);
  const brands = [text(8, 12)];
  for (let at = 16; at + 4 <= Math.min(end, bytes.length); at += 4) {
    brands.push(text(at, at + 4));
  }
  if (brands.some((brand) => brand === "avif" || brand === "avis")) return "image/avif";
  return brands.some((brand) => HEIF_BRANDS.has(brand)) ? "image/heic" : null;
}

function renamed(content: BlobPart[], original: File, type: string): File {
  const stem = original.name.replace(/\.[^.]*$/, "") || "photo";
  const extension = type === "image/jpeg" ? "jpg" : type.slice("image/".length);
  return new File(content, `${stem}.${extension}`, {
    type,
    lastModified: original.lastModified,
  });
}

async function redraw(
  file: File,
  serverReadable: boolean,
  untouchedBytes: number,
): Promise<File | null> {
  const url = URL.createObjectURL(file);
  try {
    // An <img> knows its size without decoding and, unlike createImageBitmap, lets the browser
    // decode a huge JPEG at a reduced scale. It applies the camera's orientation mark.
    const image = await loadImage(url);
    const { naturalWidth: width, naturalHeight: height } = image;
    const required = photoUploadSize(width, height, serverReadable);
    const size =
      required ?? (file.size > untouchedBytes ? photoUploadSize(width, height, false) : null);
    if (!size) return null;
    const blob = await withPainted(image, size.width, size.height, (canvas) =>
      // A decoder out of memory may paint nothing; never replace a photo with a blank page.
      isBlank(canvas)
        ? null
        : new Promise<Blob | null>((resolve) =>
            canvas.toBlob(resolve, "image/jpeg", JPEG_QUALITY),
          ),
    );
    if (!required && blob && blob.size >= file.size) return null;
    return blob?.type === "image/jpeg" ? renamed([blob], file, "image/jpeg") : null;
  } finally {
    URL.revokeObjectURL(url);
  }
}

function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () =>
      image.naturalWidth && image.naturalHeight
        ? resolve(image)
        : reject(new Error("Could not decode image"));
    image.onerror = () => reject(new Error("Could not decode image"));
    image.src = url;
  });
}

/** Paint the source for `work`. Safari keeps a canvas' memory until its size is set to zero. */
async function withPainted<T>(
  source: CanvasImageSource,
  width: number,
  height: number,
  work: (canvas: HTMLCanvasElement) => T | Promise<T>,
): Promise<T> {
  const canvas = document.createElement("canvas");
  try {
    paint(canvas, source, width, height);
    return await work(canvas);
  } finally {
    canvas.width = 0;
    canvas.height = 0;
  }
}

function paint(
  canvas: HTMLCanvasElement,
  source: CanvasImageSource,
  width: number,
  height: number,
): CanvasRenderingContext2D {
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("Canvas is unavailable");
  // JPEG has no transparency: without paper, transparent areas would turn black.
  context.fillStyle = "#fff";
  context.fillRect(0, 0, width, height);
  context.imageSmoothingEnabled = true;
  context.imageSmoothingQuality = "high";
  context.drawImage(source, 0, 0, width, height);
  return context;
}

function isBlank(canvas: HTMLCanvasElement): boolean {
  // Small enough (16 KB) to leave to the garbage collector.
  const sample = paint(document.createElement("canvas"), canvas, 64, 64);
  return sample.getImageData(0, 0, 64, 64).data.every((value) => value === 255);
}
