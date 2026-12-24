// MIT-licensed project file (not derived from DeepTutor sources).

import { requestJson } from "@/shared/api/client";
import { browserStorage } from "@/shared/storage";

/** The build this code came from; next.config.js sets it once per build. */
export const PAGE_BUILD = process.env.NEXT_PUBLIC_BUILD_ID ?? "";

const RELOADS_KEY = "gradus:page-reloads";
/** Needing another reload this soon means that reloading does not help. */
const RELOAD_INTERVAL_MS = 10 * 60 * 1000;
/** Two servers behind one address offer their builds in turn. */
const REMEMBERED_BUILDS = 8;

/** The build the server now offers when it is not `current`, else null. */
export async function newerBuild(current = PAGE_BUILD): Promise<string | null> {
  if (!current) return null;
  try {
    const { build } = await requestJson<{ build?: unknown }>("/build-id", {
      cache: "no-store",
      redirect: "error",
      skipAuthRedirect: true,
    });
    return typeof build === "string" && build && build !== current ? build : null;
  } catch {
    // Offline, signed out, or mid-deployment: ask again later.
    return null;
  }
}

function lastReloads(): { at: number; builds: string[] } {
  try {
    const { at, builds } = JSON.parse(browserStorage.readRaw("session", RELOADS_KEY) ?? "{}");
    return { at: Number(at) || 0, builds: Array.isArray(builds) ? builds.map(String) : [] };
  } catch {
    return { at: 0, builds: [] };
  }
}

/** Without storage to remember the reload in, the page stays as it is. */
function reloadOnce(builds: string[], now: number): boolean {
  if (now - lastReloads().at < RELOAD_INTERVAL_MS) return false;
  const record = JSON.stringify({ at: now, builds: builds.slice(-REMEMBERED_BUILDS) });
  if (!browserStorage.writeRaw("session", RELOADS_KEY, record)) return false;
  window.location.reload();
  return true;
}

/** Load the offered build, at most once: a cached old page must not loop. */
export function reloadForBuild(build: string, now = Date.now()): boolean {
  const { builds } = lastReloads();
  return !builds.includes(build) && reloadOnce([...builds, build], now);
}

/** Load the current page after the server refused this one's protocol. */
export function reloadAfterRefusal(now = Date.now()): boolean {
  return reloadOnce(lastReloads().builds, now);
}

let takeRefusal: (() => void) | null = null;

/** The mounted chat page takes over refusals, so it can keep unsent text first. */
export function onPageRefused(handler: () => void): () => void {
  takeRefusal = handler;
  return () => {
    if (takeRefusal === handler) takeRefusal = null;
  };
}

/** False when no page handles it and the learner has to be told. */
export function reportPageRefused(): boolean {
  if (!takeRefusal) return false;
  takeRefusal();
  return true;
}
