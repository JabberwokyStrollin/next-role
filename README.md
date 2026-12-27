# next-role

Most job-search tools are spam bots — fire thousands of applications and
hope something sticks. **next-role** is an aim bot. It identifies the
exact positions you're qualified for, scores them against your profile,
researches each company, and generates a targeted cover letter. You
apply to fewer jobs, but to the right ones.

Built for senior engineers who would rather spend an afternoon on one
strong application than a week on fifty weak ones.

---

## How it works

1. **Ingest** — paste a job URL (or the JD text for JS-rendered portals).
   The pipeline fetches the posting, scores it against your stack and
   target-role criteria, and adds it to a local JSON pipeline.
2. **Research** — for your top-ranked jobs, a second Claude call
   researches the company: sponsorship history, remote-work patterns,
   recent layoffs, ethics flags.
3. **Dashboard** — a terminal summary (and the `/today` web UI) ranks
   all active jobs by composite score so you know where to focus.
4. **Cover letter** — one command fills your own fixed letter
   (`profile/cover_letter_template.txt`) for a specific JD and writes a
   `.docx`. Only the `<...>` placeholders change per job; Claude writes
   just the JD-specific ones, so the rest stays in your voice.
5. **Comp estimate** — on demand, generate a salary + bonus estimate
   for any job to anchor your negotiation.

All scoring criteria live in your `profile/` directory — it's your
rubric, not a generic one.

---

## Documentation

| Doc | What's in it |
|---|---|
| **README.md** *(this file)* | Overview, daily operation, project structure, cost reference. |
| **[SETUP.md](SETUP.md)** | One-time install, API key, profile configuration, IMAP credentials, crawl config. |
| **[ARCHITECTURE.md](ARCHITECTURE.md)** | Engineer-facing tech doc — every function in every script (`run.py`, `serve.py`, all 15 files under `scripts/`, plus `generate_cl.js`). |
| **[DATA.md](DATA.md)** | Schema reference for every file under `data/` — `job_pipeline.json`, `company_registry.json`, `application_tracker.json`, the JSONL logs, etc. |
| **[CLAUDE.md](CLAUDE.md)** | Conventions for Claude sessions. Defines the scoring SSOT, company-filter SSOT, and ingest-time hard excludes. Read this before changing any scoring or filtering code. |

First time? Start with **SETUP.md**. Already set up? Skip to *Daily
workflow* below.

---

## Daily workflow

### Option A — Web UI (recommended)

```bash
python serve.py
```

Opens `http://localhost:5000/today` — the daily checklist with five
sections you tick off as you work through them. Opening this page also runs
three self-cleaning sweeps (no cron needed): application aging (ghosted →
rejected); **pipeline expiry** — un-applied jobs older than
`PIPELINE_EXPIRY_DAYS` (30) since they were ingested are auto-archived, so the
apply queue never fills with months-old postings (the same expiry sweep also
runs at the end of every crawl); and a **daily data backup** — an
at-most-once-per-day snapshot of the gitignored `data/*.json` files into
`data/backups/<date>/` (kept 7 days), so a stray delete or corrupt write is
recoverable. Set `NEXTROLE_BACKUP_DIR` to a path outside the repo (e.g. a
cloud-synced folder) so snapshots also survive a full `data/` loss — see
SETUP.md.

1. **Status updates** — outcomes on already-submitted applications
   (recruiter screens, interview requests, rejections, offers). Rejections
   are categorized — generic, position filled, or **interview failed** — so
   `/metrics` can break them down. Two sub-tabs: **Active** (live
   applications) and **Ghosted** (no response past 21 days; these
   auto-convert to a rejection once they pass 45 days since you applied, so
   the list keeps itself clean). The **Scan inbox for replies** button pulls
   rejection and interview-request emails from the last 14 days (via IMAP),
   matches them to your open applications, and stages one-click status
   suggestions — you review and Apply/Dismiss each; nothing changes
   automatically. It never marks your mail read, and it files identified
   replies out of your inbox (see *Mailbox scan* and *Inbox archiving* below).
   It also flags **Needs reply** — a real person asking a clarifying question
   ("are you open to relocating to Ireland?", sponsorship, salary, notice
   period). Those sort to the top of the staged list with an amber badge and no
   Apply button, because the action is to *answer the email*, not to log a
   status. Automated acknowledgements can't trigger it: the sender has to be a
   person, not `no-reply@` / `careers@` / `talent@`.
2. **Crawl** — kick off the two-lane crawler in the background and
   watch its tail update live.
3. **LinkedIn ingest** — pull job-alert emails via IMAP, pre-filter
   them, fetch the JD body on demand for each row, ingest the ones
   you like. The fetch takes every alert from the last 14 days whether
   or not you've already opened it, and never marks mail read
   (`python scripts/linkedin_fetch.py --window-days N` to look further back).
   Harvested alerts then move out of your inbox (see *Inbox archiving* below).
   Each row shows when its alert arrived. If LinkedIn rate-limits a JD
   fetch (HTTP 429), that row's **Fetch JD** button greys out with a
   1-minute countdown and unlocks itself; other rows can still be fetched.
   Paste the JD by hand if you need it sooner.
   Rows are listed newest alert first.
   **Send JD bookmarklet** (avoids the rate limit entirely): drag the
   **📋 Send JD to next-role** link from the LinkedIn section to your
   bookmarks bar. Then click a row's **open ↗**, and on the LinkedIn page
   click the bookmark. It reads the JD off the page you're looking at,
   saves it to that row, **ingests the job** (no separate Ingest click; the
   result tab waits up to a minute for scoring), closes the tabs, and
   refreshes `/today`; a status
   box on the LinkedIn page shows each step (allow pop-ups for linkedin.com
   if the browser asks). If it
   can't find the description, highlight the description text and click
   the bookmark again; it sends whatever you selected. It also copies the
   JD to your clipboard, so a blocked send can just be pasted. The bookmark stores
   its code, so after an update to it, drag a fresh copy from `/today`. If
   LinkedIn says the job is no longer accepting applications, the tab stays
   open with a **Discard this row** button instead (that job isn't ingested).
   If ingest fails or a gate discards the job, the result tab stays open with
   the reason; on a failure the JD stays on the row, so **Ingest** retries it.
   Result and error messages from a row's buttons (Fetch JD, Ingest,
   Generate CL, Apply, ...) appear inside that row, right above the buttons,
   and the page scrolls to them; messages for whole-section actions stay at
   the top of the section.
4. **Cover letters & apply** — ranked apply queue, 30 rows per page with
   **Prev / Next** links to page through the whole ranking. For each job:
   generate a cover letter, optionally generate a comp estimate, open
   the `.docx`, log the application. Actions on a later page keep you on
   that page. `/pipeline` also has a **Mark Applied** button on every
   not-yet-applied role, for logging one you found or applied to outside
   the queue. An **Applications sent today: X / N**
   meter tracks the day's submissions; this section auto-earns its green
   checkmark once you hit the daily goal. `DAILY_APPLICATION_GOAL` is
   **derived** from `APPLY_QUEUE_COUNTRY_QUOTAS` (currently `IE:4 + US:8` = 12)
   so the target and the queue shape can't drift apart; it falls back to
   `DAILY_APPLICATION_GOAL_DEFAULT` (10) under pure ranking. The count is
   derived from that day's logged applications, so it resets every day. The
   **Answer Questions** button on each row opens `/answer-questions?job_id=…`
   for ad-hoc application prompts ("Why this company?", "Tell us about a time
   you…") — paste the question, hit Generate, copy the result.
5. **Algorithm drill** — one assessment-style algorithm pattern a day from
   `profile/algorithm_reference.md`, shown as a question. *Generate in-depth
   explanation* has Claude explain how it works and how to solve it (once per
   pattern, then cached); write your own solution in the Java or Python editor,
   reveal the reference when done, then **Save & mark complete**. See
   *Algorithm & interview drills* below.
6. **Interview drill** — one common interview question a day from
   `profile/behavioral_reference.md` with its model answer; **Mark reviewed**
   once you've gone through it.
7. **Code drills** — interview-prep coding practice (see *Code drills* below).
   **Generate new drill prompt** has Claude produce a fresh, underspecified
   Java drill as a **3–6 part series**, one ~hour part per sitting; you
   implement the current part by hand in the sibling project, then **Check my
   code & get feedback** for a review and **Mark part N complete** to reveal
   the next one. A **drill parts completed today: X / 1** meter auto-earns the
   section checkmark (`DAILY_DRILL_GOAL`).

The plain `/` route is the single-URL ingest form — paste a posting URL,
fill in title/company/location, submit. The server auto-fetches the JD
if it can; for JS-rendered pages (Workday, Taleo) it prompts you to
paste the text manually.

`/metrics` shows cohort comparisons (in-flight vs rejected/ghosted vs
offers) across every composite-score component, a composite-score
distribution, a rejection-reason breakdown (generic / position filled /
interview failed / auto-ghosted), and funnel-speed stats. Useful for asking
"is the composite predicting outcomes?" and "how often do I lose at the
interview vs the screen?". Data only — no Claude calls.

`/search?q=...` (also reachable from the top-nav search box on every
page) does a case-insensitive substring match on company name and job
title across non-archived pipeline jobs. Built for recruiter-call prep:
type the company, click the role, land on `/job/<id>` with the JD,
company-research card (industry, sponsorship, remote, layoffs, ethics
flags), a government/defense screen (per-role exposure × company flag — a
`flag` penalizes apply-queue ranking, a `fail` hides the role), comp
estimate, and application timeline. Jobs with a logged
application appear first (most-recently applied first); the rest follow
by composite score.

### Option B — Command line

```bash
# Ingest a single job
python run.py --url "https://boards.greenhouse.io/company/jobs/123456"

# Ingest from a file (one URL per line; optional date: https://... YYYY-MM-DD)
python run.py --url-file urls.txt

# Research the top 20 stub companies (ranked by pre-research composite),
# then refresh the dashboard
python run.py --research-queue 20

# Preview which stubs --research-queue would pick, without spending credits
python run.py --research-queue 20 --dry-run

# Full daily run: ingest + research queue + dashboard
python run.py --url-file urls.txt --research-queue 20

# Generate cover letters for top 3 jobs (interactive — prompts y/n)
python run.py --cover-letters --top 3

# Same but non-interactive (generates without asking)
python run.py --auto-cl --top 3
```

> **Two-stage ranking.** `--research-queue` ranks stubs by the
> **pre-research composite** (stack + domain + seniority + velocity +
> freshness only — sponsorship and remote are zero-weighted so stub
> defaults can't bias the order). Cover-letter generation always ranks
> by the **full composite** so sponsorship and remote-fit matter at
> apply time. See *Scoring* below and `CLAUDE.md` for the SSOT
> convention. The inherited `--research-top N` flag still exists — it
> ranks stubs by the full composite — but `--research-queue` is the
> preferred entry point.

> **Apply-queue throttle.** Both the `/today` queue and `run.py
> --cover-letters` hide any company that already has
> `MAX_ACTIVE_APPS_PER_COMPANY` (default 3) in-flight applications. Once
> a status moves to a terminal state (or `response_date` is set), the
> slot frees immediately — there is no time-based cooldown. A company is
> also hidden while its own application limit is running (see *Application
> limits* below). The rule
> lives in `scripts/config.py:company_block_reason`; see `CLAUDE.md`
> for the SSOT convention.

### Check the pipeline

```bash
python run.py --dashboard
```

Ranked table of active jobs with composite scores, staleness, and
clickable apply links.

---

## Crawl

`--crawl` automates discovery so you don't have to feed URLs in by hand.
It runs two lanes in one pass:

**Lane 1 — Aggregators (broad).** Hits the public RemoteOK and Remotive
APIs using your `aggregator_tags` / `aggregator_keywords`. Catches
smaller and unknown companies you'd never think to look at.

**Lane 2 — ATS direct (deep).** Calls Greenhouse, Lever, and Ashby
boards directly for companies you've curated in
`data/target_boards.json`. Thorough coverage of every open role at
companies you actually care about.

Both lanes share a cheap mechanical pre-filter — title must match a
seniority term, location must match an allowed region, and the JD must
clear `min_pre_filter_score` from your stack keywords — before anything
is sent to Claude. Apply URLs from Lane 1 that point at a known ATS are
auto-added to `target_boards.json`, so the curated list grows on its own.

```bash
# See what would be ingested without spending API credits
python run.py --crawl --dry-run

# Run a real crawl, then research top stubs and show dashboard
python run.py --crawl --research-top 5

# Finer-grained control
python scripts/crawl.py --source remoteok       # one source only
python scripts/crawl.py --limit 10 --verbose    # cap ingest, show pre-filter decisions
```

Crawl configuration (`stack_keywords.yaml → crawl:` and
`target_boards.json`) is documented in **SETUP.md**.

---

## Tracking applications

After submitting, log the application — this is what flips the source
job to `applied` and counts against the per-company throttle:

```bash
python scripts/update_status.py log --job-id <uuid> --method greenhouse
```

Update status as things progress:

```bash
python scripts/update_status.py status --app-id <uuid> --status recruiter_screen
# statuses: recruiter_screen, interview, offer, rejected, ghosted, withdrawn
```

Applications with no response after 21 days (`GHOSTED_DAYS` in
`config.py`) auto-flip to `ghosted` the next time you run `--dashboard`
or open `/today`, which also frees the company's throttle slot. There
is no time-based cooldown — the slot is gated entirely on application
status.

### Inbox archiving

To keep the inbox clear, next-role moves mail it has finished with into two
folders, which Gmail shows as labels nested under **next-role**. Both are
created automatically, and moved mail keeps its read/unread state.

| Folder | What goes there | When |
|---|---|---|
| `next-role/LinkedIn Archive` | Alerts whose jobs were harvested | End of each LinkedIn fetch |
| `next-role/Response Archive` | Rejections and *Application Limit Reached* notices | End of the inbox scan that finds them |
| `next-role/Response Archive` | Interview, offer and *needs reply* mail | First scan after you Apply/Dismiss the match, or the application closes |

"Harvested" means the jobs reached the `/today` list, not that you ingested each
one. Alerts next-role never read, or couldn't parse, stay in the inbox. If a
move fails, the fetch or scan still succeeds, `/today` shows a warning, and the
next run retries. Both tools also read their archive folder, so `--reset` and
`--recheck` still find archived mail.

### Application limits

Some employers cap how often you can apply ("you've reached the maximum number
of four applications allowed within a 30-day timeframe"). When the inbox scan
finds one of these, it hides that company from the apply queue until the email's
date plus the period it states, and archives the email. This happens without a
review step. The apply queue lists each hidden company and its return date, and
the company comes back by itself. Its jobs stay in the pipeline and on
`/job/<id>`.

A newer notice extends the timer; an older one never shortens it. If the email
states no period, no timer is set, the email stays in your inbox, and `/today`
says so. To lift a timer early, delete the company's entry from
`data/company_holds.json`.

### Mailbox scan (rejections & interview requests)

Instead of hand-updating status from each email, let next-role read them
for you. The **Scan inbox for replies** button in the `/today` *Status
updates* section (or `python scripts/inbox_scan.py`) connects over IMAP,
looks at inbox mail from the last `INBOX_SCAN_WINDOW_DAYS` days (14),
matches each message to one of your open applications by company name /
sender domain, and classifies it as a **rejection**, an **interview /
screen invitation**, or an **offer** using deterministic phrase rules (no
Claude call, no cost). Plain "thank you for applying" confirmations are
ignored — only real status changes are staged.

Each hit is **staged** as a one-click suggestion — you Apply (which runs
the normal status update) or Dismiss it. Nothing changes automatically.
The suggested status tracks where the application already is: an interview
email becomes a **recruiter screen** the first time (then an **interview
request** once you're already screening), and a rejection after any live
contact is logged as **rejected (interview failed)**.

It uses the same `NEXTROLE_IMAP_*` credentials as LinkedIn ingest (see
SETUP.md) and is careful with your mailbox: it **never marks messages
read** (every fetch uses `BODY.PEEK`) and keeps its own dedup state, so
reading a message in your own mail client neither hides it from the
scanner nor is affected by the scan.

The scan is network-bound, and the first run over a busy mailbox is the slow
one — roughly 90s for a 400-message window, because it downloads the body of
every message whose sender/subject names a company you have an open
application with. Later runs are a few seconds: the dedup state records each
message it examined, so only new mail is downloaded. (`--reset` clears that,
so the next scan is a slow one again.)

That memory has one consequence worth knowing: a message the rules got *wrong*
is still recorded as examined, so tightening or widening the phrase rules only
ever affects mail that hasn't arrived yet. `--recheck` re-classifies everything
in the window under the current rules while keeping your staged queue — run it
after any change to the matching or classification rules, the same way a
policy change calls for `scan_no_sponsorship.py`.

```bash
python scripts/inbox_scan.py                 # scan + stage matches
python scripts/inbox_scan.py --dry-run       # classify only, write nothing
python scripts/inbox_scan.py --window-days 30  # widen the look-back window
python scripts/inbox_scan.py --recheck       # re-classify the window under current rules
python scripts/inbox_scan.py --reset         # clear staged matches + dedup state
```

### Algorithm & interview drills

Two `/today` sections, right before Code drills, each with a goal of **one a
day** (`DAILY_ALGORITHM_GOAL`, `DAILY_INTERVIEW_GOAL`). Their question banks
are your own markdown files in `profile/` — every `## N. Title` heading is one
item — so add or reword items by editing the file:

| Section | Bank | What you do |
|---|---|---|
| Algorithm drill | `profile/algorithm_reference.md` | Read the problem, open the in-depth explanation, write a solution in Java or Python in the browser editor, check the reference solution and gotchas, mark complete. |
| Interview drill | `profile/behavioral_reference.md` | Read the question and model answer (highlighted `[CONFIRM: …]` markers are details only you can fill in), mark reviewed. |

Today's item is the one you touched longest ago, so the whole bank rotates
before anything repeats. **Skip** sends an item to the back; **Undo** reverses
today's latest completion. Finishing one shows the next if you want to keep
going. The algorithm explanation is one Sonnet call per pattern, cached in
`data/algorithm_drills.json`. If you edit that pattern in the reference, the
section offers to regenerate it. Pre-generate them all with
`python scripts/study_drills.py explain --all` (~20 calls). Your code is saved
but never run or graded.

### Code drills (interview prep)

The `/today` **Code drills** section keeps your hand-coding fluency sharp with
short, interview-style exercises — the kind an interviewer describes out
loud on a whiteboard/live screen.

**Two language tracks: Java and Python.** The section opens on **Java**; the
`Java | Python` tabs at the top switch between them, each showing how many drills
are still active so an unfinished series is easy to spot. The tracks are fully
independent — **separate numbering** (Java can be on drill 9 while Python is on
drill 1), separate files, and a **separate proficiency profile**, since neither
the skills nor the idioms transfer between languages. Switching tabs never
disturbs the other track, and the daily parts goal counts sittings across both.

**Aiming drills at a specific interview.** Drop a
`profile/drill_focus_<language>.md` file in and generation is steered by it — the
domains to draw themes from, the style of question the company asks, the gotchas
worth using as twists. `profile/drill_focus_python.md` currently aims the Python
track at a Wealthsimple STAR-team round (ledger/statement/tax-slip domains,
`Decimal` money, practical-not-LeetCode framing, and Python's runtime gotchas as
the later-part twists). Delete the file to go back to untargeted drills, or edit
it for the next company — no code change either way. When a focus file is
active, the section says so, so its influence is never mysterious. A focus can
only change *what* gets chosen: it can't relax part sizing, add hints, or leak
later parts.

**A drill is a series, worked one part per sitting.** Each generated drill is
one small theme split into **3–6 parts**, each sized for about **an hour**
including tests. Part 1 is the plain working version; every later part adds
**exactly one** new gotcha — an ordering guarantee, eviction, defensive copies,
thread safety, a no-rescanning-on-read requirement. You only ever see the part
you're on: later parts show as *"not yet revealed"*, because seeing the whole
spec at once is what turns an hour of practice into a four-hour block you put
off and then rush.

- **Generate new drill prompt** — Claude writes the next drill series. Each
  sitting shows three layers, which together are enough to start typing:
  1. **The drill** — a standing overview of what you're building, who calls it
     and why. Same text every part.
  2. **This part** — a brief, deliberately **underspecified** prompt plus
     numbered *sitting tasks* ("Decide how bookings will be stored internally",
     "Write the book and cancel methods and get them working end to end").
  3. **The interface** — method names + params, **no return types** (deciding
     those is part of the drill).

  Underspecified means the *semantics* are yours to settle — case sensitivity,
  tie-breaking, what happens on an overlap — never that the task is vague. No
  hints about edge cases, and a part's twist is never flagged as a warning.
  Drills are numbered in sequence **per language**, after whatever's already in
  that language's directory.
- The current part renders as a **ready-to-paste class-description comment** in
  the drill's own language (`//` for Java, `#` for Python, with a copy button) —
  drop it above the class you write. Implement the impl + test file **by hand** in
  the sibling `manual-code-drills` project:

  | | Java | Python |
  |---|---|---|
  | Implementation | `java/src/main/java/drills/JavaDrill<N>.java` | `python/python_drill<N>.py` |
  | Tests | `java/src/test/java/drills/JavaDrill<N>Test.java` | `python/test_python_drill<N>.py` |
  | Class | `JavaDrill<N>` | `PythonDrill<N>` |
  | Run | `cd java && mvn test` | `cd python && pytest` |

  **All parts of a drill share that one file** — later parts extend the class you
  already wrote. **Open manual-code-drills** launches the project root (both
  tracks in one window) in your editor (VS Code by default; override
  `NEXTROLE_EDITOR_CMD`). The Python side needs `pip install pytest` once; it
  isn't a next-role dependency, because next-role never runs your code.
- Regenerating **rerolls the drill at the same number only while no part is
  done** — once you've banked a part, generating starts a fresh drill instead so
  the work isn't thrown away. Every generated series (including rerolls) is
  recorded in the process log.
- **Finish part N — grade, answer & complete** — the one button you press when
  a sitting is done. It grades your attempt, generates the reference answer
  (**rewriting** your impl + test files with it, after snapshotting what you
  wrote), and marks the part complete,
  revealing the next one. If you haven't written anything yet it fails and
  leaves the part open; if only the reference answer fails, your grade and
  completion still stand. Takes ~30-60s — it's two Claude calls.
- **Ask about this part** — a box under the prompt for when something doesn't
  add up: an interface that can't express what the part needs, an ambiguity you
  can't resolve. Claude can see the whole series, so it answers with the
  *constraint* you need without revealing the later parts. It will tell you
  plainly when the drill is at fault rather than defending a bad interface — and
  when it's a decision that's genuinely yours, it names the trade-off and leaves
  it to you. Ask early: the point is to save the sitting, not to explain it
  afterwards. Your questions are shown to the reviewer, so an assumption it told
  you to make is never marked down.
- **Undo finish of part N** — a small button beside the feedback header, for
  when you press Finish on the wrong part. It reopens that part, discards its
  grade, reference answer and last review, and puts your source files back the
  way they were, from the snapshot Finish took. **Your own code is never lost.**
  It asks for confirmation first, and always names the part it will undo.
- **Grade only (keep working)** — the same review *without* finishing, for when
  you want feedback, a fix, and another look before committing the sitting.
  Claude reads your attempt + test and
  returns an interview-style review of **the current part** (correctness,
  whether that part's requirement is really handled, regressions in earlier
  parts, the ambiguities you resolved, idiomatic use of the language, complexity,
  test quality, and signal an interviewer would flag). The latest feedback shows
  inline.

  The same call also **grades** the part — 0–5 on six skills (correctness, data
  structures, idiomatic Java *or* Python, complexity, tests, decomposition) plus a
  record of which of that language's idioms you actually reached for (Java:
  streams, Optional, records, …; Python: comprehensions, generators, dataclasses,
  `itertools`/`functools`, dunder methods, exact `Decimal` arithmetic, …). It's one call, not two: your code
  is already in that prompt, so the grade costs only the few tokens the scores
  take. Re-reviewing to check a fix overwrites the grade rather than adding a
  second one, so it can't inflate your profile.
- **Show correct answer** — a senior/staff reference solution for the class **as
  of this part** (cumulative: this part plus every earlier one), with a design-
  decisions block. It never reveals what later parts will ask for.

  Finishing also **rewrites your source files with that reference** as real,
  runnable code. That's deliberate: the file used to gather one pasted
  instruction block per sitting plus a commented copy of the answer, so by part 6
  you'd scroll past ~150 lines of stale prose to reach any code — in the very
  class you have to work in. Rewriting leaves a clean, correct base for the next
  part, and the file stays the same size at part 6 as at part 1.

  **Your attempt isn't lost.** It's snapshotted into `data/drills.json` first and
  written back by **Undo**. And because the file then contains code you were
  given, the next review is handed that baseline explicitly and told not to
  credit you for it — otherwise your proficiency scores would drift upward on
  work you didn't do.
- **Mark part N complete** — reveals the next part and counts toward the **drill
  parts completed today: X / 1** meter (`DAILY_DRILL_GOAL`), which auto-earns the
  section's checkmark. One sitting earns the day; completing the last part
  finishes the drill.

#### Proficiency and targeting

Every grade feeds a **proficiency profile** — collapsible at the bottom of the
section — that tracks two things separately, because they fail independently:

- **Skills** — how well you're doing, averaged across every graded part. A skill
  needs at least two graded parts before it counts as weak, so one bad sitting
  is treated as noise.
- **Idioms** — which parts of Java you actually reach for. You can score 5/5 on
  every skill and still never once touch streams. That's a breadth gap, not a
  quality gap, and only this axis can see it.

The profile is **derived from the stored grades, never saved separately**, so
re-reviewing a part just updates it — there's no stale copy to go wrong. It's
also **recency-weighted**: a grade's influence halves every 5 graded parts, so
improvement shows up and early rough drills don't anchor you forever. In
practice a fixed weakness drops off the target list after about one drill's
worth of better work. Idioms decay the same way, so something you used months
ago but have since stopped reaching for comes back into the rotation.

The next drill then reads it and aims at what's weak. Weak *skills* steer the
theme; a rarely-used *idiom* becomes a **re-implementation part**: no new
method, no new behaviour, just "rewrite the lookup logic entirely with the
Streams API" or "redo this the way you'd have had to in Java 8 — no `var`, no
records", with your existing tests kept passing unchanged as proof the rewrite
is faithful. At most one such part per drill, and the panel says in plain words
what the next drill will target, so it's never a black box.

next-role generates prompts, reviews and grades attempts (Sonnet, same key as
cover letters) — it never compiles or runs the Java; that's what the Maven
project and `mvn test` are for. Drill state lives in `data/drills.json`. See
*Code drills* in SETUP.md for the sibling-project layout and env vars.

---

## Scoring (summary)

next-role keeps **two** composite scores per job, each used at a
different stage of the workflow:

| Profile | Ceiling | Used for | Weights |
|---|---:|---|---|
| **Pre-research composite** | 100 | Ranking stub companies for the research queue | Stack 25, Domain 32, Seniority 18, Velocity 15, Freshness 10. **Sponsorship and Remote are zero-weighted** — their stub defaults would otherwise dominate the ordering. |
| **Full composite** | 130 | Apply-time ranking + cover-letter selection | Stack 30, Domain 25, Seniority 10, Velocity 10, Freshness 8, **Sponsorship 35, Remote 12**. |

Both profiles share one storage scale per component (e.g. Claude's
seniority is always 0-25) and only differ in how those stored points
get weighted into the composite total. All weights live in
`scripts/config.py:COMPONENTS`; both scoring functions
(`composite_score` and `composite_score_pre_research`) read from there.
**No other file may duplicate them** — see `CLAUDE.md` for the SSOT
convention.

### Target geographies

next-role targets the **US** (remote only) and **Ireland** (any work model).
Active geographies live in `scripts/geography.py:TARGET_COUNTRIES` — currently
`{"IE","US"}`. Country is derived on the fly from `location` by
`geography.derive_country`; nothing stores it.

**Canada was dropped on 2026-10-03.** The operator pivoted to a primarily
US-remote search after Canadian employers went unresponsive once sponsorship was
disclosed. The country codes still *derive* (`"Toronto, ON"` → `CA`), they're
just no longer targeted, so the geography gate drops them.

| | **US** | **Ireland** |
|---|---|---|
| Work model | **remote only** — `US_ACCEPTED_WORK_MODELS` is `{"remote"}`; hybrid, onsite *and* `unstated` are discarded after scoring | **any** — in-office, hybrid and remote all pass; it's a relocation target, so a commute is fine |
| Sponsorship | not needed (operator is a US citizen), so `composite_score` substitutes `US_SPONSORSHIP_SCORE` (15/15 — no handicap) | the researched per-company `sponsorship_score` applies |
| JD "no sponsorship" text | **kept** — not disqualifying for a citizen | still discards the posting |
| Cover-letter visa paragraph | none | the locked Ireland paragraph |
| Daily apply quota | 8, **plus** any slot Ireland can't fill | 4 |

Ambiguous-location roles (`OTHER` — "Worldwide", "Americas") still ingest unless
pinned to a foreign region, and take Ireland's visa paragraph via
`config.COVER_LETTER_FALLBACK_COUNTRY`.

**Changing the set is more than one edit.** `TARGET_COUNTRIES` governs the gates
and the ranking, but the pre-filter allowlist (`profile/stack_keywords.yaml`
`location_allow`) and `config.APPLY_QUEUE_COUNTRY_QUOTAS` are separate, and rows
already in the pipeline are not swept by the gate. Run
`python scripts/scan_geography_policy.py --apply` as part of the change — see
the "Geography / US target toggle" section of `CLAUDE.md` for the full checklist.

### Two-stage workflow

1. **Ingest** creates a stub company record with neutral defaults so
   you don't pay for research on every JD.
2. **`run.py --research-queue N`** ranks the stub-attached active jobs
   by *pre-research* composite (no contamination from stub defaults),
   applies a minimum-score gate (`RESEARCH_QUEUE_MIN_SCORE`, default
   45), and runs the two-tier Haiku flow on the top N distinct
   companies.
3. **Apply queue / cover letters** rank by *full* composite — so
   sponsorship and remote-fit signal matters at the moment you decide
   to apply.

The inherited `run.py --research-top N` flag still ranks by full
composite, but the stub defaults bias which companies surface there;
`--research-queue` is the preferred entry point for routine research.

For the per-component breakdown, the title-cap buckets, and the
company-research field schema, see:

- **ARCHITECTURE.md** → `scripts/config.py` (composite, title cap,
  freshness/velocity tiers) and `scripts/research_company.py` (Tier 1 +
  Tier 2 prompts).
- **DATA.md** → `data/company_registry.json` (every researched field,
  with valid values).

---

## Cost reference

Approximate per-operation cost at current model pricing. Actual cost
varies with JD length and the resume size you carry in the system
prompt.

| Operation | Model | Approx. cost |
|---|---|---|
| Ingest + score one job | Sonnet 5.5 | ~$0.010 |
| Research one company | Haiku 4.5 + 1 web search | ~$0.03–0.05 |
| Generate cover letter (fills template placeholders only) | Sonnet 4.6 | ~$0.01; $0 when the template has only `<Date>`/`<Job Title>`/`<Company>` (no API call) |
| Generate comp estimate | Opus 4.7 | ~$0.15–0.20 |
| Answer one application question | Sonnet 4.6 | ~$0.02–0.05 |
| Generate a code drill (3–6 part series) | Sonnet 4.6 | ~$0.01–0.02 |
| Review a code-drill attempt (one part) | Sonnet 4.6 | ~$0.02–0.05 |
| Reference solution for a part (cumulative) | Sonnet 4.6 | ~$0.03–0.06 |
| Algorithm-drill explanation (once per pattern, cached) | Sonnet 4.6 | ~$0.02–0.04; $0 for interview drills (no API call) |

Bulk re-score under a new rubric:
`python scripts/rescore_all.py --dry-run` prints a projected bill before
calling Claude for any job.

---

## Project structure

```
README.md               — overview + daily operation (this file)
SETUP.md                — one-time install + configuration
ARCHITECTURE.md         — per-script tech reference
DATA.md                 — per-file data schema reference
CLAUDE.md               — SSOT conventions for code changes
requirements.txt        — Python dependencies (pip install -r)
run.py                  — CLI orchestrator
serve.py                — local web UI (localhost:5000)
scripts/
  config.py             — shared paths, constants, scoring + filter SSOTs
  geography.py          — location → country SSOT + geography gate (dependency-free; callable by JS)
  ingest.py             — fetch + validate + score + write one job
  score_jd.py           — Claude seniority + domain scoring
  research_company.py   — two-tier company research (Haiku + 1 web search)
  crawl.py              — two-lane (aggregators + ATS) crawler
  prefilter_staged.py   — relaxed pre-filter for LinkedIn-staged rows
  linkedin_fetch.py     — IMAP fetch of LinkedIn job-alert emails
  inbox_scan.py         — IMAP scan for rejection / interview replies to open applications
  mail_archive.py       — moves harvested alerts + identified replies out of the inbox
  discard_ledger.py     — inspect/backfill/reset the crawl's discard ledger
  drills.py             — generate interview-prep code drills (Java/Python) + review attempts (Sonnet)
  study_drills.py       — daily Algorithm + Interview drills from the profile/ reference banks
  migrate_drill_layout.py — one-off: split the drills project into java/ + python/
  backup_data.py        — daily local snapshots of data/*.json (stray-delete recovery)
  dashboard.py          — terminal pipeline summary
  update_status.py      — application logging + status transitions
  metrics.py            — read-only analytics for the /metrics page
  comp_estimate.py      — Opus-driven salary + bonus estimator
  answer_questions.py   — Sonnet-driven ad-hoc application question answers
  generate_cl.js        — cover-letter generator → .docx (Node)
  rescore_all.py        — bulk re-score under a new rubric
  scan_no_sponsorship.py — retroactive no-sponsorship sweep
  scan_foreign_locations.py — retroactive foreign-pinned-location sweep
  scan_geography_policy.py — retroactive sweep for TARGET_COUNTRIES /
                             US_ACCEPTED_WORK_MODELS policy changes
  resync_tracker_country.py — re-derive stored country on logged applications
  scan_duplicate_postings.py — collapse the same role posted once per office
  scan_company_overflow.py — cap active rows per company (keeps top N by composite)
  scan_stale_jobs.py    — expire jobs sitting un-applied past PIPELINE_EXPIRY_DAYS
  cleanup_staged_jd.py  — clear similar-jobs noise from staged rows
  backfill_target_boards.py — seed target_boards.json from existing jobs
  discover_boards_from_careers.py — find ATS boards from careers pages
profile/                — gitignored: your resume, rules, scoring criteria
profile.example/        — committed templates — copy to profile/ to start
data/                   — gitignored: pipeline JSON files (see DATA.md)
data/backups/           — gitignored: daily local snapshots of data/*.json
output/                 — gitignored: generated cover letters (.docx)
```

---

© 2026 Johnny Ray Blanton III. All rights reserved.
