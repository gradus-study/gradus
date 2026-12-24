// MIT-licensed project file (not derived from DeepTutor sources).
import { act, screen } from "@testing-library/react";
import { hydrateRoot, type Root } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { afterEach, describe, expect, it } from "vitest";

import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { initI18n } from "@/i18n/init";
import {
  LocalReaderFontSizeStore,
  LocalReaderLayoutStore,
  LocalReaderModeStore,
  SynthReaderDataSource,
} from "@/lib/reader";

initI18n("en");

const BOOK_ID = "synth-lighthouse-notes";
const USER_ID = "learner-1";
const REFLOW_LABEL = "Current: reflowed. Click to switch to the original.";
const ORIGINAL_LABEL = "Current: original. Click to switch to reflowed.";
const SCROLL_LABEL = "Current: scrolling. Click to switch to one page at a time.";
const PAGED_LABEL = "Current: one page at a time. Click to switch to scrolling.";

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

describe("reader preference hydration", () => {
  it("server-renders the defaults, then applies stored preferences after hydrating", async () => {
    new LocalReaderModeStore().save(USER_ID, BOOK_ID, "original");
    new LocalReaderLayoutStore().save(USER_ID, BOOK_ID, "paged");
    new LocalReaderFontSizeStore().save(USER_ID, 150);

    const element = (
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={new SynthReaderDataSource()}
        initialPageId="synth-p-1"
        userId={USER_ID}
      />
    );

    // SSR has no storage: it must paint the same defaults a first-time
    // visitor sees, even though this learner has other preferences stored.
    const markup = renderToString(element);
    expect(markup).toContain(REFLOW_LABEL);
    expect(markup).toContain(SCROLL_LABEL);
    expect(markup).toContain("--reader-font-scale:1;");
    expect(markup).not.toContain(ORIGINAL_LABEL);
    expect(markup).not.toContain(PAGED_LABEL);

    container = document.createElement("div");
    container.innerHTML = markup;
    document.body.appendChild(container);

    const consoleError = console.error as unknown as {
      mock: { calls: unknown[][] };
    };
    await act(async () => {
      root = hydrateRoot(container as HTMLDivElement, element);
    });

    const hydrationErrors = consoleError.mock.calls.filter((call) =>
      /hydrat/i.test(call.map(String).join(" ")),
    );
    expect(hydrationErrors).toEqual([]);

    // The stored choices are applied once the client owns the tree.
    const original = await screen.findByRole("button", { name: ORIGINAL_LABEL });
    expect(original).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: PAGED_LABEL })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(
      (container.querySelector(".tm-reader") as HTMLElement).style.getPropertyValue(
        "--reader-font-scale",
      ),
    ).toBe("1.5");
  });
});
