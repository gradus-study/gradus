// MIT-licensed project file (not derived from DeepTutor sources).
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import KbSettingsSection from "@/components/knowledge/KbSettingsSection";
import {
  getKbStudentVisibility,
  setKbStudentVisibility,
} from "@/features/knowledge/api/client";
import type { KnowledgeBase } from "@/lib/knowledge-helpers";
import { authSettled, signedIn, stubFetchWithAuth } from "./helpers/auth-status";

const fixtures = vi.hoisted(() => ({
  auth: { isAdmin: true },
  getVisibility: vi.fn(),
  setVisibility: vi.fn(),
  t: (key: string) => key,
}));

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: fixtures.t }) }));
vi.mock("@/features/knowledge/api/client", () => ({
  getKbStudentVisibility: fixtures.getVisibility,
  setKbStudentVisibility: fixtures.setVisibility,
  getKnowledgeBaseVectorStatus: vi.fn().mockResolvedValue({
    vector_state: "ready",
    reason_code: "none",
    document_count: 0,
    vector_documents_complete: 0,
    vector_documents_backfilling: 0,
    vector_documents_disabled: 0,
    clipped_ratio: null,
    last_updated_at: null,
    operation_id: null,
  }),
  triggerKnowledgeBaseVectorRebuild: vi.fn(),
}));
const sharedKb = {
  name: "shared-x",
  source: "admin",
  read_only: false,
  metadata: {},
} as unknown as KnowledgeBase;

function renderSection(kb: KnowledgeBase = sharedKb) {
  return render(
    <KbSettingsSection
      kb={kb}
      onSetDefault={vi.fn().mockResolvedValue(undefined)}
      onDelete={vi.fn().mockResolvedValue(undefined)}
    />,
  );
}

beforeEach(() => {
  fixtures.auth.isAdmin = true;
  stubFetchWithAuth(() =>
    signedIn({ user_id: "admin", role: fixtures.auth.isAdmin ? "admin" : "user" }),
  );
  fixtures.getVisibility.mockReset().mockResolvedValue(true);
  fixtures.setVisibility.mockReset().mockImplementation(async (_name, value) => value);
});

afterEach(() => vi.unstubAllGlobals());

it("shows the switch on a shared library for an admin and saves immediately", async () => {
  renderSection();
  const toggle = await screen.findByRole("switch", { name: "Visible to students" });
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));
  expect(fixtures.getVisibility).toHaveBeenCalledWith("shared-x");

  fireEvent.click(toggle);
  await waitFor(() =>
    expect(fixtures.setVisibility).toHaveBeenCalledWith("shared-x", false),
  );
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "false"));
});

it("loads a stored off state and turns it back on", async () => {
  fixtures.getVisibility.mockResolvedValue(false);
  renderSection();
  const toggle = await screen.findByRole("switch", { name: "Visible to students" });
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "false"));

  fireEvent.click(toggle);
  await waitFor(() =>
    expect(fixtures.setVisibility).toHaveBeenCalledWith("shared-x", true),
  );
  await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));
});

it("hides the switch from non-admin accounts", async () => {
  fixtures.auth.isAdmin = false;
  renderSection();
  await screen.findByText("Danger zone");
  await authSettled();
  expect(screen.queryByRole("switch", { name: "Visible to students" })).toBeNull();
  expect(fixtures.getVisibility).not.toHaveBeenCalled();
});

it("hides the switch on a student's own library", async () => {
  renderSection({ ...sharedKb, source: "user" } as KnowledgeBase);
  await screen.findByText("Danger zone");
  await authSettled();
  expect(screen.queryByRole("switch", { name: "Visible to students" })).toBeNull();
});

it("hides the switch on connected/pointer libraries", async () => {
  // These kinds are never default-shared (DefaultSharedLibraries excludes them),
  // so the flag would have no effect and the switch must not appear.
  for (const type of ["linked"]) {
    const { unmount } = renderSection({
      ...sharedKb,
      metadata: { type },
    } as KnowledgeBase);
    await screen.findByText("Danger zone");
    await authSettled();
    expect(screen.queryByRole("switch", { name: "Visible to students" })).toBeNull();
    unmount();
  }
  expect(fixtures.getVisibility).not.toHaveBeenCalled();
});

it("hides student sharing and vector status for unknown typed libraries", async () => {
  renderSection({
    ...sharedKb,
    metadata: { type: "future_external" },
  } as KnowledgeBase);
  await screen.findByText("Danger zone");
  await authSettled();

  expect(screen.queryByRole("switch", { name: "Visible to students" })).toBeNull();
  expect(screen.queryByText("Vector index")).toBeNull();
  expect(fixtures.getVisibility).not.toHaveBeenCalled();
});
