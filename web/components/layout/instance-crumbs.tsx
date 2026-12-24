'use client'
// Modified by the Gradus project, 2026.

import { useCallback, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { InstanceCrumb, type CrumbItem } from '@/components/layout/LocationCrumbs'
import { PageBarSlot } from '@/components/layout/PageChrome'

import { fetchMasteryTopicIndex } from '@/lib/learning-api'
import { listKnowledgeBases } from '@/features/knowledge/api/catalog'
import { knowledgeBaseRoute } from '@/lib/resource-routes'
import {
  MASTERY_HOME,
  masteryTopicRoute,
} from '@/lib/learning-routes'

/**
 * The instance crumb of each kind of record, handed up into the page bar:
 * 「feature / this one」, opening onto the others of its kind. Each lists
 * what the feature's own page lists, so the two never disagree.
 */

type CrumbProps = {
  id: string
  label: string
  onRename?: () => void
  /** Render the crumb itself, for a page composing a longer path in its slot. */
  bare?: boolean
}

function inBar(bare: boolean | undefined, crumb: ReactNode) {
  return bare ? crumb : <PageBarSlot name="instance">{crumb}</PageBarSlot>
}

export function MasteryPathCrumb({ id, label, onRename, bare }: CrumbProps) {
  const { t } = useTranslation()
  const load = useCallback(
    async (): Promise<CrumbItem[]> =>
      (await fetchMasteryTopicIndex()).map(topic => ({
        id: topic.path_id,
        label: `${topic.emoji ? `${topic.emoji} ` : ''}${topic.name || topic.path_id}`,
        href: masteryTopicRoute(topic.path_id),
      })),
    []
  )
  return inBar(
    bare,
    <InstanceCrumb
      label={label}
      menuLabel={t('Mastery Path')}
      currentId={id}
      load={load}
      onRename={onRename}
      all={{ label: t('All paths'), href: MASTERY_HOME }}
    />
  )
}
export function KnowledgeBaseCrumb({ id, label, bare }: CrumbProps) {
  const { t } = useTranslation()
  const load = useCallback(
    async (): Promise<CrumbItem[]> =>
      (await listKnowledgeBases())
        .filter(kb => kb.metadata?.type !== 'subagent')
        .map(kb => ({ id: kb.name, label: kb.name, href: knowledgeBaseRoute(kb.name) })),
    []
  )
  return inBar(
    bare,
    <InstanceCrumb
      label={label}
      menuLabel={t('Knowledge bases')}
      currentId={id}
      load={load}
      all={{ label: t('Knowledge Center'), href: knowledgeBaseRoute() }}
    />
  )
}
