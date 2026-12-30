import { expect, test } from '@playwright/test'

test('workspace connects through the proxy to the running API', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('status')).toHaveText('Connected')
})

test('workspace can recover after a failed check', async ({ page }) => {
  await page.route('**/api/health', route => route.fulfill({ status: 503 }), { times: 1 })
  await page.goto('/')
  await expect(page.getByRole('status')).toHaveText('Unavailable')
  await page.getByRole('button', { name: 'Check again' }).click()
  await expect(page.getByRole('status')).toHaveText('Connected')
})
