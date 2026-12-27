// Modified by the Gradus project, 2026.
// The browser window, catalog and request recorder used by the settings store tests.
// Import it before SettingsStore: it installs the window stand-in when it loads.
import type {
  Catalog,
  DiagnosticsResult,
} from '../../features/settings/store/SettingsStore'

let mockLocalStorage: Record<string, string> = {}
let mockSessionStorage: Record<string, string> = {}
let dispatchedEvents: Array<{ type: string; detail: unknown }> = []

function mockWindow() {
  global.window = {
    location: { search: '', origin: 'http://localhost' },
    localStorage: {
      getItem: (key: string) => mockLocalStorage[key] ?? null,
      setItem: (key: string, value: string) => {
        mockLocalStorage[key] = value
      },
      removeItem: (key: string) => {
        delete mockLocalStorage[key]
      },
    },
    sessionStorage: {
      getItem: (key: string) => mockSessionStorage[key] ?? null,
      setItem: (key: string, value: string) => {
        mockSessionStorage[key] = value
      },
      removeItem: (key: string) => {
        delete mockSessionStorage[key]
      },
    },
    dispatchEvent: (event: { type: string; detail?: unknown }) => {
      dispatchedEvents.push({ type: event.type, detail: event.detail })
      return true
    },
    addEventListener: () => {},
    removeEventListener: () => {},
  } as unknown as typeof globalThis.window
}

mockWindow()

// ─── Fixtures ──────────────────────────────────────────────────────────────

function emptyService() {
  return { active_profile_id: null, active_model_id: null, profiles: [] }
}

/** Minimal catalog: llm active with two models, search with one provider. */
function makeCatalog(): Catalog {
  return {
    version: 1,
    connections: [],
    services: {
      llm: {
        active_profile_id: 'p1',
        active_model_id: 'm1',
        profiles: [
          {
            id: 'p1',
            name: 'OpenAI',
            binding: 'openai',
            base_url: 'https://api.openai.com/v1',
            api_key: 'sk-test',
            api_version: '',
            extra_headers: {},
            wire_api: 'auto',
            models: [
              { id: 'm1', name: 'M1', model: 'gpt-test' },
              { id: 'm2', name: 'M2', model: 'gpt-other' },
            ],
          },
        ],
      },
      search: {
        active_profile_id: 's1',
        profiles: [
          {
            id: 's1',
            name: 'Brave',
            provider: 'brave',
            base_url: '',
            api_key: 'bsk-test',
            api_version: '',
            models: [],
          },
        ],
      },
      task: emptyService(),
      embedding: emptyService(),
      tts: emptyService(),
      stt: emptyService(),
    },
  }
}

function diagnostics(overrides: Partial<DiagnosticsResult>): DiagnosticsResult {
  return {
    state: 'success',
    message: 'ok',
    profileId: 'p1',
    modelId: 'm1',
    ...overrides,
  }
}

/** Fetch recorder for persistUiSettingsPatch. */
function recordingFetcher() {
  const calls: Array<{
    input: RequestInfo | URL
    init?: RequestInit
  }> = []
  const fetcher = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    calls.push({ input, init })
    return { ok: true } as Response
  }
  return { calls, fetcher }
}

function resetStorage() {
  mockLocalStorage = {}
  mockSessionStorage = {}
  dispatchedEvents = []
  mockWindow()
}

function getMockLocalStorage() {
  return mockLocalStorage
}

function setMockLocalStorage(storage: Record<string, string>) {
  mockLocalStorage = storage
}

function getDispatchedEvents() {
  return dispatchedEvents
}

export {
  diagnostics,
  getDispatchedEvents,
  getMockLocalStorage,
  makeCatalog,
  recordingFetcher,
  resetStorage,
  setMockLocalStorage,
}
