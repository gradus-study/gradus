// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * `<prefix>.<base64url>.<base64url>…`: names of any script in one URL segment.
 *
 * base64url avoids escaping differences between Next's route segment encoding
 * and the API's query encoding.
 */
export function encodeIdParts(prefix: string, parts: readonly string[]): string {
  return [prefix, ...parts.map(base64UrlEncode)].join(".");
}

/** The parts, or null when the id has another shape or an empty part. */
export function decodeIdParts(
  id: string,
  prefix: string,
  count: number,
): string[] | null {
  const [found, ...encoded] = String(id || "").split(".");
  if (found !== prefix || encoded.length !== count) return null;
  try {
    const parts = encoded.map((part) => base64UrlDecode(part).trim());
    return parts.every(Boolean) ? parts : null;
  } catch {
    return null;
  }
}

function base64UrlEncode(value: string): string {
  const bytes = new TextEncoder().encode(value);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function base64UrlDecode(value: string): string {
  const padded = value.replace(/-/g, "+").replace(/_/g, "/");
  const binary = atob(padded.padEnd(Math.ceil(padded.length / 4) * 4, "="));
  const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0));
  return new TextDecoder().decode(bytes);
}
