// MIT-licensed project file (not derived from DeepTutor sources).
// The selects of document parsing show the new choice at once.

import { Profiler } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import DocumentParsingSettingsSection from "@/features/settings/sections/DocumentParsingSettingsSection";

initI18n("en");
import {
  deferred, jsonResponse, requestUrl, createSelectRecorder, resetSettingsTest,
  cleanupSettingsTest,
} from "@/tests/helpers/settings-select-stability";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/admin/llm",
}));

vi.mock("next/dynamic", () => ({
  default: () => () => <div data-testid="code-preview" />,
}));
beforeEach(resetSettingsTest);
afterEach(cleanupSettingsTest);
  it("keeps DocumentParsingSettingsSection image description model and parser dropdowns stable during delayed save", async () => {
    let docParsing: Record<string, unknown> = {
      engine: "text_only",
      image_description_model: null,
      engines: {
        text_only: {},
      },
      available_engines: [
        {
          id: "text_only",
          name: "Text-only",
          description: "",
          needs_local_models: false,
          available: true,
        },
      ],
      readiness: {},
    };
    const gates: Array<{
      gate: ReturnType<typeof deferred<void>>;
      fail?: boolean;
    }> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url === "/api/settings/llm-options") {
          return jsonResponse({
            active: null,
            options: [
              {
                profile_id: "vision",
                model_id: "img",
                profile_name: "Pictures",
                model_name: "Vision",
                model: "vision-1",
                provider: "openai",
                supports_vision: true,
                is_active_default: false,
              },
            ],
          });
        }
        if (url === "/api/settings/document-parsing") {
          if (init?.method === "PUT") {
            const entry = gates.shift();
            if (entry) {
              await entry.gate.promise;
              if (entry.fail) {
                return jsonResponse({ detail: "Parsing save rejected" }, 500);
              }
            }
            const body = JSON.parse(String(init.body)) as Record<
              string,
              unknown
            >;
            if ("image_description_model" in body) {
              docParsing = {
                ...docParsing,
                image_description_model: body.image_description_model,
              };
            }
            if (body.engines && typeof body.engines === "object") {
              const engines = {
                ...(docParsing.engines as Record<string, Record<string, unknown>>),
              };
              for (const [k, v] of Object.entries(
                body.engines as Record<string, Record<string, unknown>>,
              )) {
                engines[k] = { ...(engines[k] ?? {}), ...v };
              }
              docParsing = { ...docParsing, engines };
            }
          }
          return jsonResponse(docParsing);
        }
        return jsonResponse({});
      }),
    );

    let activeSelect: HTMLSelectElement | null = null;
    const recorder = createSelectRecorder(() => activeSelect);

    render(
      <Profiler id="doc-parsing" onRender={recorder.onRender}>
        <DocumentParsingSettingsSection />
      </Profiler>,
    );

    await screen.findByRole("option", { name: "Pictures / Vision" });

    const imgSelect = screen.getByLabelText(
      "Image description model",
    ) as HTMLSelectElement;
    activeSelect = imgSelect;
    expect(imgSelect.value).toBe("");

    const gate1 = deferred<void>();
    gates.push({ gate: gate1 });
    const startIdx1 = recorder.values.length;
    fireEvent.change(imgSelect, { target: { value: '["vision","img"]' } });

    expect(imgSelect.value).toBe('["vision","img"]');
    expect(imgSelect.disabled).toBe(false);
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill('["vision","img"]'),
    );

    await act(async () => {
      gate1.resolve();
      await Promise.resolve();
    });
    expect(imgSelect.value).toBe('["vision","img"]');
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill('["vision","img"]'),
    );

  });
