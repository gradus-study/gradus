// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The real unsent-draft store over a stand-in browser database, for a page
 * signed in as `user()` (`u1` unless given). Drafts are kept under
 * `<user>:<workspace>:<path>`.
 */
import { act, cleanup } from "@testing-library/react";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import { readWorkspaceDraft } from "@/lib/workspace-drafts";
import { signedIn, stubFetchWithAuth } from "./auth-status";
import { type BrowserDatabaseOptions, installBrowserDatabase } from "./browser-database";

export function installDraftStore(
  options: BrowserDatabaseOptions & { user?: () => string } = {},
) {
  const user = options.user ?? (() => "u1");
  const records = installBrowserDatabase(options);
  stubFetchWithAuth(() => signedIn({ user_id: user() }));
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: user() });
  return records;
}

/**
 * Wait until the store has answered everything asked of it so far, the
 * composer's own restore included: requests are served in turn, so a read
 * queued now finishes after them.
 */
export async function draftsSettled() {
  await act(async () => {
    await readWorkspaceDraft().catch(() => undefined);
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

/**
 * End a test without leaving draft work behind: a composer saves what it
 * holds when it unmounts, and that save must land in this test's database,
 * not in the next one's.
 */
export async function leaveDraftStore() {
  cleanup();
  await draftsSettled();
}
