# Design decisions

## Personal setup on disk

The setup command stores search preferences, timezone and matching documents in a single ignored directory. A user can edit them without touching code. Empty starter documents require the user to enter real, reviewed experience before a live search can score requirements. The demo uses temporary synthetic inputs so it works on the first install.

## Preference and evidence scores

Role and geographic eligibility narrow the list before the evidence screener runs. Compensation is optional and annual USD ranges are comparable. Jobs with unavailable or incomparable pay still need review. The evidence result cites a single résumé or bank passage per requirement. Lexical matching can miss equivalent experience, so the final decision belongs to the job seeker.

## Distribution and execution

The CLI and local scheduling work without hosted services. The repository's only GitHub workflow runs regression tests and a frontend build with synthetic data. Real searches, reports and application receipts stay in each user's own environment. The report is frozen by reporting date and timezone so a delivery retry can replay the same facts.

## Source access

The board catalog distinguishes permitted feeds and employer APIs from sites requiring manual search. The Hyppopath project informed the board selection. CareerPilot implements its own adapters and screening logic. An employer board must be explicitly configured, and the user should check the source's current access rules before enabling it. Links to listings refer to third-party material.
