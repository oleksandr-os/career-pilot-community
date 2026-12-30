"""Discovery methods, scheduling and manual handoffs. Listing this catalog is offline."""

# Name, CareerPilot route, guidance. The allowlist in Preferences controls network dispatch.
GROUPS = [
    (["Jobicy"], "daily", "Remote jobs feed. Set jobicy_industry to narrow the search."),
    (["Greenhouse", "Lever", "Ashby", "Gem", "Workable", "SmartRecruiters"], "configured employer API", "Daily for each employer slug in boards."),
    (["ATS-scoped web search"], "manual search", "Search vendor hosts per title; import the employer posting."),
    (["Freehire", "TestDevJobs"], "weekly via run-daily", "Bounded QA search. Verify employer and open status before scoring."),
    (["Haystack"], "configured public search", "At most 20 leads per explicit haystack_queries term; verify identity."),
    (["Remote OK", "We Work Remotely", "Remotive"], "optional public feed", "Add to public_feeds for a daily check."),
    (["LinkedIn", "Welcome to the Jungle (Otta)"], "manual only", "User pastes the role or employer URL. Never opened by discovery."),
    (["HiringCafe"], "browser / manual import", "Use the employer job description; omit AI summaries."),
    (["AI Hiring Board"], "browser / manual import", "Verify the original ATS posting. Listing-page scraping is prohibited."),
    (["Jack & Jill"], "signed-in user / manual import", "Confirm title and employer from their original posting."),
    (["Web search (Google, Bing, DuckDuckGo)"], "browser / manual import", "Import the first-party posting URL."),
    (["Himalayas", "Remote100K", "Built In"], "on trigger / manual import", "Check a role or employer on demand."),
    (["Recruitee", "Rippling", "Workday"], "manual ATS import",
     "Use the employer requisition URL. These secondary ATSs have no direct board parser in CareerPilot."),
    (["Wellfound"], "on trigger / manual import", "User checks the signed-in site."),
    (["SkipTheDrive", "Arc"], "manual import", "Use a user-provided posting; no proxy."),
    (["Dice"], "manual import", "Confirm the employer and original publication date."),
    (["BackedNYC"], "monthly / manual import", "Follow up on a named employer's board."),
    (["Ask HN Who is hiring"], "monthly / manual import", "Use the first week of the monthly thread."),
    (["Dynamite Jobs", "Specialist job boards", "Startup boards and candidate portals", "Small-company watchlists"],
     "manual import", "Import individual employer postings when available."),
]


def catalog():
    return [{"source": name, "mode": mode, "guidance": guidance}
            for names, mode, guidance in GROUPS for name in names]
