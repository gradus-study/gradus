// MIT-licensed project file (not derived from DeepTutor sources).
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { agentGlyph, agentKindLabel } from "@/components/agents/agent-icons";
import { SETTINGS_CATEGORIES } from "@/features/settings/navigation/settings-nav";

const HARNESSES = [
  { kind: "grok", route: "grok", label: "Grok CLI" },
  { kind: "hermes", route: "hermes", label: "Hermes Agent" },
  { kind: "openclaw", route: "openclaw", label: "OpenClaw" },
  { kind: "deepseek_harness", route: "deepseek-harness", label: "DeepSeek Harness" },
] as const;

describe("connected subagent harnesses", () => {
  it("exposes labels, brand glyphs, and settings navigation entries for every supported harness", () => {
    const navItems = SETTINGS_CATEGORIES.flatMap((category) => category.children ?? []);
    for (const harness of HARNESSES) {
      expect(agentKindLabel(harness.kind)).toBe(harness.label);
      const Glyph = agentGlyph(harness.kind);
      expect(Glyph).not.toBeNull();
      const { container } = render(Glyph ? <Glyph size={16} /> : null);
      expect(container.querySelector("svg")).not.toBeNull();
      expect(
        navItems.some((item) => item.href === `/settings#agent-${harness.route}`),
      ).toBe(true);
    }
    expect(agentGlyph("gemini")).toBeNull();
  });
});
