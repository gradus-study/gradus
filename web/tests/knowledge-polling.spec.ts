// MIT-licensed project file (not derived from DeepTutor sources).
import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { KnowledgeCatalog } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { useCatalogPolling } from "@/features/ui-layout/tm/knowledge/useCatalogPolling";

import { rawCatalog, rawLibrary } from "./knowledge-fixtures";

function libraries(ocr: { queued?: number; running?: number }) {
  return KnowledgeCatalog.fromResponse(
    rawCatalog({
      libraries: [rawLibrary({ ocr, book_count: 1 })],
    }),
    { isAdmin: false },
  ).libraries;
}

function setHidden(hidden: boolean) {
  Object.defineProperty(document, "hidden", {
    configurable: true,
    value: hidden,
  });
  document.dispatchEvent(new Event("visibilitychange"));
}

afterEach(() => {
  vi.useRealTimers();
  setHidden(false);
});

describe("useCatalogPolling", () => {
  it("refreshes every ten seconds while recognition is active", () => {
    vi.useFakeTimers();
    const refresh = vi.fn();
    renderHook(() =>
      useCatalogPolling({ libraries: libraries({ running: 1 }), refresh }),
    );

    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(refresh).toHaveBeenCalledTimes(1);
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(refresh).toHaveBeenCalledTimes(2);
  });

  it("stops as soon as every queue is empty", () => {
    vi.useFakeTimers();
    const refresh = vi.fn();
    const { rerender } = renderHook(
      ({ list }: { list: ReturnType<typeof libraries> }) =>
        useCatalogPolling({ libraries: list, refresh }),
      { initialProps: { list: libraries({ queued: 1 }) } },
    );
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(refresh).toHaveBeenCalledTimes(1);

    rerender({ list: libraries({}) });
    act(() => {
      vi.advanceTimersByTime(30_000);
    });
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("keeps retrying a selected library while it is unavailable", () => {
    vi.useFakeTimers();
    const refresh = vi.fn();
    renderHook(() =>
      useCatalogPolling({
        libraries: libraries({}),
        refresh,
        selectedUnavailable: true,
      }),
    );

    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("pauses while the tab is hidden and refreshes once when it returns", () => {
    vi.useFakeTimers();
    const refresh = vi.fn();
    renderHook(() =>
      useCatalogPolling({ libraries: libraries({ running: 1 }), refresh }),
    );

    act(() => {
      setHidden(true);
      vi.advanceTimersByTime(30_000);
    });
    expect(refresh).not.toHaveBeenCalled();

    act(() => {
      setHidden(false);
    });
    expect(refresh).toHaveBeenCalledTimes(1);
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(refresh).toHaveBeenCalledTimes(2);
  });
});
