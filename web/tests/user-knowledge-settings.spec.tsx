// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render as renderInPage, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import KnowledgeSettingsSection from "@/features/settings/sections/KnowledgeSettingsSection";
import { resetLibraryProbeCache } from "@/features/settings/sections/library-availability";
import {
  SettingsAccessProvider,
  useSettingsAccess,
} from "@/features/settings/navigation/SettingsAccessProvider";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

initI18n("en");

/** The server's answers about the library, by URL; the account is answered from ``account``. */
const api = { fetch: vi.fn<(url: string) => Promise<Response>>() };

/** Who is signed in, as the server's auth status reports it. */
const account = {
  isAdmin: false,
  userId: null as string | null,
};

/** Like the settings page, show a tab only once the account is known. */
function OnceAccountKnown({ children }: { children: ReactElement }) {
  return useSettingsAccess().resolved ? children : null;
}

/** The section as the settings page shows it, under the real access provider. */
const render = (ui: ReactElement) =>
  renderInPage(
    <SettingsAccessProvider>
      <OnceAccountKnown>{ui}</OnceAccountKnown>
    </SettingsAccessProvider>,
  );

const ok = () =>
  jsonResponse({
    features: [
      { feature: "knowledge_bases", bytes: 1073741824, files: 3, error: "" },
    ],
  });

const refused = (status: number) => async () => new Response("", { status });

const documentParsingOk = () =>
  jsonResponse({
    engine: "text_only",
    engines: { text_only: {} },
    available_engines: [
      {
        id: "text_only",
        name: "Text-only",
        description: "",
        needs_local_models: false,
        available: true,
      },
    ],
    readiness: { text_only: { ready: true, reason: "", message: "" } },
  });

beforeEach(() => {
  account.isAdmin = false;
  account.userId = null;
  invalidateAuthStatusCache();
  resetLibraryProbeCache();
  api.fetch.mockReset();
  stubFetch((request) => {
    if (request.pathname === "/api/auth/status") {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        is_admin: account.isAdmin,
        ...(account.userId ? { user_id: account.userId } : {}),
      });
    }
    return api.fetch(request.url);
  });
  api.fetch.mockImplementation(async (url: string) =>
    url.includes("/document-parsing") ? documentParsingOk() : ok(),
  );
});

describe("library storage row (student)", () => {
  it("shows the used size when discovery succeeds", async () => {
    render(<KnowledgeSettingsSection />);
    expect(await screen.findByText("Storage usage")).toBeTruthy();
    expect(await screen.findByText("Used 1.0 GB")).toBeTruthy();
    expect(screen.queryByText("Engine")).toBeNull();
    expect(screen.queryByText("Image description model")).toBeNull();
  });

  it("caches the probe per account and re-probes when the account changes", async () => {
    const discoverCalls = () =>
      api.fetch.mock.calls.filter((call) =>
        String(call[0]).includes("/data/discover"),
      ).length;

    account.userId = "account-a";
    const first = render(<KnowledgeSettingsSection />);
    expect(await screen.findByText("Used 1.0 GB")).toBeTruthy();
    expect(discoverCalls()).toBe(1);
    first.unmount();

    // Same account, fresh mount: the cached probe answers without a request.
    const second = render(<KnowledgeSettingsSection />);
    expect(await screen.findByText("Used 1.0 GB")).toBeTruthy();
    expect(discoverCalls()).toBe(1);
    second.unmount();

    // A different account must never inherit the previous account's probe.
    account.userId = "account-b";
    invalidateAuthStatusCache();
    api.fetch.mockImplementation(async (url: string) =>
      url.includes("/document-parsing")
        ? documentParsingOk()
        : jsonResponse({
            features: [
              { feature: "knowledge_bases", bytes: 2147483648, files: 5 },
            ],
          }),
    );
    render(<KnowledgeSettingsSection />);
    expect(await screen.findByText("Used 2.0 GB")).toBeTruthy();
    expect(discoverCalls()).toBe(2);
  });

  it("omits the row and shows the empty state on 403 (managed accounts)", async () => {
    api.fetch.mockImplementation(refused(403));
    render(<KnowledgeSettingsSection />);
    expect(
      await screen.findByText("No library settings available."),
    ).toBeTruthy();
    expect(screen.queryByText("Storage usage")).toBeNull();
    expect(screen.queryByText("Unable to load storage usage.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("offers Retry on a 5xx and recovers when the retry succeeds", async () => {
    api.fetch
      .mockImplementationOnce(refused(503))
      .mockImplementation(async (url: string) =>
        url.includes("/document-parsing") ? documentParsingOk() : ok(),
      );
    render(<KnowledgeSettingsSection />);
    expect(
      await screen.findByText("Unable to load storage usage."),
    ).toBeTruthy();
    expect(screen.queryByText("No library settings available.")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Used 1.0 GB")).toBeTruthy();
  });

  it("offers Retry on a network failure and recovers when the retry succeeds", async () => {
    api.fetch
      .mockImplementationOnce(async () => {
        throw new Error("network down");
      })
      .mockImplementation(async (url: string) =>
        url.includes("/document-parsing") ? documentParsingOk() : ok(),
      );
    render(<KnowledgeSettingsSection />);
    expect(
      await screen.findByText("Unable to load storage usage."),
    ).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Used 1.0 GB")).toBeTruthy();
  });
});

// Model and engine configuration lives under the admin Models & services
// group now; the Library tab is the same page for every role.
describe("the Library tab is identical for admins", () => {
  beforeEach(() => {
    account.isAdmin = true;
  });

  it("shows the storage row and no image-model or engine rows", async () => {
    render(<KnowledgeSettingsSection />);
    expect(await screen.findByText("Used 1.0 GB")).toBeTruthy();
    expect(screen.getByText("Storage usage")).toBeTruthy();
    expect(screen.queryByText("Engine")).toBeNull();
    expect(screen.queryByText("Document Parsing")).toBeNull();
    expect(screen.queryByText("Image description model")).toBeNull();
    // The engine settings are never fetched from the Library tab anymore.
    expect(
      api.fetch.mock.calls.some((call) =>
        String(call[0]).includes("/document-parsing"),
      ),
    ).toBe(false);
  });

  it("hides behind the same empty state when discovery is closed", async () => {
    api.fetch.mockImplementation(refused(403));
    render(<KnowledgeSettingsSection />);
    expect(
      await screen.findByText("No library settings available."),
    ).toBeTruthy();
    expect(screen.queryByText("Storage usage")).toBeNull();
    expect(screen.queryByText("Engine")).toBeNull();
  });
});
