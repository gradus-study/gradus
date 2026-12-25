// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, expect, it, vi } from "vitest";

import { isKnowledgeBaseGone } from "@/features/knowledge/api/catalog";

const fetchMock = vi.fn<typeof fetch>();
vi.stubGlobal("fetch", fetchMock);
afterEach(() => void fetchMock.mockReset());

it.each([
  [200, false],
  [403, true],
  [404, true],
  [500, false],
  [503, false],
])("takes only a clear no for one (%s)", async (status, gone) => {
  fetchMock.mockResolvedValue(new Response("{}", { status }));
  expect(await isKnowledgeBaseGone("account:u-2:kb:Notes")).toBe(gone);
  expect(String(fetchMock.mock.calls[0][0])).toContain(
    "/api/knowledge-bases/account%3Au-2%3Akb%3ANotes",
  );
});

it("does not take a lost connection for a no", async () => {
  fetchMock.mockRejectedValue(new TypeError("offline"));
  expect(await isKnowledgeBaseGone("account:u-2:kb:Notes")).toBe(false);
});
