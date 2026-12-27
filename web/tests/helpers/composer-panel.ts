// MIT-licensed project file (not derived from DeepTutor sources).
// Shared Compose tab queries for editor panel tests.

import { screen, waitFor, within } from "@testing-library/react";
import { expect } from "vitest";

import { waitForEditor } from "./composer-editor";

export async function composeTabButton() {
  const panel = await screen.findByRole("dialog", { name: "Viewer panel" });
  return within(panel).findByRole("button", { name: "Compose" });
}

export async function composeEditor() {
  const host = await waitFor(() => {
    const node = document.querySelector("[data-compose-tab-host]");
    expect(node).not.toBeNull();
    return node as HTMLElement;
  });
  const input = await within(host).findByRole("textbox", {}, { timeout: 5000 });
  await waitForEditor(input);
  return input;
}
