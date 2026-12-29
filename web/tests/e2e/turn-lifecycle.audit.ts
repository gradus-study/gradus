// Modified by the Gradus project, 2026.
// What a student does in every session: ask, read the answer as it comes, stop it, lose the connection, open
// another conversation. The scripted questions are explained in fixtures/chat.ts.
import { expect, test } from "@playwright/test";
import {
  answers,
  ask,
  count,
  release,
  scenario,
  stop,
  timesAsked,
  useLearningMode,
  wholeAnswer,
} from "./fixtures/chat";

test("the answer appears while it is written and is still there after a reload", async ({ page }) => {
  const name = scenario("normal");
  await page.goto("/chat");
  await ask(page, `case:${name}:hold`);

  await expect(answers(page)).toHaveText(`Opening of ${name}.`);
  await expect(stop(page)).toBeVisible();
  await release(name);
  await expect(answers(page)).toHaveText(wholeAnswer(name));
  await expect(stop(page)).toBeHidden();

  await page.reload();
  await expect(answers(page)).toHaveText(wholeAnswer(name));
});

// The tutor plans first and hands over the answer in one piece, so there is no opening to wait for.
test("in learning mode the tutor answers, and the answer is still there after a reload", async ({ page }) => {
  const name = scenario("learning");
  await page.goto("/chat");
  await useLearningMode(page);
  await ask(page, `case:${name}:hold`);

  await expect.poll(() => timesAsked(name)).toBe(1);
  // Only the tutor plans; an ordinary chat would go straight to the answer.
  expect(await count("planned", name)).toBeGreaterThan(0);
  await expect(stop(page)).toBeVisible();
  await release(name);
  await expect(answers(page)).toHaveText(wholeAnswer(name));
  await expect(stop(page)).toBeHidden();

  await page.reload();
  await expect(answers(page)).toHaveText(wholeAnswer(name));
});

test("stopping keeps what was written, also after a reload, and the next question is answered", async ({ page }) => {
  const [stopped, next] = [scenario("stopped"), scenario("after-stop")];
  let confirmStopped: () => void = () => {};
  const stoppedOnServer = new Promise<void>(resolve => {
    confirmStopped = resolve;
  });
  await page.routeWebSocket(/\/ws(\?|$)/, socket => {
    const server = socket.connectToServer();
    server.onMessage(message => {
      const event = JSON.parse(String(message)) as {
        type?: string;
        metadata?: { status?: string };
      };
      if (event.type === "done" && event.metadata?.status === "cancelled") {
        confirmStopped();
      }
      socket.send(message);
    });
  });
  await page.goto("/chat");
  await ask(page, `case:${stopped}:hold`);
  await expect(answers(page)).toHaveText(`Opening of ${stopped}.`);

  await stop(page).click();
  await expect(stop(page)).toBeHidden();
  await expect(page.getByRole("status").filter({ hasText: /^Stopped$/ })).toBeVisible();
  await stoppedOnServer;
  await release(stopped);
  for (const reload of [false, true]) {
    if (reload) await page.reload();
    await expect(answers(page)).toHaveText(`Opening of ${stopped}.`);
    await expect(page.getByRole("status").filter({ hasText: /^Stopped$/ })).toBeVisible();
    await expect(stop(page)).toBeHidden();
  }

  await ask(page, `case:${next}`);
  await expect(answers(page).last()).toHaveText(wholeAnswer(next));
  await expect(page.getByText(`Ending of ${stopped}.`)).toHaveCount(0);
});

test("an answer that goes on while the connection is down arrives whole, once", async ({ page }) => {
  const name = scenario("reconnect");
  const drops: Array<() => Promise<void>> = [];
  let refuse = false;
  await page.routeWebSocket(/\/ws(\?|$)/, async socket => {
    if (refuse) return socket.close();
    const server = socket.connectToServer();
    // Both ends, as when a network goes away: closing one leaves the other open.
    drops.push(async () => {
      await server.close();
      await socket.close();
    });
  });
  await page.goto("/chat");
  await ask(page, `case:${name}:hold`);
  await expect(answers(page)).toHaveText(`Opening of ${name}.`);

  const connections = drops.length;
  refuse = true;
  for (const drop of drops) await drop();
  await release(name);
  await expect.poll(() => count("written", name)).toBe(1);
  await expect(answers(page)).toHaveText(`Opening of ${name}.`);
  refuse = false;

  await expect(answers(page)).toHaveText(wholeAnswer(name));
  expect(drops.length).toBeGreaterThan(connections);
  expect(await timesAsked(name)).toBe(1);
});

test("reloading in the middle of an answer picks it up again", async ({ page }) => {
  const name = scenario("reload");
  await page.goto("/chat");
  await ask(page, `case:${name}:hold`);
  await expect(answers(page)).toHaveText(`Opening of ${name}.`);

  await page.reload();
  await expect(answers(page)).toHaveText(`Opening of ${name}.`);
  await release(name);
  await expect(answers(page)).toHaveText(wholeAnswer(name));
  expect(await timesAsked(name)).toBe(1);
});

test("two conversations keep their own answers while both are written", async ({ page }) => {
  const [first, second] = [scenario("first"), scenario("second")];
  await page.goto("/chat");
  await ask(page, `case:${first}:hold`);
  await expect(answers(page)).toHaveText(`Opening of ${first}.`);
  await expect(page).toHaveURL(/\/chat\/./);
  const firstPath = new URL(page.url()).pathname;

  await page.getByRole("link", { name: "New chat" }).click();
  await expect(answers(page)).toHaveCount(0);
  await ask(page, `case:${second}:hold`);
  await expect(answers(page)).toHaveText(`Opening of ${second}.`);
  await release(first);
  await release(second);
  await expect(answers(page)).toHaveText(wholeAnswer(second));

  await page.getByRole("region", { name: "Chats" }).locator(`a[href^="${firstPath}"]`).click();
  await expect(answers(page)).toHaveText(wholeAnswer(first));
});

test("a second tab on the same conversation shows the same answer", async ({ page, context }) => {
  const name = scenario("two-tabs");
  await page.goto("/chat");
  await ask(page, `case:${name}:hold`);
  await expect(answers(page)).toHaveText(`Opening of ${name}.`);
  await expect(page).toHaveURL(/\/chat\/./);

  const other = await context.newPage();
  await other.goto(page.url());
  await expect(answers(other)).toHaveText(`Opening of ${name}.`);
  await release(name);
  for (const tab of [page, other]) {
    await expect(answers(tab)).toHaveText(wholeAnswer(name));
    await expect(tab.getByRole("button", { name: "Resend" })).toHaveCount(0);
  }
  expect(await timesAsked(name)).toBe(1);
});

test("the answer goes on once the student has replied to the model's question", async ({ page }) => {
  const name = scenario("question");
  await page.goto("/chat");
  await ask(page, `case:${name}:ask`);

  await page.getByRole("button", { name: `The start of ${name}` }).click();
  await page.getByRole("button", { name: "Submit", exact: true }).click();

  await expect(answers(page).last()).toHaveText(`You chose The start of ${name}. ${wholeAnswer(name)}`);
  await expect(stop(page)).toBeHidden();
});
