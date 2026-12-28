import { expect, test } from '@playwright/test'

import { scenario } from './fixtures/chat'

test("a course's source list scrolls to its last source on a phone", async ({ page }) => {
  const name = scenario('course-sources')
  const courseName = `Scrolling sources ${name}`
  const sources = Array.from({ length: 12 }, (_, index) => ({
    kind: 'file',
    source_id: `${name}-${index + 1}`,
    label: `Course source ${index + 1}`,
  }))

  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/learning/mastery?create=1')
  const created = await page.request.post('/api/mastery-paths/topics', {
    headers: { origin: new URL(page.url()).origin },
    data: {
      name: courseName,
      goal: courseName,
      sources,
      course: { discipline: 'mathematics', canonical_name: courseName },
    },
  })
  expect(created.ok(), `course creation returned ${created.status()}`).toBe(true)
  const result = (await created.json()) as { course: { course_id: string } }

  await page.goto(`/learning/courses/${result.course.course_id}`)
  await page.getByRole('tab', { name: /Books/ }).click()
  const list = page.locator('.tm-list')
  await expect(list.locator('li')).toHaveCount(12)
  await expect(list.getByText('Course source 1', { exact: true })).toBeVisible()
  const lastSource = list.getByText('Course source 12', { exact: true })
  await list.evaluate(element => element.scrollTo({ top: element.scrollHeight }))
  await expect(lastSource).toBeInViewport()
})
