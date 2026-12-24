// MIT-licensed project file (not derived from DeepTutor sources).

import { PAGE_BUILD } from "@/lib/page-build";

export const dynamic = "force-dynamic";

/** The build now being served; an open page compares it with its own. */
export function GET(): Response {
  return Response.json({ build: PAGE_BUILD }, { headers: { "Cache-Control": "no-store" } });
}
