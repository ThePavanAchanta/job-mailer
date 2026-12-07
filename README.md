# LinkedIn hiring-post mailer

Every morning this tool finds public LinkedIn posts from people hiring **AI / GenAI engineers, ML / MLOps engineers and data scientists in Bengaluru and Hyderabad** that include a contact email **at one of your target product companies** (Google, Microsoft, Amazon, Zeta, Flipkart, ... 45 in `config.yaml`). It then sends each poster a short application with your resume attached, from your own Gmail. Nobody outside the target list is ever emailed. It is built to stay entirely within free tiers, and a dashboard shows how much of each free allowance is used.

It never logs into LinkedIn. Posts are found through Google search results via the Serper API, so your LinkedIn account can't be flagged.

---

## Setup steps

### 1. Install

```bash
pip install -r requirements.txt
cp .env.example .env
```

### 2. Get the free keys and put them in `.env`

| Key | Where | Free allowance | The tool stops at |
|---|---|---|---|
| `SERPER_API_KEY` | https://serper.dev | 2,500 searches, **one time** | 2,400 |
| `GMAIL_ADDRESS` + `GMAIL_APP_PASSWORD` | Google Account → Security → turn on 2-Step Verification → **App passwords** → create one | 500 emails/day | your `daily_limit` (50) |

Serper's free credits are a one-time grant. At the default 27 searches per run they last about 3 months, or about 5 months with `pages_per_query: 2`. When they reach the guard's stop point, searching pauses, and the dashboard and run summaries say so. Already-found leads keep being emailed. To continue after that, buy a Serper top-up (the smallest is $50 for 50,000 searches) and raise `budgets.serper.free_credits` and `stop_at`.

### 3. Personalise `config.yaml`
- **`sender`:** your name, phone, LinkedIn and GitHub. Set an unused field to `""` and its line disappears from the email.
- **`email.role_pitch`:** rewrite the three lines with your real experience and stack. This is what recruiters actually read.
- **Your resume:** put the PDF in `resume/` and set `sender.resume_path` to it.

Sending refuses to start while placeholders like `Your Name`, `<X>` or `<stack>` remain, or while the resume file is missing.

### 4. Try it locally, without sending anything

```bash
python run.py find       # search and save leads (uses about 27 searches)
python run.py preview    # shows the next emails exactly as they'd go out
python run.py usage      # free-tier usage so far
python run.py dashboard  # writes data/dashboard.html; open it in your browser
```

When the previews look right, run `python run.py send`.

### 5. Put it on a daily schedule (GitHub Actions, free)
1. Create a **private** GitHub repo and push this folder to it. It contains your resume and the list of people you've emailed. `.env` is git-ignored, so your keys are not uploaded.
2. In the repo, go to **Settings → Secrets and variables → Actions → New repository secret** and add `SERPER_API_KEY`, `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD`.
3. Open **Actions → daily-job-mailer → Run workflow** to test it once now. After that it runs by itself at 9:47 IST, Monday to Saturday.

### 6. Check the dashboard
- **Quick look:** open any run in the **Actions** tab. Its summary page shows the guardrail table: usage, stop point and status for each service, plus any warnings.
- **Full dashboard:** on that same page, download the **dashboard** artifact, unzip it, and open `dashboard.html`. Or `git pull` and open `data/dashboard.html` locally, since every run commits the latest version.

---

## Opportunity radar: two more ways into the target companies

Big product companies rarely post a recruiter's email on LinkedIn, so every run also does two things that email **only you**, as one digest ("Job radar: N new openings, M referral chances"):

1. **Careers-site radar (free, no Serper credits).** Reads the companies' own careers APIs (Amazon, and Greenhouse / Lever boards such as Databricks, Rubrik, PhonePe, Groww, CRED and Meesho). It picks AI / ML / data-science roles in Bengaluru or Hyderabad posted in the last `max_job_age_days`, leaving out manager, staff, principal, intern and sales titles. Each opening is listed once, the day it first appears, so you can apply in the first day or two.
2. **Referral radar (about 3 Serper credits a run).** Finds LinkedIn posts mentioning a target company with "referral" or "my team is hiring" plus your roles. People asking *for* referrals, and posts mentioning Optum, are skipped. Comment on or DM the poster with one line on your fit. If such a post includes an address at a target company, it becomes a normal lead and gets your application email.

Settings are under `radar:` in `config.yaml`. To add a company to the careers radar, find its careers page address (`job-boards.greenhouse.io/<slug>` or `jobs.lever.co/<slug>`) and add `Company: {ats: greenhouse, slug: <slug>}`. A wrong slug only shows a warning in the run summary. `python run.py radar` runs the radar on its own. The run summary in the Actions tab lists the latest radar items too.

## Free-tier guardrails

Every search API call is written to `data/leads.db` **before** it is sent, so nothing goes uncounted even if a run crashes. Before every call, the tool checks:

| Service | What's counted | What happens at the limit |
|---|---|---|
| Serper | lifetime searches (plus `used_before_this_tool`) | stops searching; queued emails still send. You get a warning when about 10 runs' worth of credits are left |
| Serper, per run | searches in this run (`per_run.max_search_calls: 40`) | ends the search for this run |
| GitHub Actions | billed minutes this month (each run is rounded up, plus 2 minutes of start-up) | skips whole runs until next month |
| Gmail | emails sent today | stops at `daily_limit`, and also stops immediately if Gmail reports its quota is used up |
| Run length | minutes since the run started (`max_run_minutes: 55`) | stops sending; the rest go out next run |

The guard also reacts to real errors. If Serper answers "out of credit", "bad key" or "too many requests", searching stops for the rest of the run.

**Expected use at the defaults:** about 15 Serper searches per run (3 role groups × 5 company groups × 1 page) over about 26 runs a month, roughly 390 a month. GitHub Actions comes to roughly 40 minutes per run, about 1,050 of the 2,000 free minutes a month.

If you used some Serper credits elsewhere first (for example while testing in their playground), set `budgets.serper.used_before_this_tool`.

## Dashboard contents
- **Guard meters:** used vs. free limit for Serper, GitHub minutes and Gmail, with a mark where the guard stops each one.
- **Totals:** sent all time, sent in the last 7 days, leads waiting, failed sends, posts checked, and the share of posts that had an email.
- **Charts:** emails sent vs. new leads per day, and Serper search calls per day, both over the last 30 days.
- **Breakdowns:** leads and sends by city and role group, and what happened to every post checked (lead saved, no email, job seeker, other city, not a hiring post).
- **Tables you can search and filter:**
  - **Posts:** role, city, the post's text, outcome, emails found and their status, and a link to the post.
  - **Emails:** who was emailed, the greeting used, when it was sent, and any failures.
  - **Runs:** each run's search calls, leads, sends and billed minutes.
  - **Warnings:** every time a guard stopped something.

## How posts are matched
- **Target companies only** (`filters.target_companies`): an address is emailed only if its domain belongs to a listed company (`@google.com`, `@microsoft.com`, or a subdomain of one). Gmail and other personal addresses are never emailed, even when the post says the role is "for Google", because consultancies often post that way. Posts whose emails are all outside the list show up on the dashboard as "Not a target company". The check runs again right before every send. With `search.hints_from_target_companies: true`, searches look for the companies' email domains, in groups of `companies_per_query`. With `city_in_query: false`, cities are left out of the search to save credits, and a post must name Bengaluru or Hyderabad in its text. To email anyone again, delete the `target_companies` list.
- **Cities:** each city has `query_names`, which go into the search, and `match_names`, which are every spelling and area name accepted when reading the post. For example, Bangalore also matches Bengaluru, Banglore, Bengalore, BLR, Whitefield, Koramangala and more. Matching ignores case, spaces, `-` and `/`. A post that names only another city, such as Chennai, Gurgaon or Mumbai, is skipped. Set `strict_location: true` to also skip posts that don't name any city.
- **Roles:** `match_titles` lists every spelling, so "Gen-AI Engineer", "GenAI Engineer" and "AI/ML Engineer" are all recognised. The most specific title found becomes the role named in your email's subject line.
- **Job seekers** (`#OpenToWork`, "I'm looking for a…") are skipped.
- **Excluded companies** (`filters.exclude_companies`, e.g. your current employer): a post that mentions one, including in a hashtag like `#DentsuIndia` or in an email address, is skipped entirely. An address whose domain contains one (`merkle.com`, `ugam-solutions.com`, `in.movate.com`) is never emailed. This is checked again right before every send, so leads queued before you added a company are caught too.
- **Comments are never used.**
  - Only the author's own post text is read for emails, city, role and job-seeker checks. The comment thread on the post page is removed before reading.
  - When LinkedIn blocks the post page, Google's snippet is used instead. Snippets can contain comments, so an address from a snippet is used only if the words before it invite applications ("resume to", "mail") and don't sound like a commenter ("interested", "my email").
  - Posts with more than `max_emails_per_post` addresses are skipped as comment threads.
  - Set `email_source: "post_only"` to ignore snippets entirely. This gives fewer leads, but zero risk from snippets.
  - The dashboard's **Emails** tab shows where each address came from (post text or search snippet).

## Other commands
`python run.py status` shows counts by status. `python run.py export` writes all leads to `data/leads.csv`. `python run.py recheck` throws away unsent leads and re-reads their posts with the current rules. Run it after changing filters, so leads found under the old rules don't get sent.

## Tips
- **Warm up Gmail.** Set `daily_limit: 25` for the first week, then raise it to 50.
- **Use `blocklist.txt`.** Add anyone who replies "not interested", and companies you've already applied to. One address or domain per line.
- **Fewer than 50 leads a day is normal.** The limit is a ceiling. Leads that aren't sent stay queued for 10 days.
