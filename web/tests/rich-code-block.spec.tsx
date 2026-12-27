// Modified by the Gradus project, 2026.
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import RichCodeBlock, {
  EAGER_PRISM_LANGUAGES,
  resolvePrismLanguage,
} from "@/components/common/RichCodeBlock";
import {
  getCodeBlockTheme,
  getCodeBlockThemeBackground,
} from "@/components/common/code-block-themes";
import { AppShellProvider } from "@/context/AppShellContext";
import {
  CODE_BLOCK_SHOW_LINE_NUMBERS_STORAGE_KEY,
  CODE_BLOCK_THEME_STORAGE_KEY,
  CODE_BLOCK_WRAP_LONG_LINES_STORAGE_KEY,
  LANGUAGE_STORAGE_KEY,
} from "@/context/app-shell-storage";

function setCodeBlockPreferences({
  theme,
  showLineNumbers,
  wrapLongLines,
}: {
  theme: string;
  showLineNumbers: boolean;
  wrapLongLines: boolean;
}) {
  localStorage.setItem(CODE_BLOCK_THEME_STORAGE_KEY, theme);
  localStorage.setItem(
    CODE_BLOCK_SHOW_LINE_NUMBERS_STORAGE_KEY,
    String(showLineNumbers),
  );
  localStorage.setItem(
    CODE_BLOCK_WRAP_LONG_LINES_STORAGE_KEY,
    String(wrapLongLines),
  );
}

function renderCodeBlock(raw: string, lang: string) {
  return render(
    <AppShellProvider>
      <RichCodeBlock raw={raw} lang={lang} />
    </AppShellProvider>,
  );
}

describe("RichCodeBlock preferences", () => {
  beforeEach(() => {
    localStorage.setItem(LANGUAGE_STORAGE_KEY, "en");
  });

  it("uses the selected theme background instead of a hardcoded dark style", async () => {
    setCodeBlockPreferences({
      theme: "oneLight",
      showLineNumbers: false,
      wrapLongLines: false,
    });
    const { container } = renderCodeBlock("const value = 1;", "js");
    const oneLightBackground = getCodeBlockThemeBackground(
      getCodeBlockTheme("oneLight"),
    );

    expect(oneLightBackground).toBeTruthy();
    const colorProbe = document.createElement("div");
    colorProbe.style.backgroundColor = oneLightBackground!;
    await waitFor(() => {
      expect(
        (container.querySelector(".md-code-block") as HTMLElement | null)?.style
          .backgroundColor,
      ).toBe(colorProbe.style.backgroundColor);
      expect(container.innerHTML).not.toMatch(/background:\s*#1f2937/);
    });
  });

  it("honors line-number and wrap preferences for highlighted blocks", async () => {
    setCodeBlockPreferences({
      theme: "dracula",
      showLineNumbers: true,
      wrapLongLines: true,
    });
    const { container } = renderCodeBlock(
      "print('hello')\nprint('world')",
      "python",
    );

    await waitFor(() => {
      expect(container.innerHTML).toMatch(/react-syntax-highlighter-line-number/);
      expect(container.innerHTML).toMatch(
        /<pre[^>]*style="[^"]*white-space:\s*pre-wrap[^"]*"/,
      );
    });
  });

  it("honors line-number and wrap preferences for plain text", async () => {
    setCodeBlockPreferences({
      theme: "oneDark",
      showLineNumbers: true,
      wrapLongLines: true,
    });
    const { container } = renderCodeBlock(
      "plain text line\nanother line",
      "text",
    );

    await waitFor(() => {
      expect(container.innerHTML).toMatch(/react-syntax-highlighter-line-number/);
      expect(container.innerHTML).toMatch(
        /<pre[^>]*style="[^"]*white-space:\s*pre-wrap[^"]*"/,
      );
      expect(container.innerHTML).not.toMatch(/unknown language/i);
    });
  });

  it("keeps long lines horizontally scrollable when wrapping is disabled", async () => {
    setCodeBlockPreferences({
      theme: "dracula",
      showLineNumbers: false,
      wrapLongLines: false,
    });
    const { container } = renderCodeBlock(
      "const veryLongLine = 'this should stay on one line and scroll instead of wrapping';",
      "javascript",
    );

    await waitFor(() => {
      expect(container.innerHTML).toMatch(
        /<pre[^>]*style="[^"]*overflow-x:\s*auto[^"]*"/,
      );
      expect(container.innerHTML).not.toMatch(
        /<pre[^>]*style="[^"]*white-space:\s*pre-wrap[^"]*"/,
      );
    });
  });

  it("breaks long unbroken tokens when wrapping is enabled", async () => {
    setCodeBlockPreferences({
      theme: "oneLight",
      showLineNumbers: false,
      wrapLongLines: true,
    });
    const { container } = renderCodeBlock("a".repeat(200), "javascript");

    await waitFor(() => {
      expect(container.innerHTML).toMatch(
        /<pre[^>]*style="[^"]*word-wrap:\s*break-word[^"]*"/,
      );
      expect(container.innerHTML).toMatch(
        /<code[^>]*style="[^"]*word-wrap:\s*break-word[^"]*"/,
      );
    });
  });

  it("does not let line-number flex wrappers defeat overflow wrapping", async () => {
    setCodeBlockPreferences({
      theme: "oneLight",
      showLineNumbers: true,
      wrapLongLines: true,
    });
    const { container } = renderCodeBlock(
      `${"a".repeat(200)} tail`,
      "javascript",
    );

    await waitFor(() => {
      expect(container.innerHTML).toMatch(
        /react-syntax-highlighter-line-number/,
      );
    });
    const code = container.querySelector("code");
    expect(code).not.toBeNull();
    expect(code!.innerHTML).not.toMatch(
      /<span[^>]*style="[^"]*display:\s*flex[^"]*"/,
    );
  });

  describe("lazy and deferred highlighting", () => {
    const originalIO = globalThis.IntersectionObserver;

    afterEach(() => {
      globalThis.IntersectionObserver = originalIO;
    });

    it("renders plain <pre><code> synchronously before highlighting asynchronously", async () => {
      setCodeBlockPreferences({
        theme: "oneDark",
        showLineNumbers: false,
        wrapLongLines: false,
      });
      const { container } = renderCodeBlock("def hello():\n  return 1", "python");

      // Synchronously after first commit: plain <pre><code>, no Prism token spans.
      const pre = container.querySelector("pre.md-code-block__pre");
      expect(pre).not.toBeNull();
      expect(pre!.textContent).toBe("def hello():\n  return 1");
      expect(container.querySelector(".token")).toBeNull();

      // After idle callback runs: PrismLight highlights tokens.
      await waitFor(() => {
        expect(container.querySelector(".token")).not.toBeNull();
      });
    });

    it("defers highlighting off-screen blocks until IntersectionObserver reports intersection", async () => {
      let observerCallback: IntersectionObserverCallback | null = null;
      const observe = vi.fn();
      const disconnect = vi.fn();

      globalThis.IntersectionObserver = class MockIntersectionObserver {
        constructor(cb: IntersectionObserverCallback) {
          observerCallback = cb;
        }
        observe = observe;
        disconnect = disconnect;
        unobserve = vi.fn();
        takeRecords = () => [];
        root = null;
        rootMargin = "";
        thresholds = [];
      } as unknown as typeof IntersectionObserver;

      setCodeBlockPreferences({
        theme: "oneDark",
        showLineNumbers: false,
        wrapLongLines: false,
      });
      const { container } = renderCodeBlock("const x = 42;", "javascript");

      expect(observe).toHaveBeenCalledTimes(1);
      expect(container.querySelector("pre.md-code-block__pre")).not.toBeNull();

      // Off-screen: non-intersecting entry keeps it plain.
      await act(async () => {
        observerCallback?.(
          [{ isIntersecting: false } as IntersectionObserverEntry],
          {} as IntersectionObserver,
        );
        await new Promise((resolve) => setTimeout(resolve, 25));
      });
      expect(container.querySelector("pre.md-code-block__pre")).not.toBeNull();
      expect(container.querySelector(".token")).toBeNull();

      // Near viewport: intersecting entry triggers idle highlighting.
      act(() => {
        observerCallback?.(
          [{ isIntersecting: true } as IntersectionObserverEntry],
          {} as IntersectionObserver,
        );
      });
      await waitFor(() => {
        expect(container.querySelector(".token")).not.toBeNull();
      });
    });

    it("keeps only the short eager language set registered upfront and lazy-loads others", async () => {
      expect(EAGER_PRISM_LANGUAGES.length).toBeLessThanOrEqual(20);
      expect(EAGER_PRISM_LANGUAGES).toEqual(
        expect.arrayContaining([
          "python",
          "javascript",
          "typescript",
          "bash",
          "json",
          "latex",
          "markdown",
        ]),
      );
      expect(EAGER_PRISM_LANGUAGES).not.toContain("yaml");
      expect(resolvePrismLanguage("py")).toBe("python");
      expect(resolvePrismLanguage("js")).toBe("javascript");
      expect(resolvePrismLanguage("ts")).toBe("typescript");
      expect(resolvePrismLanguage("tex")).toBe("latex");
      expect(resolvePrismLanguage("md")).toBe("markdown");
      expect(resolvePrismLanguage("sh")).toBe("bash");
      expect(resolvePrismLanguage("yml")).toBe("yaml");

      setCodeBlockPreferences({
        theme: "oneDark",
        showLineNumbers: false,
        wrapLongLines: false,
      });
      const { container } = renderCodeBlock("key: value\nlist:\n  - item", "yml");
      expect(container.querySelector("pre.md-code-block__pre")).not.toBeNull();
      await waitFor(() => {
        expect(container.querySelector(".token")).not.toBeNull();
      });
    });

    it("falls back to the full Prism build for unregistered languages once visible", async () => {
      let observerCallback: IntersectionObserverCallback | null = null;
      globalThis.IntersectionObserver = class MockIntersectionObserver {
        constructor(cb: IntersectionObserverCallback) {
          observerCallback = cb;
        }
        observe = vi.fn();
        disconnect = vi.fn();
        unobserve = vi.fn();
        takeRecords = () => [];
        root = null;
        rootMargin = "";
        thresholds = [];
      } as unknown as typeof IntersectionObserver;

      setCodeBlockPreferences({
        theme: "oneDark",
        showLineNumbers: false,
        wrapLongLines: false,
      });
      // "julia" is not in EAGER_LANGUAGES or LAZY_LANGUAGE_LOADERS.
      const { container } = renderCodeBlock(
        "function greet(name)\n  println(name)\nend",
        "julia",
      );

      // Off-screen: plain <pre><code>, no tokens.
      expect(container.querySelector("pre.md-code-block__pre")).not.toBeNull();
      expect(container.querySelector(".token")).toBeNull();

      // Becomes visible: lazily loads full Prism and highlights tokens.
      act(() => {
        observerCallback?.(
          [{ isIntersecting: true } as IntersectionObserverEntry],
          {} as IntersectionObserver,
        );
      });
      await waitFor(() => {
        expect(container.querySelector(".token")).not.toBeNull();
      });
    });

    it("reserves matching em-based line-number gutter width on plain first paint and highlighted paint", async () => {
      let observerCallback: IntersectionObserverCallback | null = null;
      globalThis.IntersectionObserver = class MockIntersectionObserver {
        constructor(cb: IntersectionObserverCallback) {
          observerCallback = cb;
        }
        observe = vi.fn();
        disconnect = vi.fn();
        unobserve = vi.fn();
        takeRecords = () => [];
        root = null;
        rootMargin = "";
        thresholds = [];
      } as unknown as typeof IntersectionObserver;

      setCodeBlockPreferences({
        theme: "oneDark",
        showLineNumbers: true,
        wrapLongLines: false,
      });
      const tenLines = Array.from({ length: 10 }, (_, i) => `line ${i + 1}`).join(
        "\n",
      );
      const { container } = renderCodeBlock(tenLines, "python");

      await waitFor(() => {
        const pre = container.querySelector(
          "pre.md-code-block__pre",
        ) as HTMLElement | null;
        // 10 lines -> 2 digits -> minWidth 2.25em + paddingRight 1em = 3.25em beyond base 1rem padding.
        expect(pre?.style.paddingLeft).toContain("3.25em");
      });
      const pre = container.querySelector(
        "pre.md-code-block__pre",
      ) as HTMLElement | null;
      expect(pre).not.toBeNull();
      expect(pre!.style.paddingLeft).not.toContain("ch");
      expect(pre!.style.paddingLeft).toContain("1rem");

      act(() => {
        observerCallback?.(
          [{ isIntersecting: true } as IntersectionObserverEntry],
          {} as IntersectionObserver,
        );
      });

      await waitFor(() => {
        const lineNumber = container.querySelector(
          ".react-syntax-highlighter-line-number",
        ) as HTMLElement | null;
        expect(lineNumber).not.toBeNull();
        expect(lineNumber!.style.boxSizing).toBe("content-box");
        expect(lineNumber!.style.minWidth).toBe("2.25em");
        expect(lineNumber!.style.paddingRight).toBe("1em");
      });
    });
  });
});
