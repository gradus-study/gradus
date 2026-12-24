// Modified by the Gradus project, 2026.
import { describe, expect, it } from 'vitest'
import { locatePage, pageSections, switchDestination } from '@/components/sidebar/page-sections'

const sections = () =>
  pageSections({ t: key => key, zh: false, isAvailable: () => false })

describe('page sections', () => {
  it('places each index page in the shelf the sidebar shows it under', () => {
    expect(locatePage('/space/questions', sections())?.section.id).toBe('resources')
    expect(locatePage('/learning', sections())?.section.id).toBe('learning')
    expect(locatePage('/kanban', sections())?.section.id).toBe('home')
    expect(locatePage('/kanban', sections())?.page.account).toBeUndefined()
    expect(locatePage('/space', sections())?.page.account).toBeUndefined()
  })

  it('places workspace detail views under their index page', () => {
    expect(locatePage('/learning/mastery/path_1', sections())?.page.href).toBe('/learning/mastery')
    expect(locatePage('/notebooks/abc', sections())).toBeNull()
  })

  it('locates conversations, study sessions and account detail views too', () => {
    expect(locatePage('/chat', sections())?.page.href).toBe('/chat')
    expect(locatePage('/chat/s1', sections())?.page.href).toBe('/chat')
    // A learning conversation is a mode of /chat: its pathname is /chat/<id>
    // (`/chat?mode=learning` is the pathname /chat; locatePage takes pathnames).
    expect(locatePage('/chat/learning-s1', sections())?.page.href).toBe('/chat')
    expect(locatePage('/memory/l1', sections())).toBeNull()
  })

  it('leaves views that draw the crumbs in their own toolbar alone', () => {
    expect(locatePage('/co-writer/doc', sections())).toBeNull()
  })

  it('switches workspace onto the same page, or the list a record lives in', () => {
    expect(switchDestination('/chat/s1')).toBe('/chat')
    // The account's pages look the same from every workspace.
    expect(switchDestination('/space/skills')).toBe('/space/skills')
  })

  it('splits the shelves into workspace content and the account', () => {
    expect(sections().map(section => [section.id, Boolean(section.account)])).toEqual([
      ['home', false],
      ['learning', false],
      ['resources', false],
      ['personalization', true],
    ])
    const personalization = sections().find(section => section.id === 'personalization')!
    expect(personalization.pages.map(page => page.href)).toContain('/agents')
    expect(sections().find(section => section.id === 'home')!.pages.map(page => page.href)).not.toContain('/agents')
    expect(locatePage('/space/personas', sections())?.page.account).toBe(true)
  })

})
