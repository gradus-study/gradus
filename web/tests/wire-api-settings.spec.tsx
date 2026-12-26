// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { ProviderAdvancedFields } from "@/features/settings/admin/ProviderAdvancedFields";

initI18n("en");

describe("ProviderAdvancedFields API format selector", () => {
  it("filters protocol options to supplier-provided apiFormats and commits changes", () => {
    const onApiFormatChange = vi.fn();
    render(
      <ProviderAdvancedFields
        apiFormat="openai_chat"
        apiFormats={["openai_chat", "openai_responses", "anthropic"]}
        onApiFormatChange={onApiFormatChange}
        overrides={{}}
        autoServices={["llm"]}
        onOverridesChange={vi.fn()}
      />,
    );

    const select = screen.getByLabelText("Interface protocol") as HTMLSelectElement;
    const optionValues = [...select.options].map((option) => option.value);
    expect(optionValues).toEqual([
      "openai_chat",
      "openai_responses",
      "anthropic",
    ]);

    fireEvent.change(select, { target: { value: "openai_responses" } });
    expect(onApiFormatChange).toHaveBeenCalledWith("openai_responses");
  });
});
