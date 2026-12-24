// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { OcrQueueClient } from "@/features/knowledge/api/ocrQueue";

const KB = "Textbooks / 2026";

function requestUrl(index = 0): URL {
  const fetchMock = vi.mocked(fetch);
  return new URL(String(fetchMock.mock.calls[index][0]), "http://localhost");
}

function requestInit(index = 0): RequestInit | undefined {
  const fetchMock = vi.mocked(fetch);
  return fetchMock.mock.calls[index][1] as RequestInit | undefined;
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockImplementation(() =>
        Promise.resolve(
          new Response(JSON.stringify({ files: [] }), { status: 200 }),
        ),
      ),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", "/");
});

describe("OcrQueueClient", () => {
  it("keeps the workspace scope outside the knowledge library", async () => {
    window.history.replaceState(null, "", "/learning?dt_workspace=");

    await OcrQueueClient.list(KB);

    const list = requestUrl(0);
    expect(list.pathname).toBe(
      "/api/knowledge-bases/Textbooks%20%2F%202026/ocr-queue",
    );
    expect(list.search).toBe("?dt_workspace=");
  });

  it("adds the resource-library scope on the knowledge library page", async () => {
    window.history.replaceState(
      null,
      "",
      "/knowledge-bases?dt_workspace=",
    );

    await OcrQueueClient.list(KB);

    const list = requestUrl(0);
    expect(list.pathname).toBe(
      "/api/knowledge-bases/Textbooks%20%2F%202026/ocr-queue",
    );
    expect(list.search).toBe("?dt_workspace=&resource_library=true");
  });

  it("deletes one file through the encoded path and keeps the query scope", async () => {
    window.history.replaceState(
      null,
      "",
      "/knowledge-bases?dt_workspace=",
    );

    await OcrQueueClient.remove(KB, "row failed/2");

    const request = requestUrl(0);
    expect(request.pathname).toBe(
      "/api/knowledge-bases/Textbooks%20%2F%202026/ocr-queue/row%20failed%2F2",
    );
    expect(request.search).toBe("?dt_workspace=&resource_library=true");
    expect(requestInit(0)?.method).toBe("DELETE");
  });
});
