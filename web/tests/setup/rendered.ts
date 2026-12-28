// Modified by the Gradus project, 2026.
import "@testing-library/jest-dom/vitest";
import { act, cleanup, configure } from "@testing-library/react";
import i18next, { type InitOptions } from "i18next";
import { afterEach, beforeEach, vi } from "vitest";

import zhApp from "@/locales/zh/app.json";

// Every rendered test waits on a condition (`findBy*` / `waitFor`); this cap
// only bounds how long a condition may stay false. The default 1 s is shorter
// than an unlucky gap between polls when a worker is descheduled on a loaded
// machine, which made those waits fail while the UI was already correct. It
// also lives here instead of in individual specs so one file's setting cannot
// leak into the next file that shares its worker.
configure({ asyncUtilTimeout: 10_000 });

// Captured before any test can install fake timers; see the afterEach below.
const realSetTimeout = globalThis.setTimeout;

// `initI18n(lang)` bundles only the English catalog; the app loads the others
// on demand (`ensureLanguage`), which a synchronous render never waits for. A
// rendered test that initialises in Chinese should see Chinese copy, so the
// zh catalog is registered with the init itself (the acceptance tests match zh text).
const initI18next = i18next.init.bind(i18next) as (
  options: InitOptions,
  callback?: unknown,
) => ReturnType<typeof i18next.init>;
i18next.init = ((options: InitOptions, callback?: unknown) =>
  initI18next(
    options && typeof options === "object" && options.lng === "zh"
      ? { ...options, resources: { ...options.resources, zh: { app: zhApp } } }
      : options,
    callback,
  )) as typeof i18next.init;

// jsdom has no layout/ResizeObserver implementation. Geometry-specific tests
// replace this with a controlled observer; unrelated component tests need only
// the browser API shape so mounting the shared scroll hook remains possible.
if (typeof globalThis.ResizeObserver === "undefined") {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}

// jsdom has no Element.scrollTo. Components that reset a scroll container on
// mount (the admin shell, settings workspaces) would otherwise throw depending
// on whether an earlier test in the same worker happened to define it.
if (typeof Element.prototype.scrollTo !== "function") {
  Object.defineProperty(Element.prototype, "scrollTo", {
    configurable: true,
    writable: true,
    value: () => {},
  });
}
if (typeof window.scrollTo !== "function") {
  Object.defineProperty(window, "scrollTo", {
    configurable: true,
    writable: true,
    value: () => {},
  });
}

Object.defineProperty(globalThis, "IS_REACT_ACT_ENVIRONMENT", {
  configurable: true,
  value: true,
  writable: true,
});

class MemoryStorage implements Storage {
  private values = new Map<string, string>();

  get length(): number {
    return this.values.size;
  }

  clear(): void {
    this.values.clear();
  }

  getItem(key: string): string | null {
    return this.values.get(key) ?? null;
  }

  key(index: number): string | null {
    return [...this.values.keys()][index] ?? null;
  }

  removeItem(key: string): void {
    this.values.delete(key);
  }

  setItem(key: string, value: string): void {
    this.values.set(key, String(value));
  }
}

// Node 25 exposes an incomplete experimental localStorage object unless a
// backing file is configured. Install deterministic in-memory storage so the
// rendered harness behaves the same on supported CI Node 22 and local Node.
Object.defineProperty(globalThis, "localStorage", {
  configurable: true,
  value: new MemoryStorage(),
});
Object.defineProperty(globalThis, "sessionStorage", {
  configurable: true,
  value: new MemoryStorage(),
});

Object.defineProperty(window, "matchMedia", {
  configurable: true,
  value: vi.fn((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(() => false),
  })),
});

// jsdom intentionally leaves canvas rendering unimplemented and logs an error
// every time a component probes for a 2D context. Tests that need drawing
// provide their own mock; the shared default keeps unrelated render tests quiet.
Object.defineProperty(HTMLCanvasElement.prototype, "getContext", {
  configurable: true,
  value: vi.fn(() => null),
});

const originalConsoleError = console.error;
const actWarning =
  /(?:not wrapped in act|testing environment is not configured to support act)/i;

beforeEach(() => {
  vi.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
    const message = args.map(String).join(" ");
    if (actWarning.test(message)) {
      throw new Error(`Unexpected React act warning: ${message}`);
    }
    originalConsoleError(...args);
  });
});

afterEach(async () => {
  cleanup();
  // A focused or hovered Tooltip loads its layer lazily (the app's only
  // React.lazy component). If the test ends before that load finishes, React
  // still resumes the suspended tooltip once the module arrives, even though
  // the tree is gone, and outside act that resume is reported against
  // whichever test happens to be running. Unmount first, so the finished test
  // cannot run anything else, then let the load finish inside act while this
  // test still owns the console. React resumes from the lazy component's own
  // import promise, a few microtasks after this import settles; one real
  // macrotask lets that resume land inside act. This import reaches the same
  // module only when the Tooltip came from the current module graph; a file
  // that imports a tooltip statically and then calls vi.resetModules waits for
  // the hint itself (see tm-modal-focus.spec.tsx).
  await act(async () => {
    await import("@/shared/ui/TooltipLayer");
    await new Promise<void>((resolve) => realSetTimeout(resolve, 0));
  });
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
});
