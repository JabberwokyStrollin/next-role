# next-role — Conventions for Claude sessions

This file holds project-specific rules that override default behavior. Read
it before you change scoring, ranking, pre-filter, or anything documented
in `ARCHITECTURE.md` / `DATA.md`.

## Documentation parity

Four docs in this repo describe the codebase; their accuracy depends on
staying in sync with the code.

- `README.md` — overview, daily workflow, project structure, cost reference
- `SETUP.md` — install steps, env vars, `profile/` contents, crawl config
- `ARCHITECTURE.md` — per-script reference (every function in every script)
- `DATA.md` — schema reference (every field of every file under `data/`)

**Code changes ship with doc changes in the same commit.** When you change
something below, update the matching doc(s) before declaring the task done.

| Code change | Doc(s) to update |
|---|---|
| Add / remove / rename a function, method, class, or module-level constant | `ARCHITECTURE.md` |
| Add a new script under `scripts/` (or rename one) | `ARCHITECTURE.md` (new section) + `README.md` "Project structure" tree |
| Add / remove / rename a field on a record in `data/*.json` | `DATA.md` |
| Add / change a JSON `event_type`, pipeline `status`, or other enum value | `DATA.md` |
| Add a new file under `data/` | `DATA.md` (new section); also `README.md` if operator-relevant |
| Change a CLI flag, web-UI route, or daily-workflow step | `README.md` |
| Change prerequisites, env vars, or `profile/` structure | `SETUP.md` |
| Change a scoring weight, `native_max`, or SSOT rule | This file (`CLAUDE.md`) + `ARCHITECTURE.md` (`config.py` section) |
| Change the Claude model used by any script | `README.md` (cost reference) + `ARCHITECTURE.md` (script section) |
| Remove or deprecate a feature | Every doc that mentions it — see verification below |

### Verification before declaring done

After the code + doc edits, grep the docs for any symbol you renamed or
removed. From the repo root:

```bash
grep -rn "<old_symbol_or_field_name>" README.md SETUP.md ARCHITECTURE.md DATA.md CLAUDE.md
```

If anything still references the old name, update or delete it.

### Test of fitness

If a developer only read the docs (never the code), would they get an
accurate picture? If no, the doc change isn't done.

If you can't decide whether a change warrants a doc update, the answer
is yes — bias toward updating.

## Scoring SSOT — single source of truth

The composite ranking system has exactly two scoring functions and three
canonical sources of truth for their inputs. **Never duplicate the values
in another file.** If you need a denominator, weight, or rule, import it
from one of these.

### Two scoring profiles, one canonical location

| Profile | Canonical function | Ceiling | When to use |
|---|---|---|---|
| **Full composite** | `composite_score(job, company)` | `COMPOSITE_MAX` (130) | Apply-time ranking; cover-letter selection; anywhere the operator is about to act on a researched job. Requires `company` argument — needs sponsorship + remote. |
| **Pre-research composite** | `composite_score_pre_research(job)` | `PRE_RESEARCH_MAX` (100) | Ranking stub companies for the research queue. Zeros out sponsorship + remote so stub defaults can't bias the order. **Never** use for apply-time decisions — sponsorship is too important to ignore there. |

| Concern | Canonical location | How to read it |
|---|---|---|
| Component weights (both profiles) + display denominators | `scripts/config.py:COMPONENTS` + `COMPOSITE_MAX` + `PRE_RESEARCH_MAX` | `from config import COMPONENTS, COMPOSITE_MAX, PRE_RESEARCH_MAX` |
| Title → seniority cap | `scripts/config.py:_SENIORITY_BUCKETS` (via `title_seniority_cap()` / `apply_title_cap()`) | `from config import apply_title_cap` |
| Banking rank suffix normalization | `scripts/config.py:strip_banking_rank()` (+ `_BANKING_RANK_RE`) | `from config import strip_banking_rank` |
| Stack keyword scores + stack max + pre-filter title/location lists | `profile/stack_keywords.yaml` | loaded once by `_load_stack_keywords()` and `load_crawl_config()` |
| Claude's native output ranges (seniority 0-25, domain 0-20) | `profile/scoring_rubric.md` | mirrored in `COMPONENTS[k].native_max`; update both together |
| Research-queue minimum score | `scripts/config.py:RESEARCH_QUEUE_MIN_SCORE` | `from config import RESEARCH_QUEUE_MIN_SCORE` |
| Active target geographies (the country toggle) | `scripts/geography.py:TARGET_COUNTRIES` (re-exported by config) | `from config import TARGET_COUNTRIES` |
| US-role sponsorship substitution | `scripts/config.py:US_SPONSORSHIP_SCORE` | `from config import US_SPONSORSHIP_SCORE` |
| Visa paragraph for an ambiguous (`OTHER`) location | `scripts/config.py:COVER_LETTER_FALLBACK_COUNTRY` | `from config import COVER_LETTER_FALLBACK_COUNTRY` |
| Free-text location → country code | `scripts/geography.py:derive_country()` (re-exported by config) | `from config import derive_country` |

### Rules

1. **Never define a parallel scoring function** anywhere outside
   `scripts/config.py`. There is exactly one `composite_score` and
   exactly one `composite_score_pre_research`. A duplicate copy silently
   falls behind config.py whenever a weight changes.

2. **Never inline a partial composite** for sort order or display, even
   "just to skip the company lookup." If sponsorship + remote are at
   stub defaults, that's what `composite_score_pre_research` is for —
   use it instead of hand-rolling a subset of the full composite. If you
   need to sort the apply queue, do:
   ```python
   co_by_id = load_companies_by_id()
   sorted_jobs = sorted(jobs, key=lambda j: composite_score(j, co_by_id.get(j.get("company_id"))), reverse=True)
   ```
   To sort the research queue:
   ```python
   sorted_jobs = sorted(jobs, key=composite_score_pre_research, reverse=True)
   ```

3. **Never hardcode a score denominator** in display code. No `/35`,
   `/130`, `/100`, `f"Stack X/25"`, etc. Always read from
   `COMPONENTS[k].native_max` (when showing the stored value),
   `COMPONENTS[k].weight` (contribution to full composite),
   `COMPONENTS[k].pre_research_weight` (contribution to pre-research
   composite), `COMPOSITE_MAX`, or `PRE_RESEARCH_MAX`.

4. **Cover-letter generation only triggers from the post-research full
   composite ranked queue.** Stub companies should be researched first via
   `--research-queue` before they enter the apply path. The `/today`
   apply queue and `run.py:generate_cover_letters` both rank by
   `composite_score(job, company)`; never swap that for the pre-research
   variant in apply-time surfaces.

5. **Pre-filter is intentionally separate.** `scripts/crawl.py:pre_filter`
   and `scripts/prefilter_staged.py:pre_filter_relaxed` run BEFORE any
   Claude calls — they MUST NOT call `composite_score`,
   `composite_score_pre_research`, or any function that requires Claude/
   research output. Doing so would multiply API costs by ~1000x (raw
   aggregator output vs the few that pass filtering). The pre-filter has
   its own SSOT in `profile/stack_keywords.yaml`.

6. **Extending the composite:** add a new key to `COMPONENTS` with both
   a `weight` (full) and a `pre_research_weight` (set to 0 if the signal
   isn't available before research) AND a new line in *both* scoring
   functions' `raw` dict. Don't add code in other files that reaches
   around the SSOT.

7. **Tuning a weight:** edit `COMPONENTS` only — both profiles live
   there. Display denominators auto-update because surfaces read from
   `COMPONENTS[k]` / `COMPOSITE_MAX` / `PRE_RESEARCH_MAX`.

8. **Tuning Claude's output range** (e.g. changing seniority from /25
   to /30): edit `profile/scoring_rubric.md` AND `COMPONENTS["seniority"].native_max`
   in lockstep. The rubric tells Claude the range; `native_max` tells the
   composite math how to multiply it (for both profiles).

9. **Moving the target seniority band takes THREE edits, not one.** The band
   is currently **Senior** (`_SENIORITY_BUCKETS` bucket A/25; Staff, Lead,
   Architect and plain unprefixed engineer titles at B/20; Principal at D/0).
   To move it you must change all of:

   1. `_SENIORITY_BUCKETS` — the per-title **ceiling**.
   2. `profile/stack_keywords.yaml` `seniority_titles` / `title_exclude` — what
      **enters** the pipeline at all.
   3. `profile/scoring_rubric.md` "Seniority Alignment" — what Claude actually
      **scores highly**.

   Editing only (1) does almost nothing, and this is the trap: the cap is a
   ceiling, not a score. When the rubric read "score how Staff-level the work
   is" with a −5 penalty for Senior-scoped JDs, Senior roles averaged ~9.7/25 —
   nowhere near even the old 15 cap — so raising their ceiling to 25 changed
   essentially nothing until the rubric was rewritten to score senior-IC fit.
   Whatever the rubric rewards is the real target band.

   Retuning also only affects **new** ingests. Existing rows keep the old cap
   until `rescore_all.py --stack-only` re-applies it mechanically (free, from
   `seniority_raw`).

### Geography / country toggle

**Geography SSOT lives in `scripts/geography.py`** — a dependency-free module (no
API key, no yaml) that holds `derive_country`, `location_passes`,
`is_remote_role`, `names_foreign_location`, `TARGET_COUNTRIES`,
`REMOTE_ONLY_SOURCES`, and all the location token lists. `config.py`
**re-exports** them, so `from config import derive_country` etc. keeps working
everywhere. The module is dependency-free for one reason: the Node cover-letter
generator can't import Python, so it calls `python scripts/geography.py
"<location>"` (prints `CA`/`IE`/`US`/`OTHER`) instead of carrying a parallel JS
copy — that copy is what kept drifting (California, Galway, Toronto). **There is
exactly one country derivation; never reintroduce a second.**

The operator is a **US citizen**, so US roles need no sponsorship; **Ireland**
does and is kept on as a relocation target. The whole feature hangs off
`geography.TARGET_COUNTRIES` (currently `frozenset({"IE","US"})`). When a code is
absent its branches never fire and the remaining countries' behavior is
byte-identical.

**Canada was removed 2026-10-03** — the operator pivoted to a primarily
US-remote search after Canadian employers went unresponsive once sponsorship was
disclosed. `CA` still *derives*; it is simply not targeted. Two asymmetries
follow and both are deliberate: **US is remote-only** (`US_ACCEPTED_WORK_MODELS`
is `{"remote"}`) while **Ireland accepts any work model** (a relocation target —
an office requirement there is irrelevant).

**Changing `TARGET_COUNTRIES` is never a one-line change.** The constant drives
the gates and the ranking, but four things sit outside it and must move
together: the YAML `location_allow` allowlist, `APPLY_QUEUE_COUNTRY_QUOTAS` (+
its `APPLY_QUEUE_BACKFILL_COUNTRY`), `COVER_LETTER_FALLBACK_COUNTRY` if the
fallback market is the one being removed, and a **retroactive sweep** —
`scripts/scan_geography_policy.py --apply` — because the gate blocks future
ingest, not the rows already stored. Country is **derived on the fly** from `location`
via `derive_country` (→ `CA`/`IE`/`US`/`OTHER`) — no stored field anywhere in
the pipeline, with **one exception**: `application_tracker.json` rows carry a
`country` *snapshot* stamped by `update_status.log_application` at apply time.
Nothing reads it (it's reporting surface — `generate_cl.js` re-derives from
`location`), but it goes stale whenever `derive_country` sharpens, so **any
change to `geography.py` needs a `scripts/resync_tracker_country.py --apply`
sweep** — the tracker-side parallel of the `scan_foreign_locations.py`
obligation below. `derive_country` collects matches in IE > CA > US order and
then returns **the first one that is in `TARGET_COUNTRIES`**, falling back to the
first match when none is enabled. So a combined posting resolves to the
sponsorship-bearing country *among the enabled ones*, and with everything
enabled the result is byte-identical to the old fixed precedence. **Keep the
enabled-preference step.** A frozen CA-before-US order misfires the moment one
side is switched off: when Canada was dropped, every combined "Remote, Canada;
Remote, United States" posting resolved to the dead country and was swept — 13
active, fully US-remote roles that the operator had just pivoted *toward*. It
never uses a bare `"us"` substring (would match "houston"). Two-letter region
*codes* (CA provinces `ON`/`BC`/…, US **state codes**) are matched only in an
anchored "City, XX" form
(`_has_region_code`, US state codes omitting the `in`/`de`/`co` country-code
collisions); Canada is detected by name / Canadian city / **province code**
("London, ON" → CA), so the bare `"CA"` code resolves to **California (US)**,
not Canada. A code that is also an English word in the `", XX "` shape goes in
`_AMBIGUOUS_WORD_CODES` and is then only matched at the **end** of the location
— currently just `"or"`, because `"… BC, or NS Only"` read as **Oregon** and
derived a Canada-only posting as US. Don't solve that class by deleting the code
(as `in`/`de`/`co` were): `"Portland, OR"` is real and common.

The IE/CA **city** tokens have the mirror-image problem: Dublin, Galway,
Limerick, Vancouver and Waterloo are also US places. A city directly pinned to a
US state (`"Dublin, OH"`, `"Vancouver, Washington"`) is removed by
`_US_PINNED_CITY_RE` before the IE/CA tokens are tested, so it derives US; a bare
`"Dublin"` still derives IE. Before that, `"Dublin, OH"` resolved to IE (tested
first, and enabled). When adding an IE/CA city token, add it to
`_IE_CITY_TOKENS` / `_CA_CITY_TOKENS`, not to the country-marker tuple, so it
gets the same protection.

Spelled-out **US state names** are separately matched on a word boundary
anywhere in the location (`_US_STATE_NAMES` / `_US_STATE_NAME_RE`) — codes alone
aren't enough, because US listings routinely name only the state with no country
and no "City, XX" pair ("Florida", "Remote - New York"). **Keep this list
complete when touching US detection.** While `"california"` was the only state
name token, every other state resolved to `OTHER`, and OTHER is *not* a harmless
default — it silently inverts three US behaviors at once: the
`OTHER → COVER_LETTER_FALLBACK_COUNTRY` cover-letter fallback stamps a
**work-permit paragraph for the wrong country onto a US role**,
`composite_score` skips the `US_SPONSORSHIP_SCORE` substitution, and
`ingest.ingest_job` skips the US exemption from the no-sponsorship discard. A
gap in US detection therefore reads as a cover-letter bug, a ranking bug, and a
false-discard bug simultaneously.

1. **The US sponsorship substitution lives ONLY in `composite_score`.** For a
   US-derived role (and only when `"US" in TARGET_COUNTRIES`), the canonical
   `composite_score` substitutes `US_SPONSORSHIP_SCORE` (native 0-15) for the
   company `sponsorship_score`. It is **15 — the full native max — so US roles
   carry no handicap**, which is simply accurate: sponsorship is a non-question
   for a citizen, and US and Irish roles compete on stack, seniority and
   freshness alone. It was `3` while the US sat behind Canada as a stop-gap (a
   deliberate thumb on the scale); the *mechanism* is unchanged, only the value,
   and any value below 15 reintroduces a tilt toward Ireland. It is **not** a
   new component and **not** a parallel composite — it's a country-conditional
   on the existing `sponsorship` input, inside the one canonical function. Tune
   via `US_SPONSORSHIP_SCORE` only (set to 0 for "zero added from sponsorship").
   `composite_score_pre_research` is untouched (already zero-weights
   sponsorship), so research-queue ranking stays country-agnostic. When US is
   off, the branch never fires and other countries' composites are
   byte-identical to before.

2. **`config.location_passes` removes rows the operator can't take** — a
   pure-string, pre-filter-safe (no-Claude) **subtractive** gate layered AFTER
   the YAML `location_allow` allowlist. Three cases: **US** rows are removed
   unless US is enabled AND the role isn't office-bound. A remote marker in the
   location passes immediately per `config.is_remote_role` (the SSOT remote
   check, **source-aware**: a region-only US location like "USA" counts as
   remote from a remote-only board in `REMOTE_ONLY_SOURCES`, but an ATS-board US
   role needs an explicit marker); otherwise the **JD body** decides via
   `geography.names_office_requirement(jd_text)`. Passing `jd_text=None` keeps
   the old strict "explicit marker required" rule, so callers opt in and none
   widens silently. **CA/IE** pass **iff enabled in `enabled_countries`** —
   relocation targets, so no work-model gate applies there, but the country must
   still be switched on. That branch returned `True` unconditionally until
   Canada was dropped, which meant removing a code from `TARGET_COUNTRIES` would
   have gated nothing here and the rows would have kept flowing through both
   pre-filters and `ingest.ingest_job`. **Any country branch must consult the
   enabled set.**
   **OTHER** rows are removed if `names_foreign_location` matches — a remote role
   pinned to a non-target region ("Remote - India", "European Union (Remote)")
   wants a candidate based there, so it's dropped; "Worldwide"/"Americas"/bare
   "Remote" pass (`_FLEXIBLE_LOCATION_TOKENS` win before `_FOREIGN_LOCATION_TOKENS`,
   which is operator-editable). Expanding `_FOREIGN_LOCATION_TOKENS` needs a
   retroactive sweep of already-ingested rows: `scan_foreign_locations.py`
   (dry-run default, `--apply`), which also runs automatically at the end of
   every real crawl via `archive_foreign_pinned` — parallel to
   `scan_no_sponsorship.py`. Called by `crawl.pre_filter`,
   `prefilter_staged.pre_filter_relaxed`, and `ingest.ingest_job` (so a manual
   paste is gated too). `location_passes` only ever subtracts.

   **Positive gate composes two SSOTs.** A row clears the pre-filter's positive
   location check if the YAML `location_allow` matches (remote / flexible /
   region terms) **OR** `derive_country(location)` is in `TARGET_COUNTRIES` — so
   target cities the YAML doesn't enumerate ("Galway", "Montreal", province
   codes) aren't dropped, without duplicating `derive_country`'s knowledge in the
   YAML. `derive_country` is pure-string (no Claude), so it's pre-filter-safe.
   Then `location_passes` subtracts (US office-bound, foreign-pinned reject).

## Work-model screen (SSOT)

Whether a US role is remote, hybrid, onsite, or simply doesn't say. Two-stage by
design, because the location field is not where most employers put this.

| Concern | Canonical location |
|---|---|
| Valid values | `scripts/config.py:WORK_MODELS` (`remote`/`hybrid`/`onsite`/`unstated`) |
| Cheap string pre-screen (JD text) | `scripts/geography.py:names_office_requirement` (+ `_OFFICE_REQUIREMENT_RE` / `_OFFICE_NOISE_RE`), consumed only by the US branch of `location_passes` |
| Accurate classification | Sonnet in `score_jd.py` (rubric "Work model" section), returned on the **existing** scoring call |
| Resolution (Claude + location shortcut) | `scripts/config.py:classify_work_model` |
| Policy: which models are acceptable | `scripts/config.py:US_ACCEPTED_WORK_MODELS` (currently `{"remote"}`) |
| Retroactive sweep after narrowing it | `scripts/scan_geography_policy.py` (dry-run default, `--apply`) |
| Ingest discard | `scripts/config.py:work_model_discard_reason`, called in `ingest.ingest_job` after `score_jd` |
| Stored value | the job's `job_type` field (replaced the old `remote`/`unknown` guess) |

### Rules

1. **Same division of labor as the gov screen.** Claude *describes* what the JD
   says; Python owns *what to do about it*. Never move the accept/reject
   decision into the rubric.

2. **The pre-screen is high-recall on purpose.** `names_office_requirement`
   returning `None` means "no office evidence in the text", **never** "confirmed
   remote". A missed pattern costs one scoring call; a false positive silently
   drops a good role. Tune it in that direction.

3. **`unstated` is not `onsite`.** Keep them distinct **as values**, always.
   Measured across 14 real boards, the old explicit-remote-marker allowlist
   dropped 939 US title-passing roles and only ~43% of them actually stated an
   office requirement; ~43% said nothing at all, and a sampled quarter of
   *those* were remote-eligible.

   `unstated` was removed from `US_ACCEPTED_WORK_MODELS` on 2026-10-03 at the
   operator's explicit direction, as part of the pivot to a primarily US-remote
   search — they were told the measurement above and chose a
   confirmed-remote-only queue anyway. So this is a **deliberate** acceptance of
   that recall cost, not the accident the rule originally guarded against. Two
   things still hold and must not be eroded:

   - **Don't fold `unstated` into `onsite`.** The two staying separate *values*
     is exactly what makes this a one-line policy change rather than a
     re-detection project; collapsing them would make the decision irreversible.
   - **Narrowing costs a Sonnet call per discarded role.** The work model is an
     output of the scoring call, so an `unstated` US role is rejected only after
     it has been paid for. If crawl spend rises or the queue starves, adding
     `"unstated"` back is the first lever.

4. **`work_model` must stay on the existing `score_jd` call.** It is free in
   token terms only because the JD is already in that prompt. A separate
   classification call would double the token spend for one enum.

5. **US-only policy.** CA/IE are relocation targets, so an office requirement is
   irrelevant there — `work_model_discard_reason` returns `None` for them. Don't
   generalize the gate to all countries.

6. **Tuning:** edit `US_ACCEPTED_WORK_MODELS` only — it is `{"remote"}` now;
   add `"unstated"` back for the higher-recall behavior, or `"hybrid"` to accept
   a commute. The detection layers below it don't change.

   **Narrowing it needs a retroactive sweep; widening it needs a ledger reset.**
   The gate runs at ingest, so existing rows keep their old verdict either way:
   narrowing leaves now-unacceptable rows active (`scan_geography_policy.py
   --apply`), and widening leaves previously-rejected URLs sitting in the
   discard ledger where the crawl will keep skipping them
   (`discard_ledger.py --reason <code> --apply`). Treat whichever applies as
   part of the change, not as follow-up.

## Applied-role suppression (SSOT)

Employers re-list the same opening under fresh URLs — NetApp re-posted one role
43 times in three weeks. Because velocity + freshness are 18 of the composite's
130 points, each re-post outranks the copy that was actually applied to, and
under country quotas it consumes a scarce daily slot.

| Concern | Canonical location |
|---|---|
| "Already applied to this role?" | `scripts/config.py:already_applied_block_reason()` |
| Role identity for the check | `scripts/config.py:find_duplicate_application()` (company + normalized title, any listing) |
| Statuses that do NOT count as applied | `scripts/config.py:DUPLICATE_CHECK_IGNORED_STATUSES` |

### Rules

1. **Apply-time only**, parallel to `company_block_reason` and
   `gov_screen_block_reason`. The job stays in the pipeline and on `/job/<id>`;
   it's only kept out of the apply queue.

2. **Never suppress silently.** Both surfaces count these separately from the
   company throttle and show the count, because "already applied" is the
   suppression an operator most often wants to inspect.

3. **`withdrawn` does not mean applied.** In this operator's workflow it has
   only ever meant a mis-clicked "Mark Applied" — there was no undo before
   `update_status.py revert`. Suppressing on it hid roles that were never
   applied to. If genuine withdrawals ever start happening, use `revert` for
   mis-clicks and drop `withdrawn` from
   `DUPLICATE_CHECK_IGNORED_STATUSES` — don't re-conflate the two.

4. **`revert` is an undo, not a status.** It deletes the application row and
   returns the job to `active`; `cmd_status` transitions are for real outcomes.
   The deletion is safe because it's logged as `application_reverted`, and the
   tracker is reconstructable from `process_log.json`.

## Apply-queue ordering SSOT

There is exactly **one** function that orders apply surfaces:
`scripts/config.py:apply_queue_order(jobs, co_by_id)`. It **reorders and never
filters** — removal stays with `company_block_reason` / `gov_screen_block_reason`,
which the surfaces apply before calling it.

| Concern | Canonical location |
|---|---|
| Apply-surface ordering | `scripts/config.py:apply_queue_order()` |
| Per-country daily target mix | `scripts/config.py:APPLY_QUEUE_COUNTRY_QUOTAS` (`{"IE":4,"US":8}`) |
| Who absorbs an unfilled quota | `scripts/config.py:APPLY_QUEUE_BACKFILL_COUNTRY` (`"US"`) |
| Company spread inside the bubbled block | `scripts/config.py:APPLY_QUEUE_MAX_PER_COMPANY` (2) |
| Daily goal | `scripts/config.py:DAILY_APPLICATION_GOAL` — **derived** from the quotas |

### Rules

1. **Surfaces must call `apply_queue_order`, never sort by `apply_rank_score`
   themselves.** `serve.render_cover_letters_body` and
   `run.generate_cover_letters` both go through it; a local sort would shape one
   surface and not the other.

2. **Quotas bubble, they don't filter.** The top N per country are moved to the
   head; everything else follows *beneath, in pure rank order*. Nothing is hidden
   or truncated, so the full ranking is always still reachable by scrolling.
   This is equally true of the backfill pass — a backfilled role was always
   already in the queue, just below the fold.

   **An unfilled quota transfers to `APPLY_QUEUE_BACKFILL_COUNTRY`** via a
   second pass, so the block still reaches `DAILY_APPLICATION_GOAL` whenever the
   inventory exists. Ireland's inventory is thin and varies day to day (39
   active rows against 99 US at the time of writing), so a shortfall is the
   normal case, not the exception — without backfill a one-Irish-role day
   shrank the block to 9 and pushed the operator into the unshaped tail to find
   their remaining target. Set it to `None` to restore the plain
   "shrink the block" behavior.

3. **`APPLY_QUEUE_COUNTRY_QUOTAS = None` restores pure ranking**, byte-identical
   to the pre-quota behavior, with no code change. Keep that path working — it's
   the whole reason the shaping is a wrapper rather than a rewrite of
   `apply_rank_score`.

4. **The per-company cap is what actually diversifies.** Quotas alone don't:
   one company with deep inventory can fill an entire country's allocation on
   composite alone. `APPLY_QUEUE_MAX_PER_COMPANY` applies **only** within the
   bubbled block, never to the tail — but it **spans both passes**, sharing one
   set of counters. A backfill that re-counted from zero would hand the whole
   Irish shortfall to the single deepest-inventory US employer, which is the
   exact concentration the cap exists to prevent.

5. **Don't hardcode the daily goal.** `DAILY_APPLICATION_GOAL` is computed from
   the quotas so the target and the queue shape can't drift; it falls back to
   `DAILY_APPLICATION_GOAL_DEFAULT` under pure ranking.

## Company-filter SSOT — single source of truth

There is exactly **one** rule for "should this company be hidden from apply
surfaces". It lives in `scripts/config.py:company_block_reason()`, alongside
the constants `MAX_ACTIVE_APPS_PER_COMPANY` and `IN_FLIGHT_STATUSES`.

| Concern | Canonical location | How to read it |
|---|---|---|
| "Hide this company right now?" predicate | `scripts/config.py:company_block_reason()` | `from config import company_block_reason` |
| Concurrent-application limit per company | `scripts/config.py:MAX_ACTIVE_APPS_PER_COMPANY` | same import |
| What "in-flight" means | `scripts/config.py:IN_FLIGHT_STATUSES` (frozenset) | same import |
| Employer-stated application limit (detection) | `scripts/config.py:detect_application_limit()` | called by `inbox_scan.apply_application_limit` |
| Employer-stated application limit (timer) | `scripts/config.py:record_company_hold()` → `data/company_holds.json`; read by `company_block_reason` | `load_json(COMPANY_HOLDS_PATH)` |
| **Stored-inventory** ceiling per company | `scripts/config.py:MAX_ACTIVE_JOBS_PER_COMPANY` (enforced by `scan_company_overflow.py`) | a different axis — see rule 1 |
| "Already applied to this role?" predicate | `scripts/config.py:already_applied_block_reason()` | `from config import already_applied_block_reason` |
| Statuses that DON'T count as having applied | `scripts/config.py:DUPLICATE_CHECK_IGNORED_STATUSES` (`{"withdrawn"}`) | same import |

**Two per-company limits exist and they are not the same thing.** Confusing
them is the easy mistake:

| | `MAX_ACTIVE_APPS_PER_COMPANY` (3) | `MAX_ACTIVE_JOBS_PER_COMPANY` (20) |
|---|---|---|
| Counts | in-flight **applications** | stored **active rows** |
| Enforced at | apply time, `company_block_reason` | post-ingest sweep, `scan_company_overflow` |
| Effect | hides a company from apply surfaces | archives its lowest-composite overflow |
| Reversible | frees when a status flips | archived rows, restorable |

### Rules

1. **Never reimplement the company-throttle rule.** No "if 3 apps at this
   company then skip" loop anywhere else. A **blind** per-company cap at ingest
   (first-N-seen, or a date-based cooldown) blocks good roles from entering the
   pipeline; only `company_block_reason` at apply time is correct for the
   *application* throttle.

   **Amendment — the inventory cap is a different axis and is allowed.**
   `scan_company_overflow.py` bounds how many active rows a company *stores*, and
   it is legitimate precisely because it is **not blind**: it ranks by the full
   `composite_score` and archives only the tail, so the best roles always
   survive. It also runs *after* ingest, so nothing is ever prevented from being
   seen and scored. The original rule's rationale — "blocks good roles from
   entering" — doesn't apply to a rank-ordered, post-ingest, reversible sweep.

   What remains forbidden: capping at **intake** on a count or a date, which
   would decide before any signal exists.

2. **Company filtering is intentionally apply-time, not ingest-time.** The
   crawl + ingest layer is permissive (only `ethics_hard_exclude` blocks at
   ingest — that's an absolute "never work here" switch, not a throttle).
   `company_block_reason` is consulted only by surfaces that present jobs
   for application: `serve.py:render_cover_letters_body` and
   `run.py:generate_cover_letters`. Adding it elsewhere breaks the model.

3. **No date-based cooldown of our own in the throttle.** A rejection / interview /
   withdraw / offer flips status and/or sets `response_date` in
   `update_status.cmd_status`, which immediately frees the slot. There is no
   time-based timer in the in-flight throttle — that rule reads only
   application *status*. **One exception, added 2026-12-26 at the operator's
   request:** an employer's own "Application Limit Reached" email hides that
   company until received date + the period the email states. That is the
   employer's policy, not a cooldown we invented. Never set a hold without a
   stated period, never guess a default, and never use this file for a cooldown
   of ours. It is separate from the registry because re-research rewrites
   registry records. (This is distinct from
   `config.auto_age_application`, which *does* advance an application's own
   status on a timer — `applied`→`ghosted`→`rejected`. That's status aging,
   not a throttle cooldown: the in-flight rule never inspects dates, only the
   resulting status.)

4. **`ghosted` does NOT count as in-flight.** Once an application ages
   past `GHOSTED_DAYS` without a response and gets auto-flipped to
   `ghosted` (by `config.auto_age_application`), the slot is freed —
   explicit choice so silently-dead apps don't permanently block the
   company. After `GHOSTED_REJECTED_DAYS` the same function converts it to
   `rejected` (reason `ghosted_timeout`); still not in-flight, still freed.

5. **Tuning the limit:** edit `MAX_ACTIVE_APPS_PER_COMPANY` only. UI
   labels read the constant.

## Ingest-time hard excludes

Two mechanical rules can discard a posting at ingest. Both log via
`append_log({"event_type": "job_discarded", ...})` and the job never enters
the pipeline. Neither is a throttle — both are absolute.

| Rule | Scope | Canonical location |
|---|---|---|
| `ethics_hard_exclude` on the company record | per-company | checked in `scripts/ingest.py:get_or_stub_company` |
| JD text explicitly refuses sponsorship | per-JD | `scripts/config.py:detect_no_sponsorship` (+ `_NO_SPONSORSHIP_PATTERNS`); called in `scripts/ingest.py:ingest_job` before scoring. **Skipped for US-derived roles** (`derive_country(location) == "US"`) — the operator is a US citizen, so a US JD's "no sponsorship" boilerplate isn't disqualifying. CA/IE/OTHER still run it. The same skip guards `scan_no_sponsorship.py`. |
| Location not an enabled target geography | per-JD | `scripts/config.py:location_passes`; called in `scripts/ingest.py:ingest_job` after validation (also in both pre-filters). Discards US roles when US is off / the JD names an office requirement. Not a throttle — a geography gate. |
| US role's work model not accepted | per-JD | `scripts/config.py:work_model_discard_reason` (+ `US_ACCEPTED_WORK_MODELS`); called in `scripts/ingest.py:ingest_job` **after** `score_jd`. The only gate that runs post-Claude, because the work model is one of that call's outputs. US-only — CA/IE are relocation targets, so an office requirement is fine there. |

`ethics_hard_exclude` is set by company research. The Haiku model returns
its own judgment on the field; on top of that, deterministic rules can
force the flag to `True` regardless of what the LLM said. All rules
funnel through one SSOT entry point:

| Concern | Canonical location |
|---|---|
| Unified auto-exclude entry point | `scripts/config.py:company_auto_exclude_reason` — returns a reason string for the first rule that fires; applied in `scripts/research_company.py:research_company` after Tier-2 merge |
| Rule: direct defense contractor | `scripts/config.py:is_defense_contractor` (+ `_DEFENSE_INDUSTRY_RE`) — industry-field match |
| Rule: confirmed employee-targeted surveillance | `scripts/config.py:is_employee_surveillance_flag` (+ `_EMPLOYEE_SURVEILLANCE_RE`) — per-flag, description match |
| Rule: confirmed mass surveillance | `scripts/config.py:is_mass_surveillance_flag` (+ `_MASS_SURVEILLANCE_DESC_RE`) — per-flag, description match |

### Rules

1. **One detector for "JD refuses sponsorship".** The regex set lives only in
   `_NO_SPONSORSHIP_PATTERNS` and is consumed through `detect_no_sponsorship`.
   Don't reach around it with ad-hoc string checks elsewhere. (Gating the
   *call* by country — the US skip via `derive_country` at the two call sites —
   is fine; that doesn't duplicate or bypass the detector itself.)

2. **Per-JD ≠ company-level sponsorship.** The composite's `sponsorship`
   weight (35) is a per-company historical score from Haiku research. A
   company can score well there and still have an individual JD that opts
   out — these two signals are intentionally independent.

3. **Retroactive cleanup:** `scripts/scan_no_sponsorship.py` exists for
   one-off passes over already-ingested rows (e.g. when the regex set
   expands). Default is dry-run; pass `--apply` to archive. New ingests
   are caught automatically by `ingest_job`, so don't schedule this.

4. **All auto-exclude policy lives in `config.py`.** Add new rules as
   `is_<X>` predicates next to the existing three, then wire them into
   `company_auto_exclude_reason`. Don't reach around them with ad-hoc
   keyword checks elsewhere, and don't put rules in the Haiku prompt —
   per the "deterministic rules in code" principle, hard policy belongs
   in Python. Claude returns categorized, described flags; we own the
   judgment of which combinations force exclusion.

5. **Adding a rule = retroactive sweep too.** When you add a new
   `is_<X>` predicate or broaden an existing one, run the predicate over
   the existing `company_registry.json` and flip + archive any matches.
   `ethics_hard_exclude` blocks future ingest, not existing pipeline
   rows — `company_block_reason` does not consult it at apply time. So
   the retroactive step must also set `pipeline_status="archived"` and
   `archived_reason` on the affected company's active jobs.

## Government / defense entanglement screen (SSOT)

A graded screen layered on top of the tier_a defense exclusion above. The
concern is **personal assignment risk** in a specific role, not whether a
company merely has government customers — so the surfaced result is a function
of a company-level flag AND the role's exposure.

**Ranking effects are apply-time only** (Phase 2). A `flag` reduces the
apply-rank by `GOV_SCREEN_FLAG_PENALTY_PCT`; a `fail` (tier_a) hides the role
from apply surfaces. The canonical `composite_score` stays **pure** — the
penalty lives only in the `apply_rank_score` wrapper, never inside the
composite (so `metrics.py`'s "components sum to composite" invariant holds).

| Concern | Canonical location |
|---|---|
| Config (flagged regions, penalty pct, support-exposed toggle) | `scripts/config.py:GOV_SCREEN_FLAGGED_REGIONS` / `GOV_SCREEN_FLAG_PENALTY_PCT` / `GOV_SCREEN_SUPPORT_ROLES_EXPOSED` |
| Company flag (`gov_defense_flag`) detection | Haiku in `research_company.py` (Tier-1 prompt), floored to `tier_a` by `config.reconcile_gov_defense_flag` |
| Role exposure (`role_exposure`) classification | Sonnet in `score_jd.py` (rubric) + deterministic title rules in `config.classify_role_exposure` (applied at `ingest.py`) |
| Combination matrix → `(result, emit_questions)` | `config.gov_screen_result` (+ `_GOV_SCREEN_MATRIX`) — Part 3 of the spec, authoritative |
| Apply-rank penalty (`flag`) | `config.apply_rank_score` (= `composite_score` × `gov_screen_penalty_factor`) |
| Apply-surface exclusion (`fail`) | `config.gov_screen_block_reason` (parallel to `company_block_reason`) |
| Interview questions | `config.GOV_SCREEN_INTERVIEW_QUESTIONS` |
| Surfacing | `serve.py:_render_gov_company_block` (company card), `_render_gov_job_block` (job detail), and the apply-queue badge in `render_cl_row` |

### Rules

1. **Same division of labor as the ethics auto-excludes.** Claude detects and
   describes (flag tier, role exposure); Python owns the policy (the matrix,
   the `tier_a` floor, the support-exposed toggle). Don't put the combination
   matrix in a prompt.

2. **`result` is derived on display, never stored.** Only the two inputs
   persist (`gov_defense_flag` on the company, `role_exposure` on the job).
   Compute the result with `config.gov_screen_result` at surface time so a
   later company re-research can't leave a stale result behind.

3. **Two exclusion paths for `tier_a`, both correct.** An *industry*-detected
   defense contractor is excluded at **ingest** via `is_defense_contractor` →
   `ethics_hard_exclude` (the job never enters). A Haiku-only `tier_a` (not
   caught by the industry regex) is excluded at **apply time** via
   `gov_screen_block_reason` (result `fail`) — the job still ingests and is
   visible on `/job/<id>`, but is hidden from the apply queue + cover-letter
   generation. This is intentional: ingest stays permissive; apply surfaces
   enforce.

4. **The penalty lives ONLY in `apply_rank_score`.** Never bake the gov
   penalty into `composite_score` (it would break the metrics
   "components sum to composite" invariant and silently move the canonical
   score). Apply-time sort surfaces — `serve.render_cover_letters_body` and
   `run.generate_cover_letters` — rank by `apply_rank_score` while still
   *displaying* the pure composite. Pre-research ranking is never penalized
   (the company flag isn't known before research).

## Code drills — one sitting per part (SSOT)

A generated drill is **not** one exercise; it's a series of 3-6 parts, each
sized for a single ~60-minute sitting.

**The unit of a part is ONE method plus its tests.** Not one "feature", not one
"plain working version". This is the rule that keeps getting relaxed and it is
the one that matters most: a part asking for three methods needs six or more
test cases to cover, which is a two-hour sitting. The canonical part 1 is
literally *"Decide how the bookings will be stored. Write the book method. Write
tests for it."* — one design decision, one method, its tests. Because parts are
that small, a theme needs 3-6 of them, which is why the range is not 2-4.

This shape exists for a behavioral reason, not an aesthetic one. When a whole
sprawling spec was shown at once (old Drill 7: six methods, session lifecycle,
merge semantics and global aggregation together), a drill took 3-4+ hours, which
produced both procrastination on starting and rushing once started — so material
got missed either way. Anything that puts the full spec back in front of the
operator recreates that, even if each individual part is still small.

| Concern | Canonical location |
|---|---|
| **Language tracks (paths, filenames, class names, vocabularies)** | `scripts/config.py:DRILL_LANGUAGES` (+ `DrillLanguage`, `DEFAULT_DRILL_LANGUAGE`, `drill_lang`, `drill_language_of`) |
| **Per-language prompt wording** | `scripts/drills.py:_LANG_PROMPTS` (+ `_LangPrompt`, `_lp`) |
| **Optional per-interview steer** | `profile/drill_focus_<language>.md` via `scripts/config.py:drill_focus` / `drill_focus_path` |
| Sitting budget + series length | `scripts/config.py:DRILL_PART_TARGET_MINUTES` (60), `DRILL_MIN_PARTS`/`DRILL_MAX_PARTS` (3-6) |
| Part sizing + content rules given to Claude | `scripts/drills.py:_generate_system(language)` (interpolates all three constants) |
| Parts list / legacy adaptation | `scripts/config.py:drill_parts` |
| Which part the operator is on | `scripts/config.py:current_drill_part` (first not-complete, else last) |
| Completion + daily goal | `scripts/config.py:mark_drill_part_complete`, `drills_completed_today` |
| One-step finish (grade + answer + complete) | `scripts/drills.py:finish_part`, `POST /today/drill/finish` |
| Undo a mis-clicked finish | `scripts/config.py:revert_drill_part`, `scripts/drills.py:revert_part`, `POST /today/drill/revert` |
| Rewrite the source files on finish | `scripts/drills.py:install_reference_code` / `capture_attempt` / `restore_attempt` (+ `_preamble`, `_split_solution_blocks`) |
| Mid-sitting clarification | `scripts/drills.py:clarify_part` (+ `_CLARIFY_SYSTEM`, `_full_series_context`), `POST /today/drill/clarify` |
| Context handed to review/solve | `scripts/drills.py:_series_context` |
| Graded vocabularies + scale | `scripts/config.py:drill_skills(language)` / `drill_idioms(language)` (both on `DRILL_LANGUAGES`), `DRILL_SKILL_MAX` (5) |
| Profile thresholds | `scripts/config.py:DRILL_PROFICIENCY_MIN_SAMPLES` (2), `DRILL_WEAK_SKILL_THRESHOLD` (3.5), `DRILL_RARE_IDIOM_MAX_USES` (1), `DRILL_MAX_TARGET_SKILLS` (3) |
| Recency weighting | `scripts/config.py:DRILL_GRADE_HALF_LIFE` (5) + `_recency_weights` |
| Derived proficiency profile | `scripts/config.py:drill_proficiency(drills, language)` / `drill_proficiency_brief(drills, language)` — **per language** |
| Per-language numbering + lookup | `scripts/config.py:next_drill_number(language)`, `current_drill(drills, language)`, `drills_in_language`, `find_drill` |
| Layout migration (one-off) | `scripts/migrate_drill_layout.py` |
| Grade extraction from a review | `scripts/drills.py:_split_assessment` (+ `_ASSESSMENT_SENTINEL`) |
| Legacy appended-reference markers | `config.py:CORRECT_CODE_BEGIN`/`_END` (+ `_PY` variants) and `strip_correct_code` — **nothing writes these any more** (finish rewrites the files); they exist so pre-rewrite files and stored snapshots are still stripped before grading |

### Rules

0. **Each language is its own track, and `number` alone is not a key.**
   `(language, number)` identifies a drill. Java sits at 9 while Python sits at
   1, so anything keyed on a bare number must also take a `language` — that
   includes `next_drill_number`, `current_drill`, `mark_drill_part_complete`,
   `revert_drill_part`, the six `drills.py` subcommands, every `/today/drill/*`
   form, and the process-log `entity_id` (`"<language>:<number>"`). An **absent**
   `language` field means `java`, because every pre-split drill has none and must
   stay attached to its files; never "fix" that by writing the field into old
   records.

   Three things follow, and each was a real bug waiting:
   - **The proficiency profile is per-language.** Neither axis transfers —
     `idiomatic_java` and `idiomatic_python` are different dimensions, and an
     idiom vocabulary is meaningless across languages. Pooling them would report
     a Python track as never having reached for `streams` and aim its next drill
     at a Java idiom that doesn't exist. Read vocabularies **only** through
     `drill_skills(language)` / `drill_idioms(language)`.
   - **Java's stored skill/idiom keys must never be renamed.** They are the keys
     in every existing `assessment`, and `_split_assessment` *drops* unknown
     keys — so a rename erases graded history silently rather than failing.
   - **`current_drill` must stay language-scoped.** A global "highest number
     wins" would make an unfinished series in one language unreachable from
     `/today` the moment you generate in another.

1. **Never surface a part the operator hasn't reached.** Not its prompt, not
   its title, not a summary. `render_drills_body` renders later parts as
   "not yet revealed" (numbers only) and `_series_context` truncates at the
   current part, so neither the reviewer nor the reference solution can leak
   the next twist. A one-line "coming up: thread safety" would undo the whole
   feature. This extends to the **overview**: it must carry no performance,
   ordering, concurrency or immutability language, because that vocabulary *is*
   the later parts' twists. A drill whose brief says "answers availability
   without rescanning" has already given away part 3.

2. **Underspecified ≠ vague, and a part must be self-sufficient.** The
   *semantics* are deliberately open (case sensitivity, tie-breaking, overlap,
   null/empty) — the *task* never is. Each sitting shows exactly three layers,
   and all three are load-bearing: the drill **overview** (`premise`, the
   standing brief), **this part's** prompt, and its **`tasks`** (≤3 imperative
   steps, last one the tests). Strip any of them and the operator can't start
   typing. Two specific failures to keep fixed:
   - The overview must not merely restate part 1. When it did, the operator
     effectively got one paragraph instead of two levels of context and
     reported the drill as unwritable.
   - Every operation the prompt or tasks name must be reachable through a
     method of this or an earlier part. Prose describing "open a named session"
     with no `openSession` in the interface reads as a *missing requirement*,
     not as an ambiguity to resolve — it's the single fastest way to make a
     well-sized drill feel broken.

3. **The daily goal counts PARTS, not drills.** `drills_completed_today` sums
   completed *parts* across all drills. Counting whole drills would mean a
   normal hour of practice never earns the checkmark, which is exactly the
   pressure that caused the rushing.

4. **One file per drill, shared by every part.** All parts extend the same impl
   + test file — `drill_impl_path`/`drill_test_path` take a drill number and a
   **language**, never a part. So `review_drill` and `solve_drill` are
   **cumulative**: they judge / write the class as of the current part.

5. **At most one new method per part — including part 1.** A later part adds one
   method, one new constraint on existing behaviour, or both; never two of
   either. A part that only changes the *behaviour* of an existing method is
   ideal. If a part's tasks say "write the X, Y and Z methods", it is too big:
   split it. **If drills start sprawling, tighten `_generate_system`'s per-part
   caps — never widen a part and add parts to compensate.** (Raising
   `DRILL_MAX_PARTS` is only correct in the other direction: parts got
   *smaller*, so a theme needs more of them. That's why it went 2-4 → 3-6.)

6. **A reroll must not discard banked work — and "banked" includes unticked
   work.** `generate_drill` replaces the current drill in place only while zero
   parts are complete AND `_has_written_code` reports nothing in that drill's
   impl file. Completion status alone is not enough: an operator can write
   246 lines across a session and never press *Mark part complete*, and a reroll
   would then silently orphan the prompts that code answers.
   `render_drills_body` mirrors both conditions in the button label — keep the
   two in sync.

7. **Legacy records are adapted on read, never migrated.** Pre-`parts` drills
   carry `prompt`/`interface`/`feedback`/`solution` at the top level;
   `drill_parts` presents them as a one-part series so surfaces don't branch.
   Don't write a migration script — and don't strip the legacy fields when a
   record is first mutated.

8. **Grading rides the review call — never add a second one.** The candidate's
   code is already in the review prompt, so scoring costs only the JSON's output
   tokens. A separate "grade me" call would double the per-sitting spend for one
   object. `_review_system(language)` **must stay interpolated**: it carries the
   sentinel and both vocabularies from `config`. (It was briefly a plain string,
   and the model dutifully echoed the literal `{_ASSESSMENT_SENTINEL}` and
   invented its own skill keys — silently ungraded, because the sanitizer
   dropped every unknown key. If grades stop appearing, check this first.)

9. **A malformed grade must never cost the operator their feedback.**
   `_split_assessment` degrades to `(whole text, None)` on any parse failure,
   drops unknown skill/idiom keys, and clamps scores. An ungraded part simply
   doesn't reach the profile — that's the correct failure mode, and it's why a
   hallucinated dimension can't enter the vocabulary through the back door.

10. **Proficiency is derived, never stored.** `drill_proficiency` recomputes
    from the per-part `assessment` objects on every read, exactly as the
    gov-screen result is recomputed rather than persisted. Don't add a
    `drill_proficiency.json`. The **latest grade per part wins** — re-reviewing
    to check a fix must contribute one sample, not three, so `assessment` is
    overwritten while `feedback` appends.

11. **The profile must decay — never a lifetime average.** Grades are weighted
    by `_recency_weights` (half-life `DRILL_GRADE_HALF_LIFE`) on BOTH axes.
    Without it, early drills graded 1-2/5 anchor the mean permanently: the
    generator keeps aiming at weaknesses already fixed and improvement is
    invisible, which is demoralising and wrong. Decay by **sample position, not
    wall-clock time** — time off shouldn't erase the profile, only further
    practice should move it. Idioms decay too, so an idiom used ten parts ago
    but since abandoned returns to the targeting pool. Measured: six 1/5 grades
    followed by 5/5 work clears the weak flag after ~5 parts (one drill) and
    converges to 4.5/5 by twelve.

12. **Two axes, and they are not interchangeable.** Skills measure how *well*;
    idioms measure *what was reached for at all*. Someone can score 5/5 across
    every skill and never touch streams — a breadth gap invisible to the skill
    axis. Never collapse idiom coverage into a skill score.

13. **The profile records the truth; the brief is a priority list.** Keep
    `weak_skills` complete in `drill_proficiency` but truncate to
    `DRILL_MAX_TARGET_SKILLS` in `drill_proficiency_brief`. Measured on real
    work, this reviewer grades hard enough that all six skills flagged weak at
    once — accurate, and useless as targeting. Naming only the worst few is
    what makes the drill actually aim.

14. **Targeting is opt-in on evidence.** `drill_proficiency_brief` returns `""`
    until something is graded, and the prompt omits the whole `## Targeting`
    section, so early drills aren't aimed at noise. At most **one**
    idiom-constrained re-implementation part per drill, and only for an idiom
    the brief actually names — never invent the constraint.

15. **The appended reference must never be graded as the candidate's work.**
    `review_drill` calls `strip_correct_code` on both files before building the
    prompt. Without it, once the operator views one answer every later review
    reads that reference back as their own code and the profile inflates —
    silently, and in the flattering direction, which is the hardest kind to
    notice. The block is a comment (the file must still compile), delimited (so
    solve replaces rather than stacks), and has its inner `*/` defanged (Java
    block comments don't nest; javadoc inside a reference hits this every time).

16. **Sizing is checked in LINES, not method count.** The generation prompt
    carries a ~60-90 line budget for a part's whole solution, a two-concept cap
    on part 1's domain surface, and a ban on setup/registration helpers, custom
    exception types and required value types in part 1. All three exist because
    a part that passed the one-method rule on paper still came back as 246 lines
    over several hours — two methods, four concepts, a record, custom
    exceptions and a dozen tests. Method count alone does not catch size.

17. **Define the data model; leave only the semantics open.** Every domain noun
    must be pinned down enough to declare a field for it — especially anything
    time-, range- or identity-shaped. A drill called "Monday 9am" a *slot*, an
    instant described as an interval, and the candidate couldn't tell whether
    overlap logic was needed. That is an unanswerable question, not productive
    ambiguity, and it burns the sitting before any code is written.

18. **Finishing a sitting is ONE action.** `finish_part` grades, generates the
    reference answer and marks the part complete. Don't split these back into
    separate buttons: in practice grading and completing were always the same
    intent, and the standalone *mark complete* was the click that got forgotten,
    so parts stayed open and the daily goal under-counted. *Grade only* survives
    as a secondary action for iterating before committing — it must never
    complete the part. Failure policy: grading failing aborts the whole thing
    (no attempt on disk means nothing to finish); the reference answer failing
    is a `WARNING:` and completion still stands.

19. **Finish must stay undoable, and the undo must drop the GRADE.** One click
    grades, answers and completes, so a misfire is cheap to make and expensive
    to leave: a grade earned by code that never implemented the part lands in
    the profile as the NEWEST and therefore highest-weighted sample, aiming the
    next drill at a weakness never demonstrated. `revert_drill_part` therefore
    drops `assessment`, `solution` and the last `feedback` entry — not just the
    status. `restore_attempt` then puts the operator's own code back from the
    snapshot `finish_part` took before the rewrite — without it the revert would
    leave the reference sitting where their attempt used to be, which is a
    deletion dressed up as an undo. Never touch the operator's own code. Same
    shape as `update_status.revert`: an undo, not a status.

20. **Finishing advances the view, so the grade must not vanish with it.**
    `render_drills_body` falls back to `_latest_reviewed_part` when the current
    part has no feedback, badging it *completed*. Without that, the review the
    operator just paid for disappears on the post-finish redirect.

21. **Finishing REWRITES the Java files with the reference; it never appends.**
    The file previously accumulated one pasted instruction block per sitting plus
    a commented copy of the answer — ~150 lines of stale prose above any code by
    part 6, in the class the operator works in, growing with every part. The
    rewrite keeps the file flat and correct. Three obligations come with it:
    - `capture_attempt` runs **before** the rewrite and `restore_attempt` on
      revert. Replacing work without a restorable snapshot is data loss, not a
      workflow.
    - `_preamble(path, language)` re-attaches whatever the file needs in order
      to still build — Java's existing `package …;` (the generated reference
      carries imports but never a package line, so a naive write produces a file
      that doesn't compile), and nothing for Python, where the flat per-language
      directory has no package and inventing one would break the test's
      import.
    - `review_drill` must hand the reviewer the **previous part's reference as a
      labelled baseline**. From part 2 on the file legitimately contains code the
      operator was given; without the label the grade — and therefore the whole
      proficiency profile — inflates on work they didn't do.

22. **Installing the reference belongs to FINISH, not to solve.** `solve_drill`
    stores and displays only. Overwriting an attempt merely because the answer
    was generated would destroy work mid-session.

23. **Hiding later parts needs a release valve, and `clarify_part` is it.**
    Concealing the rest of the series is what keeps a sitting to an hour, but it
    also means a design decision made in part 1 can be silently foreclosed by an
    interface the operator is not allowed to see — they then spend the sitting on
    a dead end. `_full_series_context` is the ONLY place the whole series is
    exposed to a model, and it marks each part HAS SEEN / HAS NOT SEEN. Answers
    must give the constraint, never the later parts' methods, titles or twists.
    Review and solve stay blind — never reach for `_full_series_context` there.

24. **A clarification must not become a trap.** Stored `clarifications` are
    passed to `review_drill`, because a reviewer that can't see them will
    penalise an assumption the tool itself sanctioned — marking down "you
    assumed names are unique" when that is exactly what the answer instructed.
    And when a question identifies a genuine gap in the given interface, the
    reviewer is told to credit it: spotting that in a real design review is
    senior behaviour. Keep both halves; either alone makes the feature unfair.

25. **Identity is data model, not a twist.** If any part identifies an entity by
    a field, the OVERVIEW must say so ("passengers are identified by name").
    This is the same rule as pinning time/range shapes, and it was the gap that
    produced the UUID dead end — no gotcha is revealed by naming the key.

26. **A focus file steers WHAT, never HOW BIG.** `profile/drill_focus_<language>.md`
    is injected as a `## Focus` section and aims a track at one specific
    interview (the domains, the company's question style, gotchas to use as
    twists). The generation prompt states explicitly that it cannot relax part
    sizing, the one-method cap, the line budget, the no-coaching rule or the ban
    on foreshadowing — and that a focus seeming to want a bigger part means *more
    parts*, not a bigger one. Keep that clause: without it a focus file becomes
    the back door through which every sizing rule above gets undone, and it will
    read as the generator misbehaving rather than as the file doing it.

    It is a **file** and not prompt text because a focus is temporary by nature —
    it exists for one company's round. A file the operator deletes beats prompt
    text someone has to remember to rip out, and editing it needs no code change
    and no doc change. `serve.py` names the active file in the section for the
    same reason: an unexplained steer looks like a bug.

27. **Language pedagogy belongs in the prompt; the company steer belongs in the
    file.** `_LANG_PROMPTS[...].language_notes` is durable — it says what this
    *operator* needs from that *language* (Python: they are senior but rusty, so
    exercise core mechanics over library trivia, stdlib only, and draw twists
    from Python's runtime gotchas). That outlives any one interview, so it must
    not live in a file that gets deleted when the interview passes. Conversely a
    company's domain and question style must not be baked into the prompt.

28. **Porting a language must not perturb the existing one.** The Java prompt
    fragments in `_LANG_PROMPTS` reproduce the original single-language prompt
    verbatim, and Java's stored skill/idiom keys are unchanged. Drill sizing has
    regressed before from small prompt edits, and there is usually a live series
    mid-flight, so "while I'm in here" rewording of the shared prompt text is how
    an unrelated track silently starts producing three-hour parts. Language-neutral
    edits to the shared body are fine; changing what it *asks for* is not.

29. **Tuning:** `DRILL_GRADE_HALF_LIFE` for how fast old grades fade,
    `DRILL_PART_TARGET_MINUTES` for sitting length,
    `DRILL_MIN_PARTS`/`DRILL_MAX_PARTS` for series length,
    `DRILL_WEAK_SKILL_THRESHOLD` / `DRILL_PROFICIENCY_MIN_SAMPLES` for how
    eagerly a weak spot is called, `DRILL_RARE_IDIOM_MAX_USES` for breadth
    sensitivity. All feed the prompt directly — no prompt edit needed for any.
    Per-language: `_LANG_PROMPTS[<lang>].solution_lines` for the line budget
    (Python's is tighter than Java's — the same exercise lands in fewer lines, so
    reusing Java's would quietly license a bigger part). **Adding a language** is
    a `DRILL_LANGUAGES` entry plus a `_LANG_PROMPTS` entry; nothing else should
    need to change.

## Algorithm + Interview drills (SSOT)

Two daily `/today` sections before Code drills, each fed by an operator-owned
question bank in `profile/`. Separate from Code drills on purpose: no parts, no
grading, no proficiency profile.

| Concern | Canonical location |
|---|---|
| Bank paths, progress paths, daily goals | `scripts/config.py:ALGORITHM_REFERENCE_PATH` / `BEHAVIORAL_REFERENCE_PATH` / `ALGORITHM_DRILLS_PATH` / `INTERVIEW_DRILLS_PATH` / `DAILY_ALGORITHM_GOAL` / `DAILY_INTERVIEW_GOAL` |
| Parsing, daily pick, completions, explanation | `scripts/study_drills.py` |
| Rendering + routes | `serve.py:render_algorithm_body` / `render_interview_body`, `POST /today/study/<kind>/<action>` |

### Rules

1. **The banks are the operator's files; never generate items.** An item is a
   `## N. Title` heading and its number is its identity in the progress store.
   Don't renumber a bank casually: history follows the number, not the text.
2. **Never fill in the behavioral doc's markers.** `[CONFIRM: …]`,
   `[FROM JD: …]` and `STATUS: NEEDS STORY` exist because only the operator
   knows those facts. The UI highlights them; no model call may complete them.
3. **One explanation call per pattern, cached with the entry's hash.** Never
   call Claude on render. Editing an entry makes its explanation stale (shown,
   with *Regenerate*), never silently wrong.
4. **The pick is deterministic rotation, not random.** Least-recently-touched
   first, so a refresh can't change today's item and the bank cycles fully.
5. **Undo removes only today's completion.** Same shape as the other undos:
   an undo, not a status, and it can't rewrite earlier days.

## Discard ledger — the crawl must not rediscover its own rejects

`ingest_job` returning `None` writes nothing to `job_pipeline.json`, and the
crawl's dedup set is built from that file. So a discard is **invisible to the
next crawl** unless it is recorded somewhere else. That somewhere is
`data/discarded_urls.json`.

This is not a minor inefficiency. The work-model gate can only run **after**
`score_jd` (the work model is one of that call's outputs), so each rediscovery
costs a JD fetch *plus* a full Sonnet call before reaching the same verdict.
Measured before the ledger existed: 123 postings re-processed every crawl, **940
discard events across only 165 unique URLs**, 860 wasted scoring calls and 10.1
hours over 7 runs — with **zero** jobs ingested. The symptom the operator saw was
"a 4-hour crawl that found nothing".

| Concern | Canonical location |
|---|---|
| Ledger path + reason codes | `scripts/config.py:DISCARDED_URLS_PATH`, `DISCARD_REASONS` |
| Record / query / reset | `config.record_discarded_url`, `is_url_discarded`, `clear_discarded_urls` |
| Recording sites | `scripts/ingest.py` — all five discard gates |
| Crawl-side skip | `scripts/crawl.py` (before any network work; counted as `discard_skips`) |
| Operator tool | `scripts/discard_ledger.py` (summarise / `--backfill` / reset) |

### Rules

1. **Every `return None` discard in `ingest_job` must record to the ledger.**
   Adding a new discard gate without a `record_discarded_url` call silently
   recreates the retry loop for that gate — and it will present as a slow crawl
   that ingests nothing, which reads like a network problem rather than a
   bookkeeping one.

2. **The crawl consults the ledger; manual ingest never does.** A URL pasted
   into `/` or `run.py --url` is an explicit operator decision and must always be
   processed. Only the crawl's own rediscovery is the problem.

3. **Skip before any network work.** The `if url in discarded_urls` check goes
   before ATS auto-discovery and the JD fetch. Placed after them it saves
   nothing, which is the entire point.

4. **Never skip silently.** The count goes in `crawl_log.jsonl` as
   `discard_skips` and `funnel.discard_ledger`. A hidden skip set makes a quiet
   crawl impossible to explain — and "quiet crawl" is exactly the failure this
   feature can cause if it over-matches.

5. **Loosening a policy REQUIRES a reason-scoped reset.** Entries are only valid
   while the rule that produced them holds. Widening
   `US_ACCEPTED_WORK_MODELS`, relaxing `_NO_SPONSORSHIP_PATTERNS`, adding a
   country to `TARGET_COUNTRIES`, or clearing an `ethics_hard_exclude` all
   invalidate a slice of the ledger — run
   `python scripts/discard_ledger.py --reason <code> --apply`. Same obligation
   as the `scan_no_sponsorship.py` / `scan_foreign_locations.py` sweeps: treat it
   as part of the policy change, not as follow-up.

6. **Reason codes are the reset selector.** Renaming one orphans every existing
   entry with the old label. Add new codes to `DISCARD_REASONS`; unknown codes
   are stored rather than dropped, but can't be reset selectively.

## Other project notes

- This is a **closed-source / proprietary** project. No `LICENSE` file, no
  contribution guidelines, no OSS framing. Treat as a commercial product.
- Data files (`data/*.json`, `output/*.docx`) are gitignored.
- The user's active resume in `profile/resume.md` is the US-remote variant
  (contact line just "Remote"), converted from
  `OneDrive\Resumes\JohnnyRayBlantonIII_CV.docx` on 2026-11-08. The
  `## Key Differentiators` and `## Accuracy Constraints` sections exist only
  in the markdown, so keep them when re-syncing from the .docx.

## Persistent user-level memories

If you're reading this through Claude Code, the project memory directory at
`~/.claude/projects/.../memory/` carries durable context — user role,
feedback rules, project decisions. Check the index there for items relevant
to your task.
