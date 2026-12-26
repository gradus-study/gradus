// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { PathTitle } from "@/components/space/learning/PathTitle";

initI18n("en");

describe("PathTitle", () => {
  it("seeds the editor with storedName rather than the derived displayName", () => {
    const onRename = vi.fn(async () => {});
    render(
      <PathTitle
        displayName="Derived Module Title"
        storedName=""
        onRename={onRename}
      />,
    );

    expect(
      screen.getByRole("heading", { name: "Derived Module Title" }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    const input = screen.getByRole("textbox", {
      name: "Topic name",
    }) as HTMLInputElement;
    expect(input.value).toBe("");
  });

  it("does not commit dirty edits on blur, and commits when Enter is pressed", async () => {
    const onRename = vi.fn(async () => {});
    render(
      <PathTitle
        displayName="Calculus"
        storedName="Calculus"
        onRename={onRename}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    const input = screen.getByRole("textbox", { name: "Topic name" });
    fireEvent.change(input, { target: { value: "Real Analysis" } });
    fireEvent.blur(input);

    expect(onRename).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox", { name: "Topic name" })).toBeInTheDocument();

    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(onRename).toHaveBeenCalledWith("Real Analysis"));
    expect(screen.queryByRole("textbox", { name: "Topic name" })).toBeNull();
  });
});
