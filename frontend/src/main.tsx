import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { SavedJobs } from './SavedJobs'
import './style.css'

const labels = {
  checking: 'Checking connection…',
  connected: 'Connected',
  offline: 'Unavailable',
}

function Workspace() {
  const [state, setState] = useState<keyof typeof labels>('checking')
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 5000)
    let active = true

    async function checkHealth() {
      try {
        const response = await fetch('/api/health', { signal: controller.signal, cache: 'no-store' })
        const healthy = response.ok && (await response.json())?.status === 'ok'
        if (active) setState(healthy ? 'connected' : 'offline')
      } catch {
        if (active) setState('offline')
      } finally {
        window.clearTimeout(timeout)
      }
    }

    void checkHealth()
    return () => {
      active = false
      controller.abort()
      window.clearTimeout(timeout)
    }
  }, [attempt])

  function retry() {
    setState('checking')
    setAttempt(attempt + 1)
  }

  return (
    <>
      <header><span className="mark" aria-hidden="true">↗</span>CareerPilot</header>
      <main>
        <h1>Job workspace</h1>
        <SavedJobs />
        <section aria-labelledby="connection-title">
          <div className="service">
            <div>
              <h2 id="connection-title">API connection</h2>
              <code>GET /api/health</code>
            </div>
            <span role="status" className={'status ' + state}>{labels[state]}</span>
          </div>
          {state === 'offline' && <p>Check that the FastAPI server is running, then try again.</p>}
          <button onClick={retry} disabled={state === 'checking'}>Check again</button>
        </section>
      </main>
    </>
  )
}

createRoot(document.getElementById('root')!).render(<Workspace />)
