// Modified by the Gradus project, 2026.
// Unsent submissions survive reloads and storage failures without being mistaken for saved messages.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { recoverySessionApiMock, recoveryTurnClientMock, recoveryUploadsMock } from "./helpers/failed-submission-recovery-mocks";

import { ChatStateAdapterProvider } from "@/features/chat/ChatStateAdapter";
import { clearFailedSubmission, moveFailedSubmissions, readFailedSubmission, readFailedSubmissions, storeFailedSubmission } from "@/core/turn/failed-submissions";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { cleanupRecovery, GIVE_UP_MS, Harness, readMessages, setupRecovery } from "./helpers/failed-submission-recovery";
const NOW = Date.UTC(2026, 11, 27, 3, 4, 5);
vi.mock("@/core/turn/UnifiedTurnClient", () => recoveryTurnClientMock());
vi.mock("@/core/turn/file-uploads", () => recoveryUploadsMock());
vi.mock("@/lib/session-api", () => recoverySessionApiMock());
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
  setupRecovery();
});
afterEach(cleanupRecovery);
afterEach(() => vi.useRealTimers());

it("falls back to localStorage text when sessionStorage is unavailable", () => {
  const localSetItem = localStorage.setItem.bind(localStorage);
  vi.spyOn(localStorage, "setItem").mockImplementation((key, value) => {
    if (value.length > 500) throw new DOMException("Quota", "QuotaExceededError");
    localSetItem(key, value);
  });
  vi.spyOn(sessionStorage, "setItem").mockImplementation(() => {
    throw new DOMException("Unavailable", "SecurityError");
  });
  storeFailedSubmission("s1", {
    content: "Keep this text", capability: "chat",
    requestSnapshot: {
      content: "Keep this text", language: "en",
      attachments: [{ filename: "huge.png", base64: "A".repeat(10_000) }],
    },
  });
  const record = readFailedSubmission("s1");
  expect(record?.content).toBe("Keep this text");
  expect(record?.retryRequiresReview).toBe(true);
  expect(localStorage.getItem(
    "deeptutor.failedSubmissions.owner.single-user.record.s1:" + record?.submissionId,
  )).toContain("Keep this text");
});

it("preserves unowned legacy fallback data without exposing it to the current account", () => {
  const old = {
    submissionId: "old-map", content: "Stale map text", capability: "chat",
    requestSnapshot: { content: "Stale map text" }, savedAt: NOW,
  };
  localStorage.setItem("deeptutor.failedSubmissions", JSON.stringify({ s1: [old] }));
  sessionStorage.setItem("deeptutor.failedSubmissions.fallback.s1", "[]");
  expect(readFailedSubmissions("s1")).toEqual([]);
  sessionStorage.setItem("deeptutor.failedSubmissions.fallback.s1", JSON.stringify([{
    ...old, submissionId: "fallback", content: "Fallback text",
  }]));
  expect(readFailedSubmissions("s1")).toEqual([]);
  expect(localStorage.getItem("deeptutor.failedSubmissions")).toContain("Stale map text");
  expect(sessionStorage.getItem("deeptutor.failedSubmissions.fallback.s1")).toContain("Fallback text");
});

it("saves to localStorage when the sessionStorage getter itself throws", () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
  vi.spyOn(window, "sessionStorage", "get").mockImplementation(() => {
    throw new DOMException("Unavailable", "SecurityError");
  });
  expect(storeFailedSubmission("s1", {
    content: "Local survives", requestSnapshot: { content: "Local survives" },
  })).not.toBeNull();
  expect(readFailedSubmission("s1")?.content).toBe("Local survives");
});

it("prunes expired records across sessions before falling back on quota", () => {
  const staleKey = "deeptutor.failedSubmissions.owner.single-user.record.old:stale";
  localStorage.setItem(staleKey, JSON.stringify({
    submissionId: "stale", content: "Old attachment", capability: "chat",
    requestSnapshot: { content: "Old attachment", attachment: "A".repeat(10_000) },
    savedAt: NOW - 8 * 24 * 60 * 60 * 1000,
  }));
  const localSetItem = localStorage.setItem.bind(localStorage);
  vi.spyOn(localStorage, "setItem").mockImplementation((key, value) => {
    if (key.startsWith("deeptutor.failedSubmissions.owner.single-user.record.") &&
        localStorage.getItem(staleKey)) {
      throw new DOMException("Quota", "QuotaExceededError");
    }
    localSetItem(key, value);
  });
  expect(storeFailedSubmission("s1", {
    content: "New text", requestSnapshot: { content: "New text" },
  })).not.toBeNull();
  expect(localStorage.getItem(staleKey)).toBeNull();
  expect(readFailedSubmission("s1")?.content).toBe("New text");
});

it("prefers a newer full local snapshot when stale session removal fails", () => {
  vi.useFakeTimers();
  try {
    vi.setSystemTime(new Date("2026-09-27T04:00:00Z"));
    const localSetItem = localStorage.setItem.bind(localStorage);
    let fullFits = false;
    vi.spyOn(localStorage, "setItem").mockImplementation((key, value) => {
      if (!fullFits && value.length > 500) {
        throw new DOMException("Quota", "QuotaExceededError");
      }
      localSetItem(key, value);
    });
    storeFailedSubmission("s1", {
      submissionId: "same-id", content: "Old text", capability: "chat",
      requestSnapshot: { content: "Old text", attachment: "A".repeat(10_000) },
    });
    fullFits = true;
    vi.spyOn(sessionStorage, "removeItem").mockImplementation(() => {
      throw new DOMException("Unavailable", "SecurityError");
    });
    storeFailedSubmission("s1", {
      submissionId: "same-id", content: "New text", capability: "chat",
      requestSnapshot: { content: "New text", attachment: "B".repeat(10_000) },
    });
    expect(readFailedSubmission("s1")?.content).toBe("New text");
    expect(readFailedSubmission("s1")?.requestSnapshot).toMatchObject({
      attachment: "B".repeat(10_000),
    });
  } finally {
    vi.useRealTimers();
  }
});

it("binds a failed draft to its server session when no destination copy fits", () => {
  storeFailedSubmission("draft:general", {
    submissionId: "draft-a", content: "Full draft", capability: "chat",
    requestSnapshot: { content: "Full draft", attachment: "A".repeat(10_000) },
  });
  const sourceKey = "deeptutor.failedSubmissions.owner.single-user.record.draft%3Ageneral:draft-a";
  const localSetItem = localStorage.setItem.bind(localStorage);
  vi.spyOn(localStorage, "setItem").mockImplementation((key, value) => {
    if (key.startsWith("deeptutor.failedSubmissions.owner.single-user.record.s2:")) {
      throw new DOMException("Quota", "QuotaExceededError");
    }
    localSetItem(key, value);
  });
  const sessionSetItem = sessionStorage.setItem.bind(sessionStorage);
  vi.spyOn(sessionStorage, "setItem").mockImplementation((key, value) => {
    if (key.startsWith("deeptutor.failedSubmissions.owner.single-user.record.s2:")) {
      throw new DOMException("Quota", "QuotaExceededError");
    }
    sessionSetItem(key, value);
  });
  expect(moveFailedSubmissions("draft:general", "s2", ["draft-a"])).toEqual(["draft-a"]);
  expect(localStorage.getItem(sourceKey)).toContain("Full draft");
  expect(readFailedSubmissions("s2").map((record) => record.content)).toEqual(["Full draft"]);
  expect(readFailedSubmissions("draft:general")).toEqual([]);
  sessionStorage.clear(); // Closing the tab removes the binding, not the durable source.
  expect(readFailedSubmissions("draft:general").map((record) => record.content)).toEqual([
    "Full draft",
  ]);
});

it("keeps the durable draft source when its destination only fits in sessionStorage", () => {
  storeFailedSubmission("draft:general", {
    submissionId: "draft-a", content: "Full draft", capability: "chat",
    requestSnapshot: { content: "Full draft", attachment: "A".repeat(10_000) },
  });
  const localSetItem = localStorage.setItem.bind(localStorage);
  vi.spyOn(localStorage, "setItem").mockImplementation((key, value) => {
    if (key.startsWith("deeptutor.failedSubmissions.owner.single-user.record.s2:")) {
      throw new DOMException("Quota", "QuotaExceededError");
    }
    localSetItem(key, value);
  });
  expect(moveFailedSubmissions("draft:general", "s2", ["draft-a"])).toEqual(["draft-a"]);
  expect(readFailedSubmission("s2")?.requestSnapshot).toMatchObject({
    attachment: expect.any(String),
  });
  sessionStorage.clear();
  expect(readFailedSubmission("draft:general")?.content).toBe("Full draft");
});

it("clears the bound draft source once the server accepts its submission", () => {
  storeFailedSubmission("draft:general", {
    submissionId: "draft-a", content: "Full draft", capability: "chat",
    requestSnapshot: { content: "Full draft" },
  });
  const localSetItem = localStorage.setItem.bind(localStorage);
  vi.spyOn(localStorage, "setItem").mockImplementation((key, value) => {
    if (key.startsWith("deeptutor.failedSubmissions.owner.single-user.record.s2:")) {
      throw new DOMException("Quota", "QuotaExceededError");
    }
    localSetItem(key, value);
  });
  moveFailedSubmissions("draft:general", "s2", ["draft-a"]);
  clearFailedSubmission("s2", "draft-a");
  expect(readFailedSubmissions("s2")).toEqual([]);
  expect(readFailedSubmissions("draft:general")).toEqual([]);
  expect(localStorage.getItem(
    "deeptutor.failedSubmissions.owner.single-user.record.draft%3Ageneral:draft-a",
  )).toBeNull();
});

it("warns when browser storage cannot save even the unsent text", async () => {
  vi.useFakeTimers();
  try {
    vi.spyOn(localStorage, "setItem").mockImplementation(() => {
      throw new DOMException("Quota", "QuotaExceededError");
    });
    vi.spyOn(sessionStorage, "setItem").mockImplementation(() => {
      throw new DOMException("Unavailable", "SecurityError");
    });
    render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>);
    fireEvent.click(screen.getByText("Send"));
    await act(async () => { await vi.advanceTimersByTimeAsync(GIVE_UP_MS); });
    expect(screen.getByTestId("submissionNotSaved").textContent).toBe("true");
    expect(screen.getByTestId("submissionFailed").textContent).toBe("true");
    expect(readMessages().at(-1)?.content).toBe("Hello offline");
    expect(readFailedSubmissions("draft:general")).toEqual([]);
  } finally {
    vi.useRealTimers();
  }
});

it("unions one tab's session fallback with another tab's local record", () => {
  const localSetItem = localStorage.setItem.bind(localStorage);
  vi.spyOn(localStorage, "setItem").mockImplementation((key, value) => {
    if (value.length > 500) throw new DOMException("Quota", "QuotaExceededError");
    localSetItem(key, value);
  });
  storeFailedSubmission("s1", {
    submissionId: "large-tab-a", content: "Tab A attachment", capability: "chat",
    requestSnapshot: {
      content: "Tab A attachment", language: "en",
      attachments: [{ filename: "large.png", base64: "A".repeat(10_000) }],
    },
  });
  expect(sessionStorage.getItem(
    "deeptutor.failedSubmissions.owner.single-user.record.s1:large-tab-a",
  )).toContain("Tab A attachment");
  storeFailedSubmission("s1", {
    submissionId: "small-tab-b", content: "Tab B text", capability: "chat",
    requestSnapshot: { content: "Tab B text", language: "en" },
  });
  expect(readFailedSubmissions("s1").map((record) => record.content).sort()).toEqual([
    "Tab A attachment", "Tab B text",
  ]);
  clearFailedSubmission("s1", "large-tab-a");
  expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual([
    "Tab B text",
  ]);
});

it("preserves an interleaved write from another tab while storing and clearing", () => {
  const localSetItem = localStorage.setItem.bind(localStorage);
  let interleaved = false;
  vi.spyOn(localStorage, "setItem").mockImplementation((key, value) => {
    if (!interleaved && key === "deeptutor.failedSubmissions.owner.single-user.record.s1:tab-a") {
      interleaved = true;
      // Tab B writes after A has prepared its value but before A commits.
      localSetItem("deeptutor.failedSubmissions.owner.single-user.record.s2:tab-b", JSON.stringify({
        submissionId: "tab-b", content: "Tab B pending", capability: "chat",
        requestSnapshot: { content: "Tab B pending", language: "en" },
          savedAt: NOW,
      }));
    }
    localSetItem(key, value);
  });
  storeFailedSubmission("s1", {
    submissionId: "tab-a", content: "Tab A pending", capability: "chat",
    requestSnapshot: { content: "Tab A pending", language: "en" },
  });
  expect(interleaved).toBe(true);
  expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual(["Tab A pending"]);
  expect(readFailedSubmissions("s2").map((record) => record.content)).toEqual(["Tab B pending"]);
  const localRemoveItem = localStorage.removeItem.bind(localStorage);
  let interleavedClear = false;
  vi.spyOn(localStorage, "removeItem").mockImplementation((key) => {
    if (!interleavedClear && key === "deeptutor.failedSubmissions.owner.single-user.record.s1:tab-a") {
      interleavedClear = true;
      localSetItem("deeptutor.failedSubmissions.owner.single-user.record.s2:tab-c", JSON.stringify({
        submissionId: "tab-c", content: "Tab C pending", capability: "chat",
        requestSnapshot: { content: "Tab C pending", language: "en" },
          savedAt: NOW,
      }));
    }
    localRemoveItem(key);
  });
  clearFailedSubmission("s1", "tab-a");
  expect(interleavedClear).toBe(true);
  expect(readFailedSubmissions("s2").map((record) => record.content)).toEqual([
    "Tab B pending", "Tab C pending",
  ]);
});

it("keeps a stale tab's retry after another tab cleared the same submission ID", () => {
  vi.useFakeTimers();
  try {
    vi.setSystemTime(new Date("2026-09-27T04:00:00Z"));
    storeFailedSubmission("s1", {
      submissionId: "shared-id", content: "First try", capability: "chat",
      requestSnapshot: { content: "First try" },
    });
    // Tab B receives the server acknowledgment while tab A still has its
    // optimistic failed row and retries that same causal ID offline.
    clearFailedSubmission("s1", "shared-id");
    storeFailedSubmission("s1", {
      submissionId: "shared-id", content: "First try", capability: "chat",
      requestSnapshot: { content: "First try" },
    });
    expect(readFailedSubmissions("s1").map((record) => record.content)).toEqual([
      "First try",
    ]);
    clearFailedSubmission("s1", "shared-id");
    expect(readFailedSubmissions("s1")).toEqual([]);
  } finally {
    vi.useRealTimers();
  }
});
