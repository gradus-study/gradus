// Modified by the Gradus project, 2026.
import { expect, test, type Page } from "@playwright/test";
import { answers, ask, scenario, wholeAnswer } from "./fixtures/chat";

const main = (page: Page) => page.getByRole("main");
const titleButton = (page: Page, title: string) => main(page).getByRole("button", { name: title, exact: true });
const titleField = (page: Page) => page.getByRole("textbox", { name: "Session title" });
const headerActions = ["Find in this conversation", "Note", "Activity", "Conversation actions"];

async function giveAccountCourses(page: Page): Promise<void> {
  await page.route(/\/api\/courses(?:\?.*)?$/, (route) =>
    route.fulfill({
      json: {
        courses: [
          {
            course_id: "course-header-audit",
            discipline: "mathematics",
            discipline_sub: "",
            canonical_name: "Algebra",
            aliases: [],
            path_id: "path-header-audit",
            path_status: "final",
            kind: "course",
            books: [],
            status: "active",
            origin: "student",
            revision: 1,
            created_at: 0,
            updated_at: 0,
            outline_prompted_at: null,
          },
        ],
      },
    }),
  );
}

/** A conversation, which the app names "About SCENARIO". Returns that title. */
async function converse(page: Page, name: string): Promise<string> {
  await page.goto("/chat");
  await ask(page, `case:${name}`);
  await expect(answers(page)).toHaveText(wholeAnswer(name));
  await expect(titleButton(page, `About ${name}`)).toBeVisible();
  return `About ${name}`;
}

test("a long title never covers the buttons beside it, and they all stay on the screen", async ({ page }) => {
  const title = await converse(page, scenario("long-title"));
  const long = "A Long English Chat Title That Must Stay Readable ทดสอบการแสดงผลภาษาไทย และอีกมากมาย";
  await titleButton(page, title).dblclick();
  await titleField(page).fill(long);
  await titleField(page).press("Enter");

  for (const width of [320, 390, 820, 1440]) {
    await page.setViewportSize({ width, height: 844 });
    const shown = titleButton(page, long);
    await expect(shown).toBeInViewport({ ratio: 1 });
    // The layout settles after a resize, so each comparison is repeated until it holds.
    await expect(async () => {
      const box = (await shown.boundingBox())!;
      for (const name of headerActions) {
        const button = main(page).getByRole("button", { name, exact: true });
        await expect(button).toBeInViewport({ ratio: 1 });
        const beside = (await button.boundingBox())!;
        expect(box.x + box.width, `title and ${name} at ${width}px`).toBeLessThanOrEqual(beside.x);
      }
    }).toPass({ timeout: 5_000 });
  }
});

test("an account with courses keeps the chat title readable and its four actions on one row", async ({ page }) => {
  await giveAccountCourses(page);
  const title = await converse(page, scenario("courses-header"));
  const long = "A Long English Chat Title That Must Stay Readable";
  await titleButton(page, title).dblclick();
  await titleField(page).fill(long);
  await titleField(page).press("Enter");

  for (const width of [320, 390, 820, 1440]) {
    await page.setViewportSize({ width, height: 844 });
    const shown = titleButton(page, long);
    await expect(shown).toBeVisible();
    await expect(async () => {
      const titleBox = (await shown.boundingBox())!;
      const picker = main(page).locator("[data-course-entry]");
      await expect(picker).toBeVisible();
      const pickerBox = (await picker.boundingBox())!;
      const firstAction = main(page).getByRole("button", { name: headerActions[0], exact: true });
      const firstActionBox = (await firstAction.boundingBox())!;
      expect(pickerBox.x + pickerBox.width, `course picker and actions at ${width}px`).toBeLessThanOrEqual(firstActionBox.x);
      for (const name of headerActions) {
        const action = main(page).getByRole("button", { name, exact: true });
        await expect(action).toBeInViewport({ ratio: 1 });
        const actionBox = (await action.boundingBox())!;
        expect(titleBox.x + titleBox.width, `title and ${name} at ${width}px`).toBeLessThanOrEqual(actionBox.x);
        if (width === 820) {
          expect(Math.abs(titleBox.y - actionBox.y), `${name} stays on the title row at ${width}px`).toBeLessThanOrEqual(1);
        }
      }
      if (width <= 390) {
        const titleText = shown.locator("span.truncate");
        const textBox = (await titleText.boundingBox())!;
        expect(textBox.width, `the title keeps room for several characters at ${width}px`).toBeGreaterThanOrEqual(48);
      }
    }).toPass({ timeout: 5_000 });
  }
});

test("Enter saves a new title and Escape keeps the old one", async ({ page }) => {
  const title = await converse(page, scenario("rename"));
  await titleButton(page, title).dblclick();
  await titleField(page).fill("Never saved");
  await titleField(page).press("Escape");
  await expect(titleButton(page, title)).toBeVisible();

  await main(page).getByRole("button", { name: "Conversation actions" }).click();
  await page.getByRole("menuitem", { name: "Rename chat" }).click();
  await titleField(page).fill(`${title}, renamed`);
  await titleField(page).press("Enter");
  await expect(titleButton(page, `${title}, renamed`)).toBeVisible();
  await page.reload();
  await expect(titleButton(page, `${title}, renamed`)).toBeVisible();
});
