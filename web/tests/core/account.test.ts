// MIT-licensed project file (not derived from DeepTutor sources).
import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { checkAccount } from "../../core/account/account";
import { ApiError } from "../../core/http/errors";
import { listConversations } from "../../core/conversations/list";
import { standInBrowser } from "./stand-ins";

standInBrowser();
const realFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = realFetch;
});
/** A browser takes an address without a host; the stand-in needs a plain object for that. */
const openAt = (pathname: string, search = "") => {
  const origin = "http://localhost";
  const location = { origin, pathname, search, hash: "", href: origin + pathname + search };
  Object.assign(window, { location });
  return location;
};
let asked: string[] = [];
function answer(body: unknown, status = 200) {
  asked = [];
  globalThis.fetch = async (input) => {
    const url = new URL(String(input), "http://localhost");
    url.searchParams.delete("dt_workspace");
    asked.push(url.pathname + url.search);
    return new Response(JSON.stringify(body), { status });
  };
}

test("says who is signed in", async () => {
  answer({ enabled: true, authenticated: true, username: "ada", display_name: "Ada" });
  assert.deepEqual(await checkAccount(), { name: "Ada" });
  assert.deepEqual(asked, ["/api/auth/status"]);
});

test("goes to the sign-in page, and back to this one afterwards", async () => {
  answer({ enabled: true, authenticated: false });
  const location = openAt("/talk", "?a=1");
  void checkAccount().then(() => assert.fail("there is no account"));
  for (let turn = 0; turn < 20 && location.href.endsWith("/talk?a=1"); turn += 1) {
    await new Promise(setImmediate);
  }
  const to = new URL(location.href, "http://localhost");
  assert.equal(to.pathname, "/login");
  assert.match(decodeURIComponent(to.search), /\/talk\?a=1$/);
});

test("a server that cannot be asked says nothing about the account", async () => {
  answer({ detail: "no" }, 500);
  const location = openAt("/talk");
  await assert.rejects(checkAccount(), (error: unknown) =>
    error instanceof ApiError && error.status === 500 && error.message === "no");
  assert.equal(location.href, "http://localhost/talk");
});

test("lists the saved conversations", async () => {
  answer({ sessions: [{ id: "s1", title: "Limits", status: "idle" }] });
  assert.deepEqual(await listConversations(5), [{ id: "s1", title: "Limits" }]);
  assert.deepEqual(asked, ["/api/sessions?limit=5"]);
});
