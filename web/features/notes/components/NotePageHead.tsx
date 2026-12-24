// Modified by the Gradus project, 2026.
'use client'

import { useLayoutEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import type { NotePage } from '@/lib/notes-api'

export default function NotePageHead({
  page,
  disabled,
  onTitle,
}: {
  page: NotePage
  disabled: boolean
  onTitle: (title: string) => void
}) {
  const { t } = useTranslation()
  const title = useRef<HTMLTextAreaElement>(null)
  useLayoutEffect(() => {
    const element = title.current
    if (!element) return
    element.style.height = '0px'
    element.style.height = `${element.scrollHeight}px`
  }, [page.title])
  return (
    <div className="dt-note-head">
      <div className="dt-note-head-body">
        <textarea
          ref={title}
          rows={1}
          disabled={disabled}
          aria-label={t('Note title')}
          placeholder={t('Untitled')}
          className="dt-note-page-title"
          value={page.title}
          onKeyDown={event => {
            if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
              event.preventDefault()
              const editor = event.currentTarget.closest('.dt-note-document')?.querySelector<HTMLElement>('.cm-content')
              if (editor) editor.focus()
              else event.currentTarget.blur()
            }
          }}
          onChange={event => onTitle(event.target.value)}
        />
      </div>
    </div>
  )
}
