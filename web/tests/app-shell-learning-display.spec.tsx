// Modified by the Gradus project, 2026.
import React from "react";
import { act, render, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AppShellProvider } from "@/context/AppShellContext";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import { publishLearningDisplay } from "@/lib/learning-display";
const mocks = vi.hoisted(() => ({ fetch: vi.fn() }));
vi.mock("@/core/http/client", () => ({
  apiUrl: (s: string) => s,
  apiFetch: (...args: unknown[]) => mocks.fetch(...args),
}));
vi.mock("@/lib/auth", () => ({ fetchAuthStatus: vi.fn() }));
const principal = (id: string) =>
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: id });
const scale = () =>
  document.documentElement.style.getPropertyValue("--learning-font-scale");
// The app shell re-reads /api/settings/ui whenever the principal changes.
// Let that async pass settle inside act; otherwise its `languageReady`
// update lands after the test's act scope and trips the act warning guard.
const settleLanguageBootstrap = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
beforeEach(() => {
  updateRecoveryPrincipal(null);
  localStorage.clear();
  mocks.fetch.mockReset();
});
it("loads server preferences and resets across accounts without browser caching", async () => {
  let owner = "alice";
  mocks.fetch.mockImplementation(async (url: string) => ({
    ok: true,
    json: async () =>
      url === "/api/settings/display"
        ? {
            content_font_scale: owner === "alice" ? 150 : 90,
            content_line_spacing: "relaxed",
          }
        : { language: "en" },
  }));
  principal(owner);
  render(
    <AppShellProvider>
      <div />
    </AppShellProvider>,
  );
  await waitFor(() => expect(scale()).toBe("1.5"));
  owner = "bob";
  act(() => principal(owner));
  await waitFor(() => expect(scale()).toBe("0.9"));
  act(() => updateRecoveryPrincipal(null));
  await settleLanguageBootstrap();
  expect(scale()).toBe("1");
  expect(
    Object.keys(localStorage).some((key) =>
      /learning|content_font|content_line/.test(key),
    ),
  ).toBe(false);
});
it("ignores stale account responses and stale Apply publications", async () => {
  let finish!: (data: unknown) => void;
  mocks.fetch.mockImplementation(async (url: string) => ({
    ok: true,
    json: () =>
      url === "/api/settings/display"
        ? new Promise((resolve) => {
            finish = resolve;
          })
        : Promise.resolve({ language: "en" }),
  }));
  principal("alice");
  render(
    <AppShellProvider>
      <div />
    </AppShellProvider>,
  );
  await waitFor(() => expect(finish).toBeDefined());
  act(() => updateRecoveryPrincipal(null));
  await settleLanguageBootstrap();
  await act(async () => {
    finish({ content_font_scale: 150, content_line_spacing: "relaxed" });
  });
  expect(scale()).toBe("1");
  act(() =>
    publishLearningDisplay(
      { content_font_scale: 150, content_line_spacing: "relaxed" },
      "user:alice",
    ),
  );
  expect(scale()).toBe("1");
});
