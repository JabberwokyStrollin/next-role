# next-role — Setup

One-time installation and configuration. After this, see `README.md` for
daily operation.

---

## Prerequisites

- Python 3.11+
- Node.js 18+ — must be resolvable from the environment **`serve.py` was
  launched in**, not just your interactive shell (see the troubleshooting
  note below)
- An [Anthropic API key](https://console.anthropic.com/)

> **Cover letters fail with "Node.js not found"?** A process inherits its
> PATH at launch and never sees later changes, so a `serve.py` started from
> an automation shell, a scheduled task, or a session predating the Node
> install can end up with a PATH that omits `C:\Program Files\nodejs` even
> though `node --version` works fine in your terminal. `config.resolve_node`
> falls back to the standard install dirs, but the clean fix is to restart
> the server from a shell where `node --version` works. To confirm what the
> running server actually inherited, restart it rather than trusting your
> own shell's PATH.

---

## 1. Clone and install dependencies

```bash
git clone https://github.com/yourname/next-role.git
cd next-role

# Python dependencies
python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # Mac/Linux
pip install -r requirements.txt

# Node dependencies (cover letter generator)
npm install
```

---

## 2. Set the API key

**Windows (persistent):**

```powershell
[System.Environment]::SetEnvironmentVariable("ANTHROPIC_API_KEY", "sk-ant-...", "User")
```

**Mac/Linux:**

```bash
echo 'export ANTHROPIC_API_KEY="sk-ant-..."' >> ~/.zshrc
```

`scripts/config.py` raises `EnvironmentError` at import time if this is
unset, so every entry point fails fast on misconfiguration.

---

## 3. Configure your profile

Copy the example profile and fill in your details:

```bash
cp -r profile.example profile          # Mac/Linux
Copy-Item -Recurse profile.example profile   # Windows
```

Edit these files in `profile/`:

| File | What it controls |
|---|---|
| `resume.md` | Your resume — injected into the comp-estimate and answer-questions prompts. |
| `cover_letter_template.txt` | Your cover letter, written once, verbatim. Per job, only the `<...>` placeholders change: `<Date>`, `<Job Title>`, `<Company>` (or `<Company Name>`, `<Title>`) are filled mechanically; **any other placeholder is a brief for Claude** — write what you want there inside the brackets, optionally with an example in parentheses. Layout is line-based: line 1 = name header, line 2 = contact line, a `Re:` line is bold, the last line (signature) is bold, every other non-empty line is a paragraph and each blank line is a spacer. |
| `cover_letter_rules.md` | Now only read for its **Locked Visa / Work Authorization Paragraphs** section (appended after the signature for CA/IE roles). The tone/structure sections no longer drive generation. |
| `scoring_rubric.md` | Claude system prompt for JD scoring — your seniority and domain criteria, plus the gov-screen role-exposure classification. |
| `stack_keywords.yaml` | Keyword weights for mechanical stack scoring **and** the crawl pre-filter. |
| `algorithm_reference.md` | Question bank for the `/today` **Algorithm drill**: one `## N. Title` section per pattern, each with a `**Problem.**` paragraph and cues, then `### Java` / `### Python` fenced reference solutions, then complexity and gotchas. Missing = the section shows a notice. |
| `behavioral_reference.md` | Question bank for the `/today` **Interview drill**: one `## N. <question>` section per question with its model answer. `[CONFIRM: …]`, `[FROM JD: …]` and `STATUS: NEEDS STORY` markers are highlighted on screen. |
| `drill_focus_<language>.md` | **Optional.** Aims code-drill generation at one upcoming interview (domains, question style, gotchas to use as twists). One per language — `drill_focus_java.md`, `drill_focus_python.md`. Absent = untargeted drills. See *Code drills* below. |

> **profile/ is gitignored.** Your resume and personal scoring criteria
> never leave your machine. Back up the directory externally (OneDrive,
> Dropbox, or a private repo).

### Code drills (optional)

The `/today` **Code drills** section generates interview-prep drills in
**Java or Python** with Claude and reviews your manual attempts. There's nothing
to author — pick a language tab, click **Generate new … drill prompt** and Claude
produces a **3–6 part series**
on one small theme. Each part gives you an overview of the whole drill, a
short deliberately underspecified prompt for that part, numbered tasks for
the sitting, and a partial interface (method names + params, no return types
— deciding those is part of the drill). You work **one part per sitting**
(about an hour each): implement it by hand, then click **Finish part N — grade,
answer & complete**, which grades it and reveals the next part.

It expects a **sibling drills project** where your code + tests live, split into
one subdirectory per language:

```
applications/
  next-role/                ← this repo
  manual-code-drills/       ← sibling
    java/                   ← Maven: pom.xml + src/
      src/main/java/drills/JavaDrill1.java, JavaDrill2.java, …
      src/test/java/drills/JavaDrill1Test.java, …
    python/                 ← flat: no package, no config
      python_drill1.py, test_python_drill1.py, …
```

- The default location is `../manual-code-drills` (override with the
  `NEXTROLE_DRILLS_DIR` env var). Generated drills continue the numbering
  **per language**, after the highest impl file already in that language's
  directory — so the two tracks never leave gaps in each other.
- **All parts of a drill share one impl + test file** — later parts extend the
  class the earlier ones built, so there's one file per drill, not one per part.
- **Java** needs Maven + a JDK (run tests with `cd java && mvn test`).
  **Python** needs pytest once — `pip install pytest` — and is deliberately flat:
  no package, no `__init__.py`, no `pytest.ini`, because pytest's default import
  mode puts the directory on `sys.path` so `from python_drill1 import
  PythonDrill1` resolves with zero config. Keep the `test_` prefix on test files
  or `pytest` silently collects nothing. Standard library only.
- **Migrating an older layout.** If your `manual-code-drills` still has
  `pom.xml`/`src/` at the top level and `Drill<N>.java` names, run
  `python scripts/migrate_drill_layout.py` (dry run) then `--apply`. It moves the
  Maven project into `java/`, creates `python/`, renames the sources, and rewrites
  the stored attempt snapshots + reference solutions in `data/drills.json` so
  Undo still produces code that compiles.
- **Aiming drills at one interview (optional).** Create
  `profile/drill_focus_<language>.md` — e.g. `profile/drill_focus_python.md` —
  describing the domains to draw themes from, the style of question the company
  asks, and gotchas worth using as later-part twists. It's injected into the
  generation prompt while the file exists; delete it to go back to untargeted
  drills. HTML comments in the file are stripped, so you can keep notes-to-self at
  the top. A focus only changes *what* is chosen — it can't relax part sizing, add
  hints, or leak later parts.
- Sitting length and series length are tunable in `scripts/config.py`:
  `DRILL_PART_TARGET_MINUTES` (60), `DRILL_MIN_PARTS` / `DRILL_MAX_PARTS`
  (3–6). They're interpolated straight into the generation prompt.
- **Open manual-code-drills** launches the folder in your editor. It defaults
  to the **VS Code** CLI (`code`), which works out of the box if VS Code's
  "code" command is on your PATH (it is by default on Windows). To use a
  different editor, set `NEXTROLE_EDITOR_CMD` to its CLI:

  ```powershell
  $env:NEXTROLE_EDITOR_CMD = "code"          # VS Code (default)
  # or an IntelliJ launcher, Sublime, etc.:
  # $env:NEXTROLE_EDITOR_CMD = "C:\Program Files\JetBrains\...\bin\idea64.exe"
  ```

  If the launch fails, the button falls back to opening the folder in File
  Explorer.
- Generation + review use the same `ANTHROPIC_API_KEY` and Sonnet model as
  cover letters; next-role never compiles, runs or lints your code. Drill
  state is stored in `data/drills.json` (gitignored).

### Resume tips

- `profile/resume.md` holds the active resume variant (currently US-remote;
  the old Canada variant is kept as `profile/resume.canada.md.bak`). There's
  no automatic per-country resume switching — swap the file when you change
  target market. Its `## Key Differentiators` and `## Accuracy Constraints`
  sections aren't on the delivered .docx; keep them when re-syncing.
- `serve.py /resume` parses Experience and Education sections out of
  `resume.md` for the copy-paste snippet builder — keep the section
  headings (`## Experience`, `## Education`) and the date-range format
  (`Jan 2020 – Mar 2026`).

### Scoring rubric

`profile/scoring_rubric.md` is the system prompt Claude sees when scoring
a JD. It defines two output ranges:

- `seniority_score` — 0-25
- `domain_fit_score` — 0-20

If you change these ranges, update `scripts/config.py:COMPONENTS` to
match — the composite math reads `native_max` from there.

---

## 4. (Optional) Data persistence

`data/` and `output/` are gitignored. The easiest way to persist them
across machines is a symlink to a cloud-synced folder:

```powershell
# Windows — move data/ to OneDrive, symlink back
Move-Item data "$env:USERPROFILE\OneDrive\next-role-data"
New-Item -ItemType SymbolicLink -Path data -Target "$env:USERPROFILE\OneDrive\next-role-data"
```

**Automatic snapshots.** Opening `/today` also takes an at-most-once-per-day
snapshot of the `data/*.json` files into `<backup-dir>/<date>/` (kept 7 days;
`scripts/backup_data.py`), so a stray delete or corrupt write is recoverable by
copying the file back. The default backup dir is `data/backups/` (in-repo,
gitignored) — that guards individual files *within* `data/`. To also survive
losing the whole `data/` tree, set `NEXTROLE_BACKUP_DIR` to a path **outside the
repo** (ideally the cloud-synced folder above):

```powershell
$env:NEXTROLE_BACKUP_DIR = "$env:USERPROFILE\OneDrive\next-role-backups"
```

See `DATA.md` for the full schema of every file under `data/`.

---

## 5. (Optional) IMAP credentials for LinkedIn ingest + mailbox scan

Two `/today` features read your inbox over IMAP (stdlib `imaplib` — no
third-party email integration) and share the same three env vars below:

- **LinkedIn ingest** (Status → LinkedIn section) pulls job postings out of
  LinkedIn job-alert emails so you don't have to copy URLs by hand — it filters
  to a sender allowlist, parses each email's HTML, and stages the postings for
  per-row review and ingest.
- **Mailbox scan** (Status updates section → *Scan inbox for replies*, or
  `python scripts/inbox_scan.py`) reads inbox mail from the last
  `INBOX_SCAN_WINDOW_DAYS` days, matches it to your open applications, and
  stages any detected rejection / interview-request replies for one-click
  status updates. Unlike LinkedIn ingest, the scanner **never marks messages
  read** and keeps its own dedup state.

Skip this section if you're sticking to the crawl + manual ingest paths.

**For Gmail**, generate an app password at
[myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)
(requires 2FA on your account). The app password is **not** your account
password — Google issues a separate 16-character token for IMAP clients.

**Windows (persistent):**

```powershell
[System.Environment]::SetEnvironmentVariable("NEXTROLE_IMAP_HOST", "imap.gmail.com", "User")
[System.Environment]::SetEnvironmentVariable("NEXTROLE_IMAP_USER", "you@gmail.com", "User")
[System.Environment]::SetEnvironmentVariable("NEXTROLE_IMAP_APP_PASSWORD", "abcd efgh ijkl mnop", "User")
```

**Mac/Linux:**

```bash
cat >> ~/.zshrc <<'EOF'
export NEXTROLE_IMAP_HOST="imap.gmail.com"
export NEXTROLE_IMAP_USER="you@gmail.com"
export NEXTROLE_IMAP_APP_PASSWORD="abcd efgh ijkl mnop"
EOF
```

For other providers, swap `NEXTROLE_IMAP_HOST` for your provider's IMAP
host (e.g. `outlook.office365.com`, `imap.fastmail.com`) and follow that
provider's app-password flow.

Both features also move finished mail into `next-role/LinkedIn Archive` and
`next-role/Response Archive`, created on first use (see README *Inbox
archiving*). This needs a server with IMAP `MOVE` support, which Gmail has;
without it, mail stays put and `/today` shows a warning.

### Optional env vars

| Var | Purpose |
|---|---|
| `NEXTROLE_EDITOR_CMD` | Editor CLI for the Code-drills **Open manual-code-drills** button (default `code`, VS Code). Falls back to the OS file manager if the launch fails. |
| `NEXTROLE_DRILLS_DIR` | Override the sibling drills project location (default `../manual-code-drills`). |
| `NEXTROLE_BACKUP_DIR` | Where daily `data/` snapshots are written (default `data/backups/`, in-repo). Set to a path outside the repo so snapshots survive a full `data/` loss. |

### Sender allowlist

`data/email_config.json` is auto-created on first fetch with
`jobalerts-noreply@linkedin.com`. Extend it with any sender that emails
you job alerts:

```json
{ "senders": ["jobalerts-noreply@linkedin.com", "alerts@otta.com"] }
```

The fetch looks at alerts from the last 14 days (`--window-days N` to change
it), **whether or not you've already opened them in your mail client**, and
never marks anything read. Dedup is the Message-ID list in
`data/email_state.json`. Run `python scripts/linkedin_fetch.py --reset` to
clear it (and the staged list) and re-stage everything in the window.

The sender allowlist applies to **LinkedIn ingest only** — the mailbox scan
(`inbox_scan.py`) ignores it and instead matches every recent inbox message
against your open applications by company name / sender domain. The scan tracks
its own processed-Message-ID list in `data/inbox_scan_state.json` (never the
server `\Seen` flag) — every message whose body it read, matched or not, so a
re-scan skips work it has already done; `python scripts/inbox_scan.py --reset`
clears it along with the staged matches.

**Expect the first scan of a busy mailbox to take a while.** It reads the
headers of every INBOX message in the look-back window, then downloads the body
of each one whose sender/subject names a company you have an open application
with. On a ~400-message 14-day window that's roughly 90s; subsequent scans are
a few seconds, because the processed-ID list means only genuinely new mail is
downloaded. `serve.py` allows the scan 300s before reporting a timeout.

If the mail server stalls or is unreachable, the scan gives up on a single
socket operation after `linkedin_fetch.IMAP_TIMEOUT_SECONDS` (60) and reports
`ERROR: could not connect to <host>` — so a network problem reads as a network
problem rather than as a 300s timeout. The same timeout covers the LinkedIn
email fetch (`scripts/linkedin_fetch.py`), which shares the constant.

---

## 6. (Optional) Crawl configuration

`run.py --crawl` and `python scripts/crawl.py` run two-lane discovery
across the public job boards. The crawl reads its config from two files.

### `data/target_boards.json` — Lane 2 (direct ATS polling)

List of ATS boards the crawler polls directly. The file is empty by
default; entries get appended automatically as `crawl.py` and
`ingest.py` see apply URLs that match a known ATS. You can also seed it
by hand:

```json
[
  {"company": "Acme Data",   "ats": "greenhouse", "slug": "acmedata"},
  {"company": "Stream Co",   "ats": "lever",      "slug": "streamco"},
  {"company": "Pipeline Inc","ats": "ashby",      "slug": "pipelineinc"}
]
```

- `ats` is one of `greenhouse`, `lever`, or `ashby` for boards the
  crawler can actually fetch. `workday` and `smartrecruiters` are also
  recorded by `detect_ats` for visibility, but `crawl.py` skips them
  silently (no implementation).
- `slug` is the company identifier in the board URL (e.g.
  `boards.greenhouse.io/<slug>`).

Two helpers grow this list in bulk:

```bash
# Seed from companies already in job_pipeline.json
python scripts/backfill_target_boards.py --dry-run

# Scrape every careers page in company_registry.json for an embedded ATS
python scripts/discover_boards_from_careers.py --dry-run --verbose
```

See `ARCHITECTURE.md` for details on each script.

### `profile/stack_keywords.yaml → crawl:` — pre-filter + Lane 1 queries

The `crawl:` section of `stack_keywords.yaml` controls both the mechanical
pre-filter (run before any Claude call) and the aggregator queries:

| Key | Purpose |
|---|---|
| `seniority_titles` | List of terms; the job title must contain at least one. |
| `title_exclude` | List of terms; reject the title if any appears as a whole word (filters pre-sales / customer-success roles that slip past `architect` / `lead`, and management titles such as `director` and `vice president` that slip past `senior`). Whole-word match is letter-boundary-aware, so `intern` blocks `"Software Intern"` but not `"... International"`; multi-word terms like `solutions architect` work too. Variants that share a prefix need separate entries — e.g. list both `intern` and `internship`. |
| `location_allow` | List of regions; the location must contain at least one (or `remote`). This is the *positive* allowlist (first gate) and now includes US/region tokens (`united states`, `usa`, `north america`, `worldwide`, `anywhere`) so US-eligible remote roles aren't dropped before the US gate. A separate code-level gate (`config.location_passes`, driven by `TARGET_COUNTRIES`) then subtracts US rows when US is disabled or not remote — see "Targeting the US" below. |
| `aggregator_tags` | List of tag groups for the RemoteOK API. Each top-level item is one API call; tags within an inner list are AND-filtered (e.g. `- [kafka, java]`). For one-or-the-other alternates (technologies that don't co-occur), write them as separate items. |
| `aggregator_keywords` | List of Remotive full-text search queries. Each item is one query string (e.g. `- kafka flink java`). |
| `min_pre_filter_score` | Minimum stack-keyword score required before full ingest. |

The `keywords:` and `max_score:` sections of the same file drive the
mechanical stack score (`stack_match_score`) for every JD — used by both
ingest and the pre-filter. See `ARCHITECTURE.md` for the SSOT rules
around stack scoring.

### Target geographies (US remote-only + Ireland)

The pipeline targets the **US** (remote only) and **Ireland** (any work model).
Active geographies are one constant in `scripts/geography.py` (the location-SSOT
module):

```python
TARGET_COUNTRIES: frozenset[str] = frozenset({"IE", "US"})
```

**Canada was removed on 2026-10-03** — the operator pivoted to a primarily
US-remote search after Canadian employers went unresponsive once sponsorship was
disclosed. Canadian locations still *derive* as `CA`; they're simply no longer
targeted, so the geography gate drops them.

A multi-country posting ("Remote, Canada; Remote, United States") resolves to an
**enabled** country in preference to a disabled one, so combined CA/US listings
correctly read as US. Among enabled countries the order is IE > CA > US, so a
combined IE/US posting still resolves to the sponsorship-bearing market.

You also need US/region tokens in `location_allow` (in your gitignored
`profile/stack_keywords.yaml`) so US-eligible remote roles survive the first
gate — `united states`, `usa`, `north america`, `worldwide`, `anywhere`. Without
them, region-only locations like `"USA"`/`"Worldwide"` are dropped at
`location_allow` before the US gate ever runs. (These are already present in the
maintained profile.) Irish cities beyond Dublin need no token — the positive
gate is "`location_allow` matches **OR** `derive_country` is in
`TARGET_COUNTRIES`", and `geography.py` already knows Cork, Galway and Limerick.

What targeting the US turns on (all keyed off `config.derive_country(location)`):

- **Non-office intake, in two stages.** US roles ingest unless they're
  office-bound. With US off, US roles are excluded entirely.

  1. **Cheap string pre-screen** (`config.location_passes`, in both pre-filters
     and at ingest). A remote marker in the *location* passes immediately —
     this check (`config.is_remote_role`) is **source-aware**, so a region-only
     "USA" counts as remote from a remote-only board (RemoteOK / Remotive) but
     not from an ATS board. Otherwise the **JD body** decides: the role is kept
     unless `geography.names_office_requirement` finds an explicit requirement
     ("three days a week in the office", "hybrid working model", "based in our
     Seattle office"). This is tuned for recall — it rejects the obvious cases
     for free and lets ambiguous ones through.
  2. **Accurate pass at ingest.** Claude returns a `work_model`
     (`remote`/`hybrid`/`onsite`/`unstated`) on the JD-scoring call it already
     makes, and `config.work_model_discard_reason` drops US roles whose model
     isn't in `US_ACCEPTED_WORK_MODELS` — **currently `{"remote"}`**, i.e.
     confirmed-remote only. Hybrid, onsite *and* `unstated` are all discarded.
     Add `"unstated"` back to keep JDs that simply don't say (the old default,
     higher recall at the cost of triage), or add `"hybrid"` if you'd accept a
     commute. The resolved value is stored as the job's `job_type`.

     Note the cost of the current setting: because the work model is an output
     of the scoring call, an `unstated` US role is discarded only *after* a
     Sonnet call has been spent on it.

  Why two stages: requiring an explicit remote marker in the location field
  dropped ~939 US roles across 14 real boards, and only ~43% of those actually
  stated an office requirement — most postings simply don't put the work model
  in that field. (Note: most crawl volume is the niche stack at Staff level, so
  geography is rarely the binding filter — `title_seniority` and `stack` drop
  the bulk.)
- **No-sponsorship JDs kept.** The ingest-time `detect_no_sponsorship` discard
  is skipped for US roles (you're a US citizen), so "we do not sponsor"
  boilerplate no longer throws the posting away. CA/IE still honor it.
- **No US sponsorship handicap.** `composite_score` substitutes
  `US_SPONSORSHIP_SCORE` for the company sponsorship score on US roles. It is
  **`15`/15** — the full native max — because sponsorship is simply not a
  question for a citizen, so US and Irish roles compete on stack, seniority and
  freshness alone. It was `3` while the US was a stop-gap behind Canada; lower
  it again in `config.py` to reintroduce a deliberate tilt toward Ireland.
- **Cover-letter work authorization.** US cover letters get **no**
  work-authorization paragraph — a US citizen applying to a US role needs none.
  `run.py` omits `--country` for US jobs and `generate_cl.js` doesn't derive US,
  so the visa section is cleanly skipped. (Ireland still gets its locked
  paragraph from `profile/cover_letter_rules.md`; ambiguous `OTHER` locations
  fall back to `config.COVER_LETTER_FALLBACK_COUNTRY`.)

**Changing `TARGET_COUNTRIES` is not a one-line change.** The constant governs
the gates and the ranking, but `location_allow` and
`config.APPLY_QUEUE_COUNTRY_QUOTAS` are separate edits, and rows already in the
pipeline keep flowing until swept — the gate blocks future ingest, not existing
inventory. Run `python scripts/scan_geography_policy.py --apply` as part of the
change (dry-run by default). `CLAUDE.md` carries the full checklist.

---

## Verification

After setup, run a dry crawl and a dashboard to verify everything is
wired up:

```bash
python run.py --crawl --dry-run
python run.py --dashboard
```

If the crawl prints a funnel breakdown without errors and the dashboard
prints "No jobs in pipeline" (because you haven't ingested any yet),
you're good to go. See `README.md` for the daily-operation flow from
here.
