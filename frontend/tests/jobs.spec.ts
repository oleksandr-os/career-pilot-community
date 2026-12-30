import { expect, test } from '@playwright/test'
import { randomUUID } from 'node:crypto'

test('save, reopen the workspace and reject the same posting', async ({ page }) => {
  const source = 'https://example.test/careers/' + randomUUID()
  const title = 'Senior SDET'
  await page.goto('/')
  await page.getByLabel('Job title').fill(title)
  await page.getByLabel('Company', { exact: true }).fill('Example Labs')
  await page.getByLabel('Source URL').fill(source)
  await page.getByRole('button', { name: 'Save job' }).click()
  await expect(page.getByText('Job saved.', { exact: true })).toBeVisible()
  const posting = page.locator('li').filter({ has: page.locator('a[href="' + source + '"]') })
  await expect(posting).toContainText('Example Labs')
  await page.reload()
  await expect(posting.getByRole('link', { name: title })).toBeVisible()

  await page.getByLabel('Job title').fill('Different title')
  await page.getByLabel('Company', { exact: true }).fill('Different company')
  await page.getByLabel('Source URL').fill(source)
  await page.getByRole('button', { name: 'Save job' }).click()
  await expect(page.getByText('A job with this source URL is already saved.')).toBeVisible()
  await expect(posting).toHaveCount(1)
  await expect(posting).toContainText(title)
  await expect(posting).toContainText('Example Labs')
})
