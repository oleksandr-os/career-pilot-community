import { useEffect, useState, type FormEvent } from 'react'

type Job = {
  id: number
  title: string
  company: string
  source_url: string
}

export function SavedJobs() {
  const [jobs, setJobs] = useState<Job[]>([])
  const [listState, setListState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [attempt, setAttempt] = useState(0)
  const [saving, setSaving] = useState(false)
  const [feedback, setFeedback] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    async function loadJobs() {
      try {
        const response = await fetch('/api/jobs', { signal: controller.signal, cache: 'no-store' })
        if (!response.ok) throw new Error('List unavailable')
        const records: Job[] = await response.json()
        if (!controller.signal.aborted) {
          setJobs(records)
          setListState('ready')
        }
      } catch {
        if (!controller.signal.aborted) setListState('error')
      }
    }
    void loadJobs()
    return () => controller.abort()
  }, [attempt])

  async function saveJob(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const draft = Object.fromEntries(new FormData(form))
    setSaving(true)
    setFeedback('')
    try {
      const response = await fetch('/api/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(draft),
      })
      if (response.status === 409) {
        setFeedback('A job with this source URL is already saved.')
        setListState('loading')
        setAttempt(previous => previous + 1)
        return
      }
      if (response.status === 422) {
        setFeedback('Enter a title, company and an HTTP or HTTPS posting URL without credentials.')
        return
      }
      if (!response.ok) throw new Error('Save failed')
      const saved: Job = await response.json()
      setJobs(previous => [saved, ...previous])
      form.reset()
      setFeedback('Job saved.')
    } catch {
      setFeedback('Could not confirm the save. Check the connection and try again.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="jobs">
      <section aria-labelledby="save-title">
        <h2 id="save-title">Save a job</h2>
        <form onSubmit={saveJob}>
          <fieldset disabled={saving}>
            <label>Job title<input name="title" required maxLength={200} /></label>
            <label>Company<input name="company" required maxLength={200} /></label>
            <label className="full">Source URL<input name="source_url" type="url" required maxLength={2083} placeholder="https://example.com/jobs/123" /></label>
          </fieldset>
          <button disabled={saving || listState !== 'ready'}>{saving ? 'Saving…' : 'Save job'}</button>
          <span className="feedback" aria-live="polite">{feedback}</span>
        </form>
      </section>
      <section aria-labelledby="list-title">
        <h2 id="list-title">Saved jobs</h2>
        {listState === 'loading' && <p>Loading saved jobs…</p>}
        {listState === 'error' && <>
          <p>Could not load saved jobs.</p>
          <button onClick={() => { setListState('loading'); setAttempt(previous => previous + 1) }}>Retry loading</button>
        </>}
        {listState === 'ready' && (jobs.length === 0
          ? <p>No jobs saved yet.</p>
          : <ul>{jobs.map(job => (
            <li key={job.id}>
              <a href={job.source_url} target="_blank" rel="noreferrer">{job.title}</a>
              <span>{job.company}</span>
            </li>
          ))}</ul>)}
      </section>
    </div>
  )
}
