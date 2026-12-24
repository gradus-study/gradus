// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * A diagram drawn for the reply PDF keeps paper colours:
 * mermaid reads its palette from the nearest `[data-diagram-palette]` scope,
 * so a chart made for a white sheet does not inherit the screen's dark theme.
 */
import { render, waitFor } from "@testing-library/react";
import type { CSSProperties } from "react";
import { describe, expect, it, vi } from "vitest";

import Mermaid from "@/components/Mermaid";
import { PAPER, PAPER_TOKENS } from "@/features/ui-layout/tm/chat/reply-pdf";

const mermaid = vi.hoisted(() => ({
  initialize: vi.fn(),
  render: vi.fn(async () => ({ svg: "<svg></svg>" })),
}));
vi.mock("mermaid", () => ({ default: mermaid }));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const lastTheme = () => mermaid.initialize.mock.calls.at(-1)?.[0].themeVariables;

describe("mermaid's palette", () => {
  it("draws in paper colours inside the print stage", async () => {
    render(
      <div data-diagram-palette="light" style={PAPER_TOKENS as CSSProperties}>
        <Mermaid chart="graph TD; A-->B;" />
      </div>,
    );

    await waitFor(() => expect(mermaid.initialize).toHaveBeenCalled(), { timeout: 4000 });
    expect(lastTheme()).toMatchObject({
      textColor: PAPER.ink,
      lineColor: PAPER.inkMuted,
      mainBkg: PAPER.paper,
      primaryBorderColor: PAPER.rule,
    });
  });

  it("still follows the app's theme everywhere else", async () => {
    render(<Mermaid chart="graph TD; A-->B;" />);

    await waitFor(() => expect(mermaid.initialize).toHaveBeenCalled(), { timeout: 4000 });
    // No app stylesheet in this harness, so the root scope falls back to its
    // own defaults — the point is that it is not the paper palette.
    expect(lastTheme().textColor).not.toBe(PAPER.ink);
  });
});
