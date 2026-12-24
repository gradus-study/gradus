/**
 * MIT-licensed project file (not derived from DeepTutor sources).
 *
 * What a persona is called on screen.
 *
 * The stored `name` is a directory slug the server generates; it is never
 * shown. The display name is what the user typed, and the three presets that
 * ship with the app are localised here rather than stored in English.
 */

import type { TFunction } from "i18next";

import type { PersonaInfo } from "@/lib/personas-api";

/** The presets bundled with the app; every other admin persona is authored
 *  text and is shown as stored. */
const BUILT_IN_PERSONAS: ReadonlySet<string> = new Set([
  "peer",
  "teacher",
  "research-assistant",
]);

export function personaLabel(t: TFunction, persona: PersonaInfo): string {
  if (persona.source === "admin" && BUILT_IN_PERSONAS.has(persona.name)) {
    return t(`personas.preset.${persona.name}.name`);
  }
  return persona.display_name || persona.name;
}

export function personaDescription(t: TFunction, persona: PersonaInfo): string {
  if (persona.source === "admin" && BUILT_IN_PERSONAS.has(persona.name)) {
    return t(`personas.preset.${persona.name}.description`);
  }
  return persona.description;
}
