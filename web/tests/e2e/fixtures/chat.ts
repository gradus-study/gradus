// MIT-licensed project file (not derived from DeepTutor sources).
// Asking questions in the real app, where only the model is scripted; see tests/e2e/browser_stack.py. A question
// names its scenario: "case:NAME" is answered with "Opening of NAME. Middle of NAME. Ending of NAME.", ":hold"
// makes the answer wait after the opening until the test releases it, and ":ask" makes the model put a question
// to the student first and start its answer with the reply.
import { expect, type Page } from "@playwright/test";

const MODEL_URL = process.env.E2E_MODEL_URL;

export const composer = (page: Page) =>
  page.getByRole("textbox", { name: /^(How can I help you today\?|Ask your tutor .*…)$/ });
export const stop = (page: Page) => page.getByRole("button", { name: "Stop generating" });
export const answers = (page: Page) => page.locator('[data-chat-message-role="assistant"]').getByRole("article");
export const wholeAnswer = (name: string) => `Opening of ${name}. Middle of ${name}. Ending of ${name}.`;

/** A name no other test, browser, retry or earlier run against the same data uses. */
export const scenario = (name: string) => `${name}-${Date.now().toString(36)}`;

export async function ask(page: Page, question: string): Promise<void> {
  const editor = page.locator('[data-main-composer] [contenteditable="true"][role="textbox"]');
  await expect(editor).toBeVisible();
  await editor.fill(question);
  await expect(editor).toHaveText(question);
  await page.getByRole("button", { name: "Send", exact: true }).click();
}

export async function useLearningMode(page: Page): Promise<void> {
  await page.getByRole("button", { name: /^Chat mode: / }).click();
  await page.getByRole("menuitemradio", { name: "Learning mode" }).click();
}

export async function release(name: string): Promise<void> {
  const response = await fetch(`${MODEL_URL}/release/${name}`, { method: "POST" });
  expect(response.ok).toBe(true);
}

/** How many times the model was asked for this answer, wrote it to the end, or planned it for the tutor. */
export async function count(kind: "calls" | "written" | "planned", name: string): Promise<number> {
  const response = await fetch(`${MODEL_URL}/calls`);
  const log = (await response.json()) as Record<typeof kind, string[]>;
  return log[kind].filter(call => call === name).length;
}

export const timesAsked = (name: string) => count("calls", name);
