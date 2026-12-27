// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The account answer of `/api/auth/status`, served at the HTTP boundary so
 * pages read it through the real `useAuthStatus` and its cache.
 */
import { act } from "@testing-library/react";
import { type AuthStatus, fetchAuthStatus, invalidateAuthStatusCache } from "@/lib/auth";
import { type FetchHandler, jsonResponse, stubFetch } from "./boundary";

export function signedIn(overrides: Partial<AuthStatus> = {}): AuthStatus {
  return {
    enabled: true,
    authenticated: true,
    user_id: "u1",
    username: "lin",
    avatar: "",
    role: "user",
    ...overrides,
  };
}

/**
 * Answer the auth status from `status()` (read on each request) and hand
 * every other request to `rest`. The status cache is cleared first, so the
 * page asks again instead of reusing an earlier test's account.
 */
export function stubFetchWithAuth(
  status: () => AuthStatus,
  rest: FetchHandler = () => undefined,
) {
  invalidateAuthStatusCache();
  return stubFetch((request) =>
    request.pathname === "/api/auth/status"
      ? jsonResponse(status())
      : rest(request),
  );
}

/**
 * Wait until the page has the account answer. A check that something stays
 * hidden from an account means nothing while the page still shows its
 * signed-out first frame.
 */
export async function authSettled() {
  await act(async () => {
    await fetchAuthStatus();
    // The hook maps the answer in a later callback; a timer runs after it.
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}
