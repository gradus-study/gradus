// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, describe, expect, vi } from "vitest";
import { readerPageRoute } from "@/lib/learning-routes";
import {
  decodeReaderBookId,
  encodeReaderBookId,
  createReaderDataSource,
  ExistingApiReaderDataSource,
  SynthReaderDataSource,
} from "@/lib/reader";
import { readerTest as it } from "../helpers/reader";

describe("synth availability gate", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("ignores ?source=synth in a production build", () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("NEXT_PUBLIC_READER_SOURCE", undefined);
    expect(
      createReaderDataSource(new URLSearchParams("source=synth")),
    ).toBeInstanceOf(ExistingApiReaderDataSource);
    expect(createReaderDataSource(new URLSearchParams(""))).toBeInstanceOf(
      ExistingApiReaderDataSource,
    );
  });

  it("honours the explicit env switch even in production", () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("NEXT_PUBLIC_READER_SOURCE", "synth");
    expect(createReaderDataSource(new URLSearchParams(""))).toBeInstanceOf(
      SynthReaderDataSource,
    );
    expect(
      createReaderDataSource(new URLSearchParams("source=synth")),
    ).toBeInstanceOf(SynthReaderDataSource);
  });

  it("allows ?source=synth outside production", () => {
    vi.stubEnv("NODE_ENV", "development");
    vi.stubEnv("NEXT_PUBLIC_READER_SOURCE", undefined);
    expect(
      createReaderDataSource(new URLSearchParams("source=synth")),
    ).toBeInstanceOf(SynthReaderDataSource);
    expect(createReaderDataSource(new URLSearchParams(""))).toBeInstanceOf(
      ExistingApiReaderDataSource,
    );
    expect(
      createReaderDataSource(new URLSearchParams("source=api")),
    ).toBeInstanceOf(ExistingApiReaderDataSource);
  });

  it("addresses a Chinese-named library's book through the native source page", async () => {
    const bookId = encodeReaderBookId("我的资料", "题库/错题.pdf");
    expect(decodeReaderBookId(bookId)).toEqual({
      kbName: "我的资料",
      documentKey: "题库/错题.pdf",
    });

    const load = vi.fn(
      async (ref: { kbName: string; documentKey: string }) => ({
        kbName: ref.kbName,
        documentKey: ref.documentKey,
        title: "错题精讲",
        authors: ["王老师"],
        language: "zh",
        pageCount: 3,
      }),
    );
    const source = new ExistingApiReaderDataSource(load);
    const book = await source.getBook(bookId);
    const toc = await source.getToc(bookId);
    const page = await source.getPage(bookId, "2");

    expect(book.title).toBe("错题精讲");
    expect(toc.pages.map((item) => item.id)).toEqual(["1", "2", "3"]);
    expect(page.imageUrl).toContain(
      `/api/knowledge-bases/${encodeURIComponent("我的资料")}/source-page`,
    );
    expect(page.imageUrl).toContain(
      `source_path=${encodeURIComponent("题库/错题.pdf")}`,
    );

    const route = readerPageRoute(bookId, "2");
    expect(route).toContain("/learning/reader/");
    expect(route).toContain(bookId);
    expect(route).toContain("?page=2");
  });
});
