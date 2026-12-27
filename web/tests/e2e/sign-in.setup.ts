// MIT-licensed project file (not derived from DeepTutor sources).
import { mkdirSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";

import { expect, test } from "@playwright/test";

import { SIGNED_IN_STATE } from "../../playwright.config";

test("a visitor signs in and gets an answer to the first question", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("textbox", { name: "Username" }).fill(process.env.E2E_USERNAME!);
  await page.getByRole("textbox", { name: "Password" }).fill(process.env.E2E_PASSWORD!);
  await page.getByRole("button", { name: "Sign In", exact: true }).click();

  await expect(page).toHaveURL(/\/chat/);
  await expect(page.getByRole("textbox", { name: "How can I help you today?" })).toBeEditable();
  await expect(page.getByRole("button", { name: /^Account menu: / })).toBeVisible();

  // A backend that has just started refuses requests while several pages make it load its tools at once. One page
  // does that here, so that the tests after this one are about the app and not about its first seconds.
  await expect.poll(async () => (await page.request.get("/api/tools")).status()).toBe(200);
  await page.getByRole("textbox", { name: "How can I help you today?" }).fill("case:first-question");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByRole("article")).toHaveText(/Ending of first-question\.$/);

  const state = await page.context().storageState();
  // WebKit does not send Secure cookies to http://localhost.
  for (const cookie of state.cookies) cookie.secure = false;
  mkdirSync(dirname(SIGNED_IN_STATE), { recursive: true });
  writeFileSync(SIGNED_IN_STATE, JSON.stringify(state));
});
