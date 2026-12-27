// MIT-licensed project file (not derived from DeepTutor sources).
// Settings pages as the app shows them: inside the app shell and the real settings stores.

import { act, render, waitFor } from "@testing-library/react";
import { useLayoutEffect, type ComponentProps, type ReactElement } from "react";
import { expect } from "vitest";
import {
  SettingsProvider,
  UiSettingsProvider,
  useSettings,
  type SettingsContextValue,
} from "@/features/settings/store";
import { AppShellTestProvider, type RecordedFetch } from "@/tests/helpers/boundary";

type LoadState = Pick<SettingsContextValue, "settingsLoading" | "settingsError">;

function LoadProbe({ onState }: { onState: (state: LoadState) => void }) {
  const { settingsLoading, settingsError } = useSettings();
  useLayoutEffect(() => {
    onState({ settingsLoading, settingsError });
  });
  return null;
}

/**
 * Render ``ui`` under the real settings store, as the settings and admin
 * layouts do, and wait until its settings have loaded without an error and
 * the system status was asked for over the test's stubbed fetch (``calls``).
 * A failed settings load fails here, not later in a confusing assertion. The test file still replaces
 * ``next/navigation``, which the store reads its router from.
 */
export async function renderWithSettings(
  ui: ReactElement,
  calls: ReadonlyArray<Pick<RecordedFetch, "pathname">>,
  shell?: ComponentProps<typeof AppShellTestProvider>["value"],
) {
  let loaded: LoadState | null = null;
  const view = render(
    <AppShellTestProvider value={shell}>
      <SettingsProvider>
        <LoadProbe onState={(state) => (loaded = state)} />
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
  expect(loaded).toEqual({ settingsLoading: false, settingsError: null });
  return view;
}
