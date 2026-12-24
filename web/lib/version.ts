// Modified by the Gradus project, 2026.
/** Normalize a version string into a ``vMAJOR.MINOR.PATCH`` tag form.
 *
 * Accepts PEP 440 / semver forms (``1.4.0``, ``v1.4.0``, ``1.4.0rc1``, ``v1.0.0-beta.4``)
 * while rejecting git-describe output like ``v1.2.3-5-gabc1234``.
 */
export function normalizeVersionTag(
  raw: string | null | undefined,
): string | null {
  const value = raw?.trim();
  if (!value) return null;
  const match = value.match(
    /^v?(\d+\.\d+\.\d+(?:(?:rc|a|b)\d+|\.dev\d+|\.post\d+|-[A-Za-z][0-9A-Za-z.-]*)?)$/,
  );
  return match ? `v${match[1]}` : null;
}

/** ``Gradus Web v1.7.1``, or ``Web v1.7.1`` where space is tight. */
export function clientLabel(
  version: string | null | undefined,
  form: "full" | "short" = "full",
): string {
  const name = form === "short" ? "Web" : "Gradus Web";
  return [name, normalizeVersionTag(version)].filter(Boolean).join(" ");
}
