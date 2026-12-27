// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The `data-mermaid-state` marker is what the reply PDF waits on, so it must
 * describe the chart as it is now: an old picture on screen is not "ready",
 * and a drawing that never comes back ends instead of spinning forever.
 */
import { act, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Mermaid, MERMAID_RENDER_TIMEOUT_MS } from "@/components/Mermaid";

const renderer = vi.hoisted(() => ({
  initialize: vi.fn(),
  render: vi.fn<(id: string, chart: string) => Promise<{ svg: string }>>(),
}));
vi.mock("mermaid", () => ({ default: renderer }));
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

const state = (container: HTMLElement) =>
  container.querySelector("[data-mermaid-state]")?.getAttribute("data-mermaid-state");

const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

afterEach(() => {
  vi.useRealTimers();
});

describe("the diagram's readiness marker", () => {
  it("is not ready while a changed chart is still being drawn", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const pendingB: Array<(value: { svg: string }) => void> = [];
    renderer.render.mockReset().mockImplementation((_id, chart) =>
      chart.includes("A-->B")
        ? Promise.resolve({ svg: '<svg aria-label="chart A"></svg>' })
        : new Promise((resolve) => pendingB.push(resolve)),
    );

    const { container, rerender } = render(<Mermaid chart="graph TD; A-->B" />);
    await pass(1000);
    expect(state(container)).toBe("ready");

    rerender(<Mermaid chart="graph TD; X-->Y" />);
    await pass(1000);
    // The old picture may stay up, but it no longer stands for this chart.
    expect(container.querySelector('[aria-label="chart A"]')).not.toBeNull();
    expect(state(container)).toBe("loading");

    await act(async () => {
      pendingB.forEach((resolve) => resolve({ svg: '<svg aria-label="chart X"></svg>' }));
    });
    expect(state(container)).toBe("ready");
    expect(container.querySelector('[aria-label="chart X"]')).not.toBeNull();
  });

  it("ends in the error card with the source when the drawing never returns", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    renderer.render.mockReset().mockImplementation(() => new Promise(() => {}));

    const { container } = render(<Mermaid chart="graph TD; A-->B" />);
    await pass(1000);
    expect(state(container)).toBe("loading");

    await pass(MERMAID_RENDER_TIMEOUT_MS);
    expect(state(container)).toBe("error");
    expect(container.textContent).toContain("Diagram took too long to render");
    expect(container.textContent).toContain("graph TD; A-->B");
  });
});
