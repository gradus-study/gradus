// MIT-licensed project file (not derived from DeepTutor sources).
import { expect, test } from "@playwright/test";
import { answers, ask, count, scenario, wholeAnswer } from "./fixtures/chat";

test("a question asked in a course is answered by the tutor and stays in that course", async ({ page }) => {
  const name = scenario("course");
  const course = `Reading graphs ${name}`;
  await page.goto("/learning/mastery?create=1");
  await page.getByRole("textbox", { name: "Learning goal" }).fill(course);
  await page.getByRole("combobox", { name: "Discipline" }).selectOption("Mathematics");
  const created = page.waitForResponse(
    response => response.url().includes("/api/mastery-paths/topics") && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Start planning the course" }).click();
  const { path_id: id } = (await (await created).json()) as { path_id: string };
  await expect(page).toHaveURL(/\/chat\/./);

  // The student and the model agree on the outline in that conversation; the scripted model cannot.
  const outline = await page.request.put(`/api/mastery-paths/topics/${id}/map`, {
    headers: { origin: new URL(page.url()).origin },
    data: { modules: [{ name: "Graphs", knowledge_points: [{ name: "Slope", kind: "concept", weight: "normal" }] }] },
  });
  expect(outline.ok(), await outline.text()).toBe(true);

  await page.goto(`/chat?mode=learning&path=${id}`);
  await ask(page, `case:${name}`);
  await expect(answers(page)).toHaveText(wholeAnswer(name));
  expect(await count("planned", name)).toBeGreaterThan(0);

  await expect(page).toHaveURL(/\/chat\/./);
  await page.reload();
  await expect(answers(page)).toHaveText(wholeAnswer(name));
  // The sidebar lists it under the course.
  const inCourse = page.getByRole("group", { name: course, exact: true });
  await expect(inCourse.getByRole("link", { name: `About ${name}`, exact: true })).toBeVisible();
});
