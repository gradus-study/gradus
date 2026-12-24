// Modified by the Gradus project, 2026.
import { ClipboardCheck, Route, type LucideIcon } from 'lucide-react';
import type { LearningKind } from '@/lib/learning-dashboard'
import { MASTERY_HOME, PRACTICE_HOME } from '@/lib/learning-routes'

export interface LearningSurface {
  kind: LearningKind | "practice"
  href: string
  /** Product copy — every field here is a translation key, never rendered raw. */
  title: string
  /** The one line that fits on a card. */
  description: string
  /** What the surface actually does, for someone who has never opened it. */
  intro: string
  /** Three capabilities, each true of the shipped feature. */
  highlights: readonly [string, string, string]
  /** Plural key for how much the learner already has here. */
  unit: string
  icon: LucideIcon
  /**
   * Identity hue. Per-surface colour is confined to the icon tile: everything
   * else on the card is theme tokens, so four surfaces read as one page.
   */
  accent: string
}

const LEARNING_SURFACE_BY_KIND = {
  mastery: {
    kind: 'mastery',
    href: MASTERY_HOME,
    title: 'Mastery Path',
    description: 'Learn through a living mastery map',
    intro:
      'Say what you want to master. You and the tutor settle the outline together, and it becomes a map of knowledge points to work through.',
    highlights: [
      'The outline is agreed in conversation before study begins',
      'Each knowledge point tracks its own mastery',
      'Reviews fall due on their own schedule',
    ],
    unit: '{{count}} paths',
    icon: Route,
    accent: 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400',
  },
  practice: {
    kind: 'practice',
    href: PRACTICE_HOME,
    title: 'Practice',
    description: 'Your question bank, mistakes and daily reviews.',
    intro: 'Bring questions from every learning activity together, import your own, and build lasting recall through daily practice.',
    highlights: [
      'Questions from chat and mastery paths collect automatically',
      'Import your own questions from spreadsheets',
      'Mistakes return when they are due for review',
    ],
    unit: '{{count}} questions',
    icon: ClipboardCheck,
    accent: 'bg-sky-500/10 text-sky-600 dark:text-sky-400',
  },
} satisfies Record<LearningKind, LearningSurface>

export const LEARNING_SURFACES: readonly LearningSurface[] = Object.values(LEARNING_SURFACE_BY_KIND)

export const learningSurface = (kind: LearningKind): LearningSurface =>
  LEARNING_SURFACE_BY_KIND[kind]
