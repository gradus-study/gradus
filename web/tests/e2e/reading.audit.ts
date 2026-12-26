// MIT-licensed project file (not derived from DeepTutor sources).
// Reading a PDF the student uploaded to a library, in the real app.
import { expect, test, type Page } from "@playwright/test";
import { scenario } from "./fixtures/chat";
import { makePdf } from "./fixtures/pdf";

const PAGES = 12;
const pdf = (title: string) => ({
  name: `${title}.pdf`,
  mimeType: "application/pdf",
  buffer: makePdf(title, PAGES),
});
const pageNumber = (page: Page) => page.getByRole("textbox", { name: "Page number" });
const heading = (page: Page, title: string, number: number) => page.getByText(`${title}, page ${number}`, { exact: true });

/** Puts a book in a library of its own, without the upload dialog, and opens it. */
async function openBook(page: Page, title: string): Promise<void> {
  await page.goto("/knowledge-bases");
  // The backend refuses when a permission check takes over a second, as it can on a busy machine.
  const create = () =>
    page.request.post("/api/knowledge-bases", {
      headers: { origin: new URL(page.url()).origin },
      multipart: { name: title, files: pdf(title) },
    });
  let created = await create();
  for (let retry = 0; retry < 5 && created.status() === 403; retry += 1) {
    await page.waitForTimeout(2_000);
    created = await create();
  }
  expect(created.ok(), await created.text()).toBe(true);
  await page.reload();
  await page.getByRole("button", { name: `${title}, ${title}` }).click();
  // On a freshly loaded page the address is rewritten twice, and a click on Read before the second time is lost.
  await expect(page).toHaveURL(/[?&]book=.*[?&]dt_workspace=/);
  await page.getByRole("link", { name: "Read", exact: true }).click();
  await expect(pageNumber(page)).toHaveValue("1");
}

async function showOriginal(page: Page, title: string): Promise<void> {
  await page.getByRole("button", { name: "Current: reflowed. Click to switch to the original." }).click();
  await expect(heading(page, title, 1)).toBeInViewport();
}

test("a PDF uploaded to a new library opens, and its pages turn", async ({ page }) => {
  const title = scenario("lamps");
  await page.goto("/knowledge-bases");
  // An empty page offers it twice.
  await page.getByRole("button", { name: "New knowledge base" }).first().click();
  const naming = page.getByRole("dialog", { name: "New knowledge base" });
  await naming.getByRole("textbox", { name: "Name" }).fill(title);
  await naming.getByRole("button", { name: "Create" }).click();
  await page.getByRole("tab", { name: title }).click();
  await page.getByRole("tabpanel").getByRole("button", { name: "Upload" }).click();
  const upload = page.getByRole("dialog", { name: "Upload" });
  await upload.locator('input[type="file"]').first().setInputFiles(pdf(title));
  await upload.getByRole("button", { name: "Upload", exact: true }).click();

  await page.getByRole("tabpanel").getByRole("button", { name: title }).click();
  await expect(page).toHaveURL(/[?&]book=/);
  await page.getByRole("link", { name: "Read", exact: true }).click();
  await showOriginal(page, title);
  await expect(page.getByText(`Page 1 of ${PAGES}`)).toBeVisible();

  await page.getByRole("button", { name: "Next page" }).click();
  await expect(heading(page, title, 2)).toBeInViewport();
  await expect(pageNumber(page)).toHaveValue("2");

  await pageNumber(page).fill("9");
  await pageNumber(page).press("Enter");
  await expect(heading(page, title, 9)).toBeInViewport();

  await page.getByRole("button", { name: "Previous page" }).click();
  await expect(heading(page, title, 8)).toBeInViewport();
  await expect(pageNumber(page)).toHaveValue("8");
});

test("zooming keeps the line the student is reading on the screen", async ({ page }) => {
  const title = scenario("zoom");
  await openBook(page, title);
  await showOriginal(page, title);
  await pageNumber(page).fill("6");
  await pageNumber(page).press("Enter");
  const line = page.getByText("Line 6 of page 6.", { exact: true });
  await line.evaluate(element => element.scrollIntoView({ block: "center" }));
  const before = (await line.boundingBox())!;

  for (const [button, zoom] of [
    ["Zoom in", "125%"],
    ["Zoom in", "150%"],
    ["Zoom out", "125%"],
  ]) {
    await page.getByRole("button", { name: button }).click();
    await expect(page.getByText(zoom, { exact: true })).toBeVisible();
    await expect(line).toBeInViewport();
    await expect(pageNumber(page)).toHaveValue("6");
  }
  await line.hover();
  await page.keyboard.down("Control");
  await page.mouse.wheel(0, -100);
  await page.keyboard.up("Control");
  await expect(page.getByText("150%", { exact: true })).toBeVisible();
  await expect(line).toBeInViewport();
  expect((await line.boundingBox())!.width).toBeGreaterThan(before.width * 1.2);
});

test("a page zoomed wider than the screen can be scrolled to both its edges", async ({ page }) => {
  const title = scenario("wide");
  await openBook(page, title);
  await showOriginal(page, title);
  for (let press = 0; press < 4; press += 1) await page.getByRole("button", { name: "Zoom in" }).click();
  await expect(page.getByText("200%", { exact: true })).toBeVisible();

  const area = page.locator("[data-reader-pdf-surface]");
  const sheet = area.locator('[data-reader-unit="1"]');
  const visible = (await area.boundingBox())!;
  await expect.poll(async () => (await sheet.boundingBox())!.width).toBeGreaterThan(visible.width);
  await area.evaluate(element => element.scrollTo({ left: 0 }));
  await expect.poll(async () => (await sheet.boundingBox())!.x).toBeGreaterThanOrEqual(visible.x);
  await area.evaluate(element => element.scrollTo({ left: element.scrollWidth }));
  await expect
    .poll(async () => {
      const box = (await sheet.boundingBox())!;
      return box.x + box.width;
    })
    .toBeLessThanOrEqual(visible.x + visible.width);
});

test("on a phone the top bar goes away while reading on and comes back when scrolling up", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openBook(page, scenario("phone"));
  const topBar = page.locator("[data-reader-header]");
  await expect(topBar).toBeInViewport();

  await page.getByRole("article", { name: "Page 1" }).hover();
  await page.mouse.wheel(0, 300);
  await expect(topBar).not.toBeInViewport();
  await page.mouse.wheel(0, -100);
  await expect(topBar).toBeInViewport();
});
