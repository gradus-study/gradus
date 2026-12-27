// Temporary probe for the flaky-test report; never merged.
import { expect, test } from "vitest";

test("zz probe fails on the first attempt", () => {
  expect(process.env.GITHUB_RUN_ATTEMPT ?? "1").not.toBe("1");
});
