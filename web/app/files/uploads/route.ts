// MIT-licensed project file (not derived from DeepTutor sources).
import { forwardBackendUpload } from "@/lib/streaming-upload-proxy";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

/** Streamed instead of rewritten: the proxy would copy the file and cut it off (see proxy.ts). */
export async function POST(request: Request): Promise<Response> {
  return forwardBackendUpload(request);
}
