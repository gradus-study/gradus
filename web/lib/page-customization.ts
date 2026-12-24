// Modified by the Gradus project, 2026.
export interface ComposerControls {
  skills: boolean
  mcp: boolean
  preferences: boolean
  voice: boolean
  /** Optional: absent (older saved customizations, or the backend schema
   *  before this control existed) behaves as `true`. */
  create?: boolean
}
export interface ChatPageCustomization {
  hidden_modes: string[]
  controls: ComposerControls
}
export interface LearningPageCustomization {
  hidden_features: string[]
}
export interface PageCustomization {
  chat: ChatPageCustomization
  learning: LearningPageCustomization
}
export const DEFAULT_PAGE_CUSTOMIZATION: PageCustomization = {
  chat: {
    hidden_modes: [],
    controls: { skills: true, mcp: true, preferences: true, voice: true },
  },
  learning: { hidden_features: [] },
}
export function toggleHidden(values: string[], value: string): string[] {
  return values.includes(value) ? values.filter(item => item !== value) : [...values, value]
}
