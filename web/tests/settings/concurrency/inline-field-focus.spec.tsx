// MIT-licensed project file (not derived from DeepTutor sources).
// A field keeps its focus while it is saved.

import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { InlineTextConfirmField } from "@/components/settings/InlineSettingField";

initI18n("en");
import {
  deferred, resetConcurrencyTest, cleanupConcurrencyTest,
} from "@/tests/helpers/settings-concurrency";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/settings/general",
}));
beforeEach(resetConcurrencyTest);
afterEach(cleanupConcurrencyTest);
  it("keeps focus on InlineTextConfirmField while saving and after save completes", async () => {
    const saveGate = deferred<void>();
    const onCommit = vi.fn(async () => {
      await saveGate.promise;
    });

    render(
      <InlineTextConfirmField
        ariaLabel="Endpoint name"
        value="Initial"
        onCommit={onCommit}
      />,
    );

    const input = screen.getByLabelText("Endpoint name") as HTMLInputElement;
    input.focus();
    expect(document.activeElement).toBe(input);

    fireEvent.change(input, { target: { value: "Updated" } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(input).toHaveAttribute("readonly");
    expect(input).not.toBeDisabled();
    expect(document.activeElement).toBe(input);

    await act(async () => {
      saveGate.resolve();
      await Promise.resolve();
    });

    expect(input).not.toHaveAttribute("readonly");
    expect(document.activeElement).toBe(input);
  });
