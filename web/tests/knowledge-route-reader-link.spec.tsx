// MIT-licensed project file (not derived from DeepTutor sources).
/** Reader links preserve the catalogue book name and document key. */

import { describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import { decodeReaderBookId, encodeReaderBookId } from "@/core/reading/book-id";
import { knowledgeBookRoute } from "@/lib/resource-routes";
import { installViewport } from "./helpers/viewport";

vi.mock("next/navigation", async () => (await import("./helpers/knowledge-route")).navigationModule());
vi.mock("@/features/knowledge/api/ocrQueue", async () => (await import("./helpers/knowledge-route")).queueModule());

// A wide screen, read through the real useDevice.
installViewport(() => false);

describe("the catalogue link a reader builds", () => {
  it("carries the name and document key the reader book id already holds", () => {
    const bookId = encodeReaderBookId("Textbooks", "books/control.pdf");
    const ref = decodeReaderBookId(bookId);
    expect(ref).not.toBeNull();

    expect(knowledgeBookRoute(ref?.kbName, ref?.documentKey)).toBe(
      "/knowledge-bases?kb=Textbooks&book=books%2Fcontrol.pdf",
    );
  });
});
