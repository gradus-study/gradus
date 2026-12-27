// MIT-licensed project file (not derived from DeepTutor sources).
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import RichMarkdownRenderer from "@/components/common/RichMarkdownRenderer";
import SimpleMarkdownRenderer from "@/components/common/SimpleMarkdownRenderer";

const SAMPLE_CODE = "```ts\nconst x = 1;\nconst y = 2;\n```";

describe("markdown renderer multiline code fallback", () => {
  it("renders a static preformatted code block when RichMarkdownRenderer has enableCode=false", () => {
    const { container } = render(
      <RichMarkdownRenderer content={SAMPLE_CODE} enableCode={false} />,
    );
    const code = container.querySelector("pre code");
    expect(code).not.toBeNull();
    expect(code?.textContent).toContain("const x = 1;");
    expect(code?.textContent).toContain("const y = 2;");
    expect(container.querySelector("pre")?.parentElement?.className).toContain(
      "bg-[#1f2937]",
    );
  });

  it("renders a static preformatted code block in SimpleMarkdownRenderer", () => {
    const { container } = render(
      <SimpleMarkdownRenderer content={SAMPLE_CODE} />,
    );
    const code = container.querySelector("pre code");
    expect(code).not.toBeNull();
    expect(code?.textContent).toContain("const x = 1;");
    expect(code?.textContent).toContain("const y = 2;");
    expect(container.querySelector("pre")?.parentElement?.className).toContain(
      "bg-[#1f2937]",
    );
  });
});
