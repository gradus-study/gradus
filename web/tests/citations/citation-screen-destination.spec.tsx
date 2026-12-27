// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it, vi } from "vitest";
import { readerPageRoute } from "@/lib/learning-routes";
import { CitationNavigation, type ReaderTabTarget } from "@/lib/reader";

const target: ReaderTabTarget = {
  bookId: "kb1.book.page",
  pageId: "12",
  citedPageId: "9",
  source: "synth",
};

describe("narrow-screen reader destination", () => {
  it("uses the full-screen route on a phone", () => {
    const navigate = vi.fn();
    const beside = vi.fn();
    CitationNavigation.openReader(target, {
      narrow: true,
      openBesideConversation: beside,
      navigate,
    });

    expect(beside).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith(
      readerPageRoute(target.bookId, "9", { source: "synth" }),
    );
  });

  it("keeps the side reader on a wide screen", () => {
    const navigate = vi.fn();
    const beside = vi.fn();
    CitationNavigation.openReader(target, {
      narrow: false,
      openBesideConversation: beside,
      navigate,
    });

    expect(navigate).not.toHaveBeenCalled();
    expect(beside).toHaveBeenCalledTimes(1);
  });

  it("reads the shell's phone breakpoint", () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === "(max-width: 767px)",
      media: query,
    }));
    expect(CitationNavigation.isNarrowViewport()).toBe(true);
  });
});
