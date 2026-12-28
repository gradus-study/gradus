import { expect, test } from '@playwright/test'

import { scenario } from './fixtures/chat'
import { makePdf } from './fixtures/pdf'

test("a course's source list scrolls to its last source on a phone", async ({ page }) => {
  const name = scenario('course-sources')
  const courseName = `Scrolling sources ${name}`
  const libraryName = `Source library ${name}`
  const files = Array.from({ length: 12 }, (_, index) => {
    const title = `Course source ${index + 1}`
    return {
      name: `${title}.pdf`,
      mimeType: 'application/pdf',
      buffer: makePdf(title, 1),
    }
  })

  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/learning/mastery?create=1')
  const libraryForm = new FormData()
  libraryForm.set('name', libraryName)
  for (const file of files) {
    libraryForm.append('files', new Blob([new Uint8Array(file.buffer)], { type: file.mimeType }), file.name)
  }
  const library = await page.request.post('/api/knowledge-bases', {
    headers: { origin: new URL(page.url()).origin },
    multipart: libraryForm,
  })
  expect(library.ok(), `library creation returned ${library.status()}: ${await library.text()}`).toBe(true)
  const libraryResult = (await library.json()) as { files: string[] }
  const sources = libraryResult.files.map((file, index) => ({
    kind: 'file',
    source_id: file,
    label: `Course source ${index + 1}`,
    metadata: { kb_name: libraryName },
  }))
  const created = await page.request.post('/api/mastery-paths/topics', {
    headers: { origin: new URL(page.url()).origin },
    data: {
      name: courseName,
      goal: courseName,
      sources,
      course: { discipline: 'math', canonical_name: courseName },
    },
  })
  expect(created.ok(), `course creation returned ${created.status()}: ${await created.text()}`).toBe(true)
  const result = (await created.json()) as { course: { course_id: string } }

  await page.goto(`/learning/courses/${result.course.course_id}`)
  await page.getByRole('tab', { name: /Books/ }).click()
  const list = page.locator('.tm-list')
  await expect(list.locator('li')).toHaveCount(12)
  const firstSource = list.getByText('Course source 1', { exact: true })
  await expect(firstSource).toBeInViewport()
  const lastSource = list.getByText('Course source 12', { exact: true })
  await expect(lastSource).not.toBeInViewport()
  const firstSourceBox = await firstSource.boundingBox()
  if (!firstSourceBox) throw new Error('The first course source has no bounding box')
  // Wheel input must reach the page scroller through the list, as it does for a student.
  await page.mouse.move(firstSourceBox.x + firstSourceBox.width / 2, firstSourceBox.y + firstSourceBox.height / 2)
  await page.mouse.wheel(0, 2000)
  await expect(lastSource).toBeInViewport()
})
