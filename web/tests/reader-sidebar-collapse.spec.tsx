// MIT-licensed project file (not derived from DeepTutor sources).
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, vi } from "vitest";

import {
  AppShellProvider,
  useAppShell,
} from "@/context/AppShellContext";
import { SIDEBAR_COLLAPSED_STORAGE_KEY } from "@/context/app-shell-storage";
import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { initI18n } from "@/i18n/init";
import { SynthReaderDataSource } from "@/lib/reader";
import { readerTest as it, settleReaderPages } from "./helpers/reader";

vi.mock("@/lib/auth", () => ({
  fetchAuthStatus: vi.fn(async () => null),
}));
vi.mock("@/core/http/client", () => ({
  apiFetch: vi.fn(async () => ({ ok: false, json: async () => ({}) })),
  apiUrl: (path: string) => path,
}));

initI18n("en");

const BOOK = "synth-lighthouse-notes";

function SidebarProbe() {
  const { sidebarCollapsed, setSidebarCollapsed } = useAppShell();
  return (
    <div>
      <output data-testid="sidebar-state">
        {sidebarCollapsed ? "collapsed" : "expanded"}
      </output>
      <button
        type="button"
        onClick={() => setSidebarCollapsed(!sidebarCollapsed)}
      >
        Toggle sidebar
      </button>
    </div>
  );
}

function reader(compact = false) {
  return (
    <ReaderScreen
      bookId={BOOK}
      dataSource={new SynthReaderDataSource()}
      initialPageId="synth-p-1"
      compact={compact}
      userId="sidebar-reader"
    />
  );
}

function sidebarState(): string {
  return screen.getByTestId("sidebar-state").textContent ?? "";
}

describe("the full-page reader and the app sidebar", () => {
  afterEach(async () => {
    await settleReaderPages();
    cleanup();
  });

  it("collapses the rail while reading and restores an expanded preference", async () => {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, "0");
    const view = render(
      <AppShellProvider>
        <SidebarProbe />
        {reader()}
      </AppShellProvider>,
    );

    await screen.findByRole("heading", { name: "涨潮之前" });
    await waitFor(() => expect(sidebarState()).toBe("collapsed"));
    // The saved preference is the learner's, not the reader's.
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)).toBe("0");

    view.rerender(
      <AppShellProvider>
        <SidebarProbe />
        <p>Library</p>
      </AppShellProvider>,
    );
    await waitFor(() => expect(sidebarState()).toBe("expanded"));
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)).toBe("0");
  });

  it("keeps a collapsed preference collapsed before and after reading", async () => {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, "1");
    const view = render(
      <AppShellProvider>
        <SidebarProbe />
        {reader()}
      </AppShellProvider>,
    );

    await screen.findByRole("heading", { name: "涨潮之前" });
    await waitFor(() => expect(sidebarState()).toBe("collapsed"));
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)).toBe("1");

    view.rerender(
      <AppShellProvider>
        <SidebarProbe />
        <p>Library</p>
      </AppShellProvider>,
    );
    await waitFor(() => expect(sidebarState()).toBe("collapsed"));
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)).toBe("1");
  });

  it("lets the learner expand the rail manually while reading", async () => {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, "0");
    render(
      <AppShellProvider>
        <SidebarProbe />
        {reader()}
      </AppShellProvider>,
    );

    await screen.findByRole("heading", { name: "涨潮之前" });
    await waitFor(() => expect(sidebarState()).toBe("collapsed"));
    fireEvent.click(screen.getByRole("button", { name: "Toggle sidebar" }));
    await waitFor(() => expect(sidebarState()).toBe("expanded"));
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)).toBe("0");
  });

  it("leaves the sidebar alone in the side panel beside chat", async () => {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, "0");
    render(
      <AppShellProvider>
        <SidebarProbe />
        {reader(true)}
      </AppShellProvider>,
    );

    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(sidebarState()).toBe("expanded");
    expect(window.localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY)).toBe("0");
  });
});
