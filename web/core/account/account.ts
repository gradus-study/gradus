// MIT-licensed project file (not derived from DeepTutor sources).
/** Who uses this page. */
import type { SchemaAuthStatusResponse } from "@/contracts/generated/api";
import { apiUrl, requestJson } from "../http/client";
import { updateRecoveryPrincipal } from "./recovery-principal";
import { browserReturnPath, loginHref } from "./return-url";

/** Ask the server who is signed in, before anything is opened: what the browser keeps belongs to an
 *  account. Without one the browser goes to the sign-in page and this does not resolve. Fails when
 *  the server cannot be asked; that says nothing about the account.
 *
 *  It asks once: an account that changes in another tab goes unnoticed until this is called again. */
export async function checkAccount(): Promise<{ name: string }> {
  const status = await requestJson<SchemaAuthStatusResponse>(apiUrl("/api/auth/status"));
  // Telling of the account can make the page change its address.
  const signIn = loginHref(browserReturnPath(window.location));
  updateRecoveryPrincipal({ ...status, user_id: status.user_id ?? undefined });
  if (status.enabled && !status.authenticated) {
    window.location.href = signIn;
    return new Promise(() => {});
  }
  return { name: status.display_name || status.username || "" };
}
