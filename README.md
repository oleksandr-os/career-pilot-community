# CareerPilot

Search for jobs that fit your location and experience. CareerPilot checks postings against your preferences, compares their requirements with your résumé and accomplishments, and writes a ranked Markdown report you can read locally. It runs from the command line on macOS or Linux with Python 3.12. The search needs no AI provider, account token or web server.

## Start with a private copy

For a private job search, select **[Use this template](https://github.com/oleksandr-os/career-pilot-community/generate) → Create a new repository**, choose **Private**, and create your copy. If you want a public fork, use **Fork** instead. Open **your new repository**, copy its HTTPS URL from **Code**, and run these commands in a terminal. Replace `YOUR-COPY-URL` with that URL. Cloning a private repository requires a GitHub account with access.

```sh
git clone YOUR-COPY-URL careerpilot
cd careerpilot
```

### Let a coding agent guide you

Open the cloned `careerpilot` folder in Codex, or start `codex` or `claude` from that folder if you already use the corresponding CLI. Another coding agent can follow the same steps if it can read this checkout, run local shell commands and reach the permitted job feeds for live discovery. A GitHub connection alone gives a hosted chat no access to files you add locally under `private/`. Choose an agent and workspace you trust with any report you ask it to read.

**First session.** Paste this into the agent:

> Read README.md and AGENTS.md. Help me set up my private job search. Check for Python 3.12, create the project virtual environment, install the listed dependencies and show me the offline demo. Ask for my target titles, remote hiring regions, hybrid cities, salary floor and timezone, then run `init` with my answers. Show me exactly where to add my résumé and experience bank using my own editor. Pause there until I say the files are ready.

When you have filled both files, send this follow-up in the same workspace:

> My files are ready. Run `run-daily`, check the discovery status, and open the Markdown report it saved. Give me the original links for the strongest matches, the reason each fits, and any missing evidence, location restrictions or unknown pay. If none merit review, tell me why. I’ll choose which postings to pursue.

**On later days**, ask the agent to run the same daily command in this checkout. If today’s report was already delivered, have it read the saved report. Review a specific posting together before requesting a résumé draft. Any submission needs your approval for that posting and exact résumé version. A schedule is a separate opt-in step in the [operator guide](docs/USAGE.md).

Codex and other agents can use the shared [project instructions](AGENTS.md). The [Claude Code instructions](CLAUDE.md) import that same file. You can also follow the commands below directly.

### Run the offline demo yourself

From the cloned folder:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
.venv/bin/python -m examples.daily_report
```

The demo prints a synthetic report in your terminal and uses a temporary database. It shows a Toronto analyst who matches a Canadian role through SQL experience in their résumé and dashboard validation in their experience bank. Forecasting is a preferred skill with no supporting passage. [Read the sample result](docs/SAMPLE_REPORT.md)

## Run your own search

1. Run `.venv/bin/python -m backend.app.cli init`. Enter your target titles, remote hiring regions, hybrid cities, optional minimum annual **USD** base salary and reporting timezone. Separate aliases with commas. For example, an Austin designer could enter `Product Designer, UX Designer` for titles, `USA, United States` for remote regions, `Austin` for hybrid cities and `America/Chicago` for the timezone. Remote matching uses geographic labels from the posting, so include the country spellings you accept. Add `Anywhere` only if you also want that label. Leave remote regions blank for a hybrid-only search. The command saves the answers locally. Rerunning it preserves your files. Edit `private/preferences.json` or `private/timezone.txt` to change them.
2. Open `private/master-resume.txt` and add the skills and experience you want considered. Put one statement per line. Omit contact details. In `private/experience-bank.txt`, add one verified accomplishment per line, such as “Built SQL checks that caught duplicate orders before weekly reporting.” To use Word instead, replace either empty TXT with a DOCX of the same base name. Use body paragraphs and keep only one format per document.
3. Run `.venv/bin/python -m backend.app.cli run-daily`. When it finishes, open the `.md` path in the command’s `files` output. For example, a Chicago report is stored at `private/reports/America/Chicago/daily-YYYY-MM-DD.md`. The adjacent JSON contains the same assessments. A second run on the same local date returns `already_delivered` after successful delivery. Profile edits apply to the next day’s search. To check an edit immediately against one posting, use `fit-screen` below.
4. Start with **Recommended follow-up**, then check **Scoring evidence**. “Relevant jobs identified” counts postings that pass the role, location and available pay filters. A listing with undisclosed pay can qualify and needs a salary check. The separate experience verdict uses your two documents, so a relevant job can still receive **SKIP**. Review the employer posting and the cited evidence. **APPLY** means the required terms have supporting passages. **APPLY-AND-SEE** flags questions or partial evidence. **SKIP** identifies a missing required item or a confirmed constraint conflict. These are review recommendations. Salary, seniority and eligibility still need judgment.

If a listing has no description, or you found it on a manual-only board, save the employer's requirements as English text in `private/posting.txt` and run:

```sh
.venv/bin/python -m backend.app.cli fit-screen --matching-dir private --description-file private/posting.txt
```

This shows the supporting quotations locally. Daily reports carry paragraph references such as `master:4` and `evidence:2`. Your résumé, preferences, SQLite database and reports belong under the Git-ignored `private/` directory. A public fork is public; keep private inputs out of commits, issue attachments and CI logs.

## Choose job sources

Guided setup starts with the public Jobicy feed across industries and filters titles locally. The default feed focuses on remote roles. Add explicitly permitted employer boards for hybrid or specialist roles. For example, replace the existing `boards` value (`[]`) in `private/preferences.json` with the array below. Substitute an employer and board slug you have checked:

```json
[{"provider": "greenhouse", "slug": "example-studio", "company": "Example Studio"}]
```

Run `.venv/bin/python -m backend.app.cli boards` to view supported routes. Some sources only support manual import. Source coverage varies by region and occupation. The first-pass relevance count measures role and location fit with compensation checks where data is available. A job can pass that filter and still have a skills gap. [Jobicy feed, attribution and access rules](https://jobicy.com/jobs-rss-feed)

## How it works

The Python CLI runs discovery, scoring and reporting without starting a server. SQLite stores observations and the daily snapshot. The Markdown report and its JSON counterpart use that same snapshot, so a delivery retry can reproduce what the user reviewed. The [synthetic sample report](docs/SAMPLE_REPORT.md) shows how a requirement points back to a specific résumé or experience-bank passage.

FastAPI serves the optional React and TypeScript interface. GitHub Actions runs pytest for the backend, builds the Vite frontend and runs Playwright for browser regressions.

## Developer checks

The Python suite uses synthetic fixtures. The full suite needs LibreOffice Writer for PDF rendering. Frontend checks use the Node version in `.nvmrc` and Chrome for Playwright.

```sh
.venv/bin/python -m pytest -q backend/tests
npm --prefix frontend ci
npm --prefix frontend run build
PLAYWRIGHT_CHANNEL=chrome npm --prefix frontend run test:e2e
```

See the [operator guide](docs/USAGE.md) for local scheduling, optional delivery, résumé drafting and confirmed application tracking. The bundled [CI workflow](.github/workflows/ci.yml) only verifies code using synthetic data.
