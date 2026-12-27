import { vi } from "vitest";

export const mocks = {
  fetchDraft: vi.fn(),
  fetchVersion: vi.fn(),
  rerank: vi.fn(),
  confirm: vi.fn(),
  abandon: vi.fn(),
  saveOutline: vi.fn(),
  toggleCandidate: vi.fn(),
  removeSource: vi.fn(),
  restore: vi.fn(),
  listLibraryBooks: vi.fn(),
};

export function withCourseDraftMenuApi(actual: typeof import("@/lib/course-api")) {
  return {
    ...actual,
    fetchCourseDraft: mocks.fetchDraft,
    fetchCourseDraftVersion: mocks.fetchVersion,
    rerankCourseDraft: mocks.rerank,
    confirmCourse: mocks.confirm,
    abandonCourseDraft: mocks.abandon,
    saveCourseDraftOutline: mocks.saveOutline,
    setCourseDraftCandidate: mocks.toggleCandidate,
    removeCourseDraftSource: mocks.removeSource,
    restoreCourseDraftVersion: mocks.restore,
    listReadableLibraryBooks: mocks.listLibraryBooks,
  };
}
