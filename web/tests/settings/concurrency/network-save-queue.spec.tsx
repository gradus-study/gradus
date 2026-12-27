// MIT-licensed project file (not derived from DeepTutor sources).
// Network settings changed quickly are saved in order.

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import NetworkSettingsPage from "@/features/settings/sections/NetworkSettingsSection";

initI18n("en");
import {
  deferred, jsonResponse, requestUrl, resetConcurrencyTest, cleanupConcurrencyTest,
} from "@/tests/helpers/settings-concurrency";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/settings/general",
}));
beforeEach(resetConcurrencyTest);
afterEach(cleanupConcurrencyTest);
  it("serializes rapid edits on NetworkSettingsSection so both port and base URL updates survive", async () => {
    let network = {
      backend_port: 8001,
      frontend_port: 3782,
      public_api_base: "",
      cors_origins: [] as string[],
    };
    const firstPut = deferred<void>();
    let putCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url === "/api/settings/network") {
          if (init?.method === "PUT") {
            putCount += 1;
            if (putCount === 1) await firstPut.promise;
            network = JSON.parse(String(init.body));
          }
          return jsonResponse({
            settings: network,
            effective: {
              backend_url: `http://localhost:${network.backend_port}`,
              frontend_url: `http://localhost:${network.frontend_port}`,
              browser_api_base: network.public_api_base || "http://localhost:8001",
              api_base_source: "default",
              cors_mode: "permissive",
              cors_origins: network.cors_origins,
              allow_remote_http_origins: false,
            },
            auth: {
              enabled: false,
              cookie_secure: false,
              cookie_samesite: "lax",
              cross_site_cookie_ready: false,
            },
            restart_required: false,
          });
        }
        return jsonResponse({});
      }),
    );

    render(<NetworkSettingsPage />);
    const backendPortInput = await screen.findByLabelText("Backend port");
    const publicBaseInput = screen.getByLabelText("Public API base");

    fireEvent.change(backendPortInput, { target: { value: "9001" } });
    fireEvent.keyDown(backendPortInput, { key: "Enter" });
    fireEvent.change(publicBaseInput, {
      target: { value: "https://api.gradus.test" },
    });
    fireEvent.keyDown(publicBaseInput, { key: "Enter" });

    await waitFor(() => expect(putCount).toBe(1));
    await act(async () => {
      firstPut.resolve();
    });
    await waitFor(() => expect(putCount).toBe(2));

    expect(network.backend_port).toBe(9001);
    expect(network.public_api_base).toBe("https://api.gradus.test");
  });
