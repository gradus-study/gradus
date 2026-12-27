// MIT-licensed project file (not derived from DeepTutor sources).
// Consumer suites start with the subject list already loaded, as a page does
// once the app has asked for it; academic-metadata.spec covers the loading
// itself. The list goes through the real request and store.
import { fetchAcademicMetadata } from '@/lib/academic-api'
import { ACADEMIC_METADATA } from './academic-metadata'

const pageFetch = globalThis.fetch
globalThis.fetch = async () => Response.json(ACADEMIC_METADATA)
try {
  await fetchAcademicMetadata()
} finally {
  globalThis.fetch = pageFetch
}
