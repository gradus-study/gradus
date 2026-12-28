import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  apiFetch: vi.fn(),
  listLLMOptions: vi.fn(),
}));

vi.mock("@/core/http/client", () => ({
  apiFetch: mocks.apiFetch,
  apiUrl: (path: string) => path,
}));
vi.mock("@/lib/llm-options", () => ({
  listLLMOptions: mocks.listLLMOptions,
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

import {
  CapabilityAccessProvider,
  useCapabilityAccess,
} from "@/components/access/CapabilityAccessContext";
import { RequireCapability } from "@/components/access/RequireCapability";

function settingsResponse(payload: unknown) {
  return { ok: true, json: async () => payload };
}

function AccessState() {
  const { isAdmin, hasLlm } = useCapabilityAccess();
  return <output>{JSON.stringify({ isAdmin, hasLlm })}</output>;
}

function renderGate() {
  return render(
    <CapabilityAccessProvider>
      <AccessState />
      <RequireCapability capability="llm">
        <div>Chat workspace</div>
      </RequireCapability>
    </CapabilityAccessProvider>,
  );
}

describe("capability access loading state", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useRealTimers();
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    mocks.apiFetch.mockResolvedValue(settingsResponse({}));
    mocks.listLLMOptions.mockResolvedValue({ options: [{ id: "model" }] });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("keeps the gate in a loading placeholder while the model request is pending", async () => {
    let resolveModels!: (value: { options: never[] }) => void;
    mocks.listLLMOptions.mockReturnValue(
      new Promise((resolve) => {
        resolveModels = resolve;
      }),
    );
    renderGate();

    expect(await screen.findByText("Loading...")).toBeInTheDocument();
    expect(screen.queryByText("Feature locked")).not.toBeInTheDocument();

    await act(async () => resolveModels({ options: [] }));
    expect(await screen.findByText("Feature locked")).toBeInTheDocument();
  });

  it("shows a retryable network error after a failed probe, not a locked notice", async () => {
    vi.useFakeTimers();
    mocks.listLLMOptions.mockRejectedValue(new Error("offline"));
    renderGate();

    await act(async () => {
      await vi.waitFor(() =>
        expect(mocks.listLLMOptions).toHaveBeenCalledTimes(1),
      );
    });
    expect(screen.queryByText("Feature locked")).not.toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Could not load access. Check your connection and retry.",
    );
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(3);
    expect(screen.queryByText("Feature locked")).not.toBeInTheDocument();
  });

  it("retries once after 500ms and accepts the successful second probe", async () => {
    vi.useFakeTimers();
    mocks.listLLMOptions
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ options: [{ id: "model" }] });
    renderGate();

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(499);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(2);
    expect(screen.getByText("Chat workspace")).toBeInTheDocument();
    expect(screen.queryByText("Feature locked")).not.toBeInTheDocument();
  });

  it("shows the locked notice only after a successful empty model response", async () => {
    mocks.listLLMOptions.mockResolvedValue({ options: [] });
    renderGate();

    expect(await screen.findByText("Feature locked")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("retries a failed probe manually using the bounded backoff sequence", async () => {
    vi.useFakeTimers();
    mocks.listLLMOptions.mockRejectedValue(new Error("offline"));
    renderGate();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(3);
    mocks.listLLMOptions.mockResolvedValue({ options: [] });
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByText("Feature locked")).toBeInTheDocument();
  });

  it("does not unmount children during focus refresh and retains access after failure", async () => {
    mocks.listLLMOptions.mockResolvedValue({ options: [{ id: "model" }] });
    const view = renderGate();
    expect(await screen.findByText("Chat workspace")).toBeInTheDocument();

    mocks.apiFetch.mockRejectedValueOnce(new Error("offline"));
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.getByText("Chat workspace")).toBeInTheDocument();
    expect(screen.queryByText("Feature locked")).not.toBeInTheDocument();
    view.unmount();
  });

  it("does not retry or show a network error for authentication failures", async () => {
    vi.useFakeTimers();
    const error = Object.assign(new Error("unauthorized"), { status: 401 });
    mocks.apiFetch.mockRejectedValue(error);
    renderGate();

    await act(async () => {
      await vi.runAllTimersAsync();
    });
    expect(mocks.apiFetch).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText("Feature locked")).not.toBeInTheDocument();
  });

  it("cancels retry timers on unmount", async () => {
    vi.useFakeTimers();
    mocks.apiFetch.mockRejectedValue(new Error("offline"));
    const view = renderGate();
    await act(async () => {
      await Promise.resolve();
    });
    view.unmount();
    await act(async () => {
      await vi.runAllTimersAsync();
    });
    expect(mocks.apiFetch).toHaveBeenCalledTimes(1);
  });

  it.each(["settings", "models"])(
    "ignores an old %s response after a newer probe has completed",
    async (source) => {
      vi.useFakeTimers();
      let resolveOld!: () => void;
      if (source === "settings") {
        mocks.apiFetch.mockReturnValueOnce(
          new Promise((resolve) => {
            resolveOld = () => resolve(settingsResponse({ catalog: {} }));
          }),
        );
      } else {
        mocks.listLLMOptions.mockReturnValueOnce(
          new Promise((resolve) => {
            resolveOld = () => resolve({ options: [{ id: "old-model" }] });
          }),
        );
      }
      renderGate();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });

      mocks.listLLMOptions.mockResolvedValue({ options: [] });
      await act(async () => {
        window.dispatchEvent(new Event("focus"));
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(screen.getByText("Feature locked")).toBeInTheDocument();

      await act(async () => {
        resolveOld();
      });
      expect(screen.getByText("Feature locked")).toBeInTheDocument();
      expect(screen.getByRole("status")).toHaveTextContent(
        '{"isAdmin":false,"hasLlm":false}',
      );
    },
  );

  it("keeps the initial error visible throughout a background refresh", async () => {
    vi.useFakeTimers();
    mocks.listLLMOptions.mockRejectedValue(new Error("offline"));
    renderGate();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    expect(screen.getByRole("alert")).toBeInTheDocument();

    await act(async () => {
      window.dispatchEvent(new Event("focus"));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText("Chat workspace")).not.toBeInTheDocument();
    expect(screen.queryByText("Feature locked")).not.toBeInTheDocument();

    mocks.listLLMOptions.mockResolvedValue({ options: [{ id: "model" }] });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(screen.getByText("Chat workspace")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it.each([true, false])(
    "retains the previous successful access (%s) after all refresh attempts fail",
    async (allowed) => {
      vi.useFakeTimers();
      mocks.listLLMOptions.mockResolvedValue({
        options: allowed ? [{ id: "model" }] : [],
      });
      renderGate();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const previousSurface = screen.getByText(
        allowed ? "Chat workspace" : "Feature locked",
      );

      mocks.listLLMOptions.mockRejectedValue(new Error("offline"));
      await act(async () => {
        window.dispatchEvent(new Event("focus"));
        await vi.advanceTimersByTimeAsync(1500);
      });
      expect(mocks.listLLMOptions).toHaveBeenCalledTimes(4);
      expect(
        screen.getByText(allowed ? "Chat workspace" : "Feature locked"),
      ).toBe(previousSurface);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.queryByText("Loading...")).not.toBeInTheDocument();
    },
  );

  it("restarts the manual retry delays at 500ms and then 1000ms", async () => {
    vi.useFakeTimers();
    mocks.listLLMOptions.mockRejectedValue(new Error("offline"));
    renderGate();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(3);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(4);
    expect(screen.getByText("Loading...")).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(499);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(4);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(5);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(999);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(5);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(6);
    expect(screen.getByRole("alert")).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(6);
  });

  const undecided = () => Object.assign(new Error("busy"), { status: 503 });

  it("says that it tries again while the server cannot decide, and opens by itself", async () => {
    vi.useFakeTimers();
    mocks.listLLMOptions.mockRejectedValue(undecided());
    renderGate();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(7_000);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(4);
    expect(screen.getByText("Can't connect right now. Trying again…")).toBeInTheDocument();
    expect(screen.queryByText("Feature locked")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    mocks.listLLMOptions.mockResolvedValue({ options: [{ id: "model" }] });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(8_000);
    });
    expect(screen.getByText("Chat workspace")).toBeInTheDocument();
  });

  it.each([[0, 800], [1, 1_200]])("does not come back together with other pages (%s)", async (random, waitMs) => {
    vi.useFakeTimers();
    vi.spyOn(Math, "random").mockReturnValue(random);
    mocks.listLLMOptions.mockRejectedValue(undecided());
    renderGate();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(waitMs - 1);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(2);
  });

  it("stops asking after a while and leaves it to the student", async () => {
    vi.useFakeTimers();
    mocks.listLLMOptions.mockRejectedValue(undecided());
    renderGate();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(120_000);
    });
    expect(mocks.listLLMOptions).toHaveBeenCalledTimes(7);
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText("Feature locked")).not.toBeInTheDocument();
  });
});
