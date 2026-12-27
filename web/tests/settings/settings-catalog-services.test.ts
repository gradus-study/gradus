// Modified by the Gradus project, 2026.
// Covers service catalogs, active selections, diagnostics, and readiness.
import assert from 'node:assert/strict'
import test from 'node:test'

import { diagnostics, makeCatalog } from '../helpers/settings-store-support'
import * as settingsContext from '../../features/settings/store/SettingsStore'
import type {
  CatalogProfile,
  DiagnosticsResult,
  ServiceName,
} from '../../features/settings/store/SettingsStore'

test('defaultCatalog has one bucket per service and is fresh on every call', () => {
  const catalog = settingsContext.defaultCatalog()

  assert.deepEqual(Object.keys(catalog.services).sort(), [
    'embedding',
    'llm',
    'search',
    'stt',
    'task',
    'tts',
  ])
  for (const [service, bucket] of Object.entries(catalog.services)) {
    assert.deepEqual(bucket.profiles, [], `${service} starts without profiles`)
    assert.equal(bucket.active_profile_id, null)
    if (service !== 'search') {
      assert.equal(bucket.active_model_id, null)
    }
  }
  // Mutating one instance must not leak into the next.
  catalog.services.llm.profiles.push({ id: 'x' } as CatalogProfile)
  assert.equal(settingsContext.defaultCatalog().services.llm.profiles.length, 0)
})

test('cloneCatalog returns a deep copy — edits to the clone never reach the source', () => {
  const source = makeCatalog()
  const clone = settingsContext.cloneCatalog(source)

  assert.notEqual(clone, source)
  assert.deepEqual(clone, source)
  clone.services.llm.active_model_id = 'm2'
  clone.services.llm.profiles[0].models.pop()
  clone.services.llm.profiles[0].extra_headers = { injected: 'yes' }
  assert.equal(source.services.llm.active_model_id, 'm1')
  assert.equal(source.services.llm.profiles[0].models.length, 2)
  assert.deepEqual(source.services.llm.profiles[0].extra_headers, {})
})

test('voiceService classifies audio services', () => {
  assert.equal(settingsContext.voiceService('tts'), true)
  assert.equal(settingsContext.voiceService('stt'), true)
  assert.equal(settingsContext.voiceService('llm'), false)
})

test('getActiveProfile resolves the active profile, falls back to the first, else null', () => {
  const catalog = makeCatalog()

  assert.equal(settingsContext.getActiveProfile(catalog, 'llm')?.id, 'p1')
  // No active id: fall back to the first profile.
  catalog.services.llm.active_profile_id = null
  assert.equal(settingsContext.getActiveProfile(catalog, 'llm')?.id, 'p1')
  // Unknown active id still falls back rather than returning nothing.
  catalog.services.llm.active_profile_id = 'missing'
  assert.equal(settingsContext.getActiveProfile(catalog, 'llm')?.id, 'p1')
  // Empty bucket.
  assert.equal(settingsContext.getActiveProfile(catalog, 'embedding'), null)
})

test('getActiveModel resolves the active model with the same fallback chain; search has no models', () => {
  const catalog = makeCatalog()

  assert.equal(settingsContext.getActiveModel(catalog, 'llm')?.id, 'm1')
  assert.equal(settingsContext.getActiveModel(catalog, 'search'), null)

  // active_model_id not set: first model wins.
  catalog.services.llm.active_model_id = null
  assert.equal(settingsContext.getActiveModel(catalog, 'llm')?.id, 'm1')
  // active_model_id stale: first model wins over an unknown id.
  catalog.services.llm.active_model_id = 'gone'
  assert.equal(settingsContext.getActiveModel(catalog, 'llm')?.id, 'm1')
  // No profiles at all.
  assert.equal(settingsContext.getActiveModel(catalog, 'tts'), null)
})

test('serviceConfigured requires a usable model entry, and a provider for search', () => {
  const catalog = makeCatalog()

  assert.equal(settingsContext.serviceConfigured(catalog, 'llm'), true)
  assert.equal(settingsContext.serviceConfigured(catalog, 'search'), true)
  assert.equal(settingsContext.serviceConfigured(catalog, 'tts'), false)

  // A model entry without a model id is not configured.
  catalog.services.llm.profiles[0].models[0].model = ''
  assert.equal(settingsContext.serviceConfigured(catalog, 'llm'), false)
  // A search profile without a provider is not configured.
  catalog.services.search.profiles[0].provider = undefined
  assert.equal(settingsContext.serviceConfigured(catalog, 'search'), false)
})

test('currentDiagnosticsResult only reports results for the currently selected profile/model', () => {
  const catalog = makeCatalog()

  assert.equal(
    settingsContext.currentDiagnosticsResult(catalog, 'llm', {}),
    null,
    'no diagnostics at all'
  )
  const matching = diagnostics({})
  assert.equal(
    settingsContext.currentDiagnosticsResult(catalog, 'llm', { llm: matching }),
    matching
  )
  // Stale: result was for a profile/model that is no longer selected.
  const stale = diagnostics({ profileId: 'p-other' })
  assert.equal(settingsContext.currentDiagnosticsResult(catalog, 'llm', { llm: stale }), null)
  // Search diagnostics match on a null model id.
  const searchResult = diagnostics({
    profileId: 's1',
    modelId: null,
  })
  assert.equal(
    settingsContext.currentDiagnosticsResult(catalog, 'search', {
      search: searchResult,
    }),
    searchResult
  )
})

test('serviceReadiness derives its four states from configuration and diagnostics', () => {
  const catalog = makeCatalog()
  const none: Partial<Record<ServiceName, DiagnosticsResult>> = {}

  assert.equal(settingsContext.serviceReadiness(catalog, 'tts', none), 'not_configured')
  assert.equal(settingsContext.serviceReadiness(catalog, 'llm', none), 'untested')
  assert.equal(
    settingsContext.serviceReadiness(catalog, 'llm', {
      llm: diagnostics({ state: 'success' }),
    }),
    'passed'
  )
  assert.equal(
    settingsContext.serviceReadiness(catalog, 'llm', {
      llm: diagnostics({ state: 'failed' }),
    }),
    'failed'
  )
  // A stale failure must not fail the service.
  assert.equal(
    settingsContext.serviceReadiness(catalog, 'llm', {
      llm: diagnostics({ state: 'failed', profileId: 'old' }),
    }),
    'untested'
  )
})
