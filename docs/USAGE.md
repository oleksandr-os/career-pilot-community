# Operator guide

Follow the [README](../README.md) for installation, the offline demo, preferences and private document setup. The following commands are optional.

### Schedule the morning report (opt-in on macOS)

From the repository root, check the timer, then enable it when ready. This example runs at 07:17 on the Mac's local clock and groups observations by the New York reporting day. Choose a minute away from the top of the hour.

```sh
.venv/bin/python -m backend.app.cli schedule status
.venv/bin/python -m backend.app.cli schedule enable --at 07:17 --timezone America/New_York
```

Enabling installs a per-user LaunchAgent for the current login session. It records absolute paths for the checkout, Python environment, database, preferences and delivery root. Disable and enable again after moving the checkout, changing the time, or changing those paths. When a loaded calendar job is missed during sleep, macOS triggers it on wake. A powered-off Mac misses the trigger. CareerPilot uses the reporting date when it actually starts. [Apple's calendar scheduling guide](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/ScheduledJobs.html)

To invoke the same workflow once, or to disable the timer:

```sh
.venv/bin/python -m backend.app.cli run-daily --timezone America/New_York
.venv/bin/python -m backend.app.cli schedule disable
```

`run-daily` fetches once per database, reporting date and zone. It freezes the daily JSON and Markdown before attempting delivery. By default the files go under `private/reports/<timezone>/`. A second trigger after delivery reports `already_delivered`. Competing invocations return exit code 75 while a workflow holds the lock. A standalone `discover` still starts a fresh discovery when the lock is free. The macOS agent writes its output and errors to `schedule.log` and `schedule-error.log` beside the database.

### Retry local delivery

For the date printed by `run-daily`, use the same timezone. Substitute the actual ISO date for `YYYY-MM-DD`.

```sh
.venv/bin/python -m backend.app.cli retry-delivery --date YYYY-MM-DD --timezone America/New_York
```

The retry restores both files from the recorded snapshot, even if preferences or later observations have changed. It uses the last delivery destination. Add `--output-dir PATH` to choose a new root. If a file write failed, fix the destination and retry. If discovery itself failed, the scheduled workflow delivers a report containing that failure and exits nonzero. Delivery can succeed for a failed discovery. An ad hoc `report` continues to show the latest evidence for a day.

### Email the daily report (opt-in)

Use an existing mailbox whose plan includes authenticated SMTP over implicit TLS. CareerPilot uses Python’s standard library and requires no email service subscription. Each email goes to one configured recipient with the daily Markdown as readable plain text and the frozen JSON as an attachment. Both can contain private application history. Choose an inbox where you want that information stored.

Create the configuration locally. From the repository root, run the following commands, then edit `private/smtp.json` in your local editor. The example values are synthetic. Use your mailbox provider’s SMTP host, username and SMTP password or app password. The default port is 465. Use plain ASCII mailbox addresses.

```sh
mkdir -p private
(umask 077 && touch private/smtp.json)
chmod 600 private/smtp.json
```

```json
{
  "host": "smtp.example.test",
  "port": 465,
  "username": "sender@example.test",
  "password": "replace-in-your-local-editor",
  "sender": "sender@example.test",
  "recipient": "reader@example.test"
}
```

Run once with email enabled, or email an existing scheduled snapshot without fetching jobs or rewriting report files. Use the date and timezone printed by the original run.

```sh
.venv/bin/python -m backend.app.cli run-daily --timezone America/New_York --email-config private/smtp.json
.venv/bin/python -m backend.app.cli retry-delivery --date YYYY-MM-DD --timezone America/New_York --email-config private/smtp.json
```

Read `email.status` in the CLI result. `accepted` means the SMTP server accepted the message for delivery. Repeating either command returns `already_accepted` for that report. A `failed` result exits nonzero. Check the mailbox configuration and use the dated retry command. An `uncertain` result means the connection or process stopped before CareerPilot could establish the outcome. Check the recipient inbox and provider activity before retrying, since an explicit retry could produce a duplicate.

To include email in the morning schedule, add `--email-config private/smtp.json` to `schedule enable`. For an existing schedule, disable it and enable it again with your original time, timezone and other options. The LaunchAgent stores the configuration path only. Omit the option to return to file-only delivery. Local file retries still use `retry-delivery` without the email option.

### Import and list saved jobs

Create a UTF-8 JSON file such as `private/jobs.json` containing an array of jobs. Use a one-record array to save a job manually.

```json
[
  {"title": "Quality Engineer", "company": "Example Labs", "source_url": "https://example.test/jobs/123"}
]
```

```sh
.venv/bin/python -m backend.app.cli import private/jobs.json --format markdown
.venv/bin/python -m backend.app.cli list --format json
```

Both commands default to JSON and accept `--format markdown`. The import report counts incoming postings, duplicates and newly saved jobs for this invocation. Importing the same file again preserves the original records and counts the repeated URLs as duplicates. Invalid input fails the batch before any jobs are saved. Errors go to stderr with a nonzero exit status. To archive a report, redirect stdout to a file under `private/`.

The CLI and API share the same SQLite store. Set `CAREERPILOT_DB_PATH` to an absolute path to use a separate file. The daily report uses the same SQLite store.

### Screen a job before drafting

Use the same fingerprinted profile and DOCX bank as résumé preparation. Only evidence-bank paragraphs selected in role bullets are eligible. The screener respects the profile's verified excerpts. A saved job, drafted résumé and application record are optional for this step.

For example, save the following synthetic description as `private/posting.txt`.

```text
Required qualifications:
- Playwright or Cypress
- TypeScript and REST APIs
Preferred qualifications:
- ClickHouse
Hard constraints:
- Must reside in the US
Responsibilities:
- Mentor automation engineers
```

```sh
.venv/bin/python -m backend.app.cli fit-screen --description-file private/posting.txt
.venv/bin/python -m backend.app.cli fit-screen --description-file private/posting.txt --meets 7 --format json > private/fit.json
```

Review line 7 before confirming it. Use repeatable `--meets LINE` or `--blocked LINE` for hard conditions in the current text, including pay, work location and authorization. Recheck the line numbers after editing. For other languages or unusual layouts, prepare an English requirement list and retain the original posting for review. Missing required sections and unclassified text prompt review. Headings such as **Benefits** and **About us** are skipped; move any personal dealbreaker in those sections to **Hard constraints**.

The scorer compares normalized terms with individual verified accomplishments. A simple alternative such as “Playwright or Cypress” can be evidenced by either tool. Numbers, durations and negated passages always require review when there is a term match. Synonyms, equivalent skills, multi-role tenure and semantic entailment require human judgment. A gap describes missing support in the curated bank. Review the exact cited text before using its reference in a draft. JSON includes hashes of the posting input, evidence bank and profile for reproducibility.

### Prepare a resume

Use the editable master and evidence bank as DOCX inputs. CareerPilot reads body paragraphs, including their hyperlink text. Tables, headers, text boxes and scanned pages require separate curation. The existing local profile lives at `private/resume-profile.json`. For a new source pair, inventory the numbered paragraphs and fingerprints locally:

```sh
.venv/bin/python -m backend.app.cli resume sources --master private/master.docx --evidence private/evidence.docx > private/source-index.json
```

In a private profile, copy the index's `sources` object. Set `name`, `headline`, `contact` and `summary` to references such as `master:1`. Add lists of paragraph references for `skills` and `education`, and a `roles` list in career-history order. Each role contains its `position` reference, an ordered pool of `bullets` and a numeric `limit`. For example, a synthetic role could use `{"position":"master:8","bullets":["master:9","evidence:4"],"limit":2}`. Optional `excerpts` map references to exact substrings of their paragraphs. Include only supported accomplishments attributed to that role. Leave interview prompts or unconfirmed estimates outside the pool. A changed source file requires reviewing the references and updating its fingerprint.

```sh
.venv/bin/python -m backend.app.cli resume draft --url https://example.test/jobs/123 --description-file private/posting.txt
.venv/bin/python -m backend.app.cli resume export VERSION
.venv/bin/python -m backend.app.cli resume approve VERSION
```

Use a saved or previously discovered posting URL. Without a local description the CLI matches on its title. `--include evidence:4` can prioritize a curated bullet for a particular application. The posting text supplies ranking terms only. Each version directory under `private/resumes/` contains the editable Word draft, PDF and a private `sources.json` that maps each claim to its source. The source manifest is for your own review.

To keep the master's visual layout for a posting, save an ordered JSON array of whole master paragraph numbers in a private file. Select the headings, contact line, role dates, accomplishments and any continuation headings you want to retain. Use the numbered source inventory to make the selection. This mode preserves directly formatted body paragraphs and uses local LibreOffice (`soffice` on PATH) to render the editable draft to PDF. It supports single-section masters and creates a fresh page-number footer. Review page breaks in the exported PDF.

```sh
.venv/bin/python -m backend.app.cli resume draft --url https://example.test/jobs/123 --master-selection private/selection.json
```

Review the exported files before invoking approval. The CLI checks their bytes against the database. To revise, adjust the profile or role inputs and generate another draft. To recover an altered export, run `resume export VERSION --output-dir private/recovered`. Approval of a resume records a timestamp for that version only. The daily report lists generated versions and the latest draft awaiting approval per posting. Scheduling and submission are separate workflows.

### Track a manual application

Use an existing resume version to start tracking its posting. The CLI returns JSON. In the examples below, replace `VERSION`, `APP`, and `ATTEMPT` with the returned identifiers. Every command runs locally.

```sh
.venv/bin/python -m backend.app.cli application create --resume VERSION
.venv/bin/python -m backend.app.cli application list
.venv/bin/python -m backend.app.cli application history APP
```

If the application needs a decision, record the question with `application needs-input APP --note "Confirm availability"` and close it with `application resolve-input APP`. To attach a revised draft for the same posting, use `application use-resume APP --resume VERSION`. Earlier attempts keep their original version.

After reviewing the exported resume, approve it with `resume approve VERSION`. When you are ready to apply manually, record the attempt and use that exact version at the destination. The attempt ID is in the last entry of the returned `attempts` list.

```sh
.venv/bin/python -m backend.app.cli application attempt APP --resume VERSION
```

Check the employer or ATS acknowledgment against the posting and the attempt. Save the destination receipt as UTF-8 text under `private/`. Supply its application reference exactly as shown and attest to your review. This records the receipt locally and marks that attempt submitted.

```sh
.venv/bin/python -m backend.app.cli application confirm APP --attempt ATTEMPT --receipt private/receipt.txt --reference EXAMPLE-123 --verified
```

If the result is unclear, use `application uncertain APP --attempt ATTEMPT --note "Portal timed out"`. Both pending and uncertain attempts stay open and block retries. Reconcile at the destination. A verified receipt closes the attempt as submitted. If you verify that nothing was submitted, use `application fail APP --attempt ATTEMPT --note "Employer verified no record" --verified-not-submitted`. You can then record a new attempt.

Log recruiter replies, interviews or other developments with `application note APP --note "Recruiter scheduled an interview"`. Use a calendar date in your reporting time zone for a follow-up. Set it again to reschedule, or clear it when done. The daily JSON and Markdown flag it on its due date and every day afterward until cleared.

```sh
.venv/bin/python -m backend.app.cli application follow-up APP --on 2030-05-10 --note "Check for a recruiter response"
.venv/bin/python -m backend.app.cli report --timezone America/New_York --format markdown
.venv/bin/python -m backend.app.cli application clear-follow-up APP
```

### Preview and submit with Lever

The adapter supports global Lever postings of the form `https://jobs.lever.co/SITE/POSTING-UUID`. Use the original Lever posting when saving the job and generating its resume. Create a tracked application with `application create --resume VERSION`. A live send requires the employer’s permission for this integration and a Postings API key issued by its Lever Super Admin. Check with that administrator about required application fields. For postings with additional questions or consent fields this adapter cannot supply, use the employer’s hosted form. [Lever Postings API](https://github.com/lever/postings-api#apply-to-a-job-posting)

Save the applicant fields as local UTF-8 JSON under `private/`. A synthetic example is shown below. The supported optional fields are `phone`, `org` and `comments`.

```json
{"name": "Example Candidate", "email": "candidate@example.test"}
```

**Dry run.** Review the applicant file and the exported PDF. Approve the resume with `resume approve VERSION` when ready. Run the preview to see the destination, application, resume version, PDF fingerprint, fields to send and approval digest. Dry run is the default and works offline, including before resume approval. Preview again after approving or changing an input.

```sh
.venv/bin/python -m backend.app.cli submit lever APP --resume VERSION --applicant-file private/lever-applicant.json --dry-run
```

**Live submission.** Set `CAREERPILOT_LEVER_SITE` to the authorized site slug and supply `CAREERPILOT_LEVER_API_KEY` through your local secret environment. Replace `APP`, `VERSION` and `PREVIEW_DIGEST` below with the reviewed identifiers. Passing `--approve` authorizes one POST with those applicant fields and PDF bytes. The adapter records its own attempt. Keep the key out of applicant files, command arguments, source control and CI.

```sh
.venv/bin/python -m backend.app.cli submit lever APP --resume VERSION --applicant-file private/lever-applicant.json --approve PREVIEW_DIGEST
```

A verified success returns `submitted`, the attempt ID and the Lever application ID. A rejection returns `failed`; a timeout or ambiguous receipt returns `uncertain`. Both return a nonzero exit code. Inspect `application history APP` before taking further action. An open attempt blocks another send until reconciled at the destination. For a rate limit, the result links back to the hosted posting. A new attempt after a verified failure requires a fresh preview and approval. Scheduled discovery and report delivery never invoke the adapter.

### Prepare for an interview

Use `application list` to find the tracked application ID. Supply a local UTF-8 copy of the job description. The default output is a Markdown brief on stdout. The command uses the resume version attached to that application, including a draft awaiting approval.

```sh
.venv/bin/python -m backend.app.cli interview-prep APP --description-file private/posting.txt
```

The brief pairs posting excerpts with passages from the exact resume and the evidence bank, gives practice questions, and selects one verified accomplishment to rehearse. Each posting excerpt has a line number. Each experience passage has a source paragraph reference. An unmatched topic is a prompt to prepare or clarify the requirement. Read the cited passage to judge how much of the requirement it supports.

For a past attempt, find its ID in `application history APP` and pass `--attempt ATTEMPT`. This uses the version recorded when that attempt started. Add `--profile PATH` to select a private profile other than `private/resume-profile.json`. To save the structured brief privately:

```sh
.venv/bin/python -m backend.app.cli interview-prep APP --attempt ATTEMPT --description-file private/posting.txt --format json > private/interview-brief.json
```

The job description stays local. Its fingerprint tells you whether it matches the text used when drafting the resume. The evidence bank DOCX must match its reviewed fingerprint, and only evidence paragraphs curated under the profile’s role bullets are eligible. Exact excerpts apply when configured. The command reads SQLite and writes its result to stdout. It requires no server, AI provider, API key or network connection.

## Run the existing web client

For the optional Phase 1 client and its regression suite, use Node 22.21.0. Select it with `nvm use` if using nvm, then run `npm --prefix frontend ci` once.

Start the API in one terminal at the repository root.

```sh
.venv/bin/python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```

In a second terminal at the root, select the same Node version and start the frontend.

```sh
npm --prefix frontend run dev
```

Open the [workspace](http://127.0.0.1:5173/). **Connected** means the browser received the expected health payload from the API. Use **Check again** to refresh. The [health endpoint](http://127.0.0.1:8000/api/health) returns `{"status":"ok"}`. Browse the [interactive API docs](http://127.0.0.1:8000/docs). Stop either server with Ctrl+C in its terminal.

## Save a job from the web client

In **Save a job**, enter the job title, company and full HTTP or HTTPS posting URL. Select **Save job**. The posting appears first under **Saved jobs**, where its title links to the source. Restart the API and refresh the page to see the same list.

The API creates `private/career-pilot.sqlite3` on startup. Git ignores this directory. To use another database, set `CAREERPILOT_DB_PATH` to an absolute file path before starting the API. Restart with that same path to reopen your records.

The source URL identifies the posting. Hostname case and default ports are normalized. Query parameters and fragments are preserved because some sites use them to identify jobs. A repeated URL leaves the original title and company intact. Saving records the opportunity locally and makes no request to the job site.

## Verify a change

Run these commands from the root.

```sh
.venv/bin/python -m pytest -q backend/tests
npm --prefix frontend run build
PLAYWRIGHT_CHANNEL=chrome npm --prefix frontend run test:e2e
```

The browser command uses an installed Google Chrome. To use Playwright's bundled Chromium instead, run `cd frontend && npx playwright install chromium && npm run test:e2e`. The tests start their own API on port 18000 and frontend on port 15173. Keep those two ports free when running tests. Both test suites use temporary SQLite databases and synthetic postings.
