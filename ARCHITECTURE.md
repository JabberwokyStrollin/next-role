# next-role — Architecture & Script Specifications

This is the engineer-facing companion to `README.md`. The README explains how
to install and use next-role; this document specifies what each script does
internally — every function, its parameters, and its role in the pipeline.

Two cross-cutting rules govern most of the code and are referenced throughout:

- **Scoring SSOT.** Composite weights, native score ranges, and the title-cap
  rules live exclusively in `scripts/config.py`. No other file may duplicate
  them or define a parallel `composite_score`. See `CLAUDE.md` for the full
  convention.
- **Company-filter SSOT.** `scripts/config.py:company_block_reason` is the
  only rule for "should this company be hidden from apply surfaces". It is
  consulted at apply time only, never at ingest or crawl time.

---

## Table of contents

**Foundational**

- [`scripts/config.py`](#scriptsconfigpy) — shared paths, constants, SSOTs, mechanical scoring
- [`scripts/geography.py`](#scriptsgeographypy) — location → country SSOT + geography gate (dependency-free; re-exported by config, callable by JS)

**Pipeline (ingest → score → research)**

- [`scripts/ingest.py`](#scriptsingestpy) — fetch + validate + score + write a single job
- [`scripts/score_jd.py`](#scriptsscore_jdpy) — Claude judgment for seniority + domain fit
- [`scripts/research_company.py`](#scriptsresearch_companypy) — two-tier company research (Haiku)
- [`scripts/crawl.py`](#scriptscrawlpy) — two-lane (aggregators + ATS direct) crawler
- [`scripts/prefilter_staged.py`](#scriptsprefilter_stagedpy) — relaxed pre-filter for staged LinkedIn rows
- [`scripts/linkedin_fetch.py`](#scriptslinkedin_fetchpy) — IMAP fetch of LinkedIn job-alert emails
- [`scripts/inbox_scan.py`](#scriptsinbox_scanpy) — IMAP scan for rejection / interview replies to open applications
- [`scripts/mail_archive.py`](#scriptsmail_archivepy) — moves harvested alerts + identified replies out of the inbox
- [`scripts/discard_ledger.py`](#scriptsdiscard_ledgerpy) — inspect / backfill / reset the crawl's discard ledger (no Claude)
- [`scripts/drills.py`](#scriptsdrillspy) — generate interview-prep code drills + review manual attempts (Sonnet)
- [`scripts/study_drills.py`](#scriptsstudy_drillspy) — daily Algorithm + Interview drills from the `profile/` reference banks (Sonnet, explanations only)
- [`scripts/backup_data.py`](#scriptsbackup_datapy) — daily local snapshots of the gitignored data/ files

**Surfaces (CLI + web)**

- [`run.py`](#runpy) — root CLI orchestrator
- [`serve.py`](#servepy) — local web UI (Flask-free stdlib HTTP)
- [`scripts/dashboard.py`](#scriptsdashboardpy) — terminal pipeline summary
- [`scripts/update_status.py`](#scriptsupdate_statuspy) — application logging + status transitions
- [`scripts/metrics.py`](#scriptsmetricspy) — read-only analytics behind the `/metrics` route

**Per-job utilities**

- [`scripts/comp_estimate.py`](#scriptscomp_estimatepy) — Opus-driven salary + bonus estimator
- [`scripts/generate_cl.js`](#scriptsgenerate_cljs) — Node-side `.docx` cover-letter generator

**One-off maintenance**

- [`scripts/rescore_all.py`](#scriptsrescore_allpy) — bulk re-score under a new rubric
- [`scripts/scan_no_sponsorship.py`](#scriptsscan_no_sponsorshippy) — retroactive no-sponsorship sweep
- [`scripts/scan_foreign_locations.py`](#scriptsscan_foreign_locationspy) — retroactive foreign-pinned-location sweep
- [`scripts/scan_geography_policy.py`](#scriptsscan_geography_policypy) — retroactive sweep for `TARGET_COUNTRIES` / `US_ACCEPTED_WORK_MODELS` changes
- [`scripts/scan_duplicate_postings.py`](#scriptsscan_duplicate_postingspy) — collapse the same role posted per-office
- [`scripts/scan_company_overflow.py`](#scriptsscan_company_overflowpy) — per-company pipeline inventory cap
- [`scripts/resync_tracker_country.py`](#scriptsresync_tracker_countrypy) — re-derive stored `country` on logged applications
- [`scripts/scan_stale_jobs.py`](#scriptsscan_stale_jobspy) — expire jobs sitting un-applied past `PIPELINE_EXPIRY_DAYS`
- [`scripts/cleanup_staged_jd.py`](#scriptscleanup_staged_jdpy) — clear similar-jobs noise from staged rows
- [`scripts/backfill_target_boards.py`](#scriptsbackfill_target_boardspy) — discover ATS boards from existing pipeline
- [`scripts/discover_boards_from_careers.py`](#scriptsdiscover_boards_from_careerspy) — discover ATS boards from careers pages

---

## `scripts/config.py`

**Role.** Foundational module imported by every other script in the pipeline.
Holds repo paths, data-file locations, Claude model IDs, the two SSOTs
(scoring + company-filter), mechanical scoring helpers that don't require an
API call (stack-keyword match, velocity tier, freshness bonus, title-based
seniority cap, no-sponsorship detector), and JSON / date helpers. **No
business logic lives anywhere else that could equivalently live here** — if
you're tempted to redefine a constant in another script, it belongs in this
file.

### Module-level constants

| Name | Type | Purpose |
|---|---|---|
| `ROOT` | `Path` | Repo root (two levels above `config.py`). |
| `DATA_DIR` | `Path` | `<ROOT>/data` — gitignored pipeline JSON files. Auto-created. |
| `COMPANY_REGISTRY_PATH` | `Path` | `data/company_registry.json` — per-company research. |
| `JOB_PIPELINE_PATH` | `Path` | `data/job_pipeline.json` — every ingested job. |
| `APPLICATION_TRACKER_PATH` | `Path` | `data/application_tracker.json` — submitted applications. |
| `PROCESS_LOG_PATH` | `Path` | `data/process_log.json` — pipeline event log. |
| `TARGET_BOARDS_PATH` | `Path` | `data/target_boards.json` — ATS boards the crawler polls. |
| `CRAWL_LOG_PATH` | `Path` | `data/crawl_log.jsonl` — JSONL append-only crawler log. |
| `COMP_ESTIMATES_PATH` | `Path` | `data/comp_estimates.json` — comp-estimate results keyed by job_id. |
| `APPLICATION_QUESTIONS_PATH` | `Path` | `data/application_questions.json` — answer-questions records keyed by job_id (dict, not list). |
| `RESUME_ENTRY_NOTES_PATH` | `Path` | `data/resume_entry_notes.json` — global supplemental notes per resume-entry slug. |
| `PROFILE_DIR` | `Path` | `<ROOT>/profile` — gitignored user-rules directory. |
| `COVER_LETTER_RULES` | `Path` | `profile/cover_letter_rules.md` — holds the locked per-country visa paragraphs read by `generate_cl.js` (the letter body itself comes from `profile/cover_letter_template.txt`). |
| `RESUME_PATH` | `Path` | `profile/resume.md` — active resume. |
| `SCORING_RUBRIC_PATH` | `Path` | `profile/scoring_rubric.md` — Claude system prompt for JD scoring. |
| `STACK_KEYWORDS_PATH` | `Path` | `profile/stack_keywords.yaml` — keyword weights + crawl pre-filter. |
| `ANSWER_QUESTIONS_RULES` | `Path` | `profile/answer_questions_rules.md` — system-prompt rules for `scripts/answer_questions.py`. |
| `RESUME_ENTRY_SLUGS` | `dict[str, str]` | Slug → human-readable label registry for the resume entries `answer_questions.py` can cite. SSOT — both the prompt and the UI chip picker read from here. |
| `OUTPUT_DIR` | `Path` | `<ROOT>/output` — generated `.docx` cover letters. Auto-created. |
| `ANTHROPIC_API_KEY` | `str` | Read from environment; module-level `EnvironmentError` if unset. |
| `_NODE_FALLBACK_DIRS` | `tuple[Path, ...]` | Standard Windows Node install dirs, searched by `resolve_node` when PATH lookup fails. |
| `NODE_MISSING_MSG` | `str` | **SSOT** operator-facing message when Node can't be found — used by both `serve.py` and `run.py`. |
| `CLAUDE_MODEL` | `str` | Sonnet 5.5 model ID (`claude-sonnet-5-5`) — used for JD scoring. Was Sonnet 4.5 until that model was retired on 2026-11-30. |
| `CLAUDE_MODEL_FAST` | `str` | Haiku 4.5 model ID — used for company research (~10× cheaper). |
| `CL_MODEL` | `str` | Sonnet 4.6 model ID — used for cover letters (`generate_cl.js`) and answer-questions (`answer_questions.py`). |
| `STACK_KEYWORDS` | `dict[str, int]` | Lowercased keyword → points map, loaded from YAML at import time. |
| `STACK_SCORE_MAX` | `int` | Cap for `compute_stack_score`; from YAML `max_score`. |
| `COMPONENTS` | `dict[str, ScoringComponent]` | **SSOT** for both scoring profiles' weights + native max per signal. |
| `COMPOSITE_MAX` | `int` | Sum of all `COMPONENTS[k].weight` — the full composite ceiling (130). |
| `PRE_RESEARCH_MAX` | `int` | Sum of all `COMPONENTS[k].pre_research_weight` — the pre-research composite ceiling (100). |
| `RESEARCH_QUEUE_MIN_SCORE` | `int` | Pre-research-score gate (45) for the research queue — jobs below this don't get research budget. |
| `US_SPONSORSHIP_SCORE` | `int` | Sponsorship value (native 0-15) substituted for the company score on US-derived roles in `composite_score`. **Currently `15` — the full native max, i.e. no handicap**, because sponsorship is a non-question for a citizen. It was `3` while the US sat behind Canada as a stop-gap; any value below 15 reintroduces a tilt toward Ireland. Only consulted when `"US" in TARGET_COUNTRIES`. |
| Geography constants (`TARGET_COUNTRIES`, `REMOTE_ONLY_SOURCES`, the location token lists, region codes) | — | Defined in [`scripts/geography.py`](#scriptsgeographypy); re-exported here. |
| `VELOCITY_TIERS` | `list[(int, int)]` | `(max_days_since_posted, score)`; first match wins; default 0. |
| `FRESHNESS_TIERS` | `list[(int, int)]` | `(max_age_days, bonus)`; bonus stacks on top of velocity. |
| `STALENESS_TIERS` | `dict[str, (int, int)]` | Inclusive day-range per tier label (`fresh` / `soft_stale` / `hard_stale`). |
| `GHOSTED_DAYS` | `int` | Applications with no response after N days (21) auto-flip to `ghosted` (see `auto_age_application`). |
| `GHOSTED_REJECTED_DAYS` | `int` | A `ghosted` application still un-answered after N days (45) since applying auto-converts to `rejected` (reason `ghosted_timeout`). Must exceed `GHOSTED_DAYS`. |
| `PIPELINE_EXPIRY_DAYS` | `int` | An un-applied job (`active` / `cover_letter_ready`) older than N days (30) since ingest (`date_found`) auto-archives with reason `stale_pipeline` (see `scan_stale_jobs.archive_stale_jobs`, auto-run at end of crawl). Distinct from `STALENESS_TIERS` (scoring, keyed off `date_posted`) and `auto_age_application` (ages applications, not jobs). |
| `REJECTION_REASONS` | `dict[str, str]` | SSOT for rejection-reason key → human label: `generic`, `position_filled`, `interview_failed`, `ghosted_timeout`. Consumed by serve.py status buttons, `metrics.py`, and the inbox scanner. |
| `DAILY_APPLICATION_GOAL` | `int` | Applications-per-day target (10). The `/today` "Cover letters & apply" section auto-earns its green checkmark once this many applications are logged *today*. Derived from `application_tracker.date_applied`, so it resets daily. serve.py reads the constant; never hardcode the number. |
| `ALGORITHM_REFERENCE_PATH`, `BEHAVIORAL_REFERENCE_PATH`, `ALGORITHM_DRILLS_PATH`, `INTERVIEW_DRILLS_PATH`, `DAILY_ALGORITHM_GOAL`, `DAILY_INTERVIEW_GOAL` | Path / `int` | Study drills (`scripts/study_drills.py`): the two `profile/` question banks, their progress stores under `data/`, and the items-per-day goals (1 each) that auto-earn the `/today` *Algorithm drill* / *Interview drill* checkmarks. |
| `DAILY_DRILL_GOAL` | `int` | Code-drill-**parts**-per-day target (1). The `/today` "Code drills" section auto-earns its checkmark once this many drill *parts* are marked complete *today* (`drills_completed_today`). Parts, not whole drills — one part is one sitting. |
| `DRILL_PART_TARGET_MINUTES`, `DRILL_MIN_PARTS`, `DRILL_MAX_PARTS` | `int` | Sitting budget per drill part (60 min) and the number of parts a generated drill is split into (3–6 — each part is one method plus its tests, so a theme needs more of them). Read by `drills._generate_system(language)` (which interpolates all three into the prompt) and by `serve.render_drills_body` for the "budget about N minutes" note. |
| `DRILLS_STORE_PATH`, `MANUAL_CODE_DRILLS_DIR`, `EDITOR_CMD` | Path / str | Generated-drill store (`data/drills.json`); the sibling project holding the code (default `../manual-code-drills`, override `NEXTROLE_DRILLS_DIR`) — **one subdirectory per language** (`java/`, `python/`), with the editor opened on the ROOT so one window holds every track; the editor CLI for the open button (`NEXTROLE_EDITOR_CMD`, default `"code"` for VS Code → file-manager fallback on failure). |
| `DATA_BACKUP_DIR`, `DATA_BACKUP_RETAIN_DAYS` | Path / int | Daily-snapshot dir (default `data/backups/`; override with `NEXTROLE_BACKUP_DIR` to a path outside the repo so snapshots survive a full `data/` loss) and retention (7). See `scripts/backup_data.py`. |
| `DRILL_LANGUAGES`, `DEFAULT_DRILL_LANGUAGE`, `DrillLanguage` | `dict[str,DrillLanguage]` / str / dataclass | **Drill-language SSOT.** One frozen record per language holding everything that varies: `key`, `label`, `subdir`, `impl_rel`/`test_rel` (filename templates, `{n}` = drill number), `class_tmpl`/`test_class_tmpl`, `comment` (line-comment prefix), `fence` (markdown code fence), `test_framework`, and the two graded vocabularies. Currently `java` (`java/src/main/java/drills/JavaDrill{n}.java`, JUnit 5) and `python` (flat `python/python_drill{n}.py` + `test_python_drill{n}.py`, pytest). Default is `java` because every pre-split drill lacks a `language` field and must read as Java or its history detaches from its files. Each language is its own **numbering track**. Filenames carry the language prefix — redundant inside a directory but not in an editor tab strip — spelled each language's own way (PascalCase class-per-file for Java, snake_case module for Python), since `idiomatic_<language>` is a graded skill and these files are the practice material. |
| `DRILL_SKILL_MAX`, per-language `skills`/`idioms` | `int` / `dict[str,str]` | The score scale (0–5) and the two graded vocabularies, which now live **on the language spec** and are read through `drill_skills(language)` / `drill_idioms(language)`. Java: how *well* (correctness, data_structures, **idiomatic_java**, complexity, tests, decomposition) and *which* idioms (streams, lambdas, optional, records, pattern_matching, collections_api, generics, polymorphism, concurrency, legacy_java8) — **these keys must not be renamed**, they are the keys in every existing stored assessment and `_split_assessment` drops unknown keys, so a rename would silently erase graded history rather than fail loudly. Python swaps in **idiomatic_python** and its own 13 idioms (comprehensions, generators, dataclasses, collections_module, itertools_functools, context_managers, type_hints, dunder_methods, exceptions_eafp, decimal_exact, unpacking, sorting_keys, legacy_python) — `decimal_exact` is an *idiom* rather than a correctness check because reaching for `Decimal` on money is a habit, and the idiom axis is what measures habits reached for at all. Interpolated into `drills._review_system(language)` and used to sanitize what comes back, so the prompt, the stored assessment and the derived profile can't drift. |
| `DRILL_GRADE_HALF_LIFE` | `int` | A grade's influence halves every this many graded parts (5). Applied to **both** axes by `_recency_weights`, so improvement surfaces and old grades stop anchoring — a lifetime average can't show progress. Weighted by **position, not wall-clock time**: a fortnight off shouldn't erase the profile, only further practice should move it. |
| `DRILL_PROFICIENCY_MIN_SAMPLES`, `DRILL_WEAK_SKILL_THRESHOLD`, `DRILL_RARE_IDIOM_MAX_USES`, `DRILL_MAX_TARGET_SKILLS` | `int` / `float` / `int` / `int` | Profile thresholds: a skill needs ≥2 graded parts before it can be called weak (one bad sitting is noise), a mean under 3.5/5 is weak, an idiom used in ≤1 part is a breadth gap, and the generation brief names at most the 3 worst skills. The profile keeps the full truth; the **brief is a priority list** — a harsh reviewer flags every skill at once early on, and "everything is weak" gives the generator nothing to aim at. |
| Proficiency helpers | funcs | All **scoped to one language**, because neither axis transfers — `idiomatic_java` and `idiomatic_python` are different dimensions and an idiom vocabulary is meaningless across languages, so pooling them would report a Python track as never having reached for `streams` and aim its next drill at a Java idiom that doesn't exist. `drill_skills(language)` / `drill_idioms(language)` (the vocabularies — the **only** way to read them, so nothing can grade an attempt against the wrong language's list); `drill_assessments(drills, language)` (every stored per-part grade on that track, oldest first — one per part); `drill_proficiency(drills, language)` (**derived, recency-weighted** profile: per-skill mean/count/weak, per-idiom uses/raw/rare, plus `weak_skills` worst-first and `rare_idioms` least-used-first — `mean` and `uses` are weighted, `count` and `raw` are honest sample counts); `_recency_weights(n)` (oldest-first half-life weights; newest always 1.0); `drill_proficiency_brief(drills, language)` (plain-text summary for the generation prompt, `""` until something is graded **on that track**, so a newly added language starts untargeted). |
| `drill_focus_path(language)`, `drill_focus(language)` | funcs | Optional per-language generation steer at `profile/drill_focus_<language>.md`: the domains to draw themes from and the gotchas worth using as later-part twists, for one specific upcoming interview. Absent file = untargeted generation, which is the right default once an interview has passed. A **file** rather than prompt text because a focus is temporary by nature and a file the operator deletes beats prompt text someone has to remember to rip back out — editing it needs no code and no doc change. HTML comments (including multi-line) are stripped, so instructions-to-self at the top of the file never reach the model. What a focus may and may not do is enforced in the generation prompt: it constrains the CHOICE of theme and twist and can **never** relax the part sizing, the one-method cap, the line budget, the no-coaching rule or the ban on foreshadowing later parts — otherwise a focus file becomes a way to quietly undo the sitting budget. |
| `CORRECT_CODE_BEGIN`/`_END`, `CORRECT_CODE_BEGIN_PY`/`_END_PY`, `strip_correct_code(text)` | str / func | Markers delimiting a reference solution appended **into** the operator's own files, and the function that removes it again. **Legacy-only now** — finishing a part *rewrites* the files (`drills.install_reference_code`) instead of appending, so nothing writes these any more; but files and stored `attempt` snapshots from before that change still carry the block, and grading it as the candidate's own work would inflate the profile exactly as it did then. `review_drill` therefore still **strips it before grading**. Java's form is a block comment so the file still compiles (two same-named classes can't coexist); Python has no block comment, so its form is line comments. `strip_correct_code` handles **both** marker styles rather than taking a `language` — they can't collide (a Java block comment isn't valid Python and vice versa), and threading a language through `capture_attempt`/`review_drill` purely for legacy data would be noise. An unterminated block drops everything from its start, since the remainder can't be trusted to be the operator's code. |
| `DISCARDED_URLS_PATH`, `DISCARD_REASONS` | Path / `dict[str,str]` | The discard ledger (`data/discarded_urls.json`) and its reason codes (`validation`, `location`, `ethics`, `no_sponsorship`, `work_model`). The codes are the reset selector — renaming one orphans existing entries. |
| Discard-ledger helpers | funcs | `load_discarded_urls()` / `save_discarded_urls()`; `record_discarded_url(url, reason, detail, company, title)` (overwrites, never duplicates; ignores an empty URL); `is_url_discarded(url, ledger=None)`; `clear_discarded_urls(reason=None)` → count removed. **Why it exists:** a discard never reaches `job_pipeline.json`, so the crawl's URL dedup has no memory of it and re-processes it every run — and the work-model verdict costs a Sonnet call to reach. Measured at 860 wasted scoring calls / 10.1h across 7 runs. |
| Drill helpers | funcs | `drill_lang(language)` → the `DrillLanguage` spec (tolerant: unknown/None → default, since the key arrives from a URL query string and a stored record as well as the CLI, and a typo should show the default track rather than 500 `/today`); `drill_language_of(record)` (absent field = java); `drill_lang_root(language)`; `drill_impl_path(n, language)` / `drill_test_path(n, language)` (**one file per drill, shared by all its parts**); `drill_class_name(n, language)` / `drill_test_class_name(n, language)` (named in the prompts *and* in the generated reference, so they must come from the same place as the filename that has to contain them); `drills_in_language(drills, language)`; `find_drill(drills, n, language)` (the `(language, number)` pair is what identifies a drill now); `load_drills`/`save_drills`; `next_drill_number(language)` (max of that language's on-disk impl files — matched by turning `impl_rel` into a capture pattern so the scan can't drift from the naming — plus that language's store numbers, +1; **scoped per language so each directory reads as an unbroken sequence**, which is why Java at 9 doesn't push the first Python drill to 10); `current_drill(drills, language)` (highest number **on that track**, so a new Python drill can't make an unfinished Java series unreachable). Part-level: `drill_parts(drill)` (the parts list; **adapts a pre-parts record on read** into an equivalent one-part series, so no data migration was needed), `current_drill_part(drill)` (first not-yet-complete part, else the last), `find_drill_part(drill, part|None)` (`None` = current), `drill_part_progress(drill)` → `(complete, total)`, `drills_completed_today()` (counts **parts** completed today), `mark_drill_part_complete(n, part=None, language=None)` → updated record or `None` (completing the last part completes the drill, which is what frees `next_drill_number` to advance); `revert_drill_part(n, part=None, language=None)` → the misclick undo, reopening the most recently completed part (or a named one) and dropping its `assessment`, `solution` and last `feedback` entry. |
| `INBOX_SCAN_WINDOW_DAYS` | `int` | Look-back window (14) for `scripts/inbox_scan.py` — INBOX messages received within this many days are scanned for rejection/interview replies, regardless of read state. |
| `_NEEDS_REPLY_PATTERNS` / `_AUTOMATED_SENDER_RE` / `_ATS_SENDER_DOMAIN_RE` | `list[Pattern]` / `Pattern` / `Pattern` | Phrase rules for a human asking a question (relocation, sponsorship, salary, notice period, "could you confirm", a bare "?"), the automated-mailbox local-part test (`no-reply@`, `careers@`, `talent@`, …), and the **ATS platform domain** test (`myworkday.com`, `greenhouse.io`, `greenhouse-mail.io`, `lever.co`, `icims.com`, `guide.co`, `goodtime.io`, …). Consumed via `detect_needs_reply` / `is_automated_sender` / `is_ats_sender`. **List the platform's RELAY domain, not just its apply-side one** — Greenhouse mails from `us.greenhouse-mail.io`, never `greenhouse.io`, so listing only the latter missed every message it actually sends. **Interview-scheduling platforms belong here too**: MongoDB's recruiter mails through Guide (`notifications@mail3.guide.co`) naming the employer only in the subject, and with the relay unlisted `company_matches` had no route to the company at all — a recruiter screen went unmatched. The domain test exists because Workday sends as `salesforce@myworkday.com`, whose local part is just the company name and passes the first test. **Both** halves must hold — keyword matching alone fires on "Questions? Just reply to this email" in every automated acknowledgement. |
| `_ACKNOWLEDGEMENT_PATTERNS` / `_RECRUITING_RELEVANCE_RE` | `list[Pattern]` / `Pattern` | "Thank you for applying / we received your application" phrasing, consumed by `detect_acknowledgement`; and the job-application relevance test behind `looks_like_recruiting_mail`, used only by the inbox matcher. |
| `_DIRECT_INVITATION_PATTERNS` | `list[Pattern]` | Phrases that invite the candidate to talk **now** — "I'd love to chat", "self-schedule", "requesting that you schedule", "schedule your interview", "your availability", Calendly. Consumed by `detect_direct_invitation`, which `classify_inbox_email` checks **before** the acknowledgement bail-out. Every pattern is second-person and present-tense on purpose: an acknowledgement's advancement language is conditional future ("if your experience is a match, one of our team members will contact you to schedule a call"), so it can't fake them. A phrase that boilerplate *could* produce — "a recruiter will reach out to schedule an initial phone screen" — belongs in the suppressible `_INTERVIEW_PATTERNS`, not here. |
| `_POSITION_FILLED_PATTERNS` / `_REJECTION_PATTERNS` / `_OFFER_PATTERNS` / `_INTERVIEW_PATTERNS` | `list[Pattern]` | Deterministic phrase rules for `classify_inbox_email`. Position-filled → rejection reason `position_filled`; general rejection → `generic`; offer → `offer`; advancement (recruiter screen / interview invitation) → signal `interview`. "invite" counts only when followed by an interview/call word (so "invite you to follow us on LinkedIn" is ignored). The screen phrase matches "…screen" **or** "…interview" ("Recruiter Phone Interview") because a calendar invitation is titled that way and contains none of the scheduling phrases — the scheduling already happened. |
| `_CONDITIONAL_LEAD_RE` | `Pattern` | Guard used by `_first_match_evidence(..., skip_conditional=True)` to skip rejection phrases embedded in a conditional clause ("If you are not selected …") — application-confirmation boilerplate, not a real rejection. |
| `_HYPOTHETICAL_OFFER_LEAD_RE` | `Pattern` | Guard passed as `skip_lead_re` when matching `_OFFER_PATTERNS`: skips an offer phrase whose lead-in is hypothetical or negated ("any", "before", "until", "prior to", "never", "without", "no"). Life360's anti-recruiting-scam footer — on every mail it sends — says "before you've received and signed any formal offer", and staged an acknowledgement as an **offer**. |
| `_ADVANCE_IN_PROGRESS` | `frozenset` | Statuses (`recruiter_screen`, `interview`) at which a rejection is an interview failure and a further advancement email promotes the screen. Consumed by `suggest_status_transition`. |
| `GOV_SCREEN_FLAGGED_REGIONS` | `list[str]` | User-editable ISO 3166-1 alpha-2 region codes for the gov/defense screen's tier_c escalation. Empty by default (region logic dormant). |
| `GOV_SCREEN_FLAG_PENALTY_PCT` | `int` | Apply-rank penalty (%) for a gov-screen `flag` result. Consumed by `gov_screen_penalty_factor` / `apply_rank_score`. |
| `GOV_SCREEN_SUPPORT_ROLES_EXPOSED` | `bool` | Whether support engineering counts as `exposed` (follow-the-sun ticket routing). Read by `classify_role_exposure`. |
| `GOV_DEFENSE_FLAGS` / `ROLE_EXPOSURES` | `tuple[str, ...]` | Valid values for `gov_defense_flag` (`none`/`tier_c`/`tier_b`/`tier_a`) and `role_exposure` (`insulated`/`ambiguous`/`exposed`). |
| `GOV_SCREEN_INTERVIEW_QUESTIONS` | `list[str]` | Role-clarity questions surfaced when the combination matrix emits them. |
| `_GOV_SCREEN_MATRIX` | `dict` | Part 3 combination matrix: `{flag: {exposure: (result, emit_questions)}}`. Consumed by `gov_screen_result`. |
| `WORK_MODELS` | `tuple[str, ...]` | Valid `work_model` / `job_type` values: `remote`, `hybrid`, `onsite`, `unstated`. Consumed by `score_jd` (validation) and `classify_work_model`. |
| `US_ACCEPTED_WORK_MODELS` | `frozenset[str]` | **The work-model policy knob.** Which models a US role may have; **currently `{"remote"}`** — confirmed-remote only, so `hybrid`, `onsite` *and* `unstated` are discarded. Add `"unstated"` back for the higher-recall default (a JD that simply doesn't say is admitted for triage), or `"hybrid"` to accept a commute. US-only; CA/IE are never gated on work model. Read by `work_model_discard_reason`. |
| `APPLY_QUEUE_COUNTRY_QUOTAS` | `dict[str,int] \| None` | Per-country daily target mix for the apply queue (`{"IE":4,"US":8}`). `None` restores pure `apply_rank_score` ordering with no code change. Read by `apply_queue_order`. |
| `APPLY_QUEUE_BACKFILL_COUNTRY` | `str \| None` | Country that absorbs quota the others couldn't fill (`"US"`), so the bubbled block still reaches `DAILY_APPLICATION_GOAL` on a thin Ireland day. `None` disables backfill and restores the plain "shrink the block" behavior. Ignored when quotas are `None`. Read by `apply_queue_order`. |
| `COVER_LETTER_FALLBACK_COUNTRY` | `str` | **SSOT** for which locked visa paragraph an ambiguous-location (`OTHER`) role receives (`"IE"`). Read by `serve.py`'s `/today/cl/generate` and `run.generate_cover_letters`; it was hardcoded as `"CA"` in both before, which is exactly the duplication that goes stale. Must be a country in `TARGET_COUNTRIES` with a section in `profile/cover_letter_rules.md`; never `"US"` (a citizen gets no paragraph). |
| `APPLY_QUEUE_MAX_PER_COMPANY` | `int` | Max roles one company may hold **within the bubbled block** (2). Without it a company with deep inventory fills a whole country's quota. Ignored when quotas are `None`. |
| `DAILY_APPLICATION_GOAL` / `DAILY_APPLICATION_GOAL_DEFAULT` | `int` | The goal is **derived** — `sum(quotas.values())` when quotas are set, else the default (10) — so target and queue shape can't drift. |
| `DUPLICATE_CHECK_IGNORED_STATUSES` | `frozenset[str]` | Application statuses that do NOT count as "already applied" (`{"withdrawn"}`). In this operator's workflow `withdrawn` has only meant a mis-clicked Mark Applied — there was no undo before `update_status.py revert`. Read by `find_duplicate_application`. |
| `MAX_ACTIVE_JOBS_PER_COMPANY` | `int` | Stored-inventory ceiling per company (20). Distinct from the apply throttle below: bounds active ROWS, not in-flight APPLICATIONS. Enforced by `scan_company_overflow.py`. |
| `MAX_ACTIVE_APPS_PER_COMPANY` | `int` | Apply-time throttle — hide a company once N in-flight apps exist (3). |
| `IN_FLIGHT_STATUSES` | `frozenset[str]` | What "in-flight" means for the throttle: `applied`, `recruiter_screen`, `interview`. `ghosted` is intentionally excluded so dead apps free the slot. |
| `_SENIORITY_BUCKETS` | `list[(str, Pattern, int)]` | Ordered (bucket, regex, cap) — first match wins. Target is **Senior** (A/25); Staff, Lead, Architect and plain unprefixed engineer titles share B/20; Principal, VP, Junior are D/0. Used by `title_seniority_cap`. |
| `_BANKING_RANK_RE` | `Pattern` | Trailing banking corporate rank ("… - Assistant Vice President", "… - AVP"), anchored to a preceding separator so a head-noun executive VP title is left alone. Consumed via `strip_banking_rank`. |
| `_NO_SPONSORSHIP_PATTERNS` | `list[Pattern]` | Regexes that detect explicit no-sponsorship language in JD text. Single source consumed via `detect_no_sponsorship`. |
| `_EMPLOYEE_SURVEILLANCE_RE` | `Pattern` | Word-boundary regex (`employee\|worker\|workforce`) matched against an ethics-flag description. Consumed via `is_employee_surveillance_flag`. |
| `_MASS_SURVEILLANCE_DESC_RE` | `Pattern` | Alternation regex for mass-surveillance indicators (`mass surveillance`, `facial recognition`, `law enforcement`, `intelligence agencies`, `predictive policing`, `border surveillance`, `spyware`, `government surveillance`). Consumed via `is_mass_surveillance_flag`. |
| `_DEFENSE_INDUSTRY_RE` | `Pattern` | Word-boundary regex (`defense\|defence\|military\|weapons\|munitions\|armaments`) matched against the company's `industry` field. Consumed via `is_defense_contractor`. |

### Side effects at import time

- Reconfigures `sys.stdout` / `sys.stderr` to UTF-8 with `errors="replace"` so
  Windows cp1252 default doesn't crash on Claude's em-dashes or the
  dashboard's box-drawing characters.
- Creates `DATA_DIR` and `OUTPUT_DIR` if missing.
- Raises `EnvironmentError` immediately if `ANTHROPIC_API_KEY` is unset — by
  design, so every entry point fails fast on misconfig.
- Loads `STACK_KEYWORDS` and `STACK_SCORE_MAX` from
  `profile/stack_keywords.yaml`; missing file raises `FileNotFoundError`.

### Classes

#### `ScoringComponent`
Frozen dataclass — one entry in the `COMPONENTS` SSOT. Carries one
weight per scoring profile.

- **Fields**
  - `weight: int` — contribution to the **full composite** (display denominator for `composite_score`).
  - `native_max: int` — max value the underlying stored field can hold (its storage scale; shared by both profiles).
  - `pre_research_weight: int` — contribution to the **pre-research composite** (display denominator for `composite_score_pre_research`). Set to `0` for company-derived signals (sponsorship, remote) so stub defaults can't bias the research-queue ordering.
- **Property `multiplier -> float`** — `weight / native_max`. How much each stored point contributes to the full composite. Returns `0.0` if `native_max` is 0.
- **Property `pre_research_multiplier -> float`** — `pre_research_weight / native_max`. Same shape, for the pre-research composite.

### Functions

#### `resolve_node() -> str | None`
**SSOT** for locating the `node` executable. Returns an absolute path, or
`None` if Node can't be found (callers should then surface
`NODE_MISSING_MSG`). Tries `shutil.which("node")` first, then each dir in
`_NODE_FALLBACK_DIRS`.

Why this exists instead of the literal string `"node"`: a bare `"node"` in
a `subprocess` call is resolved against the PATH **of the calling process**,
which is inherited at launch and can be much narrower than the machine
PATH. A `serve.py` started from an automation shell was observed with a
2-entry PATH that omitted `C:\Program Files\nodejs`, so every cover-letter
generation failed with a bare `[WinError 2] The system cannot find the file
specified` — an error naming neither Node nor PATH. Python shell-outs were
unaffected because they use `sys.executable`, which is already absolute.
Consumed by `serve.py`'s `POST /today/cl/generate` and `run.py:run_node`.

#### `_load_stack_keywords(path: Path) -> tuple[dict, int]`
Internal loader called once at module import. Reads the stack-keyword YAML
and returns `(keywords_dict, max_score)` with all keys lowercased and values
coerced to `int`. Raises `FileNotFoundError` with a remediation hint if the
file is missing.

#### `_sanitize(obj)`
Recursively strips surrogate characters (UTF-16 lone halves) from any
strings inside a nested structure. Called by `save_json` so that Windows
text scraped by Beautiful Soup doesn't break `json.dump`.

- **Parameters:** `obj` — any JSON-serializable value (str / list / dict / scalar).
- **Returns:** the same shape with strings re-encoded.

#### `load_json(path: Path) -> list`
Reads a JSON file from disk and returns the parsed value. Returns `[]` (not
`None`) if the file doesn't exist — every caller expects an iterable.

#### `save_json(path: Path, data: list) -> None`
Writes `data` to `path` as pretty-printed UTF-8 JSON (`indent=2`,
`ensure_ascii=False`). Runs `_sanitize` first so surrogate chars don't
poison the dump.

#### `sanitize_answer_text(text: str) -> str`
Strip / replace characters unsafe for plain-text application-form inputs
on generated answers, then collapse AI-tell dash patterns to commas.
Char-level pass (via `_ANSWER_SANITIZE_MAP`) replaces smart quotes with
ASCII, normalizes non-breaking space to a regular space, and removes
bullets / middle dots / asterisks / hashes / `<` / `>`. Regex pass then
collapses em-dashes, en-dashes, and double-hyphens (with any surrounding
whitespace) to `", "`, plus single hyphens with whitespace on both sides
when not flanked by digits (so `"5-10"` and `"well-known"` survive
intact). Final cleanup collapses `", , ,"` chains and double spaces, then
trims.

Called by `answer_questions.generate_answer` before persisting Claude's
output AND by `answer_questions.save_edit` before persisting an operator
edit — same policy in both paths. The copy button binds to the stored
value, so no second pass is needed at copy time.

Module-level state:
- `_ANSWER_SANITIZE_MAP` — char replacement table.
- `_DASH_PROSE_RE`, `_DASH_SINGLE_RE`, `_COMMA_CHAIN_RE`, `_MULTISPACE_RE` — pre-compiled regex passes applied in order.

#### `today() -> str`
Returns today's date as an ISO `YYYY-MM-DD` string. **Always use this — never
hardcode** so the pipeline reads as time-aware.

#### `now_utc() -> str`
Returns current UTC datetime as an ISO 8601 string (with timezone offset).
Used for `*_at` timestamp fields and the process log.

#### `days_since(iso_date: str) -> int`
Number of full days between an ISO date string and today. Raises
`ValueError` on malformed input — callers like `compute_freshness_bonus`
catch it and degrade gracefully.

#### `title_seniority_cap(title: str) -> tuple[str, int]`
Classifies a job title into a seniority bucket and returns
`(bucket_letter, max_seniority_score)`. **Target is Senior:**

| Bucket | Examples | Cap |
|---|---|---|
| **A** — at target | Senior, Sr. | 25 |
| **B** — one step off, either direction | Staff, Senior Staff, Lead Engineer, Tech Lead, Architect (above); Software / Backend / Data / Platform Engineer, Engineer II–III (below) | 20 |
| **D** — out of range | Principal, Distinguished, Fellow, VP, Junior, Intern, Associate Engineer | 0 |

Bucket **C** no longer exists: Principal moved to D and is also excluded at
intake (removed from the YAML `seniority_titles`, added to `title_exclude`), so
the D entry is defense-in-depth for a manual paste, which bypasses both
pre-filters.

A **banking rank suffix is stripped first** via `strip_banking_rank`, so
"Sr Software Developer - Assistant Vice President" is classified on
"Sr Software Developer" → bucket A, not zeroed as a VP.

Order matters: more specific patterns appear before broader ones, first match
wins. `Senior Staff` is matched **before** bucket A's bare `\bsenior\b`, or it
would read as target. Defaults to `("B", 20)` when nothing matches — an
unrecognized title is far likelier to be an unprefixed engineering role than a
Senior one, and the previous `("A", 25)` default silently granted target credit
to anything the patterns missed.

> Retuning these buckets only affects **new** ingests. Rows scored under the old
> structure keep their old cap until `rescore_all.py --stack-only` re-applies
> the cap mechanically (free, no Claude call) from `seniority_raw`.
>
> The cap is a **ceiling, not a score**. Moving the target band also needs
> `profile/scoring_rubric.md` updated — Claude decides what actually reaches the
> ceiling, and a rubric aimed at a different band will keep the new target
> scoring low regardless of its cap.

#### `strip_banking_rank(title: str) -> str`
Removes a trailing banking corporate rank (`_BANKING_RANK_RE`):
`"Sr Software Developer - Assistant Vice President"` → `"Sr Software Developer"`.
Banks append an internal pay-band rank to ordinary engineering titles; it
describes signing authority, not the job.

Anchored to a **preceding separator**, which is what distinguishes it from a
genuine executive role: `"Vice President, Data Engineering"` puts the rank at
the head and is returned unchanged, so it still hits the VP exclusion. Never
strips a title down to empty.

SSOT for the normalization — applied by `title_seniority_cap` and by both
pre-filters before their exclude + seniority checks, so one rule covers ranking
and intake. Without it these rows failed twice: `vice president` is in the YAML
`title_exclude` (intake rejected them) and matched bucket D (seniority zeroed).

#### `apply_title_cap(raw_seniority: int, title: str) -> int`
Clamps a raw Claude seniority score (0-25) by the title bucket's cap.
Negative inputs are floored at 0.

#### `strip_company_boilerplate(jd_text: str) -> str`
Truncates trailing company boilerplate (About / EEO / Benefits / Pay Range
Transparency / Compliance) before keyword scoring. Searches only the
**trailing half** of `jd_text` for any pattern in `_BOILERPLATE_MARKERS`
(Greenhouse `content-conclusion` / `content-pay-transparency` divs, HTML
heading wrappers like `<strong>About …</strong>`, plaintext heading lines,
RemoteOK's spam-protector tag) and cuts at the earliest match. Returns the
input unchanged if no marker matches. The half-only safety bound prevents
in-body section headings like "About this role" from triggering truncation.

#### `compute_stack_score(jd_text: str) -> int`
Mechanical keyword scan of the JD. Calls `strip_company_boilerplate` first
so keywords appearing only in the trailing About / EEO / Pay-Range sections
don't count (e.g. "Apache Spark" in Databricks' About blurb appeared on
every Databricks JD, even pure-frontend roles). Then sums points for every
keyword in `STACK_KEYWORDS` whose **word-boundary regex** matches the
lowercased body — `\bjava\b` no longer matches `javascript`. Caps at
`STACK_SCORE_MAX`. No Claude call — runs both in the pipeline (post-fetch)
and in the pre-filter (pre-Claude) on the **full JD** (the pre-filter no longer
truncates to a prefix — a prefix window dropped roles whose stack keywords
appeared later and was stricter than ingest's own scoring; the boilerplate
strip + word-boundary matching apply identically in both paths).

#### `compute_velocity_score(date_posted: str | None) -> int`
Walks `VELOCITY_TIERS` and returns the score for the first tier whose
`max_days` exceeds the posting age. Recomputed at scoring time by both
composite functions and every breakdown surface (not stored), so it decays as
the job ages; `ingest.py` calls it only to print/log the value at ingest.
Returns 0 for missing or malformed dates and jobs older than the last tier.
Native range `0..5`; `composite_score` multiplies
by `COMPONENTS["velocity"].multiplier`.

#### `compute_staleness(date_posted: str | None) -> str`
Returns a label `"fresh"` (< 30 days), `"soft_stale"` (30-59 days), or
`"hard_stale"` (≥ 60 days). Missing dates default to `"fresh"` rather than
penalize the row.

#### `compute_freshness_bonus(job: dict) -> int`
Day-grained bonus stacking on top of velocity. Recomputed on every call
(not stored) so the bonus decays naturally as the job ages. Prefers
`job["date_posted"]`; falls back to the date portion of `job["date_found"]`.
Returns 0 on parse failure.

#### `detect_no_sponsorship(jd_text: str) -> str | None`
Scans JD text for explicit no-sponsorship language. Returns a 20-char-padded
snippet around the first match (for logging), or `None` if no refusal is
found. Patterns deliberately err on false negatives — each requires an
explicit negation token near the word "sponsor". Caller (`ingest.py`) owns
the discard decision. **Callers skip this for US-derived roles** (the operator
is a US citizen) — see `ingest.ingest_job` and `scan_no_sponsorship.py`.

#### `classify_inbox_email(subject: str, body: str, from_header: str = "") -> tuple[str | None, str | None, str]`
Deterministically classify an inbox email's *own signal*. Returns
`(status, reason, evidence)`: `("rejected", "position_filled", …)`,
`("rejected", "generic", …)`, `("offer", None, …)`, `("interview", None, …)`
(an **advancement** signal — recruiter screen OR interview invitation), or
`("needs_reply", None, …)`, or
`(None, None, "")` when no signal is found (including application-received
confirmations). Order is **rejection → offer → direct invitation →
acknowledgement bail-out → interview → needs_reply** (the offer check is itself
skipped for an automated acknowledgement — see below) so a rejection that mentions
"interview"/"offer" isn't mislabeled, and a rejection or invitation containing a
question keeps its stronger signal.

The **acknowledgement bail-out** (`detect_acknowledgement`, gated on
`is_automated_sender`) is what stops "thank you for applying" boilerplate faking
the two weaker signals: its future-tense advancement line — *"if your experience
is a match, one of our team members will contact you to schedule a call"* —
surfaced a Ping Identity Greenhouse acknowledgement as a **Recruiter Screen**,
and its "questions? just reply" line reads as a human question. Both guards are
load-bearing: placing it **after** rejection/offer keeps real rejections (which
routinely open with "thank you for applying"), and requiring an **automated
sender** keeps a human recruiter's *"Thanks for applying! Are you open to
relocating?"* — a real question the operator must answer. The same automated-acknowledgement
test also **skips the offer check** (but never the rejection check): no real offer reads as an
application receipt, whereas acknowledgement boilerplate — anti-scam footers, offer-letter FAQ
text — mentions offers freely. This is only what the email says;
the concrete status the operator applies is resolved from the application's
current status by `suggest_status_transition` (below). Per the "deterministic
rules in code" principle, the phrase rules live here (the SSOT), never in a
prompt — the scanner makes no LLM call. Matches are staged for one-click operator
review, so the rules bias toward recall. `_first_match_evidence(text, patterns,
skip_conditional=False, skip_lead_re=None)` is the private helper returning a context
snippet around the first matching pattern; `skip_conditional=True` ignores matches inside a
conditional clause (the "If you are not selected …" confirmation boilerplate), and
`skip_lead_re` adds a further lead-in to skip on (`_HYPOTHETICAL_OFFER_LEAD_RE` for offers).
It folds curly apostrophes to straight ones before matching, so patterns written with
`won't` also match the `won’t` HTML mail usually carries. The generic-rejection set covers
contractions as well as a bare `not` — "Unfortunately … we won't be able to invite you to the
next round" (Whatnot) matched nothing while the `unfortunately` rule required the word `not`.

#### `is_ats_sender(from_header) -> bool`
True when the From header is an ATS platform's **relay** domain. Narrower than `is_automated_sender` (which also fires on `no-reply@`-style local parts): this one answers *"is a hiring system speaking for a company"*, which is what lets `inbox_scan.company_matches` trust a company name found in the subject line.

#### `looks_like_recruiting_mail(subject, body) -> bool`
Whether the message is about a job application at all — a relevance gate for inbox matching, never a status signal. Deliberately narrow: "offer" and "job" are excluded because marketing mail is full of both.

#### `detect_acknowledgement(subject, body) -> str`
SSOT for "this is an application-received confirmation, not a status change". Consumed only by `classify_inbox_email`, to suppress the interview and needs-reply signals — never a rejection or an offer, which are checked first, and never a direct invitation (below).

#### `detect_direct_invitation(subject, body) -> str`
SSOT for "this is a real invitation, whatever else the message says" — checked by `classify_inbox_email` **before** the acknowledgement bail-out, and returning the `interview` signal outright.

It exists because the two genres overlap at the opening sentence: a genuine screen invite routinely *starts* with the boilerplate that identifies an acknowledgement — *"Thanks for your application to our Senior Software Engineer, Atlas Search Systems role"* — and then invites you. A MongoDB recruiter screen was classified as no-signal on exactly that: the bail-out fired on the first sentence and the interview patterns never ran. The ordering is safe because `_DIRECT_INVITATION_PATTERNS` is restricted to present-tense, second-person phrasing that boilerplate cannot produce (see the constant's row above); the Ping Identity acknowledgement that motivated the bail-out is still suppressed.

#### `is_automated_sender(from_header) -> bool` / `detect_needs_reply(subject, body, from_header) -> str`
The **needs_reply** signal: a human asked something that wants an answer —
relocation, sponsorship, salary, notice period, "could you confirm", or simply a
question mark.

Requires **two independent signals**, which is what keeps it off the
acknowledgement flood: a non-automated sender (`is_automated_sender` rejects
boilerplate local parts *and* ATS platform domains) **and** an actual question
aimed at the reader.

Both halves needed hardening after a Salesforce acknowledgement was flagged.
It arrived as `salesforce@myworkday.com` — a local part that is just the
company name — and its body read "So what's next? We'll review your
application…". So the sender test gained the ATS-domain check, and the bare-`?`
fallback now requires the question line to contain "you" or "your": a question
that genuinely wants an answer nearly always addresses the candidate, while a
rhetorical section heading ("So what's next?", "Why join us?", "Questions?")
almost never does.
Keyword matching alone would fire on "Questions? Just reply to this email",
which nearly every automated acknowledgement contains.

Quoted history is stripped before any matching (`_strip_quoted_reply` drops `>`
lines and everything after an "On … wrote:" / "-----Original Message-----"
marker), so a later message in a thread doesn't re-flag a question already
answered.

Exists because `inbox_scan` drops any email the classifier returns no signal
for. A recruiter asking "can you confirm you're open to relocating to Ireland?"
matched none of the original four signals and was discarded — a real person
waiting on a reply looked exactly like silence.

#### `suggest_status_transition(email_status, email_reason, current_status) -> tuple[str | None, str | None]`
The transition SSOT: maps a `classify_inbox_email` signal + the application's
current status onto the concrete `(suggested_status, suggested_reason)` the
operator should apply (or `(None, None)`). **offer** → `("offer", None)`.
**rejected** → `("rejected", "interview_failed")` when the app is already at
`recruiter_screen`/`interview` (rejection after real contact = interview
failure), else `("rejected", <email_reason or "generic">)`. **interview**
(advancement) → `recruiter_screen` for a still-`applied`/`ghosted` role (the
first live contact is a screen), promoted to `interview` once already at
`recruiter_screen`, and stays `interview` for a role already interviewing (a
later round). Kept out of the composite/scoring path — pure status-transition
policy. Consumed by `serve.py` (`inbox_match_suggestion`).

#### Geography functions (re-exported from `geography.py`)
`derive_country`, `is_remote_role`, `names_foreign_location`,
`names_office_requirement`, `location_passes`,
plus `TARGET_COUNTRIES` / `REMOTE_ONLY_SOURCES`, are **defined in
`scripts/geography.py`** (dependency-free) and re-exported here so
`from config import derive_country` etc. work unchanged. See the
[`scripts/geography.py`](#scriptsgeographypy) section for their docs.

#### `is_employee_surveillance_flag(flag: dict) -> bool`
True iff an ethics flag (as produced by `research_company`) is a confirmed
employee-targeted surveillance flag. Trigger: `status == "confirmed"` AND
`category == "surveillance"` AND the description matches
`_EMPLOYEE_SURVEILLANCE_RE` (`\bemployee|worker|workforce\b`). The narrow
description filter prevents customer-data/regulatory/seller surveillance
descriptions (e.g. RBC's KYC obligations, eBay's seller-fraud monitoring)
from triggering exclusion — only employee-targeting language does.

#### `is_mass_surveillance_flag(flag: dict) -> bool`
True iff an ethics flag is confirmed mass surveillance — `status ==
"confirmed"` AND `category == "surveillance"` AND the description matches
any term in `_MASS_SURVEILLANCE_DESC_RE` (law enforcement, intelligence
agencies, facial recognition, predictive policing, border surveillance,
spyware, government surveillance). Targets the Palantir / Clearview / NSO
/ ShotSpotter class of company.

#### `is_defense_contractor(company: dict) -> bool`
True iff the company's `industry` field matches `_DEFENSE_INDUSTRY_RE`
(`defense|defence|military|weapons|munitions|armaments`). Pure
industry-field match — does not inspect ethics_flags. Intentionally
excludes ambiguous tokens like `aerospace` and `intelligence` alone, both
of which false-positive on commercial industries.

#### `company_auto_exclude_reason(company: dict) -> str | None`
Unified entry point for the three deterministic `ethics_hard_exclude`
auto-triggers. Returns a short reason string for the first rule that
fires, or `None` if no rule applies. Order: `is_defense_contractor` (fastest
check, industry-only), then per-flag rules `is_employee_surveillance_flag`,
`is_mass_surveillance_flag` (in the order each flag appears).
`research_company.research_company` calls this after merging Tier-2 flags
and flips `ethics_hard_exclude` to True if a reason is returned. The same
function powers the retroactive sweep over the existing registry.

#### `composite_score(job: dict, company: dict | None) -> int`
**The only full-composite function in the codebase.** Reads each stored
score off the job + company dicts, computes velocity and freshness live from
the job's dates, applies `COMPONENTS[k].multiplier` to
each, and returns the integer total. Used for apply-time ranking and
cover-letter selection.

US sponsorship substitution: when `"US" in TARGET_COUNTRIES` **and**
`derive_country(job["location"]) == "US"`, the `sponsorship` input is replaced
by `US_SPONSORSHIP_SCORE` instead of the company `sponsorship_score`. That
constant is now `15` — the component's full native max — so a US role carries
**no handicap**: sponsorship is simply not a question for a citizen, and US and
Irish roles compete on stack, seniority and freshness alone. (It was `3` while
the US sat behind Canada as a stop-gap, a deliberate thumb on the scale; the
mechanism is unchanged, only the value.) This is a country-conditional on the
existing input, **not** a new component or parallel composite; when US is off
the branch never fires and other countries' composites are byte-identical. `composite_score_pre_research` is
unaffected (it already zero-weights sponsorship).

- **Parameters**
  - `job` — a record from `job_pipeline.json`.
  - `company` — the matching record from `company_registry.json`, or `None` if research hasn't run yet (sponsorship + remote default to 0).
- **Returns:** `int` in `[0, COMPOSITE_MAX]`.

#### `composite_score_pre_research(job: dict) -> int`
**The only pre-research composite function in the codebase.** Sums the
five components whose data is available at ingest time (stack, domain,
seniority, velocity, freshness) weighted by
`COMPONENTS[k].pre_research_multiplier`. Sponsorship and remote-fit are
intentionally zero-weighted because their values come from company
research; using them with stub defaults (sponsorship=7/15, remote=3/5)
creates a ~23-point baseline that dominates rankings.

Used by `run.py:research_queue` to pick which stub companies to research
next. **Never** use for apply-time ranking — see `CLAUDE.md` rule 4.

- **Parameters:** `job` — a record from `job_pipeline.json`. No company argument.
- **Returns:** `int` in `[0, PRE_RESEARCH_MAX]`.

#### `detect_application_limit(subject, body) -> tuple[int | None, str] | None`
Detects an employer's "you've reached our application limit" email. Returns
`(days, evidence)`, with `days=None` when no period is stated, or `None` when it
isn't one. Requires "reached/exceeded" wording and skips conditional phrasing, so
a policy footer can't start a timer. Only durations in sentences about applying
count (never data-retention ones), and the longest wins. Uses
`_APPLICATION_LIMIT_PATTERNS`, `_LIMIT_HYPOTHETICAL_LEAD_RE`, `_LIMIT_CONTEXT_RE`,
`_LIMIT_NOISE_RE`, `_LIMIT_PERIOD_RE`, `_NUMBER_WORDS` and `_PERIOD_DAYS`.

#### `record_company_hold(company_id, company_name, received, days, evidence, message_id) -> tuple[dict, bool]`
Stores `received + days` in `COMPANY_HOLDS_PATH` (`data/company_holds.json`), one
row per company, later end date wins. Returns `(hold, changed)`.

#### `active_company_holds(holds) -> list[dict]`
Holds whose `until` is after today.

#### `company_block_reason(company_id: str | None, apps: list[dict], holds: list[dict]) -> str | None`
**The only company-throttle rule.** Returns a short human-readable reason
string if the company should be hidden from apply surfaces, or `None` if it
can be shown.

- **Parameters**
  - `company_id` — the company's ID to test (returns `None` immediately if falsy).
  - `apps` — every record from `application_tracker.json`. The function does the company-id filter itself.
  - `holds` — every record from `company_holds.json`. Required, so no surface can forget it.
- **Behavior:** counts applications at this company whose status is in `IN_FLIGHT_STATUSES` and which have no `response_date` set. If the count reaches `MAX_ACTIVE_APPS_PER_COMPANY`, returns `f"{n} active applications"`. Checked first: a running employer hold returns `"employer application limit until <date>"`.
- **Called by:** `serve.py:render_cover_letters_body` and `run.py:generate_cover_letters`. **Not** called by crawl, prefilter, or ingest — those layers are intentionally permissive.

#### `auto_age_application(app: dict) -> bool`
**SSOT for the two time-based status transitions.** Mutates one application
record in place and returns `True` iff it changed. Applies, in order:
`applied → ghosted` after `GHOSTED_DAYS`, then `ghosted → rejected` after
`GHOSTED_REJECTED_DAYS` (setting `rejection_reason="ghosted_timeout"` and
appending an explanatory note). Records with a `response_date`, or already
past these states, are untouched; the auto-rejection leaves `response_date`
`null` on purpose. **Called by** `serve.py:apply_ghosted_check` and
`update_status.cmd_list` so the web and CLI never diverge. Distinct from the
company throttle — this advances application *status*; it is not a cooldown.

#### `normalize_role_title(title: str) -> str`
Reduces a title to a comparable form: lowercases, strips punctuation, collapses
whitespace. The **full** title is compared — a specialization after a comma / `(`
is kept — so `"Senior Software Engineer, Analytics Platform"` → `"senior software
engineer analytics platform"` is **distinct** from plain `"Senior Software
Engineer"`. (Comma and parenthesis variants of the same specialization still
normalize alike.) Used only by `find_duplicate_application`.

#### `find_duplicate_application(company_id, title, apps, exclude_app_id=None) -> dict | None`
Apply-time duplicate guard. Returns an existing application at the same
`company_id` whose `normalize_role_title` matches `title` (regardless of that
app's status), else `None`. **Called by** `update_status.cmd_log` (blocks the
log unless `--force`) and `serve.py:render_cl_row` (warning badge + Mark-Applied
confirm). Catches the same role reposted under a different listing URL, which
`ingest.check_duplicate` (exact-URL, non-archived only) cannot see.

#### `classify_role_exposure(title, claude_exposure=None) -> str`
Gov-screen role exposure resolver (`insulated` | `ambiguous` | `exposed`).
Deterministic title rules win first (SA / professional services / forward-
deployed / sales / TAM / support, with support gated by
`GOV_SCREEN_SUPPORT_ROLES_EXPOSED`); else falls back to Claude's JD-level
judgment, defaulting `insulated`. Called by `ingest.py` (which has the title
`score_jd` doesn't).

#### `classify_work_model(location, source=None, claude_work_model=None) -> str`
Work-model resolver, returning a value in `WORK_MODELS`
(`remote` | `hybrid` | `onsite` | `unstated`). A remote marker in the location
wins outright (`is_remote_role` — the employer stated it in a structured field,
which beats a body reading); else Claude's `work_model` judgment from the
`score_jd` call; else `unstated`. Called by `ingest.py`.

`unstated` is deliberately its **own** value rather than being folded into
`onsite` — see `work_model_discard_reason`, which treats them differently.
Collapsing them would silently re-create the location allowlist this replaced.

#### `work_model_discard_reason(location, work_model) -> str | None`
Ingest-time hard discard, parallel to `detect_no_sponsorship`: returns a reason
when a **US** role's resolved work model isn't in `US_ACCEPTED_WORK_MODELS`,
else `None`. CA / IE / OTHER always return `None` — those are relocation
targets, so an office requirement is fine there.

Unlike the other ingest gates this necessarily runs **after** the Claude call,
because the work model is one of that call's outputs. The cheap string
pre-screen in `geography.names_office_requirement` is what keeps the wasted
spend down by rejecting the obviously office-bound for free.

#### `reconcile_gov_defense_flag(company) -> str`
Resolves a company's `gov_defense_flag`, forcing it to `tier_a` for industry-
detected defense contractors (`is_defense_contractor`) regardless of the LLM's
classification — mirrors the `ethics_hard_exclude` floor. Called in
`research_company` after the Haiku merge.

#### `gov_screen_result(gov_defense_flag, role_exposure) -> tuple[str, bool]`
SSOT for the Part 3 combination matrix. Returns `(result, emit_questions)`,
result ∈ `pass`/`flag`/`fail`. Unknown inputs degrade to `none`/`insulated`.
**Derived on display** (serve.py) from the live company flag + the job's stored
`role_exposure`; the result is never persisted, so re-research can't leave a
stale value.

#### `gov_screen_penalty_factor(job, company) -> float`
`1 - GOV_SCREEN_FLAG_PENALTY_PCT/100` when the gov-screen result is `flag`,
else `1.0` (`fail` is handled by exclusion, not penalty). Consumed by
`apply_rank_score`.

#### `apply_rank_score(job, company) -> int`
Apply-time ranking value = `composite_score(job, company)` × the gov penalty
factor. A thin wrapper over the canonical composite (not a parallel/partial
composite) plus a documented policy factor. Consumed by `apply_queue_order`
(below), which is what the two apply surfaces actually call;
`composite_score` stays the displayed score everywhere else, and `metrics.py`
is unaffected.

#### `apply_queue_order(jobs, co_by_id) -> list[dict]`
**SSOT for apply-surface ordering.** Reorders `jobs` — never filters, never
truncates. Called by `serve.render_cover_letters_body` and
`run.generate_cover_letters`; neither may sort by `apply_rank_score` itself, or
the shaping would apply to one surface and not the other.

With `APPLY_QUEUE_COUNTRY_QUOTAS` set, the top N of each country (ranked by
`apply_rank_score`, at most `APPLY_QUEUE_MAX_PER_COMPANY` from any one company)
are **bubbled to the head**; everything else follows beneath in pure rank order.
Both halves stay rank-ordered because the ranked list is traversed in order.

When a country can't fill its quota and `APPLY_QUEUE_BACKFILL_COUNTRY` is set, a
**second pass** hands the shortfall to that country, so the block still reaches
`DAILY_APPLICATION_GOAL` whenever the inventory exists. The second pass walks
the same ranked list and shares the first pass's per-company counters, so
`APPLY_QUEUE_MAX_PER_COMPANY` spans both — a thin Ireland day can't let one
deep-inventory US employer absorb the whole remainder. Backfilled roles are
appended to the block, keeping the head in rank order.

With quotas `None` the result is exactly
`sorted(jobs, key=apply_rank_score, reverse=True)` — the pre-quota behavior,
restored by config alone. Keep that path intact.

Filtering is **not** its job: `company_block_reason` and
`gov_screen_block_reason` are applied by the surfaces before the call.

The bubbled block can still be **shorter** than `sum(quotas.values())` — if the
backfill country is also out of eligible roles, or there are too few distinct
companies to satisfy `APPLY_QUEUE_MAX_PER_COMPANY`. Nothing is dropped when that
happens; the tail follows immediately in rank order, so the queue is always
complete.

#### `already_applied_block_reason(job, apps) -> str | None`
Returns a reason when this role has already been applied to under **some**
listing, else `None`. Matching is `find_duplicate_application` (company +
normalized title), which skips `DUPLICATE_CHECK_IGNORED_STATUSES` — so a
mis-clicked "Mark Applied" that was reverted or withdrawn does **not** suppress
the role.

Exists because employers re-list one opening under fresh URLs (NetApp: 43 rows
for one role in three weeks) and, since velocity + freshness are 18 of the
composite's 130 points, each re-post *outranks* the copy that was applied to —
consuming a country quota slot. Apply-time only: the job stays in the pipeline
and on `/job/<id>`. Both surfaces count it separately from the company throttle
and display the count.

#### `gov_screen_block_reason(job, company) -> str | None`
Apply-time exclusion predicate parallel to `company_block_reason`: returns a
reason when the gov-screen result is `fail` (tier_a / defense entanglement),
else `None`. Hides the role from the apply queue + cover-letter generation
without touching ingest.

---

## `scripts/geography.py`

**Role.** Single source of truth for location → country derivation and the
geography pre-filter gate. **Dependency-free** (stdlib only — no API key, no
yaml, does NOT import `config`) for two reasons: (1) `config.py` re-exports
everything here so every Python consumer shares one implementation, and (2) the
Node cover-letter generator can't import Python, so it calls this module as a
subprocess instead of carrying a parallel JS copy (which kept drifting —
California, Galway, Toronto). `TARGET_COUNTRIES` lives here (a geography
concern); `US_SPONSORSHIP_SCORE` stays in `config.py` (a scoring concern).

### Module-level constants

| Name | Purpose |
|---|---|
| `TARGET_COUNTRIES` | **SSOT** for active target geographies (currently `{"IE","US"}` — Canada dropped 2026-10-03). Read by `config.composite_score`, `derive_country` (enabled-preference on multi-country postings), `location_passes`, and `work_model_discard_reason`. |
| `_IE_/_CA_/_US_LOCATION_TOKENS` | Space-padded location substrings for `derive_country`, collected in IE > CA > US order; no bare `"us"`. Canada isn't detected by bare `"CA"` (collides with California). Precedence among matches is resolved against `TARGET_COUNTRIES` — see `derive_country`. The IE and CA tuples are built as country markers + `_IE_CITY_TOKENS` / `_CA_CITY_TOKENS`. |
| `_IE_CITY_TOKENS` / `_CA_CITY_TOKENS` | The city names in the IE/CA token lists, split out because several are also US places (Dublin OH/CA/GA, Galway NY, Limerick PA, Vancouver WA, Waterloo IA). Feed `_US_PINNED_CITY_RE`. |
| `_US_PINNED_CITY_RE` | An IE/CA city token directly followed by a US state code or name (`"Dublin, OH"`, `"Vancouver, Washington"`). `derive_country` blanks these out before testing the IE/CA tokens. Codes in `_AMBIGUOUS_WORD_CODES` only pin at the end of the location (`"Dublin, or Cork"` is a list). |
| `_CA_PROVINCE_CODES` / `_US_STATE_CODES` | Two-letter codes matched only in an anchored "City, XX" form by `_has_region_code`. US states omit `in`/`de`/`co` (country-code collisions). |
| `_AMBIGUOUS_WORD_CODES` | Region codes that are also English words in the `", XX "` shape (`{"or"}`). `_has_region_code` requires these at the **end** of the location, so the conjunction in `"… BC, or NS Only"` isn't read as Oregon. |
| `_US_STATE_NAMES` / `_US_STATE_NAME_RE` | All 50 spelled-out US state names + `district of columbia`, matched on a word boundary anywhere in the location. Needed because ATS boards write the name with no country and no "City, XX" pair ("Florida", "Remote - New York"), which the code check can't see. `georgia` resolves the US state, not the country; `indiana` now resolves US before `_FOREIGN_LOCATION_TOKENS`' `india` substring can reject it. |
| `REMOTE_ONLY_SOURCES` | Boards where every listing is remote (`remoteok`, `remotive`). |
| `_REMOTE_LOCATION_TOKENS` | Substrings denoting remote (`remote`, `anywhere`, `worldwide`, `distributed`). |
| `_FLEXIBLE_LOCATION_TOKENS` | `worldwide`/`anywhere`/`global`/`americas`/… — an OTHER role with one passes; checked before the denylist. |
| `_FOREIGN_LOCATION_TOKENS` | Non-target regions (UK, India, EU/EMEA, LATAM, APAC, …); an OTHER role pinned to one is rejected. Operator-editable. |

### Functions

#### `derive_country(location: str) -> str`
Maps a free-text location to `"CA" | "IE" | "US" | "OTHER"`. Padded-substring
match. Canada is matched by name / Canadian city / **province code**
("London, ON" → CA), so bare `"CA"` resolves to **California (US)**
("San Francisco, CA" → US, "Toronto, CA" → CA).

**A foreign city pinned to a US state is not foreign.** IE/CA tokens are tested
against a copy of the location with `_US_PINNED_CITY_RE` matches removed; US is
tested against the original, so it still sees the state. Without this,
`"Dublin, OH"` derived as **IE**: IE is collected first and is enabled, so it
won the preference step outright, and an office-bound Ohio role would have
skipped the US work-model gate and been ranked as an Irish relocation target.
A bare city (`"Dublin"`, `"Dublin (Hybrid)"`, LinkedIn's usual form) still
counts as IE.

**Multi-country postings resolve by preference, and the preference is
toggle-aware.** All matching countries are collected in the fixed order
IE > CA > US, then the first one that is in `TARGET_COUNTRIES` wins; if none is
enabled, the first match wins as before. With every country enabled this is
byte-identical to the old fixed precedence, so a combined IE/US posting still
resolves to the sponsorship-bearing market.

The enabled-preference step is a function of the toggle, not a frozen table,
because a fixed CA-before-US order misfires the moment one side is switched off:
when Canada was dropped, every combined "Remote, Canada; Remote, United States"
posting resolved to the dead country and was swept — 13 active, fully
US-remote roles (GitLab, StackAdapt, Mercury, Life360, 1Password …) that the
operator had just pivoted *toward*.

US detection has three inputs: `_US_LOCATION_TOKENS` (country forms),
`_US_STATE_CODES` via the anchored `_has_region_code`, and `_US_STATE_NAME_RE`
(spelled-out state names, word-boundary matched anywhere). The third exists
because a US-only listing frequently names just the state — `"Florida; Remote -
Massachusetts; Remote - New York"` — with no country and no "City, XX" pair.
Until it was added, only `"california"` was a state name token, so such rows
resolved to **OTHER** and inherited three wrong behaviors: the
`OTHER → COVER_LETTER_FALLBACK_COUNTRY` fallback in `serve.py` / `run.py`
stamped a **work-permit paragraph for the wrong country onto US roles**,
`composite_score` skipped the `US_SPONSORSHIP_SCORE` substitution (ranking US
roles on the company's own sponsorship score), and `ingest.ingest_job` skipped
the US exemption from the no-sponsorship discard. With Canada enabled, `"Remote - Canada; Remote - New
York"` resolves to CA; with Canada off it resolves to US, per the
enabled-preference rule above.

#### `_has_region_code(padded_loc, codes) -> bool`
`True` if the padded lowercased location holds one of `codes` in an anchored
"City, XX" / "(XX)" form (comma/paren + trailing boundary stop full country
names and embedded letters).

Codes in `_AMBIGUOUS_WORD_CODES` are also ordinary English words in that exact
`", XX "` shape, so they're additionally required to sit at the **end** of the
location. Currently just `"or"`: a multi-region list writes
`"Canada - Remote (ON, AB, BC, or NS Only)"`, and reading that conjunction as
**Oregon** derived a Canada-only posting as US. Unlike the `in`/`de`/`co`
country-code collisions — dropped from `_US_STATE_CODES` outright — `"or"` can't
simply be removed, because `"Portland, OR"` is a real and common location; the
trailing forms (`", or,"`, `", or)"`, `"(or)"`) stay unrestricted since the
conjunction never takes those shapes.

#### `is_remote_role(location, source=None) -> bool`
`True` if the location text says remote (`_REMOTE_LOCATION_TOKENS`) **or** the
listing came from a `REMOTE_ONLY_SOURCES` board. Used by `location_passes` and
by `config.classify_work_model` as the location-marker shortcut.

#### `names_foreign_location(location) -> bool`
`True` if pinned to a non-target region (`_FOREIGN_LOCATION_TOKENS`), with
`_FLEXIBLE_LOCATION_TOKENS` winning first. Only meaningful for OTHER locations.

#### `names_office_requirement(jd_text) -> str | None`
Returns the matched snippet if the **JD body** states an in-office / hybrid
requirement, else `None`. Pure string logic, so it stays pre-filter-safe.
`_OFFICE_NOISE_RE` strips recruiting-process and travel uses of "onsite"
("onsite interview", "travel to customer sites") *before* `_OFFICE_REQUIREMENT_RE`
runs, so they can't trip it.

Deliberately tuned for **recall over precision**: a missed pattern admits a role
that costs one scoring call, whereas a false positive silently drops a good one.
A `None` result means "no office evidence in the text", **never** "confirmed
remote" — the authoritative call is `config.classify_work_model` at ingest.

Exists because the US gate used to require an explicit remote marker in the
*location* string. Measured across 14 real Greenhouse boards, that allowlist
dropped 939 US title-passing roles of which only ~43% actually state an office
requirement; 14% say remote in the JD body while the location doesn't, and 43%
say nothing at all.

#### `location_passes(location, enabled_countries=None, source=None, jd_text=None) -> bool`
Pre-filter-safe subtractive gate (no Claude/composite). **US** kept only if
enabled AND not office-bound — a location remote marker passes immediately,
otherwise the JD body decides via `names_office_requirement`; **CA/IE** kept iff
**enabled in `enabled_countries`** (relocation targets, so work model is
irrelevant there, but the country must still be switched on); **OTHER** kept
unless `names_foreign_location`.

The CA/IE branch must consult `enabled_countries` rather than returning `True`
unconditionally — it did the latter until Canada was dropped, which meant
removing a code from `TARGET_COUNTRIES` would have silently failed to gate it
here, and the rows would have kept flowing through both pre-filters and
`ingest.ingest_job`. Layered after the YAML `location_allow` allowlist;
only ever subtracts. Called by `crawl.pre_filter`,
`prefilter_staged.pre_filter_relaxed`, and `ingest.ingest_job`.

**`jd_text=None` preserves the old strict US rule** (explicit location marker
required). Callers opt in to the wider gate by passing text, so no existing call
site widens silently — `prefilter_staged` passes it only when the body clears
its `MIN_JD_LENGTH`, since "no office language found in 20 characters" is not
evidence.

#### CLI (`python scripts/geography.py "<location>"`)
Prints `derive_country(argv[1])`. No API key required — used by
`generate_cl.js` to get the country without re-implementing derivation in JS.

---

## `scripts/score_jd.py`

**Role.** Claude judgment layer for the two scores that aren't mechanical.
Called by `ingest.py` after the stack score has been computed; writes `seniority_score`, `domain_fit_score`, and `score_notes`
back to the job record. Also runs standalone as a CLI for re-scoring a JD
file, an existing pipeline row, or stdin — useful when the rubric changes.

Calls Sonnet 5.5 (`CLAUDE_MODEL`) at `output_config.effort = "low"` with
`max_tokens=8000` (headroom for the model's default adaptive thinking, which
counts toward the limit) and `profile/scoring_rubric.md` as the system
prompt and the JD as the user message; requires only the two numeric scores
in the JSON response (`score_notes` defaults to `""` when omitted — it's
display-only and must not break ingest); clamps the integers to the rubric
ranges (0-25 seniority, 0-20 domain); then applies the title-based seniority
cap mechanically (see
`apply_title_cap` in `config.py`) because the model has been observed
reclassifying Principal titles based on JD scope language.

Two advisory judgments ride along on this same call, both **free in token terms**
— the JD is already in the prompt, so they cost output tokens rather than a
second pass over the text:

| Field | Values | Resolved by |
|---|---|---|
| `role_exposure` | `insulated` / `ambiguous` / `exposed` | `config.classify_role_exposure` (deterministic title rules over the raw judgment) |
| `work_model` | `remote` / `hybrid` / `onsite` / `unstated` (`WORK_MODELS`) | `config.classify_work_model` (location remote-marker shortcut over the raw judgment) |

Both are intentionally **not** required — an invalid or missing value becomes
`None` so a model miss can't break ingest. Neither is authoritative on its own;
the rubric tells Claude to *describe* what the JD says, and `config.py` owns the
policy about what to do with it.

### Functions

#### `_load_rubric() -> str`
Reads `profile/scoring_rubric.md` and returns the contents as the Claude
system prompt. Raises `FileNotFoundError` with a remediation hint if the
file is missing (i.e. the user hasn't copied `profile.example/`).

#### `score_jd(jd_text: str, title: str | None = None) -> dict`
The library entrypoint. Calls Claude with the JD, parses + validates the
response, clamps to rubric ranges, and (if `title` is provided) applies the
title cap.

- **Parameters**
  - `jd_text` — raw JD text. Sanitized for surrogate chars before sending.
  - `title` — optional job title. When provided and the cap reduces the score, the function also records `seniority_raw` (the pre-cap value) and `seniority_cap_title` for audit. Pass `None` to skip the cap (e.g. scoring a JD outside the pipeline).
- **Returns:** `dict` with `seniority_score: int (0..25)`, `domain_fit_score: int (0..20)`, `score_notes: str`. May also include `seniority_raw: int` and `seniority_cap_title: str` if the cap fired.
- **Raises:** `ValueError` if the call stops with `stop_reason` `refusal` or `max_tokens`, or if Claude's response is not parseable JSON or is missing either required numeric score (`seniority_score` / `domain_fit_score`). `score_notes`, `role_exposure`, and `work_model` are optional — missing values default to `""`, `None`, and `None` respectively. Text is read from every `text` block by type (never `content[0]`, which can be a thinking block). Markdown code fences are stripped before parsing.

#### `update_job_record(job_id: str, scores: dict) -> None`
Loads the pipeline, finds the row matching `job_id`, writes back
`seniority_score`, `domain_fit_score`, `score_notes`, and a fresh
`scored_at` ISO timestamp, then saves.

- **Raises:** `ValueError` if no job matches `job_id`.

#### `main() -> None`
CLI driver. Mutually exclusive input modes:

- `--jd FILE` — read JD text from a file path.
- `--job-id UUID` — read `jd_text` and `title` from `job_pipeline.json` and write scores back to that record.
- `--stdin` — read JD text from stdin (useful for `Get-Clipboard | python score_jd.py --stdin`).

Prints scores to stdout in all modes. Persists only when `--job-id` is
passed — file/stdin runs are dry-run by design.

---

## `scripts/comp_estimate.py`

**Role.** One-shot compensation estimator for a single job. Reads the job
and (optionally) its company record, derives a currency from the location,
loads the resume, calls Opus 4.7 with a structured prompt, validates the
JSON response against a strict schema, and upserts the result into
`data/comp_estimates.json` keyed by `job_id`. Output is consumed by the
`/today` cover-letters surface and the per-job detail page in `serve.py`.

Uses Opus 4.7 (not the pipeline default Sonnet 5.5) because Opus has deeper
salary-band knowledge and matches the user's prior manual workflow on
claude.ai. One job per invocation by design — this is not a batch tool.

### Module-level constants

| Name | Purpose |
|---|---|
| `COMP_MODEL` | Anthropic model ID — Opus 4.7. |
| `MAX_TOKENS` | 1500 — enough for the full JSON response with room for reasoning. |
| `_CAD_HINTS`, `_EUR_HINTS`, `_GBP_HINTS`, `_USD_HINTS` | Substring tuples used by `derive_currency` to map location text to a currency. |
| `_HQ_TO_CURRENCY` | Company-HQ ISO country code → currency fallback when location text doesn't match any hint. |
| `_REQUIRED_TOP`, `_REQUIRED_BASE`, `_VALID_CLASSIFICATIONS`, `_VALID_CONFIDENCE` | Schema constants consumed by `validate`. |

### Functions

#### `derive_currency(location: str, company_hq: str | None = None) -> str`
Deterministic mapping from a free-text location (and optional HQ ISO code)
to one of `CAD` / `EUR` / `GBP` / `USD`. Falls back to USD when nothing
matches.

- **Parameters**
  - `location` — the job's location field (free text).
  - `company_hq` — optional ISO country code from the company registry; used only when no location hint matches.
- **Returns:** ISO 4217 currency code (string).

#### `build_system_prompt(resume_text: str, currency: str) -> str`
Constructs the multi-section Claude system prompt: candidate resume, base
salary methodology (p50 / p85 / p90 with rationale for the p85 ask anchor),
bonus-component classifications (`Expected` / `Possible` / `Unusual` /
`Stated-in-JD`), confidence bands, the asymmetric-risk note, and the
required JSON output schema. Currency is interpolated so the model emits
amounts in the right unit.

#### `build_user_message(job: dict, company: dict | None, currency: str) -> str`
Builds the user message: company name, title, location, currency, optional
company-context bits (industry, size tier, HQ country, Glassdoor rating,
recent-layoffs flag), and the JD text. If `jd_text` is empty, an explicit
note tells the model to estimate from metadata alone and lower its
confidence accordingly.

#### `parse_comp_json(raw: str) -> dict`
Tolerant JSON parser. Handles three cases in order:
1. ` ```json ... ``` ` fence — extract between fences.
2. Generic ` ``` ... ``` ` fence — same.
3. Leading prose before a `{` — slice from the first `{` to the last `}`.

Then `json.loads`. Raises `JSONDecodeError` if all three fall through.

#### `validate(result: dict) -> None`
Strict schema check on the parsed response. Verifies all top-level keys are
present, `base` has `min` / `max` / `target`, each of `year_end_bonus` /
`signon` / `relocation` / `equity` is an object with valid `classification`
and `reason`, and `confidence` is `HIGH` / `MED` / `LOW`. Raises
`ValueError` with a pointed message on the first violation.

#### `call_claude(system: str, user_message: str) -> tuple[str, int, int]`
Single Anthropic API call. Returns `(response_text, input_tokens,
output_tokens)`. No retry — failures propagate to `main` for clean exit.

#### `load_estimates() -> list[dict]`
Reads `data/comp_estimates.json` and returns the list of records (empty
list if file missing or empty).

#### `upsert_estimate(record: dict) -> None`
Replaces any existing record with the same `job_id`, then appends the new
one. Persists with `save_json`.

#### `append_log(event: dict) -> None`
Appends a timestamped event to `data/process_log.json`. Used by `main` to
record `comp_estimate_generated` events.

#### `main() -> int`
CLI driver and only entrypoint. Exit codes:

- `0` — success (or dry-run completed).
- `2` — job_id not found, or resume missing.
- `3` — Anthropic API call failed.
- `4` — response wasn't valid JSON.
- `5` — schema validation failed.

CLI flags:

- `--job-id UUID` (required) — the job to estimate.
- `--currency CODE` (optional) — override the deterministic currency mapping.
- `--dry-run` — print the result to stdout and skip persistence + log.

Pipeline: load job → load company → derive currency → load resume → build
prompts → call Claude → parse → validate → upsert + log → print summary
(base range, target ask, confidence). On `--dry-run`, the validated result
is printed and nothing is written.

---

## `scripts/ingest.py`

**Role.** Single-job ingest pipeline. Fetches a JD (or accepts pasted text),
validates it, deduplicates against the pipeline, looks up or stubs the
company, applies the no-sponsorship hard discard, runs mechanical scoring,
calls `score_jd` for the Claude judgment scores, opportunistically
auto-adds the apply URL's ATS board to `target_boards.json`, and writes the
finished record to `job_pipeline.json`. Called both from the CLI
(`run.py --url`, `serve.py /ingest`) and as a library from `crawl.py`.

The function `get_or_stub_company` deliberately stubs unknown companies
with neutral defaults rather than blocking — research is deferred to the
top-N stub flow in `run.py`. The ethics hard-exclude check is the only
ingest-time company gate.

### Module-level constants

| Name | Purpose |
|---|---|
| `MIN_JD_LENGTH` | 200 — minimum substantive JD length; validation rejects shorter texts. |

### Functions

#### `append_log(entry: dict) -> None`
Appends a UUID + ISO-timestamped record to `data/process_log.json`. Used
throughout the module to log job discards and successful ingests.

#### `fetch_jd_from_url(url: str) -> str`
HTTP GET the posting and extract the JD body. Uses a Chrome user-agent,
15s timeout, strips `<script>`/`<style>`/`<nav>`/`<header>`/`<footer>`/
`<aside>`, then tries a list of common JD container selectors (Lever
`[data-qa]`, Greenhouse `#content`, generic `.job-description`, `main`,
`article`). Falls back to full body text if no selector yields
`MIN_JD_LENGTH` chars.

- **Raises:** `ValueError` on non-200 responses or redirects to a generic
  careers-home (dead-link heuristic). `requests.RequestException` on
  network errors.

#### `validate_job(title: str, apply_url: str, location: str, jd_text: str) -> list[str]`
Returns a list of failure reasons; empty list = pass. Checks all four
fields are non-empty/whitespace and that `jd_text` is at least
`MIN_JD_LENGTH` chars.

#### `check_duplicate(apply_url: str, jobs: list) -> dict | None`
Returns an existing active job record matching the apply URL, or `None`.
Archived records don't block re-ingest — by design, since you might want
to revisit a position that closed and reopened.

#### `get_or_stub_company(company_name: str) -> dict | None`
Case-insensitive lookup in `company_registry.json`. If found:
- returns `None` if `ethics_hard_exclude=True` (caller treats this as a discard).
- returns the existing record otherwise.

If not found, builds a stub record via `research_company.build_registry_record`,
sets `stub=True` so `run.py:research_top_stubs` knows to research it later,
logs a `company_created` event, and returns the stub.

#### `ingest_job(apply_url, company_name, title, location, jd_text, date_posted, source) -> dict | None`
Full per-job pipeline:

1. Sanitize text fields (strip surrogates + whitespace).
2. Deduplicate against pipeline by apply URL.
3. Validate; on failure, log `job_discarded` and return `None`.
4. Geography gate: `config.location_passes(location)`; on fail (country not in
   `TARGET_COUNTRIES`, US office-bound, or foreign-pinned `OTHER`) log
   `job_discarded` and return `None`. Mirrors the pre-filters so a manual
   `--paste` is gated too. Blocks *future* ingest only — existing rows need
   `scan_geography_policy.py` after a `TARGET_COUNTRIES` change.
5. Look up or stub the company; if ethics-excluded, log + return `None`.
6. Lazy-import `crawl.detect_ats` + `crawl.auto_add_board` to record the
   ATS board the URL points at (circular-import dance).
7. Run `detect_no_sponsorship` on the JD; if matched, log + return `None`
   (before any Claude call). **Skipped for US-derived roles**
   (`derive_country(location) == "US"`) — the operator is a US citizen, so US
   "no sponsorship" boilerplate isn't disqualifying.
8. Compute mechanical scores (`compute_stack_score`,
   `compute_velocity_score`, `compute_staleness`).
9. Call `score_jd.score_jd(jd_text)` for seniority + domain (+ raw
   `role_exposure` and `work_model` judgments).
10. Resolve the work model via `config.classify_work_model(location, source, …)`
   and discard on `config.work_model_discard_reason` — a US role whose model
   isn't in `US_ACCEPTED_WORK_MODELS` is logged as `job_discarded` and returns
   `None`. **The only gate that runs after the Claude call**, because the work
   model is one of its outputs; the pre-filter's `names_office_requirement`
   screen is what keeps that wasted spend down.
11. Assemble the record (UUIDs, ISO timestamps, default flags), resolving
   `role_exposure` via `config.classify_role_exposure(title, …)` and storing the
   resolved work model as `job_type`, append to `job_pipeline.json`, save, log
   `validation_summary`, return the record.

- **Parameters:** all required. `source` is a free-text label (`direct_scrape`, `manual`, `remoteok`, `lever`, ...).
- **Returns:** the persisted job dict, or `None` if discarded at any gate.

#### `main() -> None`
CLI driver. Two mutually exclusive modes:

- `--url URL [--company NAME] [--title TITLE] [--location LOC] [--posted DATE]` — fetches the JD; prompts at the terminal for any required field not provided as a flag.
- `--paste --company NAME --title TITLE --location LOC --apply-url URL [--posted DATE]` — reads JD from stdin (for JS-rendered portals).

Exits 1 if `--paste` is missing required flags or if URL fetch fails.

---

## `scripts/crawl.py`

**Role.** Two-lane automated discovery. Lane 1 hits public aggregator APIs
(RemoteOK, Remotive) using your `aggregator_tags` / `aggregator_keywords`;
Lane 2 polls every board listed in `data/target_boards.json` directly
(Greenhouse, Lever, Ashby). Both lanes feed into one mechanical pre-filter
(title allowlist + title blocklist + location allowlist + mechanical stack
score), then surviving listings go through `ingest.ingest_job`. ATS boards
detected in aggregator apply URLs are auto-added to `target_boards.json`,
so the curated list grows on its own.

Pre-filter is **intentionally pre-LLM** — it must not call `composite_score`
or any function that requires research output. Doing so would multiply API
costs by ~1000× (raw aggregator output vs. the few that pass filtering).
The pre-filter SSOT is `profile/stack_keywords.yaml` under the `crawl:` key.

### Module-level constants

| Name | Purpose |
|---|---|
| `HEADERS` | `User-Agent` for outbound HTTP calls. |
| `CRAWL_CONFIG_DEFAULTS` | Defaults for the crawl config dict when no YAML override is present. |
| `SUPPORTED_ATSES` | `{"greenhouse", "lever", "ashby"}` — ATSes with a `fetch_*` implementation. `detect_ats` may return others (Workday, SmartRecruiters); they get recorded for visibility but skipped at fetch time. |

### Functions

#### `load_crawl_config() -> dict`
Reads `profile/stack_keywords.yaml`, merges the `crawl:` section over
`CRAWL_CONFIG_DEFAULTS`, and normalizes types (lowercase strings, int
`min_pre_filter_score`). Returns a defaults-only copy when the YAML is
missing.

#### `html_to_text(html: str) -> str`
Strips tags via BeautifulSoup and rejoins non-empty lines. Used to
normalize aggregator-provided HTML JD bodies into plain text.

#### `title_excluded(title_lower: str, terms: list[str]) -> str | None`
Word-aware membership check used by both `pre_filter` (here) and
`prefilter_staged.pre_filter_relaxed`. Returns the first term in `terms`
that appears as a whole word inside `title_lower`, otherwise `None`.
Surrounds each term with non-letter lookarounds (`(?<![a-z])TERM(?![a-z])`)
so a single-word term like `"intern"` does not match inside a longer
word like `"international"`; multi-word terms (`"solutions architect"`)
and terms with non-letter chars (`"jr."`, `"entry-level"`) work too.
Both inputs MUST already be lowercase — callers lowercase the title
per-row and the terms once at config-load time.

#### `pre_filter(title, location, text, cfg, source=None) -> tuple[bool, str]`
Returns `(passes, reason_string)`. Cheap mechanical gate run on every raw
listing. Reasons start with stable prefixes (`title seniority`, `title
excluded`, `location`, `stack score`) so `_categorize_reason` can bucket
them in the funnel log without parsing free text. `title_exclude` uses
`title_excluded` for word-aware matching. The positive location check passes
if the YAML `location_allow` matches **or** `config.derive_country(location)`
is in `TARGET_COUNTRIES` (so target cities the allowlist doesn't enumerate —
"Galway", "Montreal", province codes — aren't dropped). It then applies the
`config.location_passes` subtractive gate (US office-bound + foreign-pinned
reject; reason prefix `location US-gated …`, so it buckets under `location` in
the funnel); `source` is forwarded so the remote check is source-aware
(remote-only boards count region-only US locations as remote). `text` is
forwarded as `jd_text` so the US branch can fall back to the JD body when the
location carries no remote marker — see `geography.names_office_requirement`.

#### `detect_ats(url: str) -> tuple[str, str] | None`
Pattern-matches an apply URL against five ATS shapes (Greenhouse hosted
boards + API URLs, Lever US/EU, Ashby, Workday, SmartRecruiters) and
returns `(ats_name, slug)` if any match. Returns `None` if no pattern
matches.

#### `auto_add_board(company: str, ats: str, slug: str, added_via: str = "auto_discovery") -> bool`
Appends `{company, ats, slug, added: today(), added_via}` to
`target_boards.json` unless `(ats, slug)` is already present. Returns
`True` only on a new write. `added_via` records provenance
(`auto_discovery`, `ingest`, `backfill_pipeline`, `careers_page_scrape`)
for later audit.

#### `_get(url: str) -> requests.Response | None`
HTTP GET wrapper with timeout + `raise_for_status` + caught-and-printed
exception. Returns `None` on any failure so callers can `if not resp:
continue`.

#### `_ts_to_date(ms: int | None) -> str | None`
Converts a Unix-millis epoch (Lever's `createdAt`) into a `YYYY-MM-DD`
string. Returns `None` if input is falsy.

#### `fetch_remoteok(cfg: dict) -> list[dict]`
Hits `https://remoteok.io/api?tags=<comma-separated>` once per
`aggregator_tag_groups` entry. Dedupes by apply URL within the call.
Returns a list of normalized listing dicts with the schema:
`{title, company, location, apply_url, jd_text, date_posted, source}`.

#### `fetch_remotive(cfg: dict) -> list[dict]`
Hits `https://remotive.com/api/remote-jobs?category=software-dev&search=<kw>`
once per `aggregator_keyword_groups` entry. Same output schema as
`fetch_remoteok`.

#### `fetch_greenhouse(slug: str, company: str) -> list[dict]`
Polls `https://boards-api.greenhouse.io/v1/boards/<slug>/jobs?content=true`.
Same output schema. `date_posted` uses Greenhouse's `updated_at`.

#### `fetch_lever(slug: str, company: str) -> list[dict]`
Polls `https://api.lever.co/v0/postings/<slug>?mode=json`. Prefers Lever's
`descriptionPlain` but falls back to assembling `description` +
`lists[].text` + `lists[].content[]` + `additional[].text` and HTML-stripping
the result. `date_posted` is `createdAt` (Unix millis).

#### `fetch_ashby(slug: str, company: str) -> list[dict]`
Polls Ashby's **public posting API**
(`api.ashbyhq.com/posting-api/job-board/<slug>`). Same output schema. Prefers
`descriptionPlain` over converting `descriptionHtml`, and falls back to
constructing a job URL from the slug + posting ID if `jobUrl` / `applyUrl` are
absent.

> The older `jobs.ashbyhq.com/api/non-admin/organization/job-board?organizationHostedJobsPageName=`
> endpoint now 404s for every slug, so Ashby boards silently fetched **zero**
> jobs — indistinguishable from an empty board in the crawl output. The field
> names differ too (`location` not `locationName`, `jobUrl` not
> `jobPostingUrl`, `publishedAt` not `publishedDate`).
> `discover_boards_from_careers.validate_ats_slug` hits the same endpoint and
> checks the `jobs` key — **keep the two in step**, or newly discovered Ashby
> boards will fail validation and never be added.

#### `_categorize_reason(reason: str) -> str`
Maps the `pre_filter` reason string to a stable funnel category
(`title_seniority`, `title_exclude`, `location`, `stack`, `other`) for
JSONL logging.

#### `_log_crawl_run(record: dict) -> None`
Appends one JSON line to `data/crawl_log.jsonl` summarizing the run
(duration, totals, funnel breakdown, auto-added boards). Best-effort —
never raises.

#### `crawl(dry_run=False, verbose=False, source=None, limit=None) -> int`
Main entry. Returns the number of jobs ingested.

- **Parameters**
  - `dry_run` — print candidates without calling `ingest_job`.
  - `verbose` — print pre-filter decision (pass/fail + reason) for every listing.
  - `source` — restrict to one of `remoteok`/`remotive`/`greenhouse`/`lever`/`ashby`. Default is all.
  - `limit` — cap ingest count after pre-filter.
- **Side effects:** appends to `crawl_log.jsonl`, may grow `target_boards.json` via `auto_add_board`, calls `ingest_job` for each passing candidate, and (non-dry-run only) runs `scan_foreign_locations.archive_foreign_pinned(apply=True)`, then `scan_stale_jobs.archive_stale_jobs(apply=True)`, then `scan_duplicate_postings.archive_duplicate_postings(apply=True)`, then `scan_company_overflow.archive_company_overflow(apply=True)` as best-effort self-cleaning sweeps (dedup runs before the cap so the cap counts real roles, not copies) — the first a no-op unless the foreign denylist expanded or a stray foreign row slipped in; the second archives any un-applied row that has crossed `PIPELINE_EXPIRY_DAYS` since the last crawl.

#### `main() -> None`
CLI shim around `crawl()`. Flags: `--dry-run`, `--verbose`, `--source NAME`, `--limit N`.

---

## `scripts/prefilter_staged.py`

**Role.** Apply a relaxed version of the crawl pre-filter to LinkedIn-staged
rows in `data/email_staged.json`. Mutates each surviving row in place to add
`_prefilter_pass: bool` and `_prefilter_reason: str`; rows for crawl-covered
companies are **deleted** outright rather than annotated (see `main`). The
`/today` UI reads these to badge rows green/red and to show a "discard all
failing" action.

"Relaxed" means: rows that don't have a JD body yet (typical for raw
LinkedIn URLs that auth-wall) skip the stack-score check rather than
auto-failing for missing keywords that would appear in the JD anyway.
Re-running this script after a JD is pasted upgrades the row to full
filtering.

Same pre-LLM constraint as `crawl.pre_filter` — see the SSOT banner in
`config.py`.

### Module-level constants

| Name | Purpose |
|---|---|
| `STAGED_PATH` | `data/email_staged.json` — the file mutated in place. |
| `MIN_JD_LENGTH` | 200 — threshold above which stack scoring is applied. |

### Functions

#### `_normalize_company(name: str) -> str`
Lowercase + whitespace-collapse a company name for matching.

#### `crawl_covered_companies() -> set[str]`
Normalized names of companies that already have a **crawlable** ATS board
(`ats in crawl.SUPPORTED_ATSES`) in `target_boards.json`. Used to **delete**
LinkedIn staged rows for companies the ATS crawl already covers comprehensively
(duplicate review work). Conservative exact-name match. Workday/SmartRecruiters
boards do **not** count as covered until a fetcher exists (i.e. once they're in
`SUPPORTED_ATSES`), so the deletion automatically tracks crawl capability.

#### `pre_filter_relaxed(title: str, location: str, jd_text: str, cfg: dict) -> tuple[bool, str]`
Like `crawl.pre_filter` but skips the stack-score check when `jd_text` is
shorter than `MIN_JD_LENGTH`. Lazy-imports `compute_stack_score` so the
no-JD path stays fast. Uses `crawl.title_excluded` for word-aware
`title_exclude` matching, the same positive location gate (YAML `location_allow`
**or** `derive_country` in `TARGET_COUNTRIES`), and the same
`config.location_passes` subtractive gate (reason prefix `location US-gated …`).
Returns `(passes, reason)`.

#### `main() -> None`
Loads `email_staged.json`. For each row it first checks
`crawl_covered_companies()` — if the row's company already has a crawlable
board, the row is **deleted** (dropped from the list written back, not just
flagged) so it never clutters the failing queue; otherwise the row runs through
`pre_filter_relaxed` and is kept with `_prefilter_pass` / `_prefilter_reason`
set. Writes the surviving list back and prints a machine-readable last line
`PREFILTER: passed=<n> failed=<n> deleted=<n>` (where `deleted` counts the
crawl-covered rows removed) that `serve.py:run_linkedin_prefilter` parses for
its flash message.

---

## `scripts/research_company.py`

**Role.** Two-tier company research, called from `run.py:research_top_stubs`
(typical flow) and as a standalone CLI for refreshing a single record.

- **Tier 1 (free):** Claude's training knowledge via Haiku — stable facts
  like industry, size, HQ, sponsorship history, remote patterns, Glassdoor
  baseline, ethics issues. No web search.
- **Tier 2 (1 web search):** A single targeted query
  (`<name> Glassdoor Blind rating layoffs ethics lawsuit 2025 2026`) for
  recent layoffs and new ethics flags that training data may miss. Live
  Glassdoor/Blind sentiment overrides Tier 1 if discernible.

Cost target: ~$0.03-0.05 per company vs $0.27+ with open-ended web search.

### Module-level constants

| Name | Purpose |
|---|---|
| `TIER1_SYSTEM` | Multi-section system prompt: scoring bands for sponsorship + remote, ethics categories + statuses, the gov/defense `gov_defense_flag` tier guidance (folded in — no extra search), required JSON schema. |
| `TIER2_SYSTEM` | System prompt for the single-search recency check; same JSON schema for the merge. |

### Functions

#### `_parse_json_response(message) -> dict`
Walks Claude's `content` blocks, concatenates `text`, strips markdown
fences (` ```json `, ``` ``` ```, or raw `{…}`), and returns the parsed
dict. Raises `ValueError` on parse failure.

#### `research_company(name: str, model: str = CLAUDE_MODEL_FAST) -> dict`
Calls Tier 1 then Tier 2 and merges:

- Tier 2 `recent_layoffs` / `layoff_notes` overwrite Tier 1.
- Tier 2 `glassdoor_rating` overrides if non-null.
- Tier 2 sentiment fields override if not `"unknown"`.
- Tier 2 `new_ethics_flags` are appended to Tier 1's flags.
- After merging, `config.company_auto_exclude_reason` is consulted; if any
  deterministic rule fires (defense contractor / employee surveillance /
  mass surveillance), `ethics_hard_exclude` is forced `True` (additive —
  never downgrades an LLM-set `True`) and the reason is printed.
- `gov_defense_flag` is resolved via `config.reconcile_gov_defense_flag`
  (Haiku's value, floored to `tier_a` for defense industries); `flag_evidence`
  is coerced to a list of strings. The Tier-1 user message also injects
  `GOV_SCREEN_FLAGGED_REGIONS` so region-based tier_b/tier_c can fire.
- `sponsorship_score` clamped to `0..15`, `remote_fit` clamped to `0..5`.

Default `model` is Haiku (`CLAUDE_MODEL_FAST`); pass Sonnet for higher-stakes
runs.

#### `build_registry_record(research: dict, existing_id: str | None = None) -> dict`
Wraps the research dict in a full registry record: UUID, default values
for advisory fields (including `gov_defense_flag` → `"none"` and
`flag_evidence` → `[]`), `record_created` / `record_updated` timestamps.
`confirmed_clean` starts `False` so `upsert_company` can preserve it
when updating.

#### `upsert_company(record: dict) -> tuple[str, bool]`
Upsert into `company_registry.json`, matching on `company_id` first and
falling back to a case-insensitive `name` match. If a match exists,
preserves `company_id`, `record_created`, `confirmed_clean`, **and
`name`** from the old row. Returns `(company_id, created)` where
`created=True` only on insert.

The id-first order matters: a `--company-id` refresh carries the existing
id, but research often returns a different name form for the same entity
("Yelp" → "Yelp Inc.", "Citi" → "Citigroup Inc."). Matching on name alone
missed those and appended a *second* row under the same `company_id`,
breaking the primary key — `next()`-style lookups then read the stale stub
while dict-comprehension lookups (`serve.load_companies_by_id`) read the
new row. Preserving `name` is the matching half of the fix:
`ingest.get_or_stub_company` joins postings to companies by name and jobs
denormalize it as `company_name`, so a rename would orphan both.

#### `main() -> None`
CLI driver. Mutually exclusive: `--name NAME` (research new or refresh by
name) or `--company-id UUID` (refresh by ID — looks up the name from the
registry first). Prints a multi-field summary including any ethics flags.

---

## `run.py`

**Role.** Root CLI orchestrator. Sequences crawl → ingest → top-N research
→ cover letters → dashboard in a single command, with each step optional.
Imports SSOT helpers from `scripts/config.py` and shells out to other
scripts via `subprocess` for the heavy work (`ingest.py`,
`research_company.py`, `generate_cl.js`, `dashboard.py`).

The cover-letter selection uses **the full composite via `composite_score`**
and applies `company_block_reason` for the throttle — never reimplement a
partial score or company filter here.

### Module-level constants

| Name | Purpose |
|---|---|
| `ROOT`, `SCRIPTS`, `DATA_DIR`, `OUTPUT_DIR` | Path constants. |

### Functions

#### `run_python(script: str, *args) -> int`
Spawns `python scripts/<script> <args>` with the current interpreter,
returning the exit code. Output streams to the parent terminal.

#### `run_node(script: str, *args) -> int`
Spawns `node scripts/<script> <args>`. Same contract, except it resolves the
interpreter via `config.resolve_node()` rather than relying on a bare
`"node"` PATH lookup — if Node can't be found it prints
`config.NODE_MISSING_MSG` and returns `1` instead of raising `WinError 2`.

#### `ingest_url(url: str, posted: str = None, dry_run: bool = False) -> bool`
Shells out to `scripts/ingest.py --url <url> [--posted <date>]`. Returns
`True` on exit code 0. With `dry_run=True`, prints and returns without
calling the script.

#### `ingest_url_file(filepath: str, dry_run: bool = False) -> int`
Reads a text file of URLs (one per line, optional ` YYYY-MM-DD` after
the URL, `#` comments allowed) and calls `ingest_url` per line. Returns
the count of successful ingests. Exits 1 if the file doesn't exist.

#### `_execute_research(queue: list, dry_run: bool, label: str) -> int`
Shared inner loop for both research entry points. Takes a list of
`(score, job, company)` tuples already deduped by company, shells out
to `research_company.py --name <name>` for each, clears the `stub` flag
on success, and prints per-row progress. `label` prefixes each log line
so the operator can tell which ranking surfaced the candidate
(`"job score before research"` vs `"pre-research score"`). With
`dry_run=True`, prints what would be researched without calling Claude.
Returns the number processed.

#### `research_queue(n: int, dry_run: bool = False) -> int`
**Preferred research entry point.** Ranks active jobs by
`composite_score_pre_research(job)` — which zero-weights sponsorship +
remote — so stub-default values can't bias the ordering. Applies the
`RESEARCH_QUEUE_MIN_SCORE` gate (jobs scoring below are not eligible
for research budget). Picks the top N distinct stub companies and runs
`_execute_research` on them.

- **Returns:** number of companies actually researched (or counted in dry-run).
- **Wired to CLI** as `--research-queue [N]` (default 20 if no value).

#### `research_top_stubs(n: int, dry_run: bool = False) -> int`
**Inherited surface.** Ranks active jobs by full `composite_score(job,
company)` and picks the top N stub companies (within the first
`max(n*3, 15)` ranked jobs, deduped by `company_id`). Stub-default
sponsorship + remote values influence this ordering, which is why
`research_queue` exists.

- **Returns:** number of companies actually researched.
- **Wired to CLI** as `--research-top N` (preserved for backwards compatibility — prefer `--research-queue` for routine use).

#### `generate_cover_letters(top_n: int = 5, auto: bool = False) -> None`
Selects candidates from `active` / `cover_letter_ready` jobs whose company
isn't blocked by `company_block_reason` **or** `gov_screen_block_reason`
(gov/defense `fail`), sorts by `apply_rank_score` (full composite minus the
gov-screen `flag` penalty), takes the top N, prints them with their score, and:

- If `auto=True`, generates a `.docx` for each.
- Otherwise prompts `y/n/<comma-list>` and generates for the chosen rows.

Country selection for the cover letter uses `config.derive_country`
(`CA`/`IE`/`US`/`OTHER`). `US` roles are passed **without** `--country` so
`generate_cl.js` omits the work-auth paragraph (US citizen — none expected);
ambiguous-location (`OTHER`) roles fall back to
`config.COVER_LETTER_FALLBACK_COUNTRY`. Otherwise the resolved code is passed to
`generate_cl.js --country`. Read the fallback from `config` — `serve.py`'s
`/today/cl/generate` has the same branch, and the two hardcoded copies had to be
found and changed together when Canada was dropped.

#### `main() -> None`
Argparse entry point. Flags:

- Ingest: `--url URL`, `--url-file FILE` (mutually exclusive), `--posted DATE`.
- Pipeline: `--crawl`, `--research-queue [N]` (default N=20), `--research-top N`, `--cover-letters`, `--auto-cl` (implies `--cover-letters`), `--dashboard`.
- Modifiers: `--dry-run`, `--top N` (default 5).

Order of operations: crawl → ingest → research-queue → research-top → cover letters → dashboard.
When no action flag is passed, defaults to `--dashboard`. `--dashboard` is
also auto-appended whenever the run ingested anything.

`--research-queue` honors `--dry-run` (prints the queue without spending
API credits). `--research-top` skips entirely on `--dry-run` (inherited
behavior; do not change).

---

## `serve.py`

**Role.** Local web UI on `http://localhost:5000`. Single-file stdlib
HTTP server (`BaseHTTPRequestHandler`) with three top-level surfaces:

- `/` — single-URL ingest form. Auto-fetches JD; falls back to a paste
  textbox for JS-rendered pages (Workday, etc.).
- `/today` — daily checklist with seven collapsible sections: status
  updates, crawl, LinkedIn ingest, cover letters & apply, algorithm drill,
  interview drill, code drills. Each
  section has its own POST handlers; the page round-trips state through query
  params (`?open=<section>&view=<view>`).
- `/pipeline`, `/resume`, `/job/<id>`, `/search` — supporting views. The
  top-nav search box (rendered by `page()` on every surface) submits to
  `/search?q=...` for finding a role by company name or title — built
  for recruiter-call prep, where you need to locate an applied / in-flight
  role and pull up its JD, company research, and application timeline.

Imports `composite_score`, `company_block_reason`, etc. from the
**scoring + company-filter SSOTs in `scripts/config.py`**. Never inline
a partial composite for sort or display — see `CLAUDE.md` for the SSOT
convention.

LinkedIn ingest is the most complex flow: emails are fetched by a
subprocess to `scripts/linkedin_fetch.py`, parsed into staged rows,
pre-filtered by `scripts/prefilter_staged.py`, then per-row ingested via
`scripts/ingest.py --paste`. JD bodies are fetched on demand per row by
calling `linkedin_fetch._fetch_jd_text`.

### Module-level constants

| Name | Purpose |
|---|---|
| `ROOT`, `SCRIPTS`, `DATA_DIR`, `OUTPUT_DIR` | Path constants. |
| `APPLICATION_TRACKER_PATH` | Local copy of the tracker path (also imported from `config.py`). |
| `MIN_JD_LENGTH` | 200 — JD body length threshold (mirrors ingest). |
| `DAILY_CHECKLIST_PATH`, `EMAIL_STAGED_PATH`, `INBOX_MATCHES_PATH` | Daily-checklist state, LinkedIn staged-rows file, and staged inbox rejection/interview matches (`data/inbox_matches.json`). |
| `CHECKLIST_SECTIONS` | Ordered `(id, title, hint)` for the seven `/today` sections (status_updates, crawl, linkedin_ingest, cover_letters, algorithm_drills, interview_drills, code_drills). `algorithm_drills` / `interview_drills` auto-earn their checkmarks once `study_drills.completed_today(kind)` reaches that kind's goal. The `cover_letters` checkmark is auto-earned once `applications_today_count()` reaches `config.DAILY_APPLICATION_GOAL`, and `code_drills` once `config.drills_completed_today()` (drill **parts** completed today) reaches `config.DAILY_DRILL_GOAL` (see `section_done`); the others use the manual `/today/toggle`. Code-drills store + constants live in `config.py`. |
| `STATUS_ACTION_MAP` | Button-value → `(status, rejection_reason \| None)` for status updates POSTed from `/today`. The reason key (SSOT `config.REJECTION_REASONS`) is passed to `update_status.py status --rejection-reason`; includes `rejected_interview_failed`. |
| `CRAWL_TAIL_MAX`, `INGESTED_RE` | Background crawl: tail-line cap (50) + regex to capture `Ingested: N` from stdout. |
| `crawl_state_lk`, `crawl_state` | Threading lock + state dict for the background crawl. |
| `LINKEDIN_REQUIRED_ENV` | `("NEXTROLE_IMAP_HOST", "NEXTROLE_IMAP_USER", "NEXTROLE_IMAP_APP_PASSWORD")`. |
| `_linkedin_flash`, `_cl_flash`, `_research_flash`, `_inbox_flash`, `_drill_flash` | One-shot flash-message slots. `_linkedin_flash` + `_cl_flash` render in their respective `/today` sections; `_research_flash` is popped from both the cover-letters body and `/job/<id>`; `_inbox_flash` renders in the Status-updates section for inbox-scan actions; `_drill_flash` renders in the Code-drills section for practice/open actions. |
| `CL_RENDER_CAP` | 30 — apply-queue rows per **page** in the cover-letters section. The section pages through the whole queue (`/today?open=cover_letters&page=N`), so this caps one page, not what's reachable. |
| `RESUME_MD_PATH`, `PROFILE_LINKS`, `_MONTH_ABBREVS`, `_DATE_RANGE_RE` | Resume-snippet parsing config (Experience + Education sections of `profile/resume.md`). |
| `_STATE_AT_END_RE` | Regex for trailing US state codes in education entries. |
| `_SCRIPTS_ON_PATH` | Mutex: whether `scripts/` has been inserted on `sys.path` (lazy). |
| `STYLE` | Inline CSS — every page emits this once. |

### Routes

#### `GET /` — ingest form (default landing).
#### `GET /today?open=<section>&view=<view>` — daily checklist.
#### `GET /today/crawl/status` — JSON: background crawl state for polling.
#### `GET /pipeline` — full ranked table of active jobs. Rows still `active` / `cover_letter_ready` carry a **Mark Applied** button (`mark_applied_form`, posting to `/today/apply/log` with `return_to=/pipeline`) — the way to log a role ranked too low to reach the `/today` queue's first page. The `/today/apply/log` result flash is shown at the top of the page.
#### `GET /search?q=<text>` — find a role by company name or title (case-insensitive substring across non-archived pipeline entries; results link to `/job/<id>`).
#### `GET /metrics` — read-only analytics dashboard rendered from `scripts/metrics.py:build_metrics()`.
#### `GET /resume` — Experience + Education snippet builder.
#### `GET /job/<id>` — per-job detail (composite breakdown, JD viewer, comp panel, company-research card).
#### `GET /answer-questions?job_id=<uuid>` — ad-hoc application question answerer page for one job. Two question lists (motivation, behavioral) + the global resume-entry-notes editor. Reachable from the "Answer Questions" button on every cover-letters row.
#### `POST /ingest` — handle the ingest form; auto-fetch JD or render paste form.
#### `POST /today/crawl/start` — kick off background crawl worker.
#### `POST /today/linkedin/fetch` — shell out to `linkedin_fetch.py`.
#### `POST /today/linkedin/ingest` — promote one staged row to a full pipeline ingest via `ingest.py --paste`.
#### `POST /today/linkedin/prefilter` — shell out to `prefilter_staged.py`.
#### `POST /today/linkedin/discard_failing` — drop every staged row with `_prefilter_pass=False`.
#### `POST /today/linkedin/fetchjd` — on-demand JD fetch for a single staged row.
#### `POST /today/linkedin/discard` — drop one staged row by `staging_id`.
#### `GET /linkedin/receive` — the tab the **Send JD** bookmarklet opens (`render_receive_page`). The payload rides in the URL fragment, which never reaches the server; the page reads it, strips it from the address bar, and POSTs it to `/linkedin/receive-jd`.
#### `POST /linkedin/receive-jd` — JSON `{job_id, url, jd_text, closed, token}` from the receive page. 403 unless `token` matches `bookmarklet_token()` (constant-time compare), 400 without a numeric `job_id`; otherwise `receive_bookmarklet_jd` stores the JD **and ingests it** (blocking for the scoring call) and the response is `{status, staging_id, message, html}` with `html` from `render_receive_jd_result`.
#### `POST /today/cl/generate` — shell out to `generate_cl.js --job-id`. Resolves the interpreter via `config.resolve_node()` (not a bare `"node"`); flashes `config.NODE_MISSING_MSG` if Node isn't found. Passes `--country` from the Python SSOT (`derive_country`) so the locked visa paragraph matches; US jobs get no `--country` (citizen, no paragraph) and `OTHER` falls back to `config.COVER_LETTER_FALLBACK_COUNTRY` rather than a hardcoded code.
#### `POST /today/comp/estimate` — shell out to `comp_estimate.py --job-id`.
#### `POST /today/company/research` — shell out to `research_company.py --company-id`; strip the stub flag on success and flash the result. Used by the "Research now" button on the stub banner in `render_company_card` and the stub badge in `render_cl_row`. Honors `return_to` so the user lands back on `/job/<id>` (or the cover-letters apply queue).
#### `POST /today/cl/open` — open generated `.docx` in the OS default app.
#### `POST /today/cl/archive` — flip job to `archived` (e.g. closed posting). Honors `return_to` (via `redirect_or_today`, after `_strip_row_fragment`), so archiving on page N of the queue stays on page N.
#### `POST /today/apply/log` — shell out to `update_status.py log`. Honors `return_to` the same way as archive — the queue's later pages and `/pipeline` both post here and are returned to.
#### `POST /today/toggle` — flip a section's done flag in `daily_checklist.json`.
#### `POST /today/drill/generate` — shell out to `scripts/drills.py generate --language L` (Claude): produce the next drill *series* (3–6 parts) on that language's track and append it to `data/drills.json`. Flashes the new drill number. **Every `/today/drill/*` route takes a posted `language`** (resolved through `config.drill_lang`, so an unknown value falls back to the default rather than erroring) and redirects back with `view=<language>` so the tab you were working in survives the action.
#### `POST /today/drill/review` — shell out to `scripts/drills.py review --number N --language L [--part M]` (Claude): read the operator's impl+test file from that language's directory, store + surface interview-style feedback for the posted part.
#### `POST /today/drill/solve` — shell out to `scripts/drills.py solve --number N --language L [--part M]` (Claude): generate the senior/staff-level reference "correct answer" as of that part (cumulative) from the prompts + interfaces (not the attempt), store it on the **part's** `solution`, and surface it inline.
#### `POST /today/drill/clarify` — shell out to `scripts/drills.py clarify --number N --part M --language L --question "…"` (one small Claude call). Stores the exchange on the part and surfaces it under the prompt.
#### `POST /today/drill/revert` — undo a mis-clicked Finish: shell out to `scripts/drills.py revert --number N --language L [--part M]`. No Claude call — it only removes what finish added. Surfaced as a small confirm-guarded **Undo finish of part N** button beside the feedback header, targeting the most recently completed part.
#### `POST /today/study/<kind>/<action>` — the Algorithm / Interview drill forms. `kind` is `algorithm` or `interview`; every form posts `number`. Actions: `save` (algorithm only — stores each language textarea `code_<lang>` that changed, skipping an untouched starter stub; with `action=complete` in the body it also marks the item complete), `complete`, `skip`, `revert` (undo today's latest completion of that item), `explain` (algorithm only — shells out to `scripts/study_drills.py explain --number N`, one Sonnet call, 180s timeout). Flashes via `set_study_flash`, then redirects to the section.

#### `POST /today/drill/finish` — the **primary** action: shell out to `scripts/drills.py finish --number N --language L [--part M]`, which grades the attempt, generates the reference answer (**rewriting** the operator's impl+test files with it, after snapshotting their attempt) and marks the part complete, in one step. **Two** Claude calls back to back, so it passes `timeout=420` to `run_drill_command`. A grading failure aborts everything and leaves the part open (no attempt on disk = nothing to finish); a reference-answer failure is reported but completion still stands.
#### `POST /today/drill/complete` — mark the posted `part` of drill `number` (on the posted `language`) complete via `config.mark_drill_part_complete` (sets the part's `status`/`completed_at`; the drill's too once the last part lands), counting toward `DAILY_DRILL_GOAL`. Flashes either "part X of Y done, next part is now showing" or series-complete.
#### `POST /today/drill/open-ide` — launch `config.EDITOR_CMD` (default `code`, VS Code) on `config.MANUAL_CODE_DRILLS_DIR` — the **root**, not the per-language subdirectory, so one editor window holds every track; resolves the launcher via `shutil.which` and routes `.cmd`/`.bat` (e.g. `code.cmd`) through `cmd /c`. Falls back to `os.startfile` (file manager) if the launch fails.
#### `POST /today/status` — shell out to `update_status.py status`.
#### `POST /today/inbox/scan` — shell out to `inbox_scan.py`; flash the new-match count.
#### `POST /today/inbox/apply` — apply a staged inbox match by `match_id`: resolves the match's raw email signal against the application's **live** status via `inbox_match_suggestion` → `config.suggest_status_transition`, maps the result onto a `STATUS_ACTION_MAP` key, and shells out to `update_status.py status` (reusing the manual pipeline), then removes the match.
#### `POST /today/inbox/dismiss` — drop one staged inbox match by `match_id` without changing status.
#### `POST /answer-questions/add` — create a new question (JSON in/out: `{job_id, question_text, question_class, char_cap}` → `{ok, card_html, error}`). Driven by `scripts/answer_questions.py:add_question`.
#### `POST /answer-questions/delete` — delete a draft question (JSON). Refuses to delete finalized questions.
#### `POST /answer-questions/generate` — generate/regenerate an answer for one question (JSON). Blocks the request thread for the Sonnet 4.6 call (~15–30s). Appends a new draft version; never overwrites `finalized_answer`.
#### `POST /answer-questions/save-edit` — persist a manually-edited answer as a new draft version with `source="manual_edit"`. Body: `{job_id, question_id, answer}`. Runs through `sanitize_answer_text` before storage. Driven by the editable answer textarea + "Save edit" button on each card.
#### `POST /answer-questions/finalize` — snapshot the latest draft as the finalized answer (JSON). The client-side click handler in `_AQ_PAGE_JS` first checks whether the editable answer textarea has an unsaved edit (compares `value` against the dirty-baseline `dataset.savedValue`); if dirty, it POSTs to `/answer-questions/save-edit` first so the finalize uses the operator's edited text, not the previously persisted draft. The server endpoint itself is single-purpose and always locks `history[-1]`.
#### `POST /answer-questions/unfinalize` — clear the finalized snapshot; preserves draft history (JSON).
#### `POST /answer-questions/override` — save per-question one-shot notes; silent autosave on textarea blur (JSON in, `{ok, error}` only — no card_html).
#### `POST /answer-questions/entries` — replace `resume_entries_used` for one question; called on chip add / × click (JSON).
#### `POST /answer-questions/entry-notes` — save the full global entry-notes dict; silent autosave on textarea blur (JSON).

### Functions

#### Storage helpers
- `load_applications() -> list` / `save_applications(apps) -> None` — read/write `application_tracker.json` (mirrored from config to avoid the import-time API-key check).
- `load_pipeline() -> list` — read `job_pipeline.json`. Strips surrogates.
- `load_comp_estimates_by_job() -> dict` — read `comp_estimates.json` and index by `job_id`.
- `load_companies_by_id() -> dict` — read `company_registry.json` and index by `company_id`.
- `load_daily_state(date_iso) -> dict` / `save_daily_state(date_iso, state)` — keyed-by-ISO-date checklist state.
- `load_inbox_matches() -> list[dict]` / `save_inbox_matches(rows)` / `remove_inbox_match(match_id) -> dict | None` — read/write/drop-one for `data/inbox_matches.json` (staged rejection/interview matches).

#### `applications_today_count() -> int`
Applications logged today, counted from `application_tracker.date_applied ==
today()`. Derived (never stored), so it resets at midnight. Drives the
cover-letters daily goal + auto-checkmark.

#### `section_done(sid, state, apps_today) -> bool`
Whether a checklist section counts as complete for its green badge. Most
sections read the manual toggle in `state`; `cover_letters` **also**
auto-completes once `apps_today >= config.DAILY_APPLICATION_GOAL`, and
`code_drills` once `config.drills_completed_today() >= config.DAILY_DRILL_GOAL`
(drill **parts** completed today, not whole drills — one part is one sitting),
and `algorithm_drills` / `interview_drills` (via `STUDY_SECTION_KINDS`) once
`study_drills.completed_today(kind)` reaches `config.DAILY_ALGORITHM_GOAL` /
`DAILY_INTERVIEW_GOAL`. A manual toggle still forces any of them done early. Used by `daily_checklist_page`
for the badge, the done-count/progress bar, and the first-undone auto-open.

#### `LINKEDIN_429_COOLDOWN_SECONDS` / `linkedin_cooldown_remaining(staging_id) -> int` / `_fmt_countdown(seconds) -> str`
**Per-row** post-429 Fetch JD cooldown (60 s). When `fetch_jd_for_staged` gets
`rate_limited` it records a deadline for that `staging_id` in the module-level
`_linkedin_cooldowns` dict; `linkedin_cooldown_remaining(staging_id)` returns
whole seconds left for that row (0 when none; expired entries are dropped on
read). While it is non-zero, `fetch_jd_for_staged` refuses that row without
touching LinkedIn and `render_staged_row` renders that row's Fetch JD button
disabled with a `m:ss` countdown. Other rows are unaffected: the fetch log shows
a 429 is a sporadic refusal, not a block (a different job fetched within 60 s of
a 429 was answered 8 of 10 times), so a global lockout — the first version, 180 s
— blocked fetches that would mostly have worked. The countdown script in
`render_linkedin_body` ticks each button on its own deadline and re-enables it
at zero; it reads seconds *remaining*
(`data-cooldown`), not a deadline, so the browser's clock never has to agree
with the server's. In-memory on purpose (a restart outlasts the cooldown).
Tune the constant against the `retry_after` values in `jd_fetch_log.jsonl`.

#### `days_since_iso(iso_date: str) -> int`
Local stdlib-only port of `config.days_since` so this file stays importable without an API key.

#### `fetch_jd(url: str) -> tuple[str, bool]`
Best-effort scrape mirroring `ingest.fetch_jd_from_url` but tolerant —
returns `("", False)` on any failure so the caller can show the paste
form. Adds LinkedIn-specific selectors at the top of the selector list.

#### `run_ingest(apply_url, company, title, location, jd_text, posted) -> tuple[bool, str]`
Writes the JD to a temp file, shells out to `ingest.py --paste`, returns
`(success, combined_stdout_stderr)`. Temp file is always unlinked.

#### `job_score(job: dict, co_by_id: dict) -> int`
Convenience: `composite_score(job, co_by_id.get(job['company_id']))`.

#### `apply_ghosted_check() -> None`
Runs the time-based application aging on every record by delegating to
`config.auto_age_application` (the SSOT shared with `update_status.cmd_list`):
`applied → ghosted` after `GHOSTED_DAYS`, then `ghosted → rejected` after
`GHOSTED_REJECTED_DAYS`. Called on `/today` render so the web view stays in
sync with the CLI.

#### `apply_stale_job_check() -> None`
Expires un-applied jobs older than `config.PIPELINE_EXPIRY_DAYS` (since
`date_found`) by delegating to `scan_stale_jobs.archive_stale_jobs(apply=True)`
— the same function the crawl runs at end-of-run, so the web view and the crawl
never diverge. Called on every `/today` render, giving the sweep an
at-least-daily cadence without a cron. Best-effort (swallows exceptions) so a
sweep failure can't block the daily-checklist page.

#### `apply_data_backup() -> None`
Takes an at-most-once-per-day local snapshot of the `data/` JSON files by
delegating to `backup_data.backup_once` (pruned to
`config.DATA_BACKUP_RETAIN_DAYS`). Called on every `/today` render alongside the
other sweeps for an at-least-daily cadence without a cron. Best-effort so a
backup failure can't block the daily-checklist page.

#### Background-crawl helpers
- `_crawl_worker() -> None` — daemon thread; runs `scripts/crawl.py` and streams its output into `crawl_state["output_tail"]` while parsing `Ingested: N` from the last matching line. Updates state to `done`/`error` on exit.
- `start_crawl() -> bool` — kicks off the worker if not already running. Returns `False` if a crawl is in flight.
- `crawl_status_payload() -> dict` — snapshot for the `/today/crawl/status` JSON endpoint: state, elapsed seconds, ingested count, last 8 tail lines, error.

#### LinkedIn-ingest helpers
- `linkedin_env_missing() -> list[str]` — names of unset required env vars; empty list = good.
- `load_staged_emails() -> list[dict]` / `save_staged_emails(rows)` — `data/email_staged.json` reader/writer.
- `remove_staged(staging_id) -> dict | None` — drop one row by ID; returns the removed dict.
- `staged_view_param(params) -> str` — extract + validate the staged-list view (`STAGED_VIEWS` = `default`/`all`/`failing`) from parsed POST params; unknown/missing → `default`. Used to echo the active view back into the post-action redirect so LinkedIn actions don't bounce you to the Passing view.
- `set_linkedin_flash(kind, text)` / `pop_linkedin_flash() -> dict | None` — one-shot flash message for LinkedIn-section responses (`kind` ∈ `"ok"`/`"warn"`/`"info"`).
- `run_linkedin_fetch() -> tuple[bool, int, str]` — subprocess `linkedin_fetch.py`; parses `FETCHED: N` from output.
- `run_linkedin_prefilter() -> tuple[bool, int, int, int, str]` — subprocess `prefilter_staged.py`; parses `PREFILTER: passed=N failed=N deleted=N` from output; returns `(ok, passed, failed, deleted, output)`.
- `discard_failing_staged() -> int` — drop every staged row with `_prefilter_pass=False`; returns count.
- `staged_alert_age(row) -> tuple[str, int, bool] | None` — when the LinkedIn alert behind a staged row arrived, as `(YYYY-MM-DD, days_ago, exact)`. Uses `alert_received_at` (exact) and falls back to `fetched_at` (`exact=False`, meaning the alert arrived on or before that day) for rows staged before the field existed.
- `staged_alert_label(row) -> str` — display string for `staged_alert_age`, e.g. `Alert received Dec 14 (2d ago)` or `Alert received on or before Nov 22 (24d ago)`; `""` when no date is known. Rendered in each staged row's header.
- `BOOKMARKLET_TOKEN_PATH` / `bookmarklet_token() -> str` — the shared secret every bookmarklet copy carries and `/linkedin/receive-jd` checks (`data/bookmarklet_token.txt`, created on first use with `secrets.token_urlsafe`). Needed because any site can open the receive page with a crafted fragment; it can't supply the secret. Persisted so a server restart doesn't invalidate installed bookmarks.
- `HANDLER_SOCKET_TIMEOUT` — seconds an accepted connection may sit idle before `Handler` drops it (3). See `Handler.timeout` below; it is what keeps a browser preconnect socket from stalling the single-threaded server.
- `LINKEDIN_BOOKMARKLET_JS` — the bookmarklet source (`__TOKEN__` filled at render, `__ORIGIN__` in the browser so it follows `--port`). It reads the job id from `/jobs/view/<id>` or `?currentJobId=<id>` and takes the JD by, in order: (1) the operator's text selection if ≥ 200 chars (works on any layout); (2) the **"About the job" heading**, found by walking text nodes and taking the smallest ancestor whose text is a real description (LinkedIn's logged-in pages use generated class names, so class selectors alone found nothing there); (3) known class selectors (`#job-details`, `.jobs-description__content`, …, then the guest selectors). Every strategy also searches same-origin iframes; it flags `closed` on "No longer accepting applications". Every step shows in an on-page status box (errors included, via a top-level `try`), and a failure lists the `h1`–`h3` headings seen so a new layout can be diagnosed from one paste. Before sending it copies the JD to the clipboard as a safety net. **Transport:** `window.open(origin + '/linkedin/receive#<payload>')`, then it closes its own LinkedIn tab (a no-op unless that tab was script-opened). Two earlier transports failed on the logged-in site: `fetch()` (blocked by LinkedIn's CSP `connect-src`) and a same-tab form POST (silently blocked there; the anonymous page sets no `form-action`, so it had tested fine). Opening a tab is governed by neither. The operator does the browsing, so this path never meets the 429s that throttle the server-side Fetch JD.
- `render_bookmarklet_install() -> str` — the draggable **📋 Send JD to next-role** link in the LinkedIn section header. Its `href` is built client-side from `data-src` (`LINKEDIN_BOOKMARKLET_JS` with the token already filled in, plus `location.origin`); clicking it on `/today` only explains how to install it.
- `receive_bookmarklet_jd(job_id, jd_text, closed) -> tuple[str, dict | None, str]` — store a bookmarklet JD on the staged row whose `linkedin_job_id` matches, then ingest it with `run_ingest` using the row's stored company/title/location/apply URL (the same path as the row's **Ingest** button). Returns `(status, row, message)` with status `ingested` (row removed) / `discarded` (an ingest gate rejected it — `ingest.py` exits 0 on a discard, so this is detected from its "not added to pipeline" output; row removed, as with the button) / `ingest_failed` (JD kept on the row for a manual retry) / `saved` (stored but not ingested: the row lacks a company, title, location or apply URL) / `saved_closed` (stored, not ingested: LinkedIn says the job is closed) / `closed` / `no_row` / `short`, and sets a LinkedIn flash — anchored to the row (`anchor_flash`) whenever the row is still listed — so `/today` shows the outcome. A JD under `MIN_JD_LENGTH` is never stored; a later send overwrites an earlier JD.
- `render_receive_jd_result(status, row, message) -> str` — the outcome HTML returned to the receive page: the message, plus a **Discard this row** form when LinkedIn says the job is closed.
- `render_receive_page() -> str` — the static `GET /linkedin/receive` page. Its script parses the fragment, `history.replaceState`s it away, POSTs to `/linkedin/receive-jd`, renders the returned `html`, posts `{type: 'jd-received'}` on the `nextrole-linkedin` `BroadcastChannel` so `/today` refreshes, and on a clean `ingested` closes itself after ~1.2 s (allowed because the bookmarklet opened it with `window.open`). Anything needing a decision (discard, failed ingest, closed posting, unstaged job, short JD, bad token) stays open.
- `staged_sort_key(row) -> str` — newest-alert-first sort key for the staged list: `alert_received_at`, else `fetched_at` (both ISO UTC, so they compare as strings); rows with neither sort last.
- `fetch_jd_for_staged(staging_id) -> tuple[bool, str]` — lazily imports `linkedin_fetch._fetch_jd_text`, attempts a single JD fetch for the staged row, persists if it succeeds, and returns a user-facing message keyed off the failure reason (`auth_wall`, `expired`, `not_found`, `rate_limited`, `short`, `http_error`, `exception`). `not_found` (404/410) says the posting is most likely closed and includes the alert's age; `rate_limited` (429) says explicitly that it does **not** mean the job is closed, and starts that row's `LINKEDIN_429_COOLDOWN_SECONDS` cooldown; during it, the call returns a refusal for that row with the time left and makes no request. Other rows fetch normally.

#### Cover-letter flash helpers
- `set_cl_flash(kind, text)` / `pop_cl_flash() -> dict | None` — same shape as the LinkedIn flash slot.

#### Inbox-scan helpers
- `set_inbox_flash(kind, text)` / `pop_inbox_flash() -> dict | None` — one-shot flash for the Status-updates inbox actions (rendered by `render_inbox_matches_block`).
- `inbox_match_suggestion(match, current_status) -> (status, reason)` — resolves a staged match's raw email signal (`email_status`/`email_reason`, with back-compat fallback to legacy `suggested_status`/`suggested_reason`) against the application's **live** status via `config.suggest_status_transition`, so the shown suggestion adapts if status changed between scan and review.
- `inbox_suggestion_action(status, reason) -> str | None` — maps a resolved suggestion (`recruiter_screen` / `interview` / `offer` / `("rejected", <reason>)`) onto the shared `STATUS_ACTION_MAP` key so applying a match reuses the exact manual status pipeline. `None` for unknown suggestions. `_INBOX_SUGGESTION_LABELS` supplies the human badge/button text.
- `application_limit_note(output) -> str` — flash suffix from the scan's `LIMIT:` / `LIMIT WARNING:` lines.
- `mail_archive_note(output) -> str` — flash suffix from the `ARCHIVED:` / `ARCHIVE WARNING:` line of a LinkedIn fetch or inbox scan; empty when nothing moved.
- `run_inbox_scan() -> tuple[bool, int, str]` — subprocess `inbox_scan.py`; parses `SCANNED: N` from output; returns `(ok, n_new_matches, output)`.

#### Research-now action + flash helpers
- `set_research_flash(kind, text)` / `pop_research_flash() -> dict | None` — slot for the result of `/today/company/research`. Popped at the top of `render_cover_letters_body` and `job_detail_page` so feedback follows the user back to either surface.
- `_flash_notice_html(flash, inline=False) -> str` — render a popped flash dict as a `.notice` div, or empty string. Generic over the three flash kinds (`ok`/`warn`/`info`). `inline=True` adds `.notice-inline`, for a message rendered inside a row above its buttons.
- `anchor_flash(flash, anchor) -> None` — tag a pending flash with the DOM id of the row its action came from (`row-<staging_id>`, `cl-<job_id>`, `match-<match_id>`). Row-action handlers call it right after their `set_*_flash`: LinkedIn Ingest / Fetch JD; apply-queue Generate CL, Comp estimate, Open, Archive, Mark Applied (`/today/apply/log`) and company research (whose form carries `job_id` for this); inbox Apply / Dismiss. Section-wide actions (Fetch alerts, Pre-filter, Discard failing, Inbox scan) don't anchor.
- `split_row_flash(flash, row_anchors) -> tuple[dict | None, dict | None]` — `(top, inline)`: a flash goes inline only when its anchor is one of the rows being rendered. With no anchor, or when the row is gone (ingested, archived, applied) or on another page of the queue, it falls back to the top of the section, so a message never vanishes. Used by `render_linkedin_body`, `render_cover_letters_body` (for both the CL and research flashes) and `render_inbox_matches_block`, which pass the inline notice to the matching row renderer's `notice` argument.
- `run_company_research(company_id) -> tuple[bool, str]` — pre-checks that the id exists in the registry (skips the subprocess on bogus input), shells out to `research_company.py --company-id`, verifies via `record_updated` that the upsert actually ran (since the script exits 0 even when it just prints an error), then strips the stub flag and writes the registry. Returns `(ok, message)` for the flash.

#### Resume-snippet parsing (private helpers)
- `_to_mm_yyyy(month, year) -> str` — `"Jan 2020"` → `"01/2020"`.
- `_split_date_range(text) -> (frm, to)` — parses one date range from a free-text segment.
- `_section_block(md, heading) -> str` — body of a top-level `## <heading>` section in `resume.md`.
- `_split_title_company(head) -> (title, company)` — splits a heading line on `—` / `–` / ` - `.
- `_coalesce_description(body_lines) -> str` — re-flow soft-wrapped bullets/paragraphs into single lines, drop `---` rules, collapse blank runs.

#### Resume-snippet public API
- `parse_experience(md: str) -> list[dict]` — return one dict per `### …` entry under `## Experience`. Fields: `title`, `company`, `location`, `from`, `to`, `description`.
- `parse_education(md: str) -> list[dict]` — return one dict per bullet under `## Education`. Fields: `degree`, `institution`, `location`, `from`, `to`.
- `parse_resume_snippets() -> dict` — convenience: `{"experience": [...], "education": [...]}` (or `"error"` if `resume.md` is missing or unreadable).

#### Template / page renderers
- `page(title, body, nav_query='', wide=False) -> str` — outer HTML skeleton with the shared `STYLE` block. Injects the top-nav search box on every page; `nav_query` pre-fills it (only `search_page` passes a value). `wide=True` adds the `.wrap.wide` modifier (1100px column instead of 760px) — used by the `/today` page so the 7-button status-update row fits on one line. Also carries a small load-time script: if a `.notice-inline` flash landed off screen, it is scrolled to the middle of the viewport (runs after load, so section scroll-restore scripts go first).
- `ingest_form(...) -> str` — the `/` ingest form (and the paste-mode variant).
- `pipeline_card() -> str` — short top-10 pipeline preview on the ingest landing page.
- `pipeline_page() -> str` — the full `/pipeline` table, with a Mark Applied button (`mark_applied_form`) on not-yet-applied rows and the popped `cl` flash at the top.
- `search_page(query) -> str` — the `/search` results view. Case-insensitive substring match on `company_name` and `title` across non-archived pipeline jobs; sort puts jobs that have an `application_tracker.json` entry first (by `date_applied` desc), then the rest by composite score. Empty query falls back to a browse list (capped at 40). Each row links to `/job/<id>`.
- `metrics_page() -> str` — the `/metrics` analytics page; calls `scripts/metrics.py:build_metrics()` and renders cards: overview, status breakdown, rejection-reason breakdown (labels from `config.REJECTION_REASONS`; `unspecified` for pre-field rejections), avg composite by cohort, component contribution averages, score-distribution histogram, funnel speed.
- `_fmt_num(v, suffix='') -> str` / `_hist_row(band, by_cohort, max_count) -> str` — helpers for the metrics page (number formatting + one stacked histogram row).
- `_sanitize_snippet(value: str) -> str` — escape HTML-unsafe chars inside snippet textareas.
- `_snippet_field(field_id, label, value, multiline=False) -> str` — one field + copy button.
- `render_experience_entry(idx, exp) -> str` / `render_education_entry(idx, edu) -> str` — collapsible snippet rows.
- `render_links_card() -> str` — LinkedIn + GitHub copy snippets at the bottom of `/resume`.
- `render_company_card(company, return_to='') -> str` — researched-company panel surfaced on `/job/<id>` for recruiter-call prep: industry, size, HQ, careers URL, sponsorship score+notes, remote_fit, glassdoor/blind sentiment, recent layoffs, ethics flags, and (via `_render_gov_company_block`) the company-level gov/defense flag + evidence. Reads `COMPONENTS["sponsorship"].native_max` + `COMPONENTS["remote"].native_max` for denominators (per the scoring SSOT). When the company record is still a stub, renders a warning banner with a "Research now" form that POSTs to `/today/company/research` and brings the user back to `return_to`.
- `_render_gov_company_block(company) -> str` / `_render_gov_job_block(job, company) -> str` — gov/defense screen surfacing. The first renders the company-level flag + evidence (empty for `none`); the second computes the per-role result via `config.gov_screen_result` and renders a card with flag, role exposure, result badge, the apply-rank effect (`flag` → −`GOV_SCREEN_FLAG_PENALTY_PCT`% penalty shown as `base → adj`; `fail` → "excluded"), and the interview questions when emitted (empty when there's nothing to surface). `_GOV_FLAG_LABEL` / `_GOV_RESULT_LABEL` are the shared badge label+color SSOT.
- `job_detail_page(job_id) -> str` — full per-job view with score breakdown, JD viewer, comp panel, the company-research card, and the gov/defense screen card (`_render_gov_job_block`), pinned high (right under the header for non-interview status, right under the comp card for interview-stage).
- `resume_page() -> str` — `/resume` view.
- `render_section_body(sid, view='default', cl_page=1) -> str` — dispatches to the per-section body renderer. A single `view` query param is shared across sections; only the open section interprets it (status_updates: `active`/`ghosted`; linkedin: `default`/`all`/`failing`). `code_drills` accepts the parameter for signature parity but ignores it — it always shows the current drill's current part. `cl_page` is passed only to `render_cover_letters_body`.
- `render_linkedin_body(view='default') -> str` — LinkedIn-ingest section body; `view` controls passing-only vs. all-rows filter. Rows are sorted newest alert first (`staged_sort_key`, stable, so jobs from one alert keep the email's order) before the `RENDER_ROW_CAP` cut, so a long list shows the newest rows. Every action form (fetch / pre-filter / bulk-discard / per-row) carries a hidden `view` field so the post-action redirect stays on the active view; the section's inline `<script>` also saves/restores `window.scrollY` via `sessionStorage` so acting on a row keeps the scroll position instead of jumping to the top. The same script makes each row's **open ↗** (`a[data-nr-open]`) open via `window.open(…, 'noopener')` so the bookmarklet's tab is script-closable, and listens on the `nextrole-linkedin` `BroadcastChannel`: when a bookmarklet save arrives it reloads (keeping scroll), unless an input or textarea has focus, in which case it shows a *JD arrived — Reload* notice instead of discarding your edits.
- `render_staged_row(row, view='default', notice='') -> str` — one staged-row card (`notice` is an inline flash rendered directly above the action buttons) (header shows the pre-filter badge plus `staged_alert_label`; during that row's post-429 cooldown its Fetch JD button is rendered disabled with a countdown); embeds the hidden `view` field so Ingest/Fetch JD/Discard preserve the active view on redirect.
- `render_crawl_body() -> str` — crawl-section body with the live status badge.
- `render_status_updates_body(view='active') -> str` / `render_app_row(app) -> str` — status-updates section + per-app row with status-change buttons. Two sub-tabs: `active` (live applications, excludes ghosted) and `ghosted` (auto-flipped, awaiting the `ghosted_timeout` auto-rejection). `render_app_row` includes the `rejected_interview_failed` button. Prepends `render_inbox_matches_block(apps)`.
- `render_inbox_matches_block(apps) -> str` / `render_inbox_match_row(m, current_status=None, notice='') -> str` — top-of-section panel for the inbox scanner: a "Scan inbox for replies" button (disabled when `linkedin_env_missing()`), plus any staged matches from `data/inbox_matches.json` whose application is still open, each with a one-click **Apply: <suggestion>** (posts to `/today/inbox/apply`) and **Dismiss** (`/today/inbox/dismiss`). The block passes each match's live application status into the row, which resolves the suggestion via `inbox_match_suggestion`. Rows show company, title, the resolved suggestion badge (recruiter screen / interview / offer / rejection reason), sender/subject, and the evidence snippet. Each row has `id="match-<match_id>"` so an Apply/Dismiss flash can render inside it, above its buttons (`notice`). Staged suggestions only — applying is always an explicit operator action.
- `render_cover_letters_body(cl_page=1) -> str` — (also lists companies hidden by an employer application limit, with return dates) the apply queue, `CL_RENDER_CAP` rows per page (`cl_page` is 1-based, clamped to the valid range) with `render_cl_pager` Prev/Next links above and below. Ranked by `apply_rank_score` (full composite minus the gov-screen `flag` penalty), filtered by `company_block_reason` and `gov_screen_block_reason` (gov/defense `fail` roles hidden). Rows still display the pure composite via `job_score`. Renders the **Applications sent today: X / `DAILY_APPLICATION_GOAL`** meter (from `applications_today_count`), which turns green + shows "✓ goal met" once the goal is reached.
- **Code drills** (`render_drills_body(view='default') -> str`) — the `code_drills` section. **`view` IS the language key** (`java`/`python`; `"default"` and anything unrecognized mean `config.DEFAULT_DRILL_LANGUAGE`), rendered as **language sub-tabs** using the same `lk-views` pattern as the status-updates tabs, each labelled with its count of **active** drills — which is the thing worth knowing before switching, since it's how an unfinished series announces itself. Reads the generated drills from `config.load_drills` and shows: a **drill parts completed today: X / `DAILY_DRILL_GOAL`** meter (counted across **all** languages — a sitting is a sitting), the **current drill on the selected track** (`config.current_drill(drills, language)`), a **series stepper**, and that drill's **current part only** (`config.current_drill_part`) rendered by `drill_comment_block` as a **ready-to-paste class-description comment in the drill's own language** (`//` for Java, `#` for Python) (a readonly `<textarea>` + a "Copy prompt comment" button, self-contained inline JS) — the comment only, no class stub — plus the actions **Finish part N — grade, answer & complete** (primary, one click) / **Open manual-code-drills** / **Grade only (keep working)** / **Generate new <Language> drill prompt**. Every one of those forms carries a hidden `language` field, since `(language, number)` is what identifies a drill. The standalone *mark complete* and *show correct answer* buttons are gone — both are folded into Finish; *Grade only* remains for iterating on feedback before committing the sitting. Review / solve / complete all post the current `part` and `language` alongside `number`. The stepper shows completed parts with a ✓ and their titles, the current part highlighted, and **later parts as "not yet revealed" — numbers only, never titles or prompts**, since naming the upcoming gotcha would hand it over early and put the series back into one sitting. `_render_clarify_block` renders the **Ask about this part** box with the prompt (not with the actions — its value is entirely in the timing) plus any answers so far. Feedback and the grade fall back to `_latest_reviewed_part` when the current part has none of its own — finishing advances the view to the *next* part, which would otherwise hide the grade just earned; the older part's block is badged **completed**. The feedback renders inline, followed by its **grade** (`_render_assessment_html` — a bar per skill plus the idioms actually reached for); its reference solution (once generated) renders in a collapsible **Correct answer** `<details>`. A collapsible **<Language> proficiency** panel (`_render_proficiency_html(language)`) closes the section with that track's profile from `config.drill_proficiency(None, language)`, and states in plain words what the next drill will target, so the targeting is never a black box — scoped per language, so a fresh Python track reads as untargeted no matter how much Java history exists. When `profile/drill_focus_<language>.md` exists, a one-line notice names it: a focus file aimed at a specific interview is invisible otherwise, and an operator who forgot it exists would read its steer as the generator misbehaving. The **Generate** button is labelled *Regenerate* only while no part is banked (matching `drills.generate_drill`'s reroll rule). `run_drill_command(*args)` shells out to `scripts/drills.py` (generate/review/solve, ~15-30s Claude call, 180s timeout); `set_drill_flash`/`pop_drill_flash` back the section's one-shot flash. Nothing here compiles, runs or lints the operator's code — it lives in the sibling `manual-code-drills` project (`config.MANUAL_CODE_DRILLS_DIR`), under `java/` and `python/`.
- `drill_comment_block(drill, part) -> str` — formats **one part** as a `//`-commented, word-wrapped class-description comment, in the three layers needed to start typing: header (`Drill N: Title — part M of K: Part title`), a **`The drill:`** block carrying the series `premise` (the standing brief, repeated every part), a **`Part M — <title>:`** block with that part's prompt, a numbered **`This sitting:`** block from its `tasks`, then the methods that part introduces (return types omitted, labelled "Methods this part adds" from part 2 on). Legacy parts have no premise or tasks and simply render prompt + interface under `This sitting:`. Comment only — no class stub — so it drops in above whatever class declaration you write, or gets appended when a later part extends an existing class. Later parts are never included. Matches the hand-written Drill1/Drill2 comment style; derived on render from the stored plain-text fields (nothing extra stored).
- `_fmt_currency(value, currency) -> str` — `"CAD 245,000"` formatting.
- `render_comp_panel(comp_record, job_id) -> str` — comp-estimate accordion inside a cover-letter row.
- `render_cl_row(job, co_by_id=None, comp_record=None, apps=None, return_to='', notice='') -> str` — one cover-letter row in the apply queue. `notice` holds any inline CL/research flash for this row, rendered directly above the action buttons. The Mark Applied button and "⚠ already applied" badge come from `mark_applied_form`. A non-empty `return_to` (set for pages after the first) is stamped onto every form in the row via `with_return_to`, as `<return_to>#cl-<job_id>`, so actions land back on the same page and row.
- `mark_applied_form(job, apps, return_to='', form_style='display:inline') -> tuple[str, str]` — `(dupe_badge_html, form_html)` for one job's Mark Applied button, shared by `render_cl_row` and `pipeline_page` so the two can't drift. When `apps` is supplied, runs `config.find_duplicate_application`; on a hit it returns an "⚠ already applied" badge and gates the button behind a confirm dialog that posts `force=1`.
- `with_return_to(html, return_to) -> str` — insert a hidden `return_to` field into every `POST` form in `html`.
- `_strip_row_fragment(params)` — rewrite `return_to`'s `#cl-<id>` fragment to `#cover_letters` for actions that remove the row (archive, mark applied).
- `render_cl_pager(cl_page, n_pages, start, n_visible, n_total) -> str` — the queue's "Page N of M · rows a–b of T" bar with Prev/Next links; empty when everything fits on one page. Order is the same on every page: the country-quota block bubbles to the head of page 1 and later pages continue in rank order. Also renders a `gov/defense: flag` badge showing the apply-rank penalty (`rank N/130`) when the gov-screen result is `flag`; `fail` roles are excluded upstream so they don't reach this renderer. The row still displays the pure composite via `job_score`, but the apply queue is ordered by `apply_rank_score`.
- **Algorithm drill** (`render_algorithm_body() -> str`) — the `algorithm_drills` section: a completed-today meter, today's pattern from `study_drills.current_item("algorithm")` shown as a question (problem + cues), the cached **in-depth explanation** in a collapsed *How it works & how to solve it* `<details>` (or a *Generate in-depth explanation* button when none is cached; a *Regenerate* warning when `explanation_is_stale`), a **Your solution** editor (a language `<select>` over `config.DRILL_LANGUAGES` and one monospace `<textarea>` per language, prefilled with the saved attempt or the reference's signature stub, Tab inserts four spaces) with *Save & mark complete* / *Save code*, the reference solutions + complexity + gotchas behind a collapsed reveal, *Skip*, and an Undo for today's latest completion.
- **Interview drill** (`render_interview_body() -> str`) — the `interview_drills` section: meter, today's question with its full entry (what it tests, story, model answer, follow-ups) rendered from the bank, with `[CONFIRM: …]` / `[FROM JD: …]` / `STATUS: NEEDS STORY` markers highlighted; *Mark reviewed*, *Skip*, Undo.
- Study-drill helpers: `STUDY_SECTION_KINDS` (section id → kind), `set_study_flash` / `pop_study_flash` (per-kind one-shot flash), `study_md_html(md)` (minimal markdown → HTML: headings, paragraphs with wrapped lines joined, lists, fenced code; a line opening with `**` starts a new paragraph), `_study_inline` (escape + `code` / **bold** / marker highlighting), `_study_meter`, `_study_action_form`, `_study_undo_html`, `_missing_bank_html`, `_ALGO_EDITOR_JS`, `esc_html`.
- `daily_checklist_page(open_section=None, view='default', cl_page=1) -> str` — the `/today` page assembly; `view` is the shared sub-tab param threaded to `render_section_body`, and `cl_page` (the `page` query param; non-integers fall back to 1) is the apply-queue page. Named `cl_page`, not `page`, because `page()` is the HTML-shell helper this function returns through. Each section's `<details>` carries `id="<sid>"` so links can target it (`#cover_letters`). Uses `section_done(sid, state, applications_today_count())` for each section's badge, the done-count/progress bar, and the first-undone auto-open, so the cover-letters checkmark reflects the daily goal.
- `_aq_chip_html(slug, label) -> str` — one resume-entry chip on the answer-questions card.
- `_aq_card_html(job_id, question) -> str` — full question card HTML, used both for initial page render and as the `card_html` payload returned by every `/answer-questions/*` mutating endpoint so the client can swap a single card's `outerHTML` without a full reload.
- `render_answer_questions_page(job_id) -> str` — the `/answer-questions` full-page view: header (back link + job header + composite score), motivation section, behavioral section, global resume-entry-notes panel, and the page-local JS (`_AQ_PAGE_JS`). Lazy-imports `answer_questions` so the module's API-key check doesn't fire on server startup.
- `_AQ_PAGE_JS` — module-level string holding the page-local `<script>` block. Event-delegated (matches `closest('.aq-card')`) so dynamically-replaced cards stay bound without rebinding. Every mutating endpoint returns `{ok, card_html, error}`; on success the client replaces the matching card's `outerHTML` with `card_html` (delete returns `null` and removes the card instead). Tracks dirty edit state by stamping `textarea.dataset.savedValue` on first keystroke (baseline = `defaultValue`) so the **Save edit** button can disable itself when the textarea matches what was last persisted. **Finalize chains `save-edit` first when dirty** so the locked snapshot reflects what the operator sees, not the previously persisted draft. Helpers: `currentCard(qid)` re-queries the DOM after each `replaceCard` (the prior `card` reference is detached and stale); `isDirtyEdit(card)` is the single source of truth for "are there unsaved edits".

#### `Handler(BaseHTTPRequestHandler)`
Single HTTP handler class — one method per HTTP verb plus small helpers.

- `timeout = HANDLER_SOCKET_TIMEOUT` (3 s) — per-socket idle timeout. The server is a single-threaded `HTTPServer`, and browsers open speculative preconnect sockets that never send a request; without a timeout the server blocks in `readline()` on one and every real request queues behind it (seen as the bookmarklet's receive tab hanging until clicked again). Socket I/O only — a long ingest subprocess isn't affected.

- `log_message(self, fmt, *args)` — overridden to suppress the default access-log spam.
- `send_html(self, html, status=200)` — set headers + write the body.
- `send_json(self, payload, status=200)` — same for JSON.
- `do_GET(self)` — dispatch on `urlparse(self.path).path`. Routes listed above.
- `redirect_today(self, open_section=None, fragment=None, view=None)` — 303 to `/today?open=…&view=…#…` (the `view` param is omitted when `default`/`None`).
- `redirect_or_today(self, params, open_section=None, fragment=None)` — same-origin `return_to` redirect or fall back to `redirect_today`.
- `do_POST(self)` — dispatch on path; each route consumes the body, runs the action, sets a flash, and redirects. The `/answer-questions/*` prefix is dispatched first and uses the JSON shell below instead of the redirect pattern.
- `_read_json_body(self) -> dict` — parse a JSON-encoded request body. Returns `{}` on missing / invalid JSON (the dispatcher then returns `{"ok": false, "error": "..."}`).
- `_aq_handle(self, fn) -> None` — shared shell for `/answer-questions/*` JSON handlers. Lazy-imports `answer_questions`, reads the body, calls `fn(aq, body)` which returns `(ok, card_html, error)`, and writes the JSON response. Any exception is caught and serialized as `{"ok": false, "error": str(e)}`.

#### `main() -> None`
Argparse: `--port PORT` (default 5000), `--no-browser`. Starts an
`HTTPServer` on a daemon thread, optionally opens `http://localhost:<port>/today`,
and blocks on `Ctrl+C`.

---

## `scripts/dashboard.py`

**Role.** Read-only terminal pipeline summary. No Claude, no API calls — just
loads the three JSON files, applies the SSOT composite score, and prints a
colored ranked table plus a per-component breakdown of the top 3.

Reads denominators directly from `COMPONENTS[k].native_max` and `COMPOSITE_MAX`
— no hardcoded `/25`, `/130`, etc.

### Module-level constants

| Name | Purpose |
|---|---|
| `RESET`, `GREEN`, `YELLOW`, `RED`, `GRAY`, `BOLD`, `BLUE` | ANSI color escapes. |
| `STALE_COLOR` | `{staleness_label: color}` — used to colorize the Stale column. |
| `STATUS_COLOR` | `{pipeline_status: color}` — used to colorize the Status column. |

### Functions

#### `color(text, c) -> str`
Wraps `text` in the given ANSI color + `RESET`.

#### `hyperlink(url: str) -> str`
Emits an OSC 8 clickable hyperlink (Windows Terminal, iTerm2, Hyper, etc.).
Returns `url` (or `"N/A"`) unchanged if no URL is provided.

#### `score_bar(value, max_val=COMPOSITE_MAX, width=12) -> str`
Renders a `█░` progress bar of `width` chars and the numeric value,
color-coded by tier: green ≥70, blue ≥50, yellow ≥30, red below.

#### `main() -> None`
Argparse: `--top N` (default 10), `--all` (include archived),
`--stubs` (annotate stub companies). Pipeline:

1. Load jobs + companies + applications.
2. Score every job via `composite_score`; sort desc.
3. Print a header (counts: active, applied, ghosted, companies, stubs).
4. Print the top-N table.
5. Print a per-component breakdown of the top 3 (reads denominators from
   `COMPONENTS`).
6. Print the applications summary (most-recent first).

---

## `scripts/update_status.py`

**Role.** Application tracker. Logs new applications, transitions status,
lists current applications, and reverts a mis-clicked one. No Claude. Mutates
`data/application_tracker.json` and (when logging a new application)
flips the corresponding job in `job_pipeline.json` to `applied`.

This is the surface that frees a company's throttle slot — once status
moves to a terminal state (or `response_date` gets set), the
`company_block_reason` check in `serve.py:render_cover_letters_body`
stops suppressing the company.

### Functions

#### `append_log(entry: dict) -> None`
Same shape as `ingest.append_log`. Appends a UUID + timestamped entry to
`data/process_log.json`.

#### `derive_country` (imported from `config`)
`update_status` no longer defines its own — it imports the canonical
`config.derive_country` (`"CA"` / `"IE"` / `"US"` / `"OTHER"`) and uses it to
fill in `country` on a new application record.

Time-based aging lives in `config.auto_age_application` (the SSOT shared with
`serve.py:apply_ghosted_check`), not here — `update_status` calls it from
`cmd_list`.

#### `cmd_log(args) -> None`
Implements `update_status.py log --job-id UUID [--method M] [--plain-text] [--notes T] [--force]`.

- Loads the job from `job_pipeline.json`. Exits 1 if not found.
- Refuses to double-log the **same job** (warns and returns).
- Refuses to log a **same company + same title** duplicate
  (`config.find_duplicate_application`, full-title match) unless `--force` — exits 2 with a
  warning otherwise.
- Builds an application record (including `rejection_reason=None`) with
  `composite_score_at_apply` filled from the SSOT `composite_score`.
- Flips the job's `pipeline_status` to `applied`.
- Logs an `application_logged` event.

#### `cmd_revert(args) -> None`
Implements `update_status.py revert --app-id UUID` — an **undo**, not a status
transition.

- **Deletes** the application record.
- Returns the job to `active`, but only if it's still parked at `applied` — a
  since-archived or re-applied row is left alone.
- Logs an `application_reverted` event. The deletion is safe precisely because
  of this: the tracker is reconstructable from `process_log.json`.

Exists because `withdrawn` was being used as a stand-in for undo, which
corrupted three things at once: the application counted toward metrics,
`find_duplicate_application` badged the role as already-applied, and the job row
stayed at `pipeline_status="applied"` forever — so a role that was never applied
to disappeared from every surface. Surfaced in the UI as the **"Not applied
(undo)"** button on each row of the Status-updates section, routed through
`POST /today/status` with `action=revert` (handled before `STATUS_ACTION_MAP`,
which deliberately does not contain it).

#### `cmd_status(args) -> None`
Implements `update_status.py status --app-id UUID --status NAME [--rejection-reason R] [--notes T]`.

- Updates `status` + `status_updated`.
- Sets `response_date` to today on the **first** transition out of
  `applied`/`ghosted` — this is what frees the throttle slot.
- When `--rejection-reason` is given (key from `config.REJECTION_REASONS`),
  stores it on `rejection_reason` and appends the human label to `notes`.
- Appends free-text notes if provided.
- Logs an `application_status_change` event.

#### `cmd_list(args) -> None`
Implements `update_status.py list`. Runs `config.auto_age_application`
against every app; if any changed, persists. Prints a single sorted table
of all applications.

#### `main() -> None`
Argparse with three subcommands (`log`, `status`, `list`). Status choices
are constrained: `applied`, `recruiter_screen`, `interview`, `offer`,
`rejected`, `ghosted`, `withdrawn`. `--rejection-reason` choices come from
`config.REJECTION_REASONS`.

---

## `scripts/metrics.py`

**Role.** Read-only analytics module. Loads pipeline + companies +
applications, builds cohorts (`in_flight` / `dead` / `positive` /
`other`), and aggregates per-component contribution averages, composite
score distribution, and funnel-speed stats. The single public entry
point `build_metrics()` returns a dict consumed by
`serve.py:metrics_page()` for the `/metrics` route.

No Claude calls, no mutations. All denominators (`COMPOSITE_MAX`,
per-component weights) read from the scoring SSOT in `config.py` — no
hardcoded numbers.

### Module-level constants

| Name | Purpose |
|---|---|
| `DEAD_STATUSES` | Presentation-only cohort definition: `{"rejected", "ghosted"}`. Scoped to this module — does not gate the pipeline anywhere. |
| `POSITIVE_STATUSES` | Presentation-only cohort definition: `{"offer"}`. Same scope. |

`IN_FLIGHT_STATUSES` is **not** redefined here — imported from
`config.py` per the company-filter SSOT.

### Functions

#### `_load_data() -> tuple[dict, dict, list]`
Returns `(jobs_by_id, companies_by_id, apps)`. Indexes pipeline and
registry by their respective primary keys for cheap lookup.

#### `_component_scores(job: dict, company: dict | None) -> dict[str, float | None]`
Returns the per-component **weighted contribution** for one job (same
math as `composite_score` — `raw * COMPONENTS[k].multiplier`). For
components whose underlying raw value is missing, the entry is `None`
rather than 0 so averages don't get pulled toward zero artificially.
Mirrors `composite_score`'s US substitution (uses `US_SPONSORSHIP_SCORE` for
the sponsorship component on US roles when US is enabled) so the bars keep
summing to the composite.

#### `_build_cohorts(jobs_by_id, companies_by_id, apps) -> dict[str, list[dict]]`
Walks every application, enriches it with `_composite`, `_components`,
`_days_to_response`, and bins into one of four cohorts. Composite
prefers the snapshotted `composite_score_at_apply` from the application
record; falls back to recomputing via `composite_score(job, company)`
when missing.

#### `_avg_components(records) -> dict[str, float | None]`
Average weighted contribution per component across a list of enriched
apps. Returns `None` for any component where no record has a value.

#### `_avg_composite(records) -> float | None`
Average composite across a cohort, or `None` if empty.

#### `_score_distribution(records, bucket_size=10) -> dict[str, int]`
Histogram: bands of `bucket_size` points from 0 to `COMPOSITE_MAX`,
with every band initialized to 0 so the chart always has a full x-axis.

#### `_funnel_speed(records) -> dict`
Days-to-response stats for records where `response_date` is set.
Returns `{count, min, max, median, mean}` or `{}` if no data.

#### `_status_counts(apps) -> dict[str, int]`
Flat `{status: count}` mapping for the status-breakdown table.

#### `_rejection_reasons(apps) -> dict[str, int]`
`{rejection_reason: count}` over `rejected` apps only. Rejections with no
`rejection_reason` (logged before the field) fall into `unspecified`.
Feeds the `/metrics` rejection-reason breakdown card.

#### `build_metrics() -> dict`
**Public entry point.** Returns a single dict with these keys:

| Key | Type | Meaning |
|---|---|---|
| `total_apps` | int | Total application records. |
| `status_counts` | `{status: count}` | All statuses, including `withdrawn`/`other`. |
| `rejection_reasons` | `{reason: count}` | Rejected apps by `rejection_reason` (`unspecified` for pre-field rows). |
| `cohort_sizes` | `{in_flight, dead, positive, other}` | Per-cohort counts. |
| `avg_composite` | `{in_flight, dead, positive}` | Mean composite per cohort, or `None`. |
| `avg_components` | `{cohort: {component: float\|None}}` | Mean weighted contribution per component per cohort. |
| `component_max` | `{component: int}` | Each component's `weight` from `COMPONENTS`. Display denominator. |
| `composite_max` | int | Mirrors `COMPOSITE_MAX`. |
| `score_distribution` | `{band: {in_flight, dead, positive, total}}` | Histogram data. |
| `funnel_speed` | `{cohort: {count, min, max, median, mean} \| {}}` | Days-to-response stats per cohort. |
| `score_band_size` | int | Histogram bucket width (10). |
| `components_ordered` | `list[str]` | Component display order — keys from `COMPONENTS` in insertion order. |

---

## `scripts/linkedin_fetch.py`

**Role.** Pulls LinkedIn job-alert emails out of the user's inbox via IMAP,
parses each one's HTML, and writes the extracted jobs to
`data/email_staged.json` for the `/today` UI to render. Authentication is
via env vars (`NEXTROLE_IMAP_HOST` / `NEXTROLE_IMAP_USER` /
`NEXTROLE_IMAP_APP_PASSWORD`) so OAuth flows aren't required — for Gmail,
the user generates a 16-char app password and points
`NEXTROLE_IMAP_HOST=imap.gmail.com` at it.

**Read-flag independence.** The fetch searches `SINCE` (the last
`FETCH_WINDOW_DAYS` days) + `FROM`, with **no `UNSEEN` term**; it selects the
mailbox read-only while harvesting, fetches only with `BODY.PEEK`, and issues no `STORE` — so
the server `\Seen` flag is neither consulted nor changed, the same model as
`inbox_scan.py`. It used to search `UNSEEN` only, which meant that opening an
alert in your mail client before the fetch ran hid it from the pipeline
silently: the jobs were never staged, never logged, and never reached the
discard ledger, so nothing showed what had been missed.

Two dedup safeguards: `staged_ids` / `staged_urls` (per-run, in-memory,
seeded from the current staged list) and `data/email_state.json`
`seen_message_ids` (cross-run, by RFC 822 Message-ID). Headers are peeked in
batches of `HEADER_BATCH_SIZE` to read each message's Message-ID, so only
unharvested alerts download a body. A message is recorded once it **parses
into at least one job**, even if every job was already staged (otherwise it is
re-downloaded on every fetch while it stays in the window); a message that
parses to nothing stays unrecorded, so a parser fix picks it up next time. The
`--reset` flag clears the local state so every alert in the window is
re-staged.

**Archiving.** After state is saved, harvested alerts move out of INBOX via
`mail_archive.archive_alerts`. The fetch searches the archive folder as well as
INBOX, so `--reset` can still re-stage archived alerts. Prints `ARCHIVED: N`, or
`ARCHIVE WARNING: <message>` on a failed move, which never fails the fetch.

JD bodies are **not** fetched automatically — LinkedIn soft-banned the
user when prior runs did bulk JD fetches. The `/today` UI offers a
per-row "Fetch JD" button that calls `_fetch_jd_text` at human cadence
instead.

### Module-level constants

| Name | Purpose |
|---|---|
| `ROOT`, `DATA_DIR`, `EMAIL_CFG`, `EMAIL_STATE`, `STAGED_PATH`, `JD_FETCH_LOG` | Path constants. |
| `DEFAULT_SENDERS` | `["jobalerts-noreply@linkedin.com"]` — written to `email_config.json` if it doesn't exist. |
| `MIN_JD_LENGTH` | 200 — mirrors `serve.py` so a JD fetch that yields less is treated as failure. |
| `JD_FETCH_HEADERS` | Chrome user-agent for outbound JD fetches. |
| `FETCH_WINDOW_DAYS` | `14` — look-back window for the alert search (`--window-days` overrides it). Because read state is ignored, this window plus `seen_message_ids` is what bounds a fetch. |
| `HEADER_BATCH_SIZE` | `100` — messages per batched header `FETCH`. **Shared with `inbox_scan.py`**, which imports it, along with `_fetch_header_batch` and `_since_date`. See that module's round-trip budget for why batching matters. |
| `_FETCH_SEQ_RE` | Matches the leading sequence number of an untagged `FETCH` response line, to pair each returned literal with its message. |
| `IMAP_TIMEOUT_SECONDS` | `60` — **canonical socket timeout for every IMAP connection in the project.** Defined here next to `get_creds` and imported by `inbox_scan.py` alongside it, so the two mailbox tools can't diverge. Bounds a **single** blocking socket operation, not a whole run, so it stays well under `serve.py`'s per-action subprocess caps. Without it a stalled connect or a mid-run server hang blocks forever and only the subprocess kill ends the run — reporting a bare "timed out" that can't distinguish a slow mailbox from a dead network. |

### Functions

#### Config / state I/O
- `load_allowlist() -> list[str]` — reads `data/email_config.json`'s `senders` list, falls back to `DEFAULT_SENDERS`. Auto-creates the file on first call.
- `load_seen_ids() -> set[str]` — reads `data/email_state.json` `seen_message_ids`.
- `add_seen_ids(new_ids: set[str]) -> None` — union with existing IDs and write back.
- `load_staged() -> list[dict]` / `save_staged(rows: list[dict]) -> None` — `data/email_staged.json` reader/writer.

#### HTML parsing
- `_decode_subject(raw: str | None) -> str` — handles RFC 2047 encoded headers.
- `_alert_received_at(raw_date: str | None) -> str | None` — parses an alert email's `Date` header into an ISO UTC timestamp for the staged row's `alert_received_at`; `None` when missing or unparseable.
- `_backfill_alert_dates(rows, dates_by_mid) -> int` — fills `alert_received_at` on staged rows that lack it, keyed by `source_message_id`, from the Message-ID → Date map `fetch_via_imap` builds during its header peek. Only alerts still inside the fetch window resolve. Returns the count filled.
- `_extract_html(msg: email.message.Message) -> str` — walks multipart, returns the first `text/html` body decoded with its declared charset.
- `_normalize_linkedin_url(url: str) -> str` — strips `/comm/` from `/comm/jobs/view/` (auth-walls) and drops the entire query string (which often carries `otpToken=…` triggering an email-login redirect). Applied at parse time so both auto-fetch and the user's "open ↗" link land on the no-auth variant.
- `parse_linkedin_alert(html: str) -> list[dict]` — finds every anchor matching `/jobs/view/<id>`, groups by ID, picks the anchor whose parent `<td>` has the richest text, and emits `{linkedin_job_id, title, company, location, apply_url}`. Splits the second line on U+00B7 (middle dot) to separate company from location.

#### JD auto-fetch
- `_log_jd_fetch(record: dict) -> None` — appends one JSON line to `data/jd_fetch_log.jsonl`. Best-effort; never raises.
- `_fetch_jd_text(url: str) -> tuple[str, bool, str]` — best-effort GET + extract. Returns `(text, ok, reason)` with `reason ∈ {ok, auth_wall, expired, not_found, rate_limited, http_error, exception, short}`. A non-200 splits three ways: 404/410 → `not_found` (posting removed), 429 → `rate_limited` (LinkedIn throttling; says nothing about the job), anything else → `http_error`. A `rate_limited` log record also stores LinkedIn's `Retry-After` header as `retry_after`. LinkedIn-specific behavior: only `div.description__text--rich` / `section.show-more-less-html` are trusted as JD containers (generic `main`/`article` selectors return sign-in chrome on LinkedIn); the function detects login-wall redirects (`/uas/login`, `/ssr-login/`) and expired-posting redirects (where `/jobs/view/` disappears from the resolved URL). Called one URL at a time at human cadence — bulk parallel fetch trips LinkedIn's bot detection.

#### IMAP fetch
- `get_creds() -> tuple[str, str, str]` — read all three env vars or exit 2 with a helpful message.
- `_fetch_header_batch(M, seq_nums) -> dict[bytes, bytes]` — one `BODY.PEEK[HEADER.FIELDS (FROM SUBJECT MESSAGE-ID DATE)]` `FETCH` for up to `HEADER_BATCH_SIZE` messages; returns `{sequence_number: raw_header_bytes}`. Messages the server omits are absent and get skipped by the caller. Also used by `inbox_scan.py`.
- `_since_date(window_days) -> str` — IMAP `SINCE` token (DD-Mon-YYYY), UTC. Also used by `inbox_scan.py`.
- `fetch_via_imap(dry_run: bool = False, window_days: int | None = None) -> int` — main flow: a `SINCE` + `FROM` search per allowlisted sender in INBOX and `LINKEDIN_ARCHIVE_FOLDER` (`window_days` defaults to `FETCH_WINDOW_DAYS`), batched header peek to skip Message-IDs already in `seen_message_ids`, then `BODY.PEEK[]` + parse for the rest. Each new staged row gets `alert_received_at` from its email's `Date`; the header peek also collects Message-ID → Date for every alert in the window and calls `_backfill_alert_dates` so older staged rows pick up their date (saved even when no new jobs were found). Never touches `\Seen`. Returns the number of new staged jobs. `dry_run` writes neither the staged list nor the state file. Connects with `timeout=IMAP_TIMEOUT_SECONDS`; an unreachable or stalled server is **fatal** here (prints `ERROR: could not connect to <host>`, exits 2) because there's nothing partial worth reporting.
- `reset_seen_state() -> tuple[int, int]` — clear local dedup state and the staged-jobs list so the next fetch re-stages every alert in the window. Returns `(n_local_cleared, n_staged_cleared)`. Local-only: it used to remove `\Seen` on the server too, which stopped being necessary once the fetch stopped depending on that flag.
- `rehydrate_staged() -> tuple[int, int]` — re-run `_normalize_linkedin_url` over existing staged rows after a parser upgrade. Returns `(n_normalized, n_total)`.
- `fetch_from_sample(path: Path, dry_run: bool = False) -> int` — parse a local `.eml` file as if it had been fetched. For testing without an IMAP server.

#### `main() -> None`
Argparse: `--dry-run`, `--window-days N` (default `FETCH_WINDOW_DAYS`),
`--sample EML_PATH`, `--reset`, `--rehydrate`.
Prints machine-readable last lines for `serve.py` to parse:
`FETCHED: N`, `RESET: local=N staged=N`, `REHYDRATE:
normalized=N total=N`, or `ERROR: <message>`.

The IMAP fetch runs through a local `_imap_guard` helper that catches a socket stall or dropped connection
*mid-run* (`TimeoutError` / `OSError` / `imaplib.IMAP4.abort`) and reports it on
the `ERROR:` line rather than dying with a traceback `serve.py` can't parse.

---

## `scripts/inbox_scan.py`

**Role.** Scans the mailbox for rejections, interview/screen invitations, and
offers and stages them for one-click review in the `/today` "Status updates"
section. Connects via IMAP (same `NEXTROLE_IMAP_*` env vars as `linkedin_fetch.py`,
reusing its `get_creds`), looks at INBOX messages received within the last
`config.INBOX_SCAN_WINDOW_DAYS` days, matches each to an **open** application in
`application_tracker.json` that already existed when the message was sent (by
company name in the sender/subject or the sender's domain label), and classifies it via `config.classify_inbox_email`.
The match stores the **raw email signal** (`email_status`/`email_reason`); the
concrete status to apply is resolved later against the live application status
by `serve.py` (`config.suggest_status_transition`), never frozen at scan time.
Matches are written to `data/inbox_matches.json`; nothing mutates application
status here (the operator applies each match from the UI).

**Read-flag safety.** Like `linkedin_fetch.py`, this scanner **never marks
messages `\Seen`** — every fetch uses `BODY.PEEK` and it issues no `STORE`. It
keeps its own processed-Message-ID list in `data/inbox_scan_state.json` (every
message whose body it examined — see the round-trip budget below), so the scan
is independent of the server-side read flag: reading mail in your own client
neither hides matches from the scanner nor is changed by it.

**Archiving.** After matches are saved, identified replies move out of INBOX via
`mail_archive.archive_responses`. Rejections go at once; other signals wait until
their match is handled (`archivable_ids`). Prints `ARCHIVED: N`, or `ARCHIVE
WARNING: <message>` on a failed move, which leaves the ids pending for the next
scan and never fails this one.

**IMAP round-trip budget.** The scan is network-bound, and `serve.py` gives the
subprocess 300s. Two properties keep it inside that:

1. **Headers are fetched in batches of `HEADER_BATCH_SIZE`**, not one message at
   a time. Every message in the window needs a header fetch (the Message-ID
   dedup key isn't knowable before it), and on Gmail a round trip is ~0.4s — so
   per-message fetching cost ~170s for a routine 400-message window and, with
   the body fetches on top, overran the 300s timeout. Batched, the header phase
   is ~4s.
2. **A message is recorded as processed once its body has been examined**,
   whatever the classification. Company names appear in job-alert subjects, so
   ~40% of a window clears the header-level company match and gets a full body
   download (~0.35s each, transfer-bound — batching does not help). Recording
   only *matches* would re-download all of them on every scan; recording every
   examined message makes a re-scan ~3s. Message content is immutable, so a
   no-signal message cannot become a match later; `--reset` re-examines
   everything if the classifier changes.

### Module-level constants

| Name | Purpose |
|---|---|
| `INBOX_MATCHES`, `INBOX_STATE` | `data/inbox_matches.json` (staged matches) and `data/inbox_scan_state.json` (own dedup state). |
| `HEADER_BATCH_SIZE` | `100` — messages per batched header `FETCH`. **Imported from `linkedin_fetch.py`** (shared, not defined here). See the round-trip budget above. |
| `IMAP_TIMEOUT_SECONDS` | **Imported from `linkedin_fetch.py`** (not defined here), alongside `get_creds`, so both mailbox tools share one timeout — see that module's table for the rationale. `60`s bounds a single blocking socket operation, well under `serve.py`'s 300s scan cap. |
| `TERMINAL_STATUSES` | `frozenset({"rejected", "offer", "withdrawn"})` — applications a reply can no longer change; excluded from matching. Every other status (incl. `ghosted`) is "open". |
| `_GENERIC_CO_TOKENS` | Company-name tokens too generic to match on (`inc`, `llc`, `technologies`, …); dropped from the match phrase. |

### Functions

- `load_matches()` / `save_matches(rows)` — read/write `inbox_matches.json`.
- `load_processed_ids() -> set[str]` / `add_processed_ids(new_ids)` — the own-dedup Message-ID state.
- `load_pending_archive_ids() -> set[str]` / `save_pending_archive_ids(ids)` — identified replies awaiting their move. `_load_state_ids(field)` / `_save_state(processed, pending_archive)` are the shared reader/writer, so updating one list never drops the other.
- `archivable_ids(pending, matches, open_apps) -> set[str]` — which pending replies may leave the inbox: all except non-rejections still staged against an open application, so a recruiter's question can't vanish before it's answered.
- `apply_application_limit(app, subject, body, received, key, dry_run=False) -> bool | None` — sets the company timer for an application-limit email and logs `company_hold_set`. `None` = not one; `True` = timer set, so archive it; `False` = no readable period, so nothing is set and the email stays in INBOX. Runs before `classify_inbox_email`; never staged for review. Prints `LIMIT:` / `LIMIT WARNING:` lines. When the subject alone shows it's a limit email, `scan_via_imap` matches it against closed applications too.
- `_window_batches(M, since, n_open)` — generator of message-number batches from INBOX, then `RESPONSE_ARCHIVE_FOLDER`. Consume each batch before requesting the next; the numbers are valid only while their folder is selected.
- `load_open_applications() -> list[dict]` — applications whose status ∉ `TERMINAL_STATUSES`.
- `_decode_header(raw) -> str` — RFC 2047 header decode.
- `_extract_text(msg) -> str` — message body as plain text (prefer `text/plain`, else strip HTML).
- `_received_date(msg) -> str` — `Date:` header → `YYYY-MM-DD`.
- `_company_core_tokens(name)` / `_company_slug(name)` / `_sender_domain_label(from_header)` — normalization helpers for matching.
- `_token_runs(tokens) -> set[str]` — every contiguous run of a company's core tokens, concatenated ("Sun Life Financial" → `sun`, `sunlife`, `sunlifefinancial`, `life`, …). This is what a sender's domain label is allowed to equal in route 1. A plain substring test matched `@mail3.guide.co` to **Guidepoint** ("guide" is a substring of "guidepoint") and so attributed a MongoDB recruiter screen to the wrong employer; runs require the label to end on a word boundary while keeping `sunlife.com` → Sun Life Financial and `disney.com` → The Walt Disney Company.
- `company_matches(company_name, from_header, subject) -> bool` — **the message must come FROM the employer**, via one of three sender-anchored routes: (1) the sender's own domain is the company — the label must equal a whole `_token_runs` run of the name, or contain the whole name (`recruiting.yahooinc.com` → Yahoo); (2) an ATS or interview-scheduling relay (`is_ats_sender`) names the company in From/Subject — Greenhouse and Guide both identify the employer only in the text; (3) the company appears in the From **display name**, covering a recruiter at a personal or agency address. A name in the SUBJECT alone is deliberately not a route: it matched a Quora Digest headed *"Are Google interviews harder than … Amazon and Microsoft?"* to a Microsoft application. `_from_display_name` splits the header.
- `applied_by(app, received) -> bool` — True unless the application's `date_applied` is **after** the message's `received` date (same-day passes; an unknown date on either side never excludes). Applied both at the header-level candidate filter in `scan_via_imap` and inside `match_application`. Exists because a message whose sender matches no *open* application is never marked processed, so an old rejection for a long-closed role sat in the window until a new application at the same company opened — then, as the sole candidate, it was staged against that brand-new application and applied (an old Reddit rejection marked a same-day Reddit application `rejected`).
- `_title_tokens(title)` / `match_application(open_apps, from_header, subject, body, received="") -> dict | None` — pick the open application the message relates to; when several open apps share the matched company, prefer the one whose title tokens appear in the subject/body, breaking a tie on the most recent `date_applied`. The tie-break is what handles a follow-up in a thread: only the first message names the role, so a later "Re:" has zero title overlap across three open MongoDB applications and file order otherwise picked one at random. Gated first by `config.looks_like_recruiting_mail`: a plausible sender is not enough on its own, because Microsoft Rewards mails from `microsoftrewards.com` — whose domain label contains "microsoft" — and a prize-draw promo cleared the sender test.
- `_message_key(mid, from_header, subject, received) -> str` — stable dedup key (Message-ID, else a content digest).
- `build_match(...) -> dict` — assemble one staged-match record (see DATA.md `inbox_matches.json`).
- `_since_date` / `_fetch_header_batch` — **imported from `linkedin_fetch.py`**; see that section.
- `scan_via_imap(window_days, dry_run=False, recheck=False) -> int` — main flow: `SINCE` search, batched header-peek + cheap company match, then per-message body-peek + classify, stage new matches. Every message whose body is examined joins the processed-ID set (not just matches), and that set is saved whenever `dry_run` is false — even with zero matches. Returns count staged. `recheck=True` ignores the processed-ID list for that run (in memory — nothing is deleted), so every message in the window is classified again under the current rules; already-staged matches are still skipped, so nothing duplicates. **That is the obligation that comes with editing the classification or matching rules**: a message the old rules swallowed is recorded as processed and is never looked at again, so a fix would otherwise only apply to mail that hasn't arrived yet — the same retroactive-sweep duty as `scan_no_sponsorship.py` after a policy change.
- `scan_from_sample(path, dry_run=False) -> int` — classify a local `.eml` against open applications. For testing without IMAP.
- `reset_state() -> tuple[int, int]` — clear staged matches + processed-id state.

#### `main() -> None`
Argparse: `--dry-run`, `--window-days N` (default `INBOX_SCAN_WINDOW_DAYS`),
`--sample EML_PATH`, `--recheck`, `--reset`. Prints a machine-readable last line for
`serve.py` to parse: `SCANNED: N`, `RESET: matches=N processed=N`, or
`ERROR: <message>`.

Wraps `scan_via_imap` in a `(TimeoutError, OSError, imaplib.IMAP4.abort)`
handler so a socket stall partway through the scan (or the server dropping the
connection) exits `2` with an `ERROR:` line rather than a traceback. That run's
progress is dropped — matches and processed ids are written only once the scan
completes — so the next scan redoes it.

---

## `scripts/mail_archive.py`

**Role.** Library (no CLI) that moves mail next-role has finished with out of
INBOX. Called at the end of `linkedin_fetch.fetch_via_imap` and
`inbox_scan.scan_via_imap`, always after their own state is saved. Uses only the
server's atomic `MOVE`, never COPY + delete, which on Gmail can trash mail
depending on account settings. Read state is unchanged. Works by UID, since
sequence numbers shift as messages leave.

| Name | Purpose |
|---|---|
| `LINKEDIN_ARCHIVE_FOLDER` / `RESPONSE_ARCHIVE_FOLDER` | `next-role/LinkedIn Archive` / `next-role/Response Archive`. Renaming one leaves mail already archived in the old folder. |
| `ARCHIVE_BATCH_SIZE` | `100` — messages per header `FETCH` / `MOVE`. |
| `_UID_RE` | Pulls the UID out of a `FETCH` response line. |

- `quote(value) -> str` — IMAP quoted string.
- `select_folder(M, folder, readonly=True) -> bool` — select; False if the folder doesn't exist.
- `_ensure_folder(M, folder)` — create + subscribe if missing.
- `_search_uids(M, *criteria) -> list[bytes]` — UID search; raises on failure.
- `_move_uids(M, uids, folder) -> int` — batched `UID MOVE` from INBOX; raises `imaplib.IMAP4.error` if the server lacks `MOVE` or refuses.
- `archive_alerts(M, senders, harvested) -> int` — moves INBOX alerts whose Message-ID is in `harvested`. Not bounded by the fetch window; unharvested alerts stay.
- `archive_responses(M, message_ids) -> int` — moves the INBOX messages with these Message-IDs; ids no longer in INBOX are ignored.

---

## `scripts/discard_ledger.py`

**Role.** Operator tool for `data/discarded_urls.json` — the crawl's memory of
postings it already judged and threw away. No Claude calls.

**Three modes.**

- *(default)* summarise the ledger by reason code.
- `--backfill` — rebuild entries from `job_discarded` events in
  `process_log.json`. Those events have always carried `source_url`, so the
  memory is recoverable retroactively instead of relearned one expensive crawl
  at a time. Only ever **adds**; an existing entry is left alone (the live one is
  more precise). `reason_for_detail` maps the log's prose back to a reason code,
  work-model patterns first since their wording also contains "role".
- `--reason <code>` / `--all`, with `--apply` — delete entries. Dry-run by
  default, and the dry run warns that each cleared URL costs a fresh JD fetch +
  Claude call on the next crawl.

**When a reset is mandatory.** Loosening the policy that caused the discards.
Widen `US_ACCEPTED_WORK_MODELS` to accept `"hybrid"` and every `work_model` entry
is a role the operator would now take but the crawl will never look at again:
`python scripts/discard_ledger.py --reason work_model --apply`. This is the
ledger's parallel of the `scan_no_sponsorship.py` / `scan_foreign_locations.py`
sweeps.

**CLI.** Machine-readable last line: `LEDGER: <total>`, `BACKFILLED: <n>`,
`CLEARED: <n>`, or `WOULD_CLEAR: <n>`.

---

## `scripts/drills.py`

**Role.** Backs the `/today` "Code drills" section with three Claude-driven
actions. The store, numbering, paths, naming and part helpers live in
`config.py`; this script adds the LLM calls and owns the per-language **prompt
wording**. Uses `CL_MODEL` (Sonnet), the same key/model as cover letters /
answer-questions. **Never compiles, runs or lints the operator's code** — it
lives in the sibling drills project (`config.MANUAL_CODE_DRILLS_DIR`), one
subdirectory per language.

**Multi-language.** Every action takes `--language` (see
`config.DRILL_LANGUAGES`: `java`, `python`). Each language is its own
**numbering track** with its own graded vocabularies, so `--number` alone no
longer identifies a drill — the pair `(language, number)` does. `--language`
defaults to `config.DEFAULT_DRILL_LANGUAGE` (`java`), which is also what a
record with no `language` field means, so pre-split drills stay attached to
their files.

**A drill is a multi-part series.** One small theme is split into
`config.DRILL_MIN_PARTS`..`DRILL_MAX_PARTS` (3–6) parts, each sized for a single
~`config.DRILL_PART_TARGET_MINUTES` sitting: part 1 is the plain working
version, and every later part adds **exactly one** new gotcha. All parts extend
the **same** impl + test file (`config.drill_impl_path` /
`drill_test_path`), so `review` and `solve` are **cumulative** — they judge /
write the class as of the current part.

**Per-language prompt fragments.** `_LangPrompt` (frozen dataclass) +
`_LANG_PROMPTS` hold everything the prompts phrase differently per language:
`solution_lines` (line budget — 60–90 Java, 50–80 Python, because the same
exercise lands in fewer Python lines and reusing Java's budget would quietly
license a bigger part), `part1_bans`, `twist_menu`, `idiom_examples`,
`iface_note`/`iface_examples`, `idiom_calibr`, `solve_style`, `design_block`,
and `language_notes`. `_lp(language)` resolves one. The **Java fragments
reproduce the original single-language prompt verbatim** — a live Java series
was mid-flight and drill sizing has regressed before from small prompt edits, so
the port must not perturb Java generation at all.

Python's `language_notes` is the pedagogical core of that track: it states that
the candidate is a senior engineer whose primary language is *not* Python, so
drills must exercise **core language mechanics** (dicts/sets/lists/tuples,
slicing, unpacking, comprehensions, iteration, exceptions, dunder methods,
sorting keys) rather than library trivia, must use the **standard library only**
(no pandas/numpy — the file has to run under a bare interpreter), and should draw
later-part twists from Python's **well-known runtime gotchas** (mutable default
args, late binding in loop closures, shallow vs deep copy, `is` vs `==`, mutation
during iteration, single-use generators, `defaultdict` inserting on read, shared
mutable class attributes, `__eq__` without `__hash__`, float money, truthiness) —
introduced as a plain requirement, never named as a trap.

**Prompt builders** (functions, not constants, since they interpolate the
language): `_generate_system(language)`, `_review_system(language)`,
`_solve_system(number, language)`. `_review_system` **must** stay interpolated —
it was briefly a plain string and the model echoed the literal sentinel
placeholder and invented its own skill keys, silently ungraded because the
sanitizer drops unknown keys. `_solve_system` takes the *number* too, because the
reference must declare the exact class the operator's file has to contain (Java
won't compile otherwise, and a mismatched Python class breaks the test's import).
`_CLARIFY_SYSTEM` is language-neutral and stays a constant.

**Functions.**

- `_log_id(number, language) -> str` — the process-log `entity_id`,
  `"<language>:<number>"`. Qualified because a bare `"9"` now matches two
  drills. Nothing reads these events back (write-only audit trail), but an
  ambiguous id would defeat the one purpose the log has.
- `generate_drill(language='java') -> dict` — asks Claude for a drill *series*
  in three layers, which is what makes a part actionable on its own: a
  drill-level `premise` (**the overview** — 3–5 sentences on what's being built,
  who calls it and why, and that it's one class extended across sittings), then
  3–6 parts, each with a short, deliberately **underspecified** interview-style
  `prompt`, a `tasks` list (≤3 imperative steps — what to *do* this sitting,
  last one always the tests), and a partial interface (method names + params,
  **no return types**, **no hints** about edge cases / pitfalls, and only the
  methods **that part** introduces). `_generate_system(language)` interpolates
  the three `DRILL_*` constants and enforces the sizing rules (part 1 plain, **≤3
  methods**, finishable in the sitting including tests; one twist per later
  part; a part that only changes existing behaviour is ideal) plus three
  coherence rules: the overview may not restate the current part, foreshadow a
  later part, or use performance/ordering/concurrency/immutability language; it
  may not name the class (always the language's `class_tmpl` — `JavaDrill<N>` /
  `PythonDrill<N>`); and every operation the prompt or
  tasks mention must be reachable through a method of this or an earlier part —
  describing an action with no method (*"open a session"*) reads as a missing
  requirement rather than an ambiguity to resolve. Prior drill titles are passed
  to avoid repeats — **only those on the same language track**, since a Java
  theme isn't "already used" for Python and listing it would rule out a
  perfectly good first Python drill — with distinctness defined as a different
  **domain and core data-structure problem**, not a reworded title. When
  `config.drill_proficiency_brief(drills, language)` is non-empty it's appended
  as a **`## Targeting`** section, and the prompt then requires a theme that
  exercises the weak skills plus **exactly one re-implementation part** forcing
  a rare idiom: a part that adds no method and no behaviour, asking instead for
  a rewrite of existing code using the required idiom with the existing tests
  kept passing unchanged as proof the rewrite is faithful. Its `interface` is
  empty, so it satisfies the one-method cap trivially. Never more than one per
  drill, and never an idiom the Targeting section doesn't name; with nothing
  graded the section is omitted and generation is untargeted — and because the
  brief is language-scoped, a **newly added language starts untargeted no matter
  how much history the other track has**. When
  `config.drill_focus(language)` is non-empty (i.e.
  `profile/drill_focus_<language>.md` exists) it's appended as a **`## Focus`**
  section, aiming the drill at one specific upcoming interview; the prompt states
  that a focus constrains *what* is chosen and **cannot** relax the part sizing,
  the one-method cap, the line budget, the no-coaching rule or the ban on
  foreshadowing — if a focus seems to want a bigger part, the model is told to
  split it into more parts instead. **A reroll replaces the current drill at the
  same number only while none of its parts are complete** — once a sitting is
  banked a reroll would discard that work, so generation takes
  `config.next_drill_number(language)` instead (as it also does when the drill is
  finished or the store is empty); the reroll check, the numbering and the
  already-used list are all scoped to the one track, so generating a Python drill
  can neither reroll nor renumber an in-flight Java series. **Every** generated
  series — including rerolls — is written to the process log (`drill_generated`,
  with `premise`, the full `parts` array, `language`, a `focused` flag and a
  `regenerated` flag), so there's a durable record of all
  drills created even though the store keeps only the latest active version.
  Raises `ValueError` if Claude returns no parts.
- `clarify_part(number, question, part=None, language=None) -> tuple[int, str]` — answer a
  question about the part in hand and store the exchange on the part as
  `clarifications`. **Why it exists:** hiding later parts is what keeps a sitting
  to an hour, but it also means a design decision made in part 1 can be silently
  foreclosed by an interface the operator isn't allowed to see, and they burn the
  sitting on a dead end. Real case: `claim(String, int)` can't distinguish two
  passengers sharing a name, so returning a UUID looks right — but part 4's
  `swap(String, String)` means nothing downstream accepts one.
  `_CLARIFY_SYSTEM` sorts the question into *theirs to decide* (name the
  trade-off, don't decide it), *a constraint they can't see* (state the
  constraint, never which part imposes it), or *a genuine flaw* (say so plainly
  and credit it at review). `_full_series_context` hands over the **whole**
  series marked HAS SEEN / HAS NOT SEEN — the only place that happens; review and
  solve stay blind to what comes next. Cheap: the series and the question, never
  the code.
- `review_drill(number, part=None, language=None) -> tuple[int, str]` — reviews
  ONE part (default: the current one). Reads the operator's impl + test file —
  the whole file, since every part extends the same class
  — and asks Claude (`_review_system(language)`) for an interview-style review
  scoped to
  that part (correctness, whether **this part's** requirement is genuinely
  handled, **regressions** in earlier parts, the ambiguities the prompt left
  open, idiomatic use of the language, complexity, test quality, interview
  signal). Appends
  `{at, text}` to **the part's** `feedback` and returns `(part number,
  feedback)`. Raises `FileNotFoundError` if no attempt exists yet.
  The same call **also grades the work**: the prose is followed by an
  `---ASSESSMENT---` sentinel and a JSON object of per-skill scores +
  `idioms_used`, split out by `_split_assessment` and stored on the part as
  `assessment`. One call, not two — the candidate's code is already in that
  prompt, so grading costs only the JSON's output tokens. The **latest grade
  overwrites**, so re-reviewing to check a fix contributes one sample, not
  three. `_review_system` **must stay interpolated**: it carries the
  sentinel and both vocabularies from `config`, **for that language** — grading a
  Python attempt against Java's keys would drop every skill and leave the part
  silently ungraded.
- `_split_assessment(text, language=None) -> (prose, assessment | None)` — splits the review on
  the sentinel. Anything unparseable degrades to `(whole text, None)`: a
  malformed grade must never cost the operator their written feedback, and an
  ungraded part simply doesn't reach the profile. Unknown skill/idiom keys are
  dropped and scores clamped to `0..DRILL_SKILL_MAX`, so a hallucinated
  dimension can't enter the vocabulary through the back door. The vocabularies
  validated against are **the language's**.
- `revert_part(number, part=None, language=None) -> dict` — undo a finish, in the store **and**
  on disk. Reopens the part via `config.revert_drill_part`, then
  `restore_attempt` writes the archived `attempt` back over the files. Without
  that restore the revert would be destructive rather than an undo: finishing
  replaced the files with the reference, so merely reopening the part would
  leave the reference sitting where the attempt used to be and the operator
  would have nothing to revise. Logged as `drill_part_reverted`.
- `finish_part(number, part=None, language=None) -> dict` — one sitting, one step: grade →
  reference answer → mark complete, returning
  `{part, feedback, solution, written, completed}`. Grading and completing were
  always the same intent in practice, and the separate *mark complete* click was
  the one that got forgotten, leaving parts open and under-counting the daily
  goal. **Order and failure policy are deliberate:** grading runs first and its
  failure aborts (the part stays open); the reference answer is a bonus, so its
  failure prints a `WARNING:` line but the part is still graded and completed.
- `install_reference_code(number, part_no, solution_md, language=None) -> list[Path]` —
  **replaces** the drill's impl + test file with the reference solution
  as real, runnable code. Replacing rather than appending is the point: the
  file used to accumulate one pasted instruction block per sitting *plus* a
  commented copy of the reference, so by part 6 that is ~150 lines of stale
  prose above any code, in a class the operator has to work in. Rewriting leaves
  a clean, correct base for the next sitting and keeps exactly one instruction
  block in the file — the one they paste for the part in hand. Design notes ride
  along as a header comment, using the language's line-comment prefix. Whatever
  the file needs in order to still build is re-attached by
  `_preamble(path, language)` — Java's existing `package …;` (the generated
  reference carries imports but never a package line), and nothing for Python,
  whose flat directory has no package and where inventing one would break the
  test's import. `_split_solution_blocks(markdown, language)` pulls the notes and
  the two fenced blocks (via `_code_block_re`) out of the solve response. Creates
  the per-language directory if the first drill in a language lands there.
- `capture_attempt(number, language=None) -> dict` — snapshots the operator's own `impl`/`test`
  **before** the rewrite, stored on the part as `attempt`. This is what makes a
  finish reversible rather than destructive.
- `_has_written_code(number, language=None) -> bool` — whether the operator has written
  anything of their own into the drill's impl file, ignoring any appended reference.
  Guards the in-place reroll: **work exists before it's marked complete**, so a
  drill with code but zero ticked-off parts must not be replaced.
- `solve_drill(number, part=None, language=None) -> tuple[int, str]` — **stores and returns
  only; never touches the source files.** Installing the reference belongs to
  *finishing* a sitting; overwriting an attempt merely because the answer was
  generated would destroy work mid-session. — asks Claude
  (`_solve_system(number, language)`) for the reference "correct answer" as of one
  part: a senior/staff-level implementation of the language's class
  (`JavaDrill<N>` / `PythonDrill<N>`) + its test suite, with an explicit
  design-decisions block, **cumulative** (this part plus every earlier one),
  derived from the **prompts + interfaces only** (it does not read the
  operator's attempt). Stores it on **the part's** `solution` (`{at, text}`,
  overwritten on regenerate) and returns `(part number, markdown)`. Uses
  `SOLVE_MAX_TOKENS` (4000) rather than `MAX_TOKENS` — a late part's solution
  carries the whole series.
- `_series_context(record, part) -> str` — the Markdown recap handed to both
  review and solve: the overview, the earlier parts already built into the
  class, then the current part with its sitting tasks. **Everything after the
  current part is withheld** — a reviewer or reference solution that knew the
  later twists would design for them, handing over exactly the head start the
  split exists to withhold.
- `_load_for_part(number, part, language=None) -> (drills, record, part)` —
  resolves a drill by `(language, number)` via `config.find_drill` and a part
  (`None` = current), and materializes a legacy record's adapted part into
  `parts` so the caller's mutation persists. `_iface_lines` / `_task_lines`
  format the interface and sitting-task lists.
- `restore_attempt(number, part, language=None) -> list[Path]` — writes the
  archived `attempt` snapshot back over the installed reference on revert.
  Creates the per-language directory if needed.
- `_call_claude(system, user, max_tokens=MAX_TOKENS)`, `_extract_json`,
  `_append_log` — helpers mirroring `answer_questions.py`.

**CLI.** `python scripts/drills.py generate [--language L]` /
`... review --number N [--part M] [--language L]` / `... solve …` /
`... clarify … --question "…"` / `... revert …` / `... finish …`. Every
subcommand takes `--language` (choices from `config.DRILL_LANGUAGES`, default
`config.DEFAULT_DRILL_LANGUAGE`); `--part` defaults to the current part.
Prints a machine-readable last line for `serve.py`: `GENERATED: <n>`,
`REVIEWED: <n>.<part>`, `SOLVED: <n>.<part>`, `CLARIFIED: <n>.<part>`,
`REVERTED: <n>.<part>`, `FINISHED: <n>.<part>`, or `ERROR: <message>`. These stay
**number-only on purpose** — the caller always supplies the language, so
qualifying them would break `serve.py`'s parse for no gain.

---

## `scripts/study_drills.py`

**Role.** Backs the `/today` **Algorithm drill** and **Interview drill**
sections, which sit right before Code drills. Both are daily, one-item
sections driven by a question bank in `profile/`:

| Kind | Bank | Progress store | Daily goal |
|---|---|---|---|
| `algorithm` | `profile/algorithm_reference.md` (`config.ALGORITHM_REFERENCE_PATH`) | `data/algorithm_drills.json` (`config.ALGORITHM_DRILLS_PATH`) | `config.DAILY_ALGORITHM_GOAL` (1) |
| `interview` | `profile/behavioral_reference.md` (`config.BEHAVIORAL_REFERENCE_PATH`) | `data/interview_drills.json` (`config.INTERVIEW_DRILLS_PATH`) | `config.DAILY_INTERVIEW_GOAL` (1) |

An item is any `## N. Title` heading in a bank; its **number is its identity**
in the progress store, so renumbering a bank reattaches history to different
items. Unnumbered `##` sections (the pattern-spotting table, the story map) are
context and are skipped. The only Claude call is the algorithm **explanation**:
`CL_MODEL` (Sonnet), once per pattern, cached. Interview items render straight
from the doc at no cost.

**Selection.** `current_item(kind)` returns the item touched least recently
(completion or skip; never-touched first, ties by doc order). Deterministic, so
a refresh shows the same item, and the whole bank rotates before anything
repeats. Completing an item moves the pick on, so a second item that day is
just "keep going".

### Module-level constants

| Name | Purpose |
|---|---|
| `StudyKind` | Frozen dataclass: `key`, `label`, `reference` (bank path), `store` (progress path), `goal`. |
| `STUDY_KINDS` | `{"algorithm": StudyKind, "interview": StudyKind}` — built from the `config.py` paths and goals. |
| `EXPLAIN_MAX_TOKENS` | 3000 — output cap for one explanation. |
| `_EXPLAIN_SYSTEM` | Explanation prompt: fixed sections (*The idea*, *Why it works*, *Walkthrough* on a small input, *Solving it in an interview*, *Variations*, *Mistakes to avoid*), must stay consistent with the reference solution, must **not** write out a full solution (the reference is shown separately, behind a reveal). |
| `_ITEM_HEADING_RE`, `_FENCE_RE` | `## N. Title` item headings; fenced code blocks. |

### Functions

- `study_kind(key) -> StudyKind` — resolve a kind; `KeyError` on unknown.
- `parse_reference(path) -> list[dict]` — every numbered item, in doc order:
  `{"number", "title", "body", "hash"}`. HTML comments are stripped; a trailing
  `---` rule is dropped. `hash` is a 16-char sha256 of title + body. Missing
  file → `[]`, which `/today` renders as a "no items" notice.
- `reference_items(kind)` / `find_item(kind, number)` — the parsed bank / one item.
- `split_algorithm_item(body) -> dict` — `prompt` (text before the first `###`
  heading: problem + cues), `solutions` (`{fence_tag: code}`), `notes` (text
  after the last fence: complexity + gotchas), `stubs` (`{language: starter}`
  from `_stub`).
- `_stub(language, code)` — the reference's first `def` / `static … {`
  signature with an empty body, so the operator starts from the answer's name
  and parameters.
- `load_store(kind)` / `save_store(kind, rows)` — the progress JSON array.
- `_record(rows, number, title)` — get-or-create a record in a loaded list.
- `get_record(kind, number)` — the stored record, or an unsaved empty one.
- `_last_touch(rec)` — latest completion or `skipped_at`; `""` when untouched.
- `current_item(kind)` — today's item (see *Selection*).
- `completed_today(kind, rows=None)` — completions stamped today; drives the goal.
- `last_completed_today(kind)` — the record behind the section's Undo.
- `mark_complete(kind, number)` — append a completion timestamp.
- `revert_complete(kind, number) -> bool` — remove today's latest completion of
  one item. Only ever touches today's, so it's an undo, not history rewriting.
- `skip_item(kind, number)` — stamp `skipped_at`, sending the item to the back.
- `save_attempt(number, language, code) -> bool` — store the operator's
  algorithm code for one language (latest wins). Languages are
  `config.DRILL_LANGUAGES` keys.
- `_call_claude(system, user, max_tokens)` — one Sonnet message; imports
  `anthropic` lazily so the module loads without it.
- `explanation_is_stale(rec, item) -> bool` — the cached explanation's
  `source_hash` differs from the bank's current entry. `/today` then shows a
  *Regenerate* button instead of quietly explaining the old text.
- `explain(number) -> dict` — generate and cache one explanation.

### CLI

```bash
python scripts/study_drills.py list                  # both banks + today's picks
python scripts/study_drills.py explain --number 7    # one pattern
python scripts/study_drills.py explain --all         # every missing or stale one
```

`serve.py` shells out to `explain --number N` (180s timeout) from the
section's *Generate in-depth explanation* button. Everything else is called
in-process.

---

## `scripts/migrate_drill_layout.py`

**Role.** **One-off.** Moves the sibling drills project to the per-language
layout and renames the Java drills to the language-prefixed scheme. Run once,
when the drill system gained a second language. **Idempotent and re-runnable** —
every step checks whether it has already been done, and the identifier regex has
a negative lookbehind on `Java` so a second run can't produce `JavaJavaDrill8`.
Dry run by default; `--apply` to act.

**Steps.**

1. Moves `pom.xml`, `src/` and `target/` into `java/`. `pom.xml` needs **no
   edit** — it uses the standard Maven layout with no `<sourceDirectory>`
   override, so it keeps working from its new home.
2. Creates `python/` with a README on running pytest (`_PY_README`).
3. Renames `Drill<N>.java` → `JavaDrill<N>.java` and `Drill<N>Test.java` →
   `JavaDrill<N>Test.java`, rewriting the class identifiers and every cross-file
   reference inside them. Java requires the public class name to match the
   filename, so **the rename and the identifier rewrite are one operation** —
   doing either alone leaves a project that doesn't compile.
4. Rewrites the same identifiers inside `data/drills.json`. **This is the step
   that's easy to miss and expensive to skip:**
   - `attempt` is what `drills.revert_part` writes back over the installed
     reference. A snapshot still saying `class Drill9` restored into
     `JavaDrill9.java` produces a file that doesn't compile — so Undo would be
     *broken*, not merely stale.
   - `solution` text is handed to the reviewer as the *baseline you were GIVEN*
     from part 2 on. If it names a class the file no longer declares, the
     reviewer compares against the wrong thing.

   Historical `feedback` prose is deliberately left alone — a record of what was
   said at the time, not something read back as code.

**Functions.** `rewrite_identifiers(text)` (`_IDENT_RE` — one pattern covers both
`Drill12` and `Drill12Test`, since there's no word boundary after the digits);
`plan_moves` / `plan_renames` / `plan_store_edits` (the dry-run plan);
`apply_store_edits(drills)` → fields changed.

**Verify after applying:** `cd java && mvn -q test-compile`.

---

## `scripts/backup_data.py`

**Role.** Guards the gitignored, otherwise-unbacked `data/` files against a
stray delete or corrupt write. Takes an **at-most-once-per-day** snapshot of the
important `data/*.json` files into `config.DATA_BACKUP_DIR/<YYYY-MM-DD>/` and
prunes to the most recent `config.DATA_BACKUP_RETAIN_DAYS` (7). The backup dir
defaults to `data/backups/` (in-repo) but is relocated outside the repo by
setting `NEXTROLE_BACKUP_DIR` — when in-repo it guards single-file loss *within*
`data/`; pointed outside, snapshots also survive a full `data/` loss.
`job_pipeline.json` is skipped (large, regenerable via crawl, already `.bak`'d by
`rescore_all`/`scan_*`).

**Functions.**

- `backup_once(force=False) -> (did, dest)` — snapshot today's files unless
  today's dir already exists (idempotent; `force` overrides). Per-file
  best-effort copy, then `prune()`. Called by `serve.apply_data_backup` on every
  `/today` render.
- `prune(retain=DATA_BACKUP_RETAIN_DAYS) -> int` — delete all but the newest
  `retain` snapshot dirs.
- `_source_files()` — `data/*.json` minus `_SKIP_NAMES` (`job_pipeline.json`) and
  `*.bak`; non-recursive, so `backups/` is never re-snapshotted.

**CLI.** `python scripts/backup_data.py` (snapshot today) / `--force` / `--list`.

---

## `scripts/comp_estimate.py`

**Role.** One-shot compensation estimator for a single job. Reads the job
and (optionally) its company record, derives a currency from the location,
loads the resume, calls Opus 4.7 with a structured prompt, validates the
JSON response against a strict schema, and upserts the result into
`data/comp_estimates.json` keyed by `job_id`. Output is consumed by the
`/today` cover-letters surface and the per-job detail page in `serve.py`.

Uses Opus 4.7 (not the pipeline default Sonnet 5.5) because Opus has deeper
salary-band knowledge and matches the user's prior manual workflow on
claude.ai. One job per invocation by design — this is not a batch tool.

### Module-level constants

| Name | Purpose |
|---|---|
| `COMP_MODEL` | Anthropic model ID — Opus 4.7. |
| `MAX_TOKENS` | 1500 — enough for the full JSON response with room for reasoning. |
| `_CAD_HINTS`, `_EUR_HINTS`, `_GBP_HINTS`, `_USD_HINTS` | Substring tuples used by `derive_currency` to map location text to a currency. |
| `_HQ_TO_CURRENCY` | Company-HQ ISO country code → currency fallback when location text doesn't match any hint. |
| `_REQUIRED_TOP`, `_REQUIRED_BASE`, `_VALID_CLASSIFICATIONS`, `_VALID_CONFIDENCE` | Schema constants consumed by `validate`. |

### Functions

#### `derive_currency(location: str, company_hq: str | None = None) -> str`
Deterministic mapping from a free-text location (and optional HQ ISO code)
to one of `CAD` / `EUR` / `GBP` / `USD`. Falls back to USD when nothing
matches.

#### `build_system_prompt(resume_text: str, currency: str) -> str`
Constructs the multi-section Claude system prompt: candidate resume, base
salary methodology (p50 / p85 / p90 with rationale for the p85 ask anchor),
bonus-component classifications (`Expected` / `Possible` / `Unusual` /
`Stated-in-JD`), confidence bands, the asymmetric-risk note, and the
required JSON output schema. Currency is interpolated so the model emits
amounts in the right unit.

#### `build_user_message(job: dict, company: dict | None, currency: str) -> str`
Builds the user message: company name, title, location, currency, optional
company-context bits (industry, size tier, HQ country, Glassdoor rating,
recent-layoffs flag), and the JD text. If `jd_text` is empty, an explicit
note tells the model to estimate from metadata alone and lower its
confidence accordingly.

#### `parse_comp_json(raw: str) -> dict`
Tolerant JSON parser. Handles three cases in order:
1. ` ```json ... ``` ` fence — extract between fences.
2. Generic ` ``` ... ``` ` fence — same.
3. Leading prose before a `{` — slice from the first `{` to the last `}`.

Then `json.loads`. Raises `JSONDecodeError` if all three fall through.

#### `validate(result: dict) -> None`
Strict schema check on the parsed response. Verifies all top-level keys are
present, `base` has `min` / `max` / `target`, each of `year_end_bonus` /
`signon` / `relocation` / `equity` is an object with valid `classification`
and `reason`, and `confidence` is `HIGH` / `MED` / `LOW`. Raises
`ValueError` with a pointed message on the first violation.

#### `call_claude(system: str, user_message: str) -> tuple[str, int, int]`
Single Anthropic API call. Returns `(response_text, input_tokens,
output_tokens)`. No retry — failures propagate to `main` for clean exit.

#### `load_estimates() -> list[dict]`
Reads `data/comp_estimates.json` and returns the list of records (empty
list if file missing or empty).

#### `upsert_estimate(record: dict) -> None`
Replaces any existing record with the same `job_id`, then appends the new
one. Persists with `save_json`.

#### `append_log(event: dict) -> None`
Appends a timestamped event to `data/process_log.json`. Used by `main` to
record `comp_estimate_generated` events.

#### `main() -> int`
CLI driver and only entrypoint. Exit codes:

- `0` — success (or dry-run completed).
- `2` — job_id not found, or resume missing.
- `3` — Anthropic API call failed.
- `4` — response wasn't valid JSON.
- `5` — schema validation failed.

CLI flags:

- `--job-id UUID` (required) — the job to estimate.
- `--currency CODE` (optional) — override the deterministic currency mapping.
- `--dry-run` — print the result to stdout and skip persistence + log.

Pipeline: load job → load company → derive currency → load resume → build
prompts → call Claude → parse → validate → upsert + log → print summary
(base range, target ask, confidence). On `--dry-run`, the validated result
is printed and nothing is written.

---

## `scripts/answer_questions.py`

**Role.** Ad-hoc application question answerer. Operator pastes a question
("Why this company?", "Tell us about a time you made a high-impact
architectural decision…"); the module assembles a prompt from
`profile/answer_questions_rules.md` + the resume + `RESUME_ENTRY_SLUGS` +
non-empty global entry notes + any per-question override, calls Sonnet 4.6,
sanitizes the answer, and appends it to `draft_history` for that question.

Web-UI only — no CLI entrypoint, no `main()`. Driven by `serve.py`'s
`/answer-questions/*` JSON routes.

Two question classes (`motivation`, `behavioral`) get separate strategy
sections in the rules file but share the same accuracy/tone constraints.
`char_cap` is honored as a hard limit at prompt time; over-cap drafts still
get persisted so the operator can see what happened and regenerate.

`draft_history` is append-only — regeneration **never** overwrites a prior
version. `finalized_answer` is only set by an explicit `finalize_answer`
call and is preserved across regenerations until the operator unfinalizes.

### Module-level constants

| Name | Purpose |
|---|---|
| `MAX_TOKENS` | 1500 — enough for the JSON payload + a long answer with room for reasoning. |
| `QUESTION_CLASSES` | `("motivation", "behavioral")` — validated by `add_question`. |
| `QUESTION_STATUSES` | `("draft", "finalized")` — only used for documentation; status is set by the lifecycle helpers. |

### Functions

#### `load_questions() -> dict`
Reads `data/application_questions.json` and returns the top-level dict
keyed by `job_id`. Returns `{}` if file missing. Coerces a stray empty
list (from a brand-new `load_json` return) to `{}`.

#### `save_questions(data: dict) -> None`
Persists via `save_json`.

#### `load_entry_notes() -> dict`
Reads `data/resume_entry_notes.json` and returns the slug→note dict. On
first access, seeds the file with every slug from `RESUME_ENTRY_SLUGS`
mapped to `""`. On subsequent loads, backfills any newly-added slugs so
the UI never hits a KeyError.

#### `save_entry_notes(notes: dict) -> None`
Persists. Drops unknown slugs on write — only the canonical
`RESUME_ENTRY_SLUGS` set survives.

#### `get_job_questions(job_id: str) -> dict`
Returns `{"motivation": [...], "behavioral": [...]}` for the job. Both
class keys are always present even if the job has no questions yet.

#### `_find_question(data: dict, job_id: str, question_id: str) -> tuple[str | None, dict | None]`
Internal lookup. Returns `(class_key, record)` or `(None, None)`.

#### `add_question(job_id: str, question_text: str, question_class: str, char_cap: int | None) -> dict`
Creates a new question with a fresh UUID, appends it to the job + class
list, persists, returns the new record. Raises `ValueError` on unknown
`question_class` or empty `question_text`.

#### `delete_question(job_id: str, question_id: str) -> bool`
Removes a draft question. Refuses (`ValueError`) to delete a question
with `status == "finalized"` — operator must unfinalize first. Returns
`True` if found and removed, `False` if not found.

#### `update_question_override(job_id: str, question_id: str, override_notes: str) -> dict`
Writes `question_override_notes`. Per-question, one-shot, survives
regeneration but never propagates to other questions.

#### `update_resume_entries(job_id: str, question_id: str, slugs: list[str]) -> dict`
Replaces `resume_entries_used` with the operator's chip selection.
Filters to slugs that exist in `RESUME_ENTRY_SLUGS` (unknown ones are
dropped) and deduplicates while preserving order.

#### `_format_slug_registry() -> str`
Builds the `RESUME_ENTRY_SLUGS:` block of the system prompt — one line
per slug with its display label. Tells the model which slug strings are
valid for `resume_entries_used`.

#### `_format_entry_notes(notes: dict) -> str`
Builds the global-notes block. Skips slugs with empty notes; if all are
empty, returns `""` so the prompt stays clean.

#### `build_prompt(job: dict, company: dict | None, question_record: dict, entry_notes: dict) -> tuple[str, str]`
Returns `(system_prompt, user_message)`. System prompt assembles the rules
file, the resume, the slug registry, non-empty entry notes, and a final
"This question is class X" pointer. User message carries job + JD + the
question itself + the char-cap line + override notes + previously-used
slugs (regeneration hint).

#### `_parse_answer_json(raw: str) -> dict`
Tolerant JSON parser. Mirrors `comp_estimate.parse_comp_json` exactly:
strips ` ```json ... ``` ` fences, generic ` ``` ... ``` ` fences, then
leading prose before `{`.

#### `_call_claude(system: str, user_message: str) -> tuple[str, int, int]`
Single Anthropic call against `CL_MODEL` (Sonnet 4.6). Returns
`(response_text, input_tokens, output_tokens)`.

#### `_append_log(event: dict) -> None`
Appends to `data/process_log.json`. Event types written:
`application_question_generated`, `application_question_finalized`.

#### `generate_answer(job_id: str, question_id: str) -> dict`
End-to-end generation. Loads the question, job, company, and entry notes;
builds the prompt; calls Claude; parses; sanitizes via
`config.sanitize_answer_text`; appends a new `draft_history` version with
the computed `char_count`; writes the model's `resume_entries_used` back
onto the record (filtered to known slugs). Never touches
`finalized_answer`. Returns the updated record.

Raises `ValueError` for: question not found, job not found, non-JSON
response, missing/blank `answer`, non-list `resume_entries_used`.

#### `save_edit(job_id: str, question_id: str, answer_text: str) -> dict`
Persist a manually-edited answer as a new `draft_history` entry with
`source = "manual_edit"`. The submitted text is run through
`config.sanitize_answer_text` first so the dash policy and other
invariants apply uniformly to operator edits and Claude output. Never
mutates a prior version — every save appends. Raises `ValueError` if the
sanitized text is empty.

#### `finalize_answer(job_id: str, question_id: str) -> dict`
Snapshots the latest draft into `finalized_answer` + `finalized_at` and
sets `status = "finalized"`. Raises `ValueError` if there are no drafts.

#### `unfinalize_answer(job_id: str, question_id: str) -> dict`
Clears `finalized_answer` / `finalized_at` and sets `status = "draft"`.
Draft history is preserved.

---

## `scripts/generate_cl.js`

**Role.** Node-side `.docx` cover-letter generator. The letter is a **fixed,
operator-written template** — `profile/cover_letter_template.txt` — and only
its `<...>` placeholders vary per job. `<Date>`, `<Job Title>`/`<Title>`,
`<Company>`/`<Company Name>` are filled mechanically from the job record;
**every other placeholder is a brief for Claude**, and one small Sonnet 4.6
call writes just those fills from the JD. This replaced whole-letter
generation (a 380-word-capped Claude draft from resume + rules) because too
many AI tells bled into full drafts. The fills pass a deterministic AI-tell
screen (`AI_TELL_PATTERNS`) with one retry. The visa paragraph for the right
country is still parsed out of `profile/cover_letter_rules.md`. Output is a
styled `.docx` via the `docx` npm library at
`output/<date>_<company>_<title>.docx`.

Written in Node specifically because the `docx` library has better fidelity
for the styling spec (Calibri, navy headers, exact margins) than the Python
alternatives the user evaluated.

Exports `cleanTitle`, `parseTemplate`, `renderTemplate`, `findTells`,
`staticPlaceholderValues`, `buildDocx` for offline checks; `main()` runs only
when invoked as a script (`require.main === module`).

### Module-level constants

| Name | Purpose |
|---|---|
| `ROOT`, `DATA_DIR`, `OUTPUT_DIR`, `PROFILE_DIR`, `PIPELINE_PATH`, `REGISTRY_PATH`, `LOG_PATH`, `CL_TEMPLATE_PATH`, `CL_RULES_PATH` | Path constants. `CL_TEMPLATE_PATH` = `profile/cover_letter_template.txt`. |
| `API_KEY` | Read from `process.env.ANTHROPIC_API_KEY`; exits 1 if unset. |
| `CL_MODEL` | `"claude-sonnet-4-6"`. |
| `MAX_TOKENS` | 1000 — fills are a sentence or two each. |
| `COUNTRY_NAME_TO_CODE` | `{"canada": "CA", "ireland": "IE", "united kingdom": "UK", "uk": "UK"}` — used by `parseVisaParagraphs` to match `### <country>` headings. **US is intentionally absent** (US citizen → no work-auth paragraph), so US jobs produce no visa section. |
| `PLACEHOLDER_RE` | `/<([^<>\n]+)>/g` — a template placeholder. |
| `AI_TELL_PATTERNS` | `[regex, label]` pairs a Claude fill must not match: em/en dashes, semicolons, `!`, angle brackets, and stock LLM vocabulary (`delve`, `leverage`, `robust`, `seamless`, `ecosystem`, `spearhead`, `not just X`, intensifiers, …). Deterministic so the rule holds regardless of the prompt. |

### Functions

#### Helpers
- `loadJson(p) / saveJson(p, data)` — read/write JSON.
- `todayISO()` — local-time `YYYY-MM-DD`. Uses local components rather than `toISOString()` so the filename date matches `todayLong()` around midnight.
- `todayLong()` — `"May 18, 2026"` for the `<Date>` placeholder.
- `uuidv4()` — RFC 4122 v4 UUID for log entries.
- `appendLog(entry)` — adds a UUID + timestamps + writes to `data/process_log.json`.
- `slugify(str)` — non-alphanum → `_`, trim underscores. Used for filenames.

#### `callClaude(system, userMessage)` — async
Single `fetch` against `https://api.anthropic.com/v1/messages` with the API
key in `x-api-key`. Logs token counts to stdout. Throws on non-200.

#### `parseVisaParagraphs(rulesText)`
Locates the `## Locked Visa / Work Authorization Paragraphs` section in
`profile/cover_letter_rules.md` and extracts per-country paragraphs.
Each `### <Country>` subsection becomes one entry; the country heading
is mapped to an ISO code via `COUNTRY_NAME_TO_CODE` (`Canada` → `CA`,
`Ireland` → `IE`, `United Kingdom` / `UK` → `UK`). Returns `{CA: "…", IE: "…"}`
(etc.). There is no US entry — US roles intentionally get no visa paragraph.
Before parsing, HTML comments (`<!-- … -->`) and standalone Markdown horizontal
rules (`---`) are stripped from the section: the last subsection has no
following `### ` to bound its capture, so without this it would swallow any
trailing comment/rule that separates the section from the next `## ` — which
previously leaked into Ireland letters (Ireland being the last subsection).

#### `staticPlaceholderValues(job)`
Map of lowercase placeholder name → mechanical value: `date` (`todayLong()`),
`job title` / `title` (`cleanTitle(job.title)`), `company` / `company name`.
A placeholder whose name is a key here is never sent to Claude.

#### `cleanTitle(title)`
Strips board decoration the old Claude-written `Re:` line used to drop: a
trailing parenthetical naming a location / work model / requisition ID
(`"(Remote - US)"`, `"(R12345)"`), then a trailing `", Remote"`, then a
trailing `" - Remote"` / `" | Remote"`. Other parentheticals (`"(Platform)"`)
are kept. Falls back to the raw title if stripping empties it. Finally, any
em/en dash (`—`/`–`) becomes a plain hyphen, since a dash in the `Re:` line reads
as an AI tell.

#### `parseTemplate(text, staticValues)` → `{ lines, slots }`
Splits the template into lines (CRLF-normalized, trailing whitespace trimmed)
and collects the Claude slots: each distinct non-static placeholder, in order,
as `{ id: "1"…, raw: "<…>", brief: inner text }`. A placeholder repeated
verbatim is one slot.

#### `renderTemplate(lines, staticValues, slots, fills)`
Substitutes static values and per-slot text (`fills` keyed by slot id) into
the lines. Also used with `[[BLANK n]]` markers to build the prompt preview.

#### `findTells(text)` / `checkFills(slots, fills)`
`findTells` returns the labels of every `AI_TELL_PATTERNS` match.
`checkFills` returns human-readable problems: a missing fill, any tells, or a
fill over 60 words.

#### `buildFillSystem()` / `buildFillUser(job, preview, slots, feedback)`
The fill prompt. System: fill only the blanks; continue the surrounding
sentence grammatically; follow the brief but never copy its example; be
specific to this JD; match the letter's plain voice; make **no** claims about
the candidate (the static letter does that); the banned-word list. User: the
whole letter with `[[BLANK n]]` markers, each blank's brief, company / title /
location, the JD, and — on retry — the problems to fix. Output is JSON
`{"1": "...", ...}`. The resume is deliberately **not** sent.

#### `parseJsonObject(text)` / `normalizeFill(text)`
Tolerant JSON extraction (fenced or bare); whitespace-collapse and strip
wrapping quotes from a fill.

#### `fillSlots(job, lines, staticValues, slots)` — async → `{ fills, problems }`
Calls Claude; if `checkFills` reports problems (or the JSON doesn't parse),
retries **once** with them named. Returns the second answer either way, with
any remaining problems. No slots → no API call.

#### `buildDocx(lines, outputPath, visaText = null)` — async
Renders the **filled template line by line**, so the `.docx` mirrors the
template file. Styling is positional:

- Line 1: centered 14pt navy bold (name header).
- Line 2: centered 9.5pt (contact line).
- A line starting `Re:`: bold.
- The last non-empty line (signature): bold.
- Every other non-empty line: 10.5pt Calibri paragraph. Each blank line: a spacer.
- Visa paragraph (if any) prefixed with `"Note: "` after the signature.
- US-Letter page size with explicit margins.

Writes the file via `Packer.toBuffer` + `fs.writeFileSync`.

#### `main()` — async
- Parses `--job-id UUID` and optional `--country CA|IE`.
- Loads the job; exits 1 if not found.
- Derives the country from `--country` (passed by `run.py`/`serve.py` from the Python SSOT) or, when absent, by shelling out to `python scripts/geography.py "<location>"` — the same `config.derive_country` logic, so no parallel JS derivation. Maps `CA`/`IE` → the matching visa paragraph; `US`/`OTHER` → none.
- Loads `cover_letter_template.txt`; exits 1 if missing. `cover_letter_rules.md` is read only when a country paragraph is wanted (missing file → paragraph omitted with a note).
- Resolves the country-specific visa paragraph (replaces `[Company Name]` placeholders); logs whether one was applied.
- `fillSlots`; exits 1 if any slot is still empty after the retry. Remaining tells are reported but don't block.
- Filename: a **regeneration reuses the job's existing `cover_letter_path` and overwrites that file in place** (the employer sees the filename, and a `_v2` suffix reads as a recycled letter). A first generation gets `<YYYY-MM-DD>_<Company>_<Title>.docx`, with a bare `_2`, `_3`, ... only when that name already belongs to another job's letter (a same-day re-listing), so neither is clobbered.
- If Windows refuses the write because the file is open in Word (`EBUSY`/`EPERM`), exits 1 with a "close it in Word" message before touching the job record.
- Calls `buildDocx`, writes the file.
- Updates the job record (`cover_letter_generated=true`, version bump, `cover_letter_path`, `pipeline_status="cover_letter_ready"`).
- Logs a `cover_letter_generated` event.
- Prints a post-generation checklist (the `Re:` title, each fill, any tells that survived the retry, visa-applied note, manual verification reminders).

---

## `scripts/rescore_all.py`

**Role.** Bulk re-score utility for use after editing
`profile/scoring_rubric.md` or `profile/stack_keywords.yaml`. Recomputes
the mechanical stack score for every selected job (free) and re-fetches
seniority + domain from Claude (paid, ~$0.013/job). Backs up
`job_pipeline.json` to a `.bak` before the first write and checkpoints
every 10 jobs so a `Ctrl+C` mid-run doesn't lose completed work.

### Module-level constants

| Name | Purpose |
|---|---|
| `CHECKPOINT_EVERY` | 10 — flush partial progress to disk every N jobs. |
| `EST_COST_PER_CALL` | Cost estimate (~$0.010) for Sonnet 5.5 — `3500 input × $2/M + 300 output × $10/M`. Used to print the projected bill in `--dry-run`. |

### Functions

#### `select_jobs(jobs: list, include_applied: bool) -> list`
Returns jobs whose `pipeline_status` is in `{active, cover_letter_ready}`
by default, plus `{applied, archived}` when `include_applied=True`.

#### `main() -> int`
Argparse: `--dry-run`, `--limit N`, `--include-applied`, `--stack-only`,
`--job-ids ID[,ID...]`, `--job-ids-file PATH`.

Pipeline:

1. Load pipeline; exit 0 if empty.
2. Resolve target set: explicit `--job-ids` / `--job-ids-file` override
   the status filter; otherwise `select_jobs(jobs, include_applied)`.
3. Print cost estimate (skipped on `--stack-only`).
4. On `--dry-run`, exit 0.
5. Back up to `<pipeline>.bak`.
6. Loop selected jobs:
   - Skip rows without `jd_text`.
   - Recompute `stack_match_score`.
   - Unless `--stack-only`, call `score_jd(jd_text, title=…)` (passes
     title so the mechanical cap applies on the way out). On API failure,
     **roll back** the stack change to keep the row internally consistent
     until retry.
   - Print per-job before/after diff.
   - Checkpoint to disk every `CHECKPOINT_EVERY` jobs with elapsed/ETA.
7. Final save + summary (biggest drops, biggest gains, failures).

Exits 0 on full success, 1 if any LLM call failed, 130 on Ctrl+C, 2 on
unexpected exception. The `.bak` is always retained.

---

## `scripts/scan_no_sponsorship.py`

**Role.** Retroactive sweep for jobs whose JD explicitly refuses visa
sponsorship. New ingests are caught automatically by `ingest_job`'s
`detect_no_sponsorship` call — this script exists only for one-off passes
over already-ingested rows (e.g. when the regex set expands). Default is
dry-run; pass `--apply` to archive matches.

### Functions

#### `main() -> int`
Argparse: `--apply`, `--include-applied`.

Pipeline:

1. Load pipeline; exit 0 if empty.
2. Filter to `{active, cover_letter_ready}` (plus `applied` if requested).
3. For each, skip US-derived rows (`config.derive_country(location) == "US"`
   — the operator is a US citizen, mirroring the ingest-time skip), then call
   `detect_no_sponsorship(job.jd_text)`; collect matches with their snippets.
4. Print the matched list. On `--apply=False`, return 0.
5. Back up `job_pipeline.json` to `.bak`.
6. For each match: flip `pipeline_status="archived"`, set `archived_at` +
   `archived_reason="JD says no sponsorship"`, append a `job_archived`
   event to `data/process_log.json`.

---

## `scripts/scan_foreign_locations.py`

**Role.** Retroactive sweep for jobs pinned to a foreign (non-target) region —
"Remote - India", "European Union (Remote)", "Berlin, Germany", etc. New
ingests are already blocked at the gate (`config.location_passes` in
`ingest.ingest_job`), so this exists for two cases: re-sweeping after the
operator **expands** `geography._FOREIGN_LOCATION_TOKENS`, and the odd
manually-pasted row. Default is dry-run; `--apply` archives. It also runs
automatically (apply mode) at the end of every real crawl via
`crawl.crawl` → `archive_foreign_pinned`.

### Module-level constants

| Name | Purpose |
|---|---|
| `ARCHIVE_REASON` | `"foreign-pinned remote (not an eligible geography)"` — written to `archived_reason` + the log detail. |
| `_DEFAULT_STATUSES` | `{active, cover_letter_ready}` — the statuses swept unless `--include-applied`. |

### Functions

#### `is_foreign_pinned(location: str) -> bool`
SSOT predicate: `derive_country(location) == "OTHER"` AND
`names_foreign_location(location)` — exactly the rows `location_passes` rejects
on its OTHER branch.

#### `find_foreign(jobs, statuses) -> list[dict]`
The in-scope jobs (status in `statuses`) whose location is foreign-pinned.

#### `archive_foreign_pinned(apply=True, include_applied=False, verbose=False) -> int`
Archives active foreign-pinned jobs in place; returns the count archived (or
that *would* be, when `apply=False`). Writes a `.bak` backup + `job_archived`
log entries **only when there's something to archive**, so a no-op call (the
common case) touches nothing. Shared by the CLI and the crawl's end-of-run
auto-sweep.

#### `main() -> int`
Argparse `--apply` / `--include-applied`. Previews via
`archive_foreign_pinned(apply=False, verbose=True)`, then archives on `--apply`.

---

## `scripts/scan_geography_policy.py`

**Role.** Retroactive sweep for rows the **current** geography / work-model
policy would no longer admit. New ingests are already gated
(`config.location_passes` and `config.work_model_discard_reason`, both in
`ingest.ingest_job`), so this covers the retroactive half of a policy change:
removing a country from `geography.TARGET_COUNTRIES`, or narrowing
`config.US_ACCEPTED_WORK_MODELS`. Those gates block *future* ingest, not
existing inventory — without a sweep the already-stored rows keep reaching the
apply queue. Default is dry-run; `--apply` archives.

Written for the 2026-10-03 pivot (Canada dropped, US narrowed to
confirmed-remote; 135 rows archived — 98 CA + 37 US-`unstated`), but the
predicates read the live config, so it stays correct for later toggles. Unlike
`scan_foreign_locations`, it does **not** run automatically at the end of a
crawl: a policy change is a deliberate act, and a sweep that fires on its own
would archive inventory the operator hadn't decided to give up.

**Scope is deliberately narrow — two rules only.** It does *not* re-run the full
`location_passes` gate, because that gate's US branch falls back to the strict
"explicit remote marker in the location" rule when no `jd_text` is supplied, and
this script has no JD bodies to hand it; running it here would archive US rows
that were legitimately admitted on the strength of their JD. `OTHER`-derived
rows are likewise left alone — they belong to `scan_foreign_locations.py`, and
`OTHER` is not a country being toggled.

### Module-level constants

| Name | Purpose |
|---|---|
| `_TOGGLEABLE` | `("CA", "IE", "US")` — the country codes this sweep will archive on. Excludes `"OTHER"` by design. |
| `_DEFAULT_STATUSES` | `{active, cover_letter_ready}` — the statuses swept unless `--include-applied`. |

### Functions

#### `policy_reject_reason(job: dict) -> str | None`
SSOT predicate: why the current policy rejects this row, or `None`. Fires when
`derive_country(location)` is in `_TOGGLEABLE` but not in `TARGET_COUNTRIES`
(→ `"<CC> is no longer a target geography"`), or when
`config.work_model_discard_reason` fires for a US row. Reads both live rather
than hardcoding values, so a re-run after a later toggle sweeps whatever is
disabled *then*.

#### `find_rejects(jobs, statuses) -> list[tuple[dict, str]]`
The in-scope `(job, reason)` pairs the current policy rejects.

#### `archive_policy_rejects(apply=True, include_applied=False, verbose=False) -> int`
Archives the rejected rows in place; returns the count archived (or that *would*
be, when `apply=False`). Writes a `.bak` backup + `job_archived` log entries
**only when there's something to archive**, so a no-op run touches nothing. The
per-row `archived_reason` is the specific reason string, so a later sweep or an
operator can tell a geography archive from a work-model one.

#### `main() -> int`
Argparse `--apply` / `--include-applied`. Prints the active `TARGET_COUNTRIES`,
previews a per-reason breakdown plus the first 15 rows, then archives on
`--apply`.

---

## `scripts/scan_duplicate_postings.py`

**Role.** Collapses the same role posted many times — employers routinely list
one opening once per office — keeping the best copy and archiving the rest.
Default is dry-run; `--apply` archives; `--include-ready` also sweeps
`cover_letter_ready`. Runs automatically (apply mode) at the end of every real
crawl, **before** `scan_company_overflow` so the inventory cap counts real roles
rather than copies.

`ingest.check_duplicate` matches on `apply_url`, and each city listing has its
own URL, so it never catches these: Databricks' "Sr. Forward Deployed Engineer
(FDE) - Communications" occupied 14 active rows. 188 of ~1,260 active rows (15%)
were redundant this way.

Mostly cosmetic until the apply queue gained country quotas — now it costs
slots. With `APPLY_QUEUE_MAX_PER_COMPANY` at 2, two copies of one role can take
both of a company's places in a country's allocation, and archiving a dead
posting can bubble up *the same posting again*.

**The dedup key includes derived country.** Two copies in one country are
redundant; copies in different countries are different opportunities. Camunda
posts one backend role in both County Galway (IE) and Denmark, NB (CA) —
collapsing those would delete a whole country option from the quota.
Country-aware keying removes 188 rows where a naive company+title key removes
246.

### Module-level constants

| Name | Purpose |
|---|---|
| `ARCHIVE_REASON` | `"duplicate posting (kept best of {n})"` — formatted with the group size. |
| `_NORM_RE` | Collapses runs of non-alphanumerics for title normalization. |
| `_DEFAULT_STATUSES` | `{active}` — the statuses swept unless `--include-ready`. |

### Functions

#### `normalize_title(title) -> str`
Lowercase, non-alphanumeric runs collapsed to one space, trimmed. Deliberately
does **not** strip a banking rank: "… - AVP" and "… - Vice President" are
different pay bands at one bank, so merging them would discard a distinct
posting. (Contrast `config.strip_banking_rank`, which stops that suffix
distorting the *seniority* read — a different question from identity.)

#### `duplicate_key(job) -> tuple`
`(company_id, normalize_title(title), derive_country(location))`.

#### `find_duplicates(jobs, statuses, co_by_id) -> list[dict]`
Every member of a duplicate group except its best. Ranked by `composite_score`,
tie-broken by most recent `date_posted` then `job_id`, so repeated runs make the
same choice.

#### `archive_duplicate_postings(apply=True, include_ready=False, verbose=False) -> int`
Archives the redundant copies in place; returns the count archived (or that
*would* be, when `apply=False`). Writes a `.bak` backup + `job_archived` log
entries only when there's something to archive. Applied rows are never touched.

#### `main() -> int`
Argparse `--apply` / `--include-ready`. Previews with per-company counts, then
archives on `--apply`.

---

## `scripts/scan_company_overflow.py`

**Role.** Caps how many **active rows** any one company holds in the pipeline,
keeping its best by composite and archiving the overflow. Default is dry-run;
`--apply` archives; `--cap N` overrides `MAX_ACTIVE_JOBS_PER_COMPANY`;
`--include-ready` also sweeps `cover_letter_ready`. Also runs automatically
(apply mode) at the end of every real crawl, **last** of the three sweeps, so it
sees the rows that crawl just added.

Exists because a widened gate can dump one company's whole board in at once —
a single run added 228 Databricks rows, leaving that company holding 19% of
every active row. Steady-state intake is a handful per company per crawl, so
this is a **stock** problem, not a flow problem: bound the standing inventory
rather than block intake.

**Not a company throttle.** `config.company_block_reason` /
`MAX_ACTIVE_APPS_PER_COMPANY` remain the only rule for whether a company can be
*applied to*. This bounds stored inventory; that bounds in-flight applications.
See the two-limits table in `CLAUDE.md`'s Company-filter SSOT.

**Why no age rule.** "Older / lower fit" is one ordering, not two: velocity (10)
and freshness (8) are already 18 of the composite's 130 points, so a stale
posting sinks by itself. An explicit age rule would double-count time and could
let a fresh weak posting evict an older strong one. Cycling falls out of
re-running: as top rows are applied to or expire, slots free and the next
crawl's arrivals take them.

### Module-level constants

| Name | Purpose |
|---|---|
| `ARCHIVE_REASON` | `"company inventory cap (kept top {cap} by composite)"` — formatted with the active cap, written to `archived_reason` + the log detail. |
| `_DEFAULT_STATUSES` | `{active}` — the statuses swept unless `--include-ready`. |

### Functions

#### `find_overflow(jobs, statuses, cap, co_by_id) -> list[dict]`
Groups in-scope rows by company, ranks each group by `composite_score`, and
returns everything past `cap`. A company at or under the cap contributes
nothing.

#### `archive_company_overflow(apply=True, cap=None, include_ready=False, verbose=False) -> int`
Archives the overflow in place; returns the count archived (or that *would* be,
when `apply=False`). Writes a `.bak` backup + `job_archived` log entries **only
when there's something to archive**, so a no-op call touches nothing. Shared by
the CLI and the crawl's end-of-run auto-sweep.

#### `main() -> int`
Argparse `--apply` / `--cap` / `--include-ready`. Previews with per-company
counts, then archives on `--apply`.

---

## `scripts/resync_tracker_country.py`

**Role.** Retroactive sweep for the stored `country` field on
`application_tracker.json` rows. `update_status.log_application` stamps
`country = derive_country(location)` at apply time, so the value is correct
*when written* — but it's a **snapshot**, and `derive_country` keeps getting
sharper (US state names, Canadian province codes, IE/CA-before-US ordering).
Each such improvement leaves already-logged rows holding a stale verdict. This
is the tracker-side parallel of `scan_foreign_locations.py`: run it after
changing `geography.py`. Default is dry-run; `--apply` writes. On a normal run
it finds zero.

Nothing currently *reads* the field — `generate_cl.js` re-derives from
`location` via the `geography.py` subprocess, so a stale value can't mis-stamp a
work-permit paragraph. It's reporting/analysis surface, where a wrong country
silently skews any per-geography read of the tracker.

### Functions

#### `find_stale(apps) -> list[tuple[dict, str, str]]`
Returns `(app, stored, fresh)` for every row whose stored `country` disagrees
with a fresh `derive_country(location)`. A row with no stored country counts as
stale.

#### `resync_country(apply=True, verbose=False) -> int`
Rewrites stale values in place; returns the count corrected (or that *would* be,
when `apply=False`). Writes a `.bak` backup **only when there's something to
change**, so a no-op run touches nothing. Emits no process-log entry — it
corrects a derived cache to match the SSOT rather than changing an
application's real-world state.

#### `main() -> int`
Argparse `--apply`. Previews via `resync_country(apply=False, verbose=True)`,
then writes on `--apply`.

---

## `scripts/scan_stale_jobs.py`

**Role.** Expire jobs that have sat un-applied in the pipeline too long — a row
whose ingest timestamp (`date_found`) is older than `config.PIPELINE_EXPIRY_DAYS`
(45) and that is still `active` / `cover_letter_ready` auto-archives with reason
`stale_pipeline`. Age is measured from `date_found` (always present, = "how long
it's been ours to act on"), not `date_posted` (source-supplied, often null). This
is distinct from `STALENESS_TIERS` (scoring only) and `auto_age_application`
(ages applications). Applied rows are never swept here. Default is dry-run;
`--apply` archives. Also runs automatically (apply mode) in two places, so the
sweep needs no cron: at the end of every real crawl via `crawl.crawl` →
`archive_stale_jobs`, and on every `/today` render via
`serve.apply_stale_job_check` (an at-least-daily cadence).

### Module-level constants

| Name | Purpose |
|---|---|
| `ARCHIVE_REASON` | `"stale_pipeline"` — written to `archived_reason`. |
| `_DEFAULT_STATUSES` | `{active, cover_letter_ready}` — the statuses swept unless `--include-applied`. |

### Functions

#### `_job_age_days(job) -> int | None`
Days since `date_found` (via `config.days_since` on the `YYYY-MM-DD` prefix).
Returns `None` when the timestamp is missing/unparseable, so such a row is never
swept.

#### `is_stale(job) -> bool`
SSOT predicate: `_job_age_days(job)` is not `None` and `> PIPELINE_EXPIRY_DAYS`.

#### `find_stale(jobs, statuses) -> list[dict]`
The in-scope jobs (status in `statuses`) that are stale.

#### `archive_stale_jobs(apply=True, include_applied=False, verbose=False) -> int`
Archives stale un-applied jobs in place; returns the count archived (or that
*would* be, when `apply=False`). Writes a `.bak` backup + `job_archived` log
entries **only when there's something to archive**. Shared by the CLI and the
crawl's end-of-run auto-sweep.

#### `main() -> int`
Argparse `--apply` / `--include-applied`. Previews via
`archive_stale_jobs(apply=False, verbose=True)`, then archives on `--apply`.

---

## `scripts/cleanup_staged_jd.py`

**Role.** One-off cleanup script for `data/email_staged.json` rows whose
`jd_text` contains LinkedIn's similar-jobs / expired-job landing page text
rather than a real JD body. The current `linkedin_fetch._fetch_jd_text`
classifies these correctly (returns `reason="expired"`); this script
cleans up rows fetched **before** that detection landed.

After running, the affected rows have empty `jd_text`, the "Fetch JD"
button re-appears in the `/today` UI, and the next per-row fetch
classifies them correctly.

### Module-level constants

| Name | Purpose |
|---|---|
| `STAGED_PATH` | `data/email_staged.json`. |
| `CORRUPTION_MARKERS` | Tuple of phrases (`"Sign in to set job alerts for"`, `"Get notified when a new job is posted"`, `"You've viewed all jobs for this search"`) that appear only on LinkedIn's landing pages. Match-any. |

### Functions

#### `looks_corrupted(jd_text: str) -> bool`
Returns `True` if any `CORRUPTION_MARKERS` phrase is in `jd_text`.

#### `main() -> None`
Argparse: `--dry-run`. Loads staged rows, filters by `looks_corrupted`,
prints the first 5 matches, and (unless `--dry-run`) clears `jd_text`
on every match and persists.

---

## `scripts/backfill_target_boards.py`

**Role.** One-time pass over `data/job_pipeline.json` to discover ATS
boards from already-ingested apply URLs and append them to
`data/target_boards.json`. Was needed because the ATS auto-detection in
`ingest.py` and `crawl.py` was added after the pipeline already had
hundreds of jobs. Safe to re-run — existing `(ats, slug)` pairs are
deduped.

### Functions

#### `main() -> None`
Argparse: `--dry-run`. Pipeline:

1. Load pipeline + target_boards.
2. Build a `{(ats, slug)}` set of already-known boards.
3. Iterate jobs, run `crawl.detect_ats(apply_url)` on each, group new
   discoveries by `(ats, slug)`, keep up to 2 example URLs per group for
   debugging.
4. Print discoveries grouped by ATS.
5. On `--dry-run`, exit. Otherwise append new entries with
   `added=today()`, `added_via="backfill_pipeline"` and save.

---

## `scripts/discover_boards_from_careers.py`

**Role.** Pulls ATS boards out of company careers pages. For each company
in `company_registry.json`, fetches the `job_portal_url` (or skips to an
API probe if the URL is missing) and applies a five-strategy detector to
find the underlying Greenhouse / Lever / Ashby slug. Strategies 4 and 5
do a live API hit before recording so we never store an unverified
`(ats, slug)` pair.

Writes diagnostic records to `data/board_discovery_log.jsonl` so
"why didn't X get discovered" is auditable after the fact without
re-running the scrape.

### Module-level constants

| Name | Purpose |
|---|---|
| `BOARD_DISCOVERY_LOG` | `data/board_discovery_log.jsonl`. |
| `HEADERS` | Chrome user-agent. |
| `REQUEST_DELAY_S` | 0.8 — pacing between careers-page fetches (different host each time). |
| `API_DELAY_S` | 0.3 — pacing between ATS API validation calls (three shared hosts). |
| `PROXY_PARAMS` | `{"gh_jid": "greenhouse", "ashby_jid": "ashby", "lever_jid": "lever"}` — query params that betray which ATS a careers proxy fronts. |
| `PROXY_PARAM_RE` | Compiled regex hitting any `PROXY_PARAMS` key. |

### Functions

#### `slug_from_name(name: str) -> str`
Best-guess slug: lowercase + alphanumeric only. Catches the common case
where the slug matches the company name (`stripe`, `databricks`, `lyft`)
but misses legal-name / rebrand cases (e.g. DoorDash's `doordashusa`).

#### `validate_ats_slug(ats: str, slug: str) -> bool`
Hits the appropriate ATS public API and returns `True` only if the
response has at least one job. Skips known-unsupported ATSes. The Ashby URL
and response key must match `crawl.fetch_ashby` — see the warning in that
function's entry.

#### `_log(record: dict) -> None`
Appends a JSON line to `BOARD_DISCOVERY_LOG`. Best-effort; never raises.

#### `api_probe_only(company_name: str) -> tuple[tuple[str, str] | None, dict]`
Used when the company has no `job_portal_url`. Probes all three
supported ATSes with `slug_from_name(company)` and returns the first
that validates, plus a diagnostic dict.

#### `detect_in_careers_page(url: str, company_name: str) -> tuple[tuple[str, str] | None, dict]`
Five-strategy detector applied to the careers page in order, cheapest first:

1. **Redirect** — `detect_ats(resp.url)` (the resolved URL after redirects).
2. **Tag attributes** — `<a href>`, `<iframe src>`, `<script src>` each checked through `detect_ats`.
3. **Raw HTML** — run `detect_ats` against the response body text.
4. **Proxy param + validated slug** — if the body contains `gh_jid=` / `ashby_jid=` / `lever_jid=`, take that as a hint, guess the slug from the company name, and validate via `validate_ats_slug` before recording.
5. **API probe** — blindly try all three ATSes with the guessed slug.

Returns `(ats_info_or_None, diagnostic_dict)`. The diagnostic carries a
`reason` field (`match_redirect`, `match_a_href`, `match_iframe_src`,
`match_script_src`, `match_raw_html`, `match_proxy_validated`,
`match_api_probe`, `no_ats_found`, `exception`, `http_error`) which is
written to the log.

#### `main() -> None`
Argparse: `--dry-run`, `--limit N`, `--company NAME`, `--verbose`.

Pipeline:

1. Load registry + existing target_boards.
2. Cheap early-skip: if a company already has any board in target_boards
   (matched on lowercased name), skip it.
3. For each remaining company: full careers-page scrape if
   `job_portal_url` is set, otherwise `api_probe_only`.
4. Log every diagnostic to `BOARD_DISCOVERY_LOG`.
5. Print summary (scanned, discovered, already known, no-match, fetch-failed).
6. On `--dry-run`, exit. Otherwise append discoveries with
   `added=today()`, `added_via="careers_page_scrape"` and save.
