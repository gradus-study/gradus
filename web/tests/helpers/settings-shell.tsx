// MIT-licensed project file (not derived from DeepTutor sources).
// Settings pages as the app shows them: inside the app shell and the real settings stores.

import { act, render, waitFor } from "@testing-library/react";
import type { ComponentProps, ReactElement } from "react";
import { expect } from "vitest";
import { SettingsProvider, UiSettingsProvider } from "@/features/settings/store";
import { AppShellTestProvider, type RecordedFetch } from "@/tests/helpers/boundary";

/**
 * Render ``ui`` under the real settings store, as the settings and admin
 * layouts do, and wait until it has loaded its settings and the system status
 * over the test's stubbed fetch (``calls``). The test file still replaces
 * ``next/navigation``, which the store reads its router from.
 */
export async function renderWithSettings(
  ui: ReactElement,
  calls: ReadonlyArray<Pick<RecordedFetch, "pathname">>,
  shell?: ComponentProps<typeof AppShellTestProvider>["value"],
) {
  const view = render(
    <AppShellTestProvider value={shell}>
      <SettingsProvider>
        <UiSettingsProvider>{ui}</UiSettingsProvider>
      </SettingsProvider>
    </AppShellTestProvider>,
  );
  await waitFor(() =>
    expect(calls.some((call) => call.pathname === "/api/system/status")).toBe(true),
  );
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  return view;
}
