import { beforeEach, expect, it, vi } from "vitest";

const fixture = vi.hoisted(() => ({ apiFetch: vi.fn() }));
vi.mock("@/core/http/client", () => ({
  apiFetch: fixture.apiFetch,
  apiUrl: (path: string) => path,
}));

beforeEach(() => {
  vi.resetModules();
  fixture.apiFetch.mockReset();
});

function serve(chat: unknown, library: unknown) {
  fixture.apiFetch.mockImplementation(async (path: string) => ({
    ok: true,
    json: async () => (path.includes("chat-attachments") ? chat : library),
  }));
}

it("takes both limits from the server and shares them between consumers", async () => {
  serve(
    { effective: { max_file_bytes: 40 } },
    { extensions: [".pdf", ".epub", ".png"], max_file_size_bytes: 90 },
  );
  const { fileSizeLimit, loadAttachmentLimits } = await import("@/core/composer/limits");
  const [first, second] = await Promise.all([loadAttachmentLimits(), loadAttachmentLimits()]);
  expect(second).toBe(first);
  expect(await loadAttachmentLimits()).toBe(first);
  expect(fixture.apiFetch).toHaveBeenCalledTimes(2);
  const limitOf = (name: string) => fileSizeLimit(name, first);
  expect(["a.PDF", "a.epub"].map(limitOf)).toEqual([90, 90]);
  // The library takes pictures, but one in a message has the smaller limit.
  expect(["a.png", "a.doc", "a.docx", "noext"].map(limitOf)).toEqual([40, 40, 40, 40]);
});

it("gives every format but pictures the library's limit if it takes any", async () => {
  serve(
    { effective: { max_file_bytes: 40 } },
    { extensions: [".pdf"], max_file_size_bytes: 90, allow_any_extension: true },
  );
  const { fileSizeLimit, loadAttachmentLimits } = await import("@/core/composer/limits");
  const limits = await loadAttachmentLimits();
  expect(["a.doc", "a.jpg"].map((name) => fileSizeLimit(name, limits))).toEqual([90, 40]);
});

it("has 200 MB for documents and 80 MB for the rest until the server answers", async () => {
  const { DEFAULT_ATTACHMENT_LIMITS, fileSizeLimit } = await import("@/core/composer/limits");
  const megabytes = (name: string) =>
    fileSizeLimit(name, DEFAULT_ATTACHMENT_LIMITS) / (1024 * 1024);
  expect(["a.pdf", "a.docx", "a.pptx", "a.xlsx", "a.epub", "a.py", "a.csv"].map(megabytes)).toEqual(
    Array(7).fill(200),
  );
  const { classifyFile } = await import("@/core/composer/file-kinds");
  expect(classifyFile(new File(["x"], "a.epub"))).toBe("doc");
  expect(["a.jpg", "a.heic", "a.doc", "a.ppt", "a.xls"].map(megabytes)).toEqual(Array(5).fill(80));
});

it.each(["network", "http", "invalid"])("falls back to 80 MB on %s failure", async (failure) => {
  if (failure === "network") {
    fixture.apiFetch.mockRejectedValue(new Error("offline"));
  } else {
    fixture.apiFetch.mockResolvedValue({
      ok: failure !== "http",
      json: async () => ({ effective: { max_file_bytes: 0 } }),
    });
  }
  const { loadAttachmentLimits } = await import("@/core/composer/limits");
  expect((await loadAttachmentLimits()).maxFileBytes).toBe(80 * 1024 * 1024);
});
