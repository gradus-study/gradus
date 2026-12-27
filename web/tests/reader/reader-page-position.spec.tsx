// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, describe, expect, vi } from "vitest";
import { createThrottledCallback } from "@/lib/reader";
import { readerTest as it } from "../helpers/reader";

describe("page URL sync", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("writes the first page at once and coalesces the rest", () => {
    vi.useFakeTimers();
    const write = vi.fn();
    const sync = createThrottledCallback<string>(write, 250);

    sync.push("page-1");
    expect(write).toHaveBeenCalledTimes(1);
    expect(write).toHaveBeenCalledWith("page-1");

    sync.push("page-2");
    sync.push("page-3");
    expect(write).toHaveBeenCalledTimes(1);

    vi.advanceTimersByTime(250);
    expect(write).toHaveBeenCalledTimes(2);
    expect(write).toHaveBeenLastCalledWith("page-3");
    sync.cancel();
  });
});
