import { vi } from "vitest";

export const api = {
  fetchDraft: vi.fn(),
  setCandidate: vi.fn(),
  addSource: vi.fn(),
  saveOutline: vi.fn(),
  removeSource: vi.fn(),
  fetchVersion: vi.fn(),
  announce: vi.fn(),
  listReadableLibraryBooks: vi.fn(),
};

export function withCourseDraftTextbooksApi(actual: typeof import("@/lib/course-api")) {
  return {
    ...actual,
    fetchCourseDraft: api.fetchDraft,
    setCourseDraftCandidate: api.setCandidate,
    addCourseDraftSource: api.addSource,
    saveCourseDraftOutline: api.saveOutline,
    removeCourseDraftSource: api.removeSource,
    fetchCourseDraftVersion: api.fetchVersion,
    announceCourseDraftChanged: api.announce,
    listReadableLibraryBooks: api.listReadableLibraryBooks,
  };
}
