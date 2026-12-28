// MIT-licensed project file (not derived from DeepTutor sources).
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ACADEMIC_METADATA } from './fixtures/academic-metadata'

const api = vi.hoisted(() => ({ fetch: vi.fn() }))
vi.mock('@/core/http/client', () => ({ apiFetch: api.fetch, apiUrl: (path: string) => path }))

beforeEach(() => {
  vi.resetModules()
  api.fetch.mockReset()
})

describe('academic metadata session cache', () => {
  it('shares simultaneous requests and reuses the successful response', async () => {
    api.fetch.mockResolvedValue({ ok: true, json: async () => ACADEMIC_METADATA })
    const { fetchAcademicMetadata } = await import('@/lib/academic-api')
    const first = fetchAcademicMetadata()
    const second = fetchAcademicMetadata()
    expect(first).toBe(second)
    expect(await first).toEqual(ACADEMIC_METADATA)
    expect(await fetchAcademicMetadata()).toEqual(ACADEMIC_METADATA)
    expect(api.fetch).toHaveBeenCalledExactlyOnceWith('/api/courses/metadata')
  })

  it('allows retry after HTTP errors and network failures', async () => {
    api.fetch
      .mockResolvedValueOnce({ ok: false, status: 503 })
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValue({ ok: true, json: async () => ACADEMIC_METADATA })
    const { fetchAcademicMetadata } = await import('@/lib/academic-api')
    await expect(fetchAcademicMetadata()).rejects.toThrow('503')
    await expect(fetchAcademicMetadata()).rejects.toThrow('offline')
    expect(await fetchAcademicMetadata()).toEqual(ACADEMIC_METADATA)
    expect(api.fetch).toHaveBeenCalledTimes(3)
  })

  it.each([
    { features: [] },
    { ...ACADEMIC_METADATA, subjects: null },
    { ...ACADEMIC_METADATA, subjects: [{ value: 'math', label: 'Mathematics' }] },
    { ...ACADEMIC_METADATA, create_subjects: ['missing'] },
    { ...ACADEMIC_METADATA, mastery_thresholds: {} },
  ])('rejects malformed metadata and allows recovery: %j', async invalid => {
    api.fetch
      .mockResolvedValueOnce({ ok: true, json: async () => invalid })
      .mockResolvedValue({ ok: true, json: async () => ACADEMIC_METADATA })
    const { fetchAcademicMetadata, getAcademicMetadataSnapshot } = await import('@/lib/academic-api')
    await expect(fetchAcademicMetadata()).rejects.toThrow('Invalid academic metadata')
    expect(getAcademicMetadataSnapshot()).toEqual({ data: null, failed: true })
    await expect(fetchAcademicMetadata()).resolves.toEqual(ACADEMIC_METADATA)
    expect(getAcademicMetadataSnapshot()).toEqual({ data: ACADEMIC_METADATA, failed: false })
  })
})
