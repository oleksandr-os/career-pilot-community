# CareerPilot

Search for jobs that fit your location and experience. CareerPilot checks postings against your preferences, compares their requirements with your résumé and accomplishments, and writes a ranked Markdown report you can read locally. It runs from the command line on macOS or Linux with Python 3.12. The search needs no AI provider, account token or web server.

## Try a report before sharing any personal data

For a private job search, select **[Use this template](https://github.com/oleksandr-os/career-pilot-community/generate) → Create a new repository**, choose **Private**, and create your copy. If you want a public fork, use **Fork** instead. Open **your new repository**, copy its HTTPS URL from **Code**, and run these commands in a terminal. Replace `YOUR-COPY-URL` with that URL. Cloning a private repository requires a GitHub account with access.

```sh
git clone YOUR-COPY-URL careerpilot
cd careerpilot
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

## Developer checks

The Python suite uses synthetic fixtures. The full suite needs LibreOffice Writer for PDF rendering. Frontend checks use the Node version in `.nvmrc` and Chrome for Playwright.

```sh
.venv/bin/python -m pytest -q backend/tests
npm --prefix frontend ci
npm --prefix frontend run build
PLAYWRIGHT_CHANNEL=chrome npm --prefix frontend run test:e2e
```

See the [operator guide](docs/USAGE.md) for local scheduling, optional delivery, résumé drafting and confirmed application tracking. The bundled [CI workflow](.github/workflows/ci.yml) only verifies code using synthetic data.
