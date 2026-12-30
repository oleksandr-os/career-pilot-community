import { defineConfig } from '@playwright/test'
import { fileURLToPath } from 'node:url'

const root = fileURLToPath(new URL('../', import.meta.url))
const api = 'http://127.0.0.1:18000'
const ui = 'http://127.0.0.1:15173'

export default defineConfig({
  testDir: './tests',
  use: { baseURL: ui, channel: process.env.PLAYWRIGHT_CHANNEL || undefined },
  webServer: [
    {
      command: '.venv/bin/python -m backend.tests.serve_e2e',
      cwd: root,
      url: api + '/api/health',
    },
    {
      command: 'npm run dev -- --port 15173',
      env: { CAREERPILOT_API_ORIGIN: api },
      url: ui,
    },
  ],
})
