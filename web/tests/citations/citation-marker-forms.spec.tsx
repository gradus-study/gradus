// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import AssistantResponse from "@/components/common/AssistantResponse";

describe("citation marker forms", () => {
  it("emphasises the entry every numbered marker form names", async () => {
    // The display layer accepts a bare number or a `web-`/`rag-`/`code-`/`src-`
    // prefix (`web/lib/markdown-display.ts:383`). All five spellings name the
    // same numbered entry, so all five flash entry 3.
    for (const marker of ["3", "web-3", "rag-3", "src-3", "code-3"]) {
      const view = render(
        <AssistantResponse
          content={
            `A claim [${marker}](#references "citation").\n\n` +
            "## References\n\n- [3] Third source\n"
          }
        />,
      );
      const link = await screen.findByRole("link", {
        name: marker.replace("-", ""),
      });
      fireEvent.click(link);
      expect(
        document.querySelector(".citation-entry-emphasis")?.textContent,
      ).toContain("[3] Third source");
      view.unmount();
    }
  });

  it("never reads a research marker as a numbered entry", async () => {
    // `CIT-…`/`PLAN-…` write their own `ref-cit-…` anchor
    // (`deeptutor/agents/research/pipeline.py:1422-1458`); they are not
    // reference-entry numbers, so an answer that also has a `[1]` entry must
    // not flash it.
    render(
      <AssistantResponse
        content={
          'Copied evidence [CIT-1-01](#references "citation") and a numbered ' +
          'claim [1](#references "citation").\n\n## References\n\n' +
          "- [1] First source\n"
        }
      />,
    );

    const research = await screen.findByRole("link", { name: "CIT-1-01" });
    fireEvent.click(research);
    expect(document.querySelector(".citation-entry-emphasis")).toBeNull();

    const numbered = screen.getByRole("link", { name: "1" });
    fireEvent.click(numbered);
    expect(
      document.querySelector(".citation-entry-emphasis")?.textContent,
    ).toContain("[1] First source");
  });

  it("finds entries written as paragraphs, table rows and definitions", async () => {
    // Most reference lists are markdown, but the renderer also passes raw
    // HTML through. Any block that starts with `[N]` is an entry, whatever
    // its tag.
    const shapes = [
      { tag: "p", html: "<p>[1] Paragraph source</p>" },
      {
        tag: "tr",
        html: "<table><tbody><tr><td>[1] Table row source</td></tr></tbody></table>",
      },
      { tag: "dd", html: "<dl><dd>[1] Definition source</dd></dl>" },
    ];
    for (const { tag, html } of shapes) {
      const view = render(
        <AssistantResponse
          content={
            'A claim [1](#references "citation").\n\n## References\n\n' +
            `${html}\n`
          }
        />,
      );
      const link = await screen.findByRole("link", { name: "1" });
      const entry = await waitFor(() => {
        const element = Array.from(
          document.querySelectorAll<HTMLElement>(tag),
        ).find((candidate) =>
          (candidate.textContent || "").trim().startsWith("[1]"),
        );
        expect(element).toBeDefined();
        return element as HTMLElement;
      });

      fireEvent.click(link);
      expect(document.querySelector(".citation-entry-emphasis")).toBe(entry);
      view.unmount();
    }
  });

  it("does not read a longer entry number as the marker itself", async () => {
    // `[1]` must stop at its own entry: a long entry 1 title must not lose to
    // the shortest block starting with `[1]`, and `[10]`/`[11]` are their own
    // entries rather than `[1]` matches.
    const expectations = [
      [
        "1",
        "[1] A first source with a considerably longer title than the tenth",
      ],
      ["10", "[10] Tenth source"],
      ["11", "[11] Eleventh source"],
    ] as const;
    for (const [name, text] of expectations) {
      const view = render(
        <AssistantResponse
          content={
            `Claims [${name}](#references "citation").\n\n` +
            "## References\n\n" +
            "- [1] A first source with a considerably longer title than the tenth\n" +
            "- [2] Second source\n" +
            "- [10] Tenth source\n" +
            "- [11] Eleventh source\n"
          }
        />,
      );
      fireEvent.click(await screen.findByRole("link", { name }));
      const emphasised = document.querySelector(".citation-entry-emphasis");
      expect(emphasised?.textContent).toBe(text);
      view.unmount();
    }
  });

  it("keeps a middle click away from the entry jump", async () => {
    render(
      <AssistantResponse
        content={
          'A claim [3](#references "citation").\n\n## References\n\n' +
          "- [3] Third source\n"
        }
      />,
    );
    const link = await screen.findByRole("link", { name: "3" });

    const middle = new MouseEvent("auxclick", {
      bubbles: true,
      cancelable: true,
      button: 1,
    });
    fireEvent(link, middle);
    expect(middle.defaultPrevented).toBe(false);
    expect(document.querySelector(".citation-entry-emphasis")).toBeNull();

    // The same handler still jumps for a plain click, so the middle button
    // was skipped by the guard rather than by a dead listener.
    fireEvent.click(link);
    expect(
      document.querySelector(".citation-entry-emphasis")?.textContent,
    ).toContain("[3] Third source");
  });
});
