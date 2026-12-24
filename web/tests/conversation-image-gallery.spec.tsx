// MIT-licensed project file (not derived from DeepTutor sources).

import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import AssistantResponse from "@/components/common/AssistantResponse";
import { initI18n } from "@/i18n/init";

initI18n("en");

const FIRST = "data:image/png;base64,AAAA";
const SECOND = "data:image/png;base64,BBBB";

describe("conversation image gallery", () => {
  it("opens a Markdown image in the reader image viewer", () => {
    render(
      <AssistantResponse content={`Here it is.\n\n![Figure one](${FIRST})`} />,
    );

    fireEvent.click(
      screen.getByRole("button", {
        name: "View full-size image: Figure one",
      }),
    );

    const dialog = screen.getByRole("dialog", { name: "Image viewer" });
    expect(
      within(dialog).getByRole("img", { name: "Figure one" }),
    ).toHaveAttribute("src", FIRST);
  });

  it("switches between every image in the same message", () => {
    render(
      <AssistantResponse
        content={`First:\n\n![Figure one](${FIRST})\n\nSecond:\n\n![Figure two](${SECOND})`}
      />,
    );

    fireEvent.click(
      screen.getByRole("button", {
        name: "View full-size image: Figure one",
      }),
    );
    const dialog = screen.getByRole("dialog", { name: "Image viewer" });
    expect(
      within(dialog).getByRole("img", { name: "Figure one" }),
    ).toHaveAttribute("src", FIRST);

    fireEvent.click(within(dialog).getByRole("button", { name: "Next image" }));
    expect(
      within(dialog).getByRole("img", { name: "Figure two" }),
    ).toHaveAttribute("src", SECOND);
  });
});
