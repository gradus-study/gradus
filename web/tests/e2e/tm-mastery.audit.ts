// MIT-licensed project file (not derived from DeepTutor sources).
import { expect, test } from "@playwright/test";

const pathId = process.env.TM_MASTERY_E2E_PATH_ID || "";
const userInput = "请讲解数学中的二次函数并示范";

test.skip(!pathId, "TM_MASTERY_E2E_PATH_ID is not set; API E2E remains the browser-free acceptance.");

test("the mastery page sends tm_mastery with the mastery_path workspace", async ({ page }) => {
  const startTurns: Array<Record<string, unknown>> = [];
  page.on("websocket", (socket) => {
    socket.on("framesent", (event) => {
      if (typeof event.payload !== "string") return;
      try {
        const frame = JSON.parse(event.payload) as Record<string, unknown>;
        if (frame.type === "start_turn") startTurns.push(frame);
      } catch {
        // The audit only inspects this one typed command; other frames may be binary.
      }
    });
  });

  // A new conversation in learning mode on the course path, on the chat page.
  await page.goto(`/chat?mode=learning&path=${encodeURIComponent(pathId)}`);
  const composer = page.getByRole("textbox").last();
  await expect(composer).toBeVisible({ timeout: 60_000 });
  await composer.fill(userInput);
  await page.getByRole("button", { name: /^Send$/ }).click();

  await expect(page.getByText("二次函数的定义").first()).toBeVisible({ timeout: 120_000 });
  await expect
    .poll(() => startTurns.find((frame) => frame.capability === "tm_mastery"), {
      timeout: 30_000,
    })
    .toBeTruthy();

  const masteryFrame = startTurns.find((frame) => frame.capability === "tm_mastery")!;
  expect(masteryFrame.workspace_mode).toBe("mastery_path");
  expect(masteryFrame.mastery_path_id).toBe(pathId);
  expect(String(masteryFrame.content || "")).toBe(userInput);
  expect(String(masteryFrame.content || "")).not.toContain("[Workspace Context]");
});
