// MIT-licensed project file (not derived from DeepTutor sources).
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import KbSettingsSection from "@/components/knowledge/KbSettingsSection";
import KnowledgeBaseVectorStatusPanel, {
  formatClippedRatio,
} from "@/components/knowledge/KnowledgeBaseVectorStatusPanel";
import type {
  KnowledgeBaseVectorReasonCode,
  KnowledgeBaseVectorState,
  KnowledgeBaseVectorStatus,
} from "@/features/knowledge/api/client";
import { ensureLanguage, initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import type { KnowledgeBase } from "@/lib/knowledge-helpers";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

function makeStatus(
  overrides: Partial<KnowledgeBaseVectorStatus> = {},
): KnowledgeBaseVectorStatus {
  return {
    vector_state: "ready",
    reason_code: "none",
    document_count: 10,
    vector_documents_complete: 10,
    vector_documents_backfilling: 0,
    vector_documents_disabled: 0,
    clipped_ratio: 0.125,
    last_updated_at: "2026-12-29T10:00:00Z",
    operation_id: null,
    ...overrides,
  };
}

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function serveVectorApi(options: {
  role?: "admin" | "user";
  authEnabled?: boolean;
  authUnavailable?: boolean;
  status?: KnowledgeBaseVectorStatus;
  statusError?: number;
  rebuildResponse?: { operation_id: string; state: "queued" | "running" };
  rebuildError?: number;
  onStatus?: () => Response | Promise<Response>;
  onRebuild?: () => Response | Promise<Response>;
}) {
  return stubFetch((req) => {
    if (req.pathname === "/api/auth/status") {
      if (options.authUnavailable) {
        return jsonResponse({ detail: "auth down" }, 503);
      }
      return jsonResponse({
        enabled: options.authEnabled ?? true,
        authenticated: options.authEnabled ?? true,
        role: options.role ?? "user",
        user_id: options.role === "admin" ? "admin-1" : "user-1",
      });
    }
    if (req.pathname === "/api/workspaces") {
      return jsonResponse([]);
    }
    if (req.pathname.endsWith("/vector-status") && req.method === "GET") {
      if (options.onStatus) return options.onStatus();
      if (options.statusError) {
        return jsonResponse(
          { detail: "status unavailable" },
          options.statusError,
        );
      }
      return jsonResponse(options.status ?? makeStatus());
    }
    if (req.pathname.endsWith("/vector-rebuild") && req.method === "POST") {
      if (options.onRebuild) return options.onRebuild();
      if (options.rebuildError) {
        return jsonResponse(
          { detail: "rebuild denied" },
          options.rebuildError,
        );
      }
      return jsonResponse(
        options.rebuildResponse ?? { operation_id: "op-1", state: "queued" },
        202,
      );
    }
    return undefined;
  });
}

describe("KnowledgeBaseVectorStatusPanel", () => {
  beforeEach(async () => {
    initI18n("zh");
    await ensureLanguage("zh");
    invalidateAuthStatusCache();
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    invalidateAuthStatusCache();
  });

  it.each<[KnowledgeBaseVectorState, string]>([
    ["ready", "正常"],
    ["missing", "没建"],
    ["backfilling", "补算中"],
    ["corrupt", "损坏"],
    ["model_mismatch", "模型不符"],
    ["error", "出错"],
    ["loading", "载入中"],
    ["disabled", "未启用"],
  ])("renders localized label for vector_state=%s", async (state, label) => {
    serveVectorApi({
      role: "user",
      status: makeStatus({ vector_state: state }),
    });

    render(<KnowledgeBaseVectorStatusPanel kbName="physics-notes" />);

    expect(await screen.findByText("最后更新")).toBeVisible();
    expect(screen.getByText(label)).toBeVisible();
  });

  it.each<[KnowledgeBaseVectorReasonCode, string]>([
    ["vector_index_missing", "缺少向量索引"],
    ["vector_index_corrupt", "向量索引损坏"],
    ["vector_model_mismatch", "向量模型不符"],
    ["vector_backfill_failed", "向量补算失败"],
    ["service_loading", "服务载入中"],
  ])(
    "renders reason_code=%s when present",
    async (reasonCode, localizedLabel) => {
      serveVectorApi({
        role: "user",
        status: makeStatus({
          vector_state: "error",
          reason_code: reasonCode,
        }),
      });

      render(<KnowledgeBaseVectorStatusPanel kbName="physics-notes" />);

      expect(await screen.findByText(localizedLabel)).toBeVisible();
      expect(screen.getByText(`(${reasonCode})`)).toBeVisible();
    },
  );

  it("formats clipped ratio (including 0 and non-finite), timestamps, and document counts", async () => {
    serveVectorApi({
      role: "user",
      status: makeStatus({
        clipped_ratio: 0.125,
        vector_documents_complete: 8,
        vector_documents_backfilling: 2,
        vector_documents_disabled: 1,
        last_updated_at: "2026-12-29T10:00:00Z",
      }),
    });

    const { unmount } = render(
      <KnowledgeBaseVectorStatusPanel kbName="physics-notes" />,
    );
    expect(await screen.findByText("12.5%")).toBeVisible();
    expect(screen.getByText("8 已完成 · 2 补算中 · 1 未启用")).toBeVisible();
    const updatedLabel = screen.getByText("最后更新").nextElementSibling;
    expect(updatedLabel?.textContent).not.toBe("—");
    unmount();

    // clipped_ratio = 0 renders "0.0%"
    serveVectorApi({
      role: "user",
      status: makeStatus({
        clipped_ratio: 0,
        last_updated_at: "not-a-date",
        vector_documents_complete: 0,
        vector_documents_backfilling: 0,
        vector_documents_disabled: 0,
      }),
    });
    const { unmount: unmountZero } = render(
      <KnowledgeBaseVectorStatusPanel kbName="zero-notes" />,
    );
    expect(await screen.findByText("0.0%")).toBeVisible();
    expect(screen.getByText("not-a-date")).toBeVisible();
    expect(screen.queryByText("向量文档")).toBeNull();
    unmountZero();

    // null / NaN clipped_ratio and null timestamp render "—"
    serveVectorApi({
      role: "user",
      status: makeStatus({
        clipped_ratio: Number.NaN,
        last_updated_at: null,
        vector_documents_complete: 0,
        vector_documents_backfilling: 0,
        vector_documents_disabled: 0,
      }),
    });
    render(<KnowledgeBaseVectorStatusPanel kbName="empty-notes" />);
    const dashes = await screen.findAllByText("—");
    expect(dashes.length).toBeGreaterThanOrEqual(2);
  });

  it("hides the rebuild button from non-admin users, disabled auth, and unavailable auth status", async () => {
    // Non-admin user
    const userApi = serveVectorApi({ role: "user" });
    const { unmount: unmountUser } = render(
      <KnowledgeBaseVectorStatusPanel kbName="physics-notes" />,
    );
    expect(await screen.findByText("正常")).toBeVisible();
    expect(screen.queryByRole("button", { name: "重建向量索引" })).toBeNull();
    expect(
      userApi.calls.some((c) => c.pathname.endsWith("/vector-rebuild")),
    ).toBe(false);
    unmountUser();

    // Auth disabled (backend require_admin returns 403)
    invalidateAuthStatusCache();
    serveVectorApi({ authEnabled: false, role: "admin" });
    const { unmount: unmountDisabled } = render(
      <KnowledgeBaseVectorStatusPanel kbName="physics-notes" />,
    );
    expect(await screen.findByText("正常")).toBeVisible();
    expect(screen.queryByRole("button", { name: "重建向量索引" })).toBeNull();
    unmountDisabled();

    // Auth status unavailable
    invalidateAuthStatusCache();
    serveVectorApi({ authUnavailable: true });
    render(<KnowledgeBaseVectorStatusPanel kbName="physics-notes" />);
    expect(await screen.findByText("正常")).toBeVisible();
    expect(screen.queryByRole("button", { name: "重建向量索引" })).toBeNull();
  });

  it("formatClippedRatio guards finite numbers and falls back to dash", () => {
    expect(formatClippedRatio(0)).toBe("0.0%");
    expect(formatClippedRatio(0.125)).toBe("12.5%");
    expect(formatClippedRatio(null)).toBe("—");
    expect(formatClippedRatio(undefined)).toBe("—");
    expect(formatClippedRatio(Number.NaN)).toBe("—");
    expect(formatClippedRatio(Number.POSITIVE_INFINITY)).toBe("—");
    expect(formatClippedRatio(Number.NEGATIVE_INFINITY)).toBe("—");
  });

  it("shows the rebuild button to admins, triggers POST, shows queued state, re-enables button, and clears notice on terminal status", async () => {
    let statusCalls = 0;
    const { calls } = serveVectorApi({
      role: "admin",
      onStatus: () => {
        statusCalls += 1;
        if (statusCalls === 1) {
          return jsonResponse(
            makeStatus({
              vector_state: "missing",
              reason_code: "vector_index_missing",
              operation_id: null,
            }),
          );
        }
        if (statusCalls === 2) {
          return jsonResponse(
            makeStatus({
              vector_state: "backfilling",
              reason_code: "none",
              operation_id: "op-99",
            }),
          );
        }
        return jsonResponse(
          makeStatus({ vector_state: "ready", reason_code: "none", operation_id: null }),
        );
      },
      rebuildResponse: { operation_id: "op-99", state: "queued" },
    });
    const user = userEvent.setup();

    render(<KnowledgeBaseVectorStatusPanel kbName="physics/notes" />);

    const button = await screen.findByRole("button", { name: "重建向量索引" });
    await user.click(button);

    expect(await screen.findByRole("status")).toHaveTextContent(
      "向量索引重建已排队。",
    );
    await waitFor(() => {
      expect(
        calls.some(
          (c) =>
            c.method === "POST" &&
            c.pathname.endsWith(
              "/api/knowledge-bases/physics%2Fnotes/vector-rebuild",
            ),
        ),
      ).toBe(true);
    });
    // Button MUST re-enable after post-rebuild refresh finishes
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "重建向量索引" })).not.toBeDisabled();
    });

    // Manual refresh resolves to ready and clears the stale queued notice
    await user.click(screen.getByRole("button", { name: "刷新状态" }));
    expect(await screen.findByText("正常")).toBeVisible();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("clears rebuild notice automatically when immediate post-rebuild refresh already reports terminal ready with null operation_id", async () => {
    serveVectorApi({
      role: "admin",
      status: makeStatus({ vector_state: "ready", operation_id: null }),
      rebuildResponse: { operation_id: "op-fast", state: "queued" },
    });
    const user = userEvent.setup();

    render(<KnowledgeBaseVectorStatusPanel kbName="physics-notes" />);
    await user.click(
      await screen.findByRole("button", { name: "重建向量索引" }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("status")).toBeNull();
      expect(screen.getByRole("button", { name: "重建向量索引" })).not.toBeDisabled();
    });
  });

  it("shows running state when rebuild response state is running", async () => {
    let statusCalls = 0;
    serveVectorApi({
      role: "admin",
      onStatus: () => {
        statusCalls += 1;
        return jsonResponse(
          statusCalls === 1
            ? makeStatus({ vector_state: "missing", operation_id: null })
            : makeStatus({ vector_state: "backfilling", operation_id: "op-100" }),
        );
      },
      rebuildResponse: { operation_id: "op-100", state: "running" },
    });
    const user = userEvent.setup();

    render(<KnowledgeBaseVectorStatusPanel kbName="physics-notes" />);

    await user.click(
      await screen.findByRole("button", { name: "重建向量索引" }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      "向量索引重建进行中。",
    );
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "重建向量索引" })).not.toBeDisabled();
    });
  });

  it("always renders localized errors for HTTP failures without detail, network errors, and non-Error rejections", async () => {
    // Status HTTP error without detail
    serveVectorApi({
      role: "admin",
      onStatus: () => new Response("Internal Server Error", { status: 500 }),
    });
    const { unmount: unmountHttp } = render(
      <KnowledgeBaseVectorStatusPanel kbName="broken-kb" />,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "无法加载向量索引状态。",
    );
    unmountHttp();

    // Network TypeError on status load
    serveVectorApi({
      role: "admin",
      onStatus: () => Promise.reject(new TypeError("Failed to fetch")),
    });
    const { unmount: unmountNet } = render(
      <KnowledgeBaseVectorStatusPanel kbName="net-kb" />,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "无法加载向量索引状态。",
    );
    unmountNet();

    // Non-Error rejection on rebuild
    serveVectorApi({
      role: "admin",
      onRebuild: () => Promise.reject("boom"),
    });
    const user = userEvent.setup();
    render(<KnowledgeBaseVectorStatusPanel kbName="physics-notes" />);
    await user.click(
      await screen.findByRole("button", { name: "重建向量索引" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "无法重建向量索引。",
    );
  });

  it("handles manual refresh failure followed by successful retry, and rebuild POST success followed by refresh failure", async () => {
    let statusCalls = 0;
    serveVectorApi({
      role: "admin",
      onStatus: () => {
        statusCalls += 1;
        if (statusCalls === 2) {
          return jsonResponse({ detail: "temporary" }, 503);
        }
        return jsonResponse(makeStatus({ vector_state: "ready" }));
      },
    });
    const user = userEvent.setup();

    const { unmount } = render(
      <KnowledgeBaseVectorStatusPanel kbName="physics-notes" />,
    );
    expect(await screen.findByText("正常")).toBeVisible();

    // Manual refresh fails
    await user.click(screen.getByRole("button", { name: "刷新状态" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "无法加载向量索引状态。",
    );

    // Retry succeeds
    await user.click(screen.getByRole("button", { name: "刷新状态" }));
    await waitFor(() => {
      expect(screen.queryByRole("alert")).toBeNull();
    });
    expect(screen.getByText("正常")).toBeVisible();
    unmount();

    // Rebuild succeeds, post-rebuild refresh fails
    let postCalls = 0;
    serveVectorApi({
      role: "admin",
      onStatus: () => {
        postCalls += 1;
        if (postCalls >= 2) {
          return jsonResponse({ detail: "boom" }, 503);
        }
        return jsonResponse(makeStatus({ vector_state: "missing" }));
      },
      rebuildResponse: { operation_id: "op-2", state: "queued" },
    });
    render(<KnowledgeBaseVectorStatusPanel kbName="physics-notes" />);
    await user.click(
      await screen.findByRole("button", { name: "重建向量索引" }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      "向量索引重建已排队。",
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "无法加载向量索引状态。",
    );
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "重建向量索引" })).not.toBeDisabled();
    });
  });

  it("handles overlapping manual refresh and rebuild without leaving controls stuck disabled", async () => {
    const refreshDeferred = createDeferred<Response>();
    const rebuildDeferred = createDeferred<Response>();
    let statusCalls = 0;

    serveVectorApi({
      role: "admin",
      onStatus: () => {
        statusCalls += 1;
        if (statusCalls === 1) {
          return jsonResponse(makeStatus({ vector_state: "missing", operation_id: null }));
        }
        if (statusCalls === 2) {
          return refreshDeferred.promise;
        }
        return jsonResponse(makeStatus({ vector_state: "backfilling", operation_id: "op-overlap" }));
      },
      onRebuild: () => rebuildDeferred.promise,
    });
    const user = userEvent.setup();

    render(<KnowledgeBaseVectorStatusPanel kbName="physics-notes" />);
    const rebuildBtn = await screen.findByRole("button", { name: "重建向量索引" });
    const refreshBtn = screen.getByRole("button", { name: "刷新状态" });

    await user.click(refreshBtn);
    await user.click(rebuildBtn);

    await act(async () => {
      rebuildDeferred.resolve(
        jsonResponse({ operation_id: "op-overlap", state: "queued" }, 202),
      );
      await rebuildDeferred.promise;
    });
    await act(async () => {
      refreshDeferred.resolve(
        jsonResponse(makeStatus({ vector_state: "missing", operation_id: null })),
      );
      await refreshDeferred.promise;
    });

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "重建向量索引" })).not.toBeDisabled();
      expect(screen.getByRole("button", { name: "刷新状态" })).not.toBeDisabled();
    });
  });

  it("ignores stale out-of-order responses when kbName switches mid-flight", async () => {
    const first = createDeferred<Response>();
    const second = createDeferred<Response>();
    let callCount = 0;

    serveVectorApi({
      role: "user",
      onStatus: () => {
        callCount += 1;
        return callCount === 1 ? first.promise : second.promise;
      },
    });

    const { rerender } = render(
      <KnowledgeBaseVectorStatusPanel kbName="kb-a" />,
    );
    rerender(<KnowledgeBaseVectorStatusPanel kbName="kb-b" />);

    await act(async () => {
      second.resolve(jsonResponse(makeStatus({ vector_state: "ready" })));
      await second.promise;
    });
    expect(await screen.findByText("正常")).toBeVisible();

    // Now the stale first response resolves with "corrupt" — must be ignored
    await act(async () => {
      first.resolve(jsonResponse(makeStatus({ vector_state: "corrupt" })));
      await first.promise;
    });
    expect(screen.getByText("正常")).toBeVisible();
    expect(screen.queryByText("损坏")).toBeNull();
  });

  it("exposes a persistent aria-live region and marks decorative icons aria-hidden", async () => {
    serveVectorApi({ role: "admin", status: makeStatus({ vector_state: "ready" }) });

    const { container } = render(
      <KnowledgeBaseVectorStatusPanel kbName="physics-notes" />,
    );
    expect(container.querySelector('[aria-live="polite"]')).not.toBeNull();
    expect(await screen.findByText("正常")).toBeVisible();
    const svgs = Array.from(container.querySelectorAll("svg"));
    expect(svgs.length).toBeGreaterThan(0);
    for (const svg of svgs) {
      expect(svg).toHaveAttribute("aria-hidden", "true");
    }
  });

  it("integrates into KbSettingsSection for regular KBs and stays hidden for MarginNote and Kiwix", async () => {
    const api = serveVectorApi({ role: "user", status: makeStatus() });
    const baseKb = {
      name: "regular-kb",
      source: "user",
      read_only: false,
      metadata: {},
    } as unknown as KnowledgeBase;

    const { unmount } = render(
      <KbSettingsSection
        kb={baseKb}
        onSetDefault={vi.fn().mockResolvedValue(undefined)}
        onDelete={vi.fn().mockResolvedValue(undefined)}
      />,
    );
    expect(await screen.findByText("向量索引")).toBeVisible();
    expect(
      api.calls.some((c) => c.pathname.endsWith("/regular-kb/vector-status")),
    ).toBe(true);
    unmount();

    for (const type of ["marginnote4", "kiwix"]) {
      const pointerApi = serveVectorApi({ role: "user", status: makeStatus() });
      const { unmount: unmountPointer } = render(
        <KbSettingsSection
          kb={{ ...baseKb, name: `${type}-kb`, metadata: { type } } as unknown as KnowledgeBase}
          onSetDefault={vi.fn().mockResolvedValue(undefined)}
          onDelete={vi.fn().mockResolvedValue(undefined)}
        />,
      );
      expect(screen.queryByText("向量索引")).toBeNull();
      expect(
        pointerApi.calls.some((c) => c.pathname.endsWith("/vector-status")),
      ).toBe(false);
      unmountPointer();
    }
  });
});
