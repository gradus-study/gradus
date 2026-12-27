// MIT-licensed project file (not derived from DeepTutor sources).
import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import AttachmentsSettingsSection from "@/features/settings/sections/AttachmentsSettingsSection";
import { initI18n } from "@/i18n/init";
import { apiFetch } from "@/core/http/client";

vi.mock("@/core/http/client", async (original) => ({
  ...(await original<typeof import("@/core/http/client")>()),
  apiFetch: vi.fn(),
}));

initI18n("en");

it("no longer speaks of a restart for larger files", async () => {
  vi.mocked(apiFetch).mockImplementation(async () =>
    Response.json({
      settings: { max_file_mb: 80, max_total_mb: 100, max_chars_per_doc: 1, max_chars_total: 1 },
      effective: { max_file_bytes: 1, max_total_bytes: 1, max_chars_per_doc: 1, max_chars_total: 1 },
      bounds: { max_file_mb: [1, 200], max_total_mb: [1, 500], chars: [1, 2] },
    }),
  );
  render(<AttachmentsSettingsSection />);
  expect(await screen.findByText("Max file size (MB)")).toBeVisible();
  expect(screen.getByText("New limits take effect immediately.")).toBeVisible();
  expect(document.body).not.toHaveTextContent(/restart|WebSocket/i);
});
