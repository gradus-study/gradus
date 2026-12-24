// Modified by the Gradus project, 2026.
import { describe, expect, it } from 'vitest'
import { moduleRouteAvailable, type ModuleStatus } from '@/hooks/useModules'

const unavailable: ModuleStatus = {
  id: 'example', installed: false, enabled: false, ready: false,
  navigation: ['/example', '/example/nested'], issues: [],
}
describe('module navigation ownership', () => {
  it('blocks absent module pages including nested direct URLs', () => {
    expect(moduleRouteAvailable('/example/nested/item', [unavailable])).toBe(false)
    expect(moduleRouteAvailable('/chat', [unavailable])).toBe(true)
    expect(moduleRouteAvailable('/example-other', [unavailable])).toBe(true)
  })
  it('distinguishes enabled modules from execution readiness', () => {
    expect(moduleRouteAvailable('/example', [{ ...unavailable, installed: true, enabled: true }])).toBe(true)
    expect(moduleRouteAvailable('/example', [{ ...unavailable, installed: true }])).toBe(false)
  })
})
