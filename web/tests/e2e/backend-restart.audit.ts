// MIT-licensed project file (not derived from DeepTutor sources).
// Every other test needs the backend, so this file runs alone, after them; see playwright.config.ts.
import { expect, test } from "@playwright/test";
import { answers, ask, scenario, stop, wholeAnswer } from "./fixtures/chat";

test("an answer cut off by a backend restart keeps what was written and can be retried", async ({ page }) => {
  const name = scenario("restart");
  await page.goto("/chat");
  await ask(page, `case:${name}:hold`);
  await expect(answers(page)).toHaveText(`Opening of ${name}.`);

  const restarted = await fetch(`${process.env.E2E_CONTROL_URL}/restart-backend`, { method: "POST" });
  expect(restarted.ok).toBe(true);

  const interrupted = page.getByRole("main").getByRole("alert").filter({ hasText: "interrupted this turn" });
  for (const reload of [false, true]) {
    if (reload) await page.reload();
    await expect(answers(page)).toHaveText(`Opening of ${name}.`);
    await expect(interrupted).toBeVisible();
    await expect(stop(page)).toBeHidden();
  }

  await fetch(`${process.env.E2E_MODEL_URL}/release/${name}`, { method: "POST" });
  await interrupted.getByRole("button", { name: "Retry" }).click();
  await expect(answers(page).last()).toHaveText(wholeAnswer(name));
  await expect(interrupted).toHaveCount(0);
});
