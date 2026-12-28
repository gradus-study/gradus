import { expect, test } from '@playwright/test'

import { ask, count, scenario } from './fixtures/chat'

test('a provider error tells the student the model is unavailable', async ({
  page,
}) => {
  const name = scenario('model-error')
  const message = 'Unable to reach the model provider. Please retry.'

  await page.goto('/chat')
  await ask(page, `case:${name}:error`)

  const failure = page.getByRole('main').getByRole('alert')
  await expect(failure.getByText(message, { exact: true })).toBeVisible()
  await expect(failure.getByRole('button')).toHaveCount(0)
  expect(await count('calls', name)).toBeGreaterThan(0)
})
