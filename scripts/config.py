"""
config.py — Shared configuration for the next-role pipeline.
All other scripts import from here. No logic lives here — only paths,
constants, and environment loading.
"""

import os
import sys
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from datetime import date, datetime, timedelta, timezone

import yaml

# ─── stdout encoding ──────────────────────────────────────────────────────────
# Windows defaults stdout to cp1252, which can't encode common Unicode that
# Claude returns in score_notes (arrows, em-dashes) or that the dashboard
# prints (box-drawing). Force UTF-8 so the pipeline doesn't crash on output.
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

# ─── Repo root (two levels above this file) ────────────────────────────────────

ROOT = Path(__file__).parent.parent.resolve()

# ─── Data directory (gitignored) ──────────────────────────────────────────────

DATA_DIR = ROOT / "data"
DATA_DIR.mkdir(exist_ok=True)

# ─── KV file paths ────────────────────────────────────────────────────────────

COMPANY_REGISTRY_PATH    = DATA_DIR / "company_registry.json"
# Employer-stated "application limit" timers. Its own file, not a registry field:
# company research rewrites registry records and would drop it.
COMPANY_HOLDS_PATH       = DATA_DIR / "company_holds.json"
JOB_PIPELINE_PATH        = DATA_DIR / "job_pipeline.json"
APPLICATION_TRACKER_PATH = DATA_DIR / "application_tracker.json"
PROCESS_LOG_PATH         = DATA_DIR / "process_log.json"
TARGET_BOARDS_PATH       = DATA_DIR / "target_boards.json"
CRAWL_LOG_PATH           = DATA_DIR / "crawl_log.jsonl"
COMP_ESTIMATES_PATH        = DATA_DIR / "comp_estimates.json"
APPLICATION_QUESTIONS_PATH = DATA_DIR / "application_questions.json"
RESUME_ENTRY_NOTES_PATH    = DATA_DIR / "resume_entry_notes.json"
DRILLS_STORE_PATH          = DATA_DIR / "drills.json"

# ─── Data backups ─────────────────────────────────────────────────────────────
#
# data/ is gitignored and otherwise unbacked, so a stray delete or corrupt write
# loses real operator state. scripts/backup_data.py takes an at-most-once-per-day
# snapshot of the important data/*.json files into DATA_BACKUP_DIR/<YYYY-MM-DD>/
# and keeps the most recent DATA_BACKUP_RETAIN_DAYS.
#
# Default is data/backups/ (gitignored, in-repo) — that guards single-file loss
# within data/ but not loss of the whole tree. Set NEXTROLE_BACKUP_DIR to a path
# OUTSIDE the repo (e.g. a cloud-synced folder) so snapshots survive even a full
# data/ wipe.
_backup_env = os.environ.get("NEXTROLE_BACKUP_DIR", "").strip()
DATA_BACKUP_DIR = (
    Path(_backup_env).expanduser() if _backup_env else DATA_DIR / "backups"
).resolve()
DATA_BACKUP_RETAIN_DAYS = 7

# ─── Code drills (interview-prep) ─────────────────────────────────────────────
#
# The /today "Code drills" section generates interview-style drills and reviews
# the operator's manual attempts. The actual code + tests live in a SIBLING
# project (default ../manual-code-drills, override with NEXTROLE_DRILLS_DIR),
# split into one subdirectory PER LANGUAGE. "Open manual-code-drills" launches
# EDITOR_CMD on the root of that folder (default "code", the VS Code CLI;
# override with NEXTROLE_EDITOR_CMD), falling back to the OS file manager if the
# launch fails — so one editor window holds every track.
#
# Drills are practiced in SITTINGS, not marathons. A generated drill is ONE
# small theme split into DRILL_MIN_PARTS..DRILL_MAX_PARTS parts, each sized to
# fit a single ~DRILL_PART_TARGET_MINUTES sitting: part 1 is the plain working
# version, and every later part adds exactly ONE new gotcha to the same class.
# All parts of a drill share ONE impl file and ONE test file, which the operator
# keeps extending. Only the current part is ever surfaced — the later parts
# stay hidden so the drill can't read as a 4-hour block, which is what drove
# both procrastination and rushing when a whole spec was shown at once.

# The unit of a part is ONE method plus its tests — not one "feature". Three
# methods and the ~6 tests needed to cover them is a two-hour sitting, which is
# the same overrun the split was meant to end. Because each part is that small,
# a theme needs more of them to finish: hence 3-6 parts, not 2-4.
DRILL_PART_TARGET_MINUTES = 60
DRILL_MIN_PARTS = 3
DRILL_MAX_PARTS = 6

MANUAL_CODE_DRILLS_DIR = Path(
    os.environ.get("NEXTROLE_DRILLS_DIR") or (ROOT.parent / "manual-code-drills")
).resolve()
EDITOR_CMD = os.environ.get("NEXTROLE_EDITOR_CMD", "code").strip()


# ─── Drill languages (SSOT) ───────────────────────────────────────────────────
#
# Everything that varies between drill languages lives HERE, in one record per
# language, so adding a third language is a dict entry rather than a hunt
# through drills.py and serve.py. `drills.py` owns the per-language PROMPT
# fragments (wording is prompt authoring, not configuration); this owns the
# facts: where files go, what they're called, and the graded vocabularies.
#
# Each language is its OWN NUMBERING TRACK. Java at drill 9 and Python at drill
# 1 coexist, so a bare number no longer identifies a drill — every function
# keyed on `number` also takes a `language`. Two consequences worth knowing:
#   * `next_drill_number` scans only that language's directory + that
#     language's rows in the store, so neither track leaves gaps in the other.
#   * The process log's `entity_id` is "<language>:<number>" for the same
#     reason; "9" alone would be ambiguous.
#
# Filenames carry the language too (JavaDrill9.java, python_drill1.py). The
# prefix is redundant inside a directory but not in an editor tab strip, which
# is where the operator actually reads it. Each language spells the prefix its
# OWN way — PascalCase class-per-file for Java, snake_case module for Python —
# because `idiomatic_<language>` is a graded skill and these files are the
# practice material: a `javaDrill9` class would be modelling the bad habit.


@dataclass(frozen=True)
class DrillLanguage:
    """One drill language: paths, naming, and the graded vocabularies.

    `skills` and `idioms` are per-language and NOT interchangeable. Java's
    `idiomatic_java` and Python's `idiomatic_python` are different dimensions,
    and an idiom vocabulary is meaningless across languages — which is why the
    proficiency profile is scoped to one track (see `drill_proficiency`)."""
    key:             str        # stored on the record; the CLI + URL value
    label:           str        # display name, also interpolated into prompts
    subdir:          str        # per-language root under MANUAL_CODE_DRILLS_DIR
    impl_rel:        str        # impl path under that root; {n} = drill number
    test_rel:        str        # test path under that root
    class_tmpl:      str        # class the operator writes
    test_class_tmpl: str        # test class / module-level convention
    comment:         str        # line-comment prefix for the pasted prompt
    fence:           str        # markdown code-fence tag in solve output
    test_framework:  str        # named in the prompts
    skills:          dict       # graded skill key -> description
    idioms:          dict       # tracked idiom key -> description


# Skill keys are deliberately near-identical across languages so the meter in
# the UI is comparable; only the `idiomatic_*` dimension is language-specific.
# Java's keys MUST stay exactly as they are — they're the keys already stored in
# every existing assessment, and `_split_assessment` drops unknown keys, so a
# rename would silently erase graded history rather than fail loudly.
_JAVA_SKILLS: dict[str, str] = {
    "correctness":     "Does it do what the part asked, edge cases included",
    "data_structures": "Right collection / structure for the job",
    "idiomatic_java":  "Standard-library fluency, modern constructs, naming",
    "complexity":      "Time and space, and avoiding needless rework",
    "tests":           "Do the tests actually pin the behaviour down",
    "decomposition":   "Method breakdown, cohesion, readability",
}

_PYTHON_SKILLS: dict[str, str] = {
    "correctness":      "Does it do what the part asked, edge cases included",
    "data_structures":  "Right collection / structure for the job",
    "idiomatic_python": "Standard-library fluency, Pythonic constructs, naming",
    "complexity":       "Time and space, and avoiding needless rework",
    "tests":            "Do the tests actually pin the behaviour down",
    "decomposition":    "Function breakdown, cohesion, readability",
}

_JAVA_IDIOMS: dict[str, str] = {
    "streams":          "Stream pipelines — map/filter/collect, grouping, reduction",
    "lambdas":          "Lambdas and method references",
    "optional":         "Optional rather than null sentinels",
    "records":          "Records for value types",
    "pattern_matching": "Sealed types, pattern-matching switch, enhanced instanceof",
    "collections_api":  "Beyond get/put — computeIfAbsent, merge, TreeMap, Deque, …",
    "generics":         "Type parameters / bounded types on your own API",
    "polymorphism":     "Interfaces or abstract classes unifying implementations",
    "concurrency":      "java.util.concurrent types, synchronization",
    "legacy_java8":     "Pre-var, pre-record style: explicit iteration, anonymous classes",
}

# The Python vocabulary leans toward what a data-pipeline interview actually
# exercises: lazy iteration, the collections/itertools toolbox, exact
# arithmetic. `decimal_exact` is here rather than treated as a correctness bug
# because reaching for Decimal on money is a habit, and the idiom axis is what
# measures habits reached for at all.
_PYTHON_IDIOMS: dict[str, str] = {
    "comprehensions":     "List/dict/set comprehensions and generator expressions",
    "generators":         "yield / lazy iteration instead of building full lists",
    "dataclasses":        "dataclass or NamedTuple for value types",
    "collections_module":  "defaultdict, Counter, deque, ChainMap over hand-rolled equivalents",
    "itertools_functools": "itertools / functools — groupby, chain, reduce, lru_cache, partial",
    "context_managers":   "with-statements, contextlib, custom __enter__/__exit__",
    "type_hints":         "Annotations on your own API, typing constructs",
    "dunder_methods":     "__eq__/__hash__/__repr__/__iter__/__len__, operator protocols",
    "exceptions_eafp":    "Purposeful exception types and try/except (EAFP) over pre-checks",
    "decimal_exact":      "Decimal / Fraction for exact arithmetic instead of float",
    "unpacking":          "Tuple unpacking, *args/**kwargs, starred assignment, enumerate/zip",
    "sorting_keys":       "sorted with key / operator.itemgetter, stable multi-key ordering",
    "legacy_python":      "Pre-comprehension style: index loops, manual accumulation, %-formatting",
}

DRILL_LANGUAGES: dict[str, DrillLanguage] = {
    "java": DrillLanguage(
        key="java", label="Java", subdir="java",
        impl_rel="src/main/java/drills/JavaDrill{n}.java",
        test_rel="src/test/java/drills/JavaDrill{n}Test.java",
        class_tmpl="JavaDrill{n}", test_class_tmpl="JavaDrill{n}Test",
        comment="//", fence="java", test_framework="JUnit 5",
        skills=_JAVA_SKILLS, idioms=_JAVA_IDIOMS,
    ),
    # Flat layout, no package: pytest's default `prepend` import mode puts the
    # test file's own directory on sys.path, so `from python_drill1 import
    # PythonDrill1` resolves with zero config — no __init__.py, no pytest.ini.
    # The test filename MUST keep the `test_` prefix or bare `pytest` collects
    # nothing and the sitting looks like it passed.
    "python": DrillLanguage(
        key="python", label="Python", subdir="python",
        impl_rel="python_drill{n}.py",
        test_rel="test_python_drill{n}.py",
        class_tmpl="PythonDrill{n}", test_class_tmpl="test_* functions",
        comment="#", fence="python", test_framework="pytest",
        skills=_PYTHON_SKILLS, idioms=_PYTHON_IDIOMS,
    ),
}

# Java is the default for one reason: every drill that predates the language
# split is Java and carries no `language` field, so an absent value must read
# as "java" or the whole existing history detaches from its files.
DEFAULT_DRILL_LANGUAGE = "java"


def drill_lang(language: str | None = None) -> DrillLanguage:
    """Resolve a language key to its spec, falling back to the default for
    None / unknown values. Tolerant rather than strict because the key arrives
    from a URL query string and a stored record as well as the CLI, and a typo
    should show the default track rather than 500 the whole /today page."""
    return DRILL_LANGUAGES.get(
        (language or "").strip().lower(), DRILL_LANGUAGES[DEFAULT_DRILL_LANGUAGE])


def drill_language_of(drill: dict) -> str:
    """The language key of a drill record. Pre-split records have no
    `language` field and are Java by definition."""
    return drill_lang(drill.get("language")).key


def drill_lang_root(language: str | None = None) -> Path:
    """The per-language root inside the sibling drills project."""
    return MANUAL_CODE_DRILLS_DIR / drill_lang(language).subdir


def drill_impl_path(number: int, language: str | None = None) -> Path:
    """Absolute path to the impl file the operator writes for this drill."""
    spec = drill_lang(language)
    return drill_lang_root(spec.key) / spec.impl_rel.format(n=number)


def drill_test_path(number: int, language: str | None = None) -> Path:
    """Absolute path to the test file the operator writes for this drill."""
    spec = drill_lang(language)
    return drill_lang_root(spec.key) / spec.test_rel.format(n=number)


def drill_class_name(number: int, language: str | None = None) -> str:
    """The class the operator is expected to write (e.g. `JavaDrill9`,
    `PythonDrill1`). Named in the prompts and in the generated reference, so it
    has to come from the same place as the filename that must contain it."""
    return drill_lang(language).class_tmpl.format(n=number)


def drill_test_class_name(number: int, language: str | None = None) -> str:
    """The test class, or the collection convention where a language prefers
    bare functions (pytest)."""
    return drill_lang(language).test_class_tmpl.format(n=number)


# Markers delimiting a reference solution appended INTO the operator's own
# files. Finishing a part now REWRITES those files instead (see
# `drills.install_reference_code`), so nothing writes these any more — but
# `strip_correct_code` still has to recognise them, because files and stored
# attempt snapshots from before that change still carry the block, and grading
# it as the candidate's own work would inflate the profile exactly as it did
# then. Java's form is a block comment (the file must still compile — two
# classes of one name can't coexist); Python has no block comment, so its form
# is line comments.
CORRECT_CODE_BEGIN = "/* ===== CORRECT CODE"
CORRECT_CODE_END   = "===== END CORRECT CODE ===== */"
CORRECT_CODE_BEGIN_PY = "# ===== CORRECT CODE"
CORRECT_CODE_END_PY   = "# ===== END CORRECT CODE ====="

_CORRECT_CODE_MARKERS = ((CORRECT_CODE_BEGIN, CORRECT_CODE_END),
                         (CORRECT_CODE_BEGIN_PY, CORRECT_CODE_END_PY))


def strip_correct_code(text: str) -> str:
    """Remove every appended Correct Code block, in any language's marker form.
    Idempotent, and returns the text unchanged when there is none. An
    unterminated block (hand-edited, or a truncated write) drops everything from
    its start, since the remainder can't be trusted to be the operator's own
    code.

    Handles both marker styles rather than taking a `language` argument: the
    markers can't collide (a Java block comment isn't valid Python and vice
    versa), and the callers that matter — `capture_attempt`, `review_drill` —
    would otherwise have to thread a language through purely for legacy data."""
    for begin_marker, end_marker in _CORRECT_CODE_MARKERS:
        if begin_marker not in text:
            continue
        out, idx = [], 0
        while True:
            begin = text.find(begin_marker, idx)
            if begin < 0:
                out.append(text[idx:])
                break
            out.append(text[idx:begin])
            end = text.find(end_marker, begin)
            if end < 0:
                break
            idx = end + len(end_marker)
        text = "".join(out).rstrip("\n")
    return text


# ─── Discard ledger ───────────────────────────────────────────────────────────
#
# A discarded posting never enters job_pipeline.json, so the crawl's URL dedup
# (built from that file) has no memory of it and re-ingests it on every run.
# Because the work-model gate can only run AFTER score_jd — the work model is one
# of that call's outputs — each retry costs a JD fetch plus a full Sonnet call
# before reaching the same verdict. Measured: 123 postings re-processed every
# crawl, 860 wasted scoring calls and 10.1 hours across 7 runs, for zero ingests.
#
# The ledger is that missing memory: url -> {reason, detail, at, company, title}.
#
# Two deliberate boundaries:
#   * The CRAWL consults it; manual ingest does NOT. A pasted URL is an explicit
#     operator decision and must always be processed, ledger or no ledger.
#   * Entries record WHY. Policy can change — widening US_ACCEPTED_WORK_MODELS
#     makes every `work_model` entry stale — so a reason-scoped reset is possible
#     (scripts/clear_discards.py) instead of blowing the whole ledger away.

DISCARDED_URLS_PATH = DATA_DIR / "discarded_urls.json"

# Reason codes. Stable strings — they're the reset selector, so renaming one
# orphans existing entries.
DISCARD_REASONS: dict[str, str] = {
    "validation":     "Required field missing or malformed",
    "location":       "Location not an enabled target geography",
    "ethics":         "Company is ethics-excluded",
    "no_sponsorship": "JD explicitly refuses visa sponsorship",
    "work_model":     "US role's work model not accepted (hybrid/onsite)",
}


def load_discarded_urls() -> dict:
    """The discard ledger ({} when missing or malformed)."""
    data = load_json(DISCARDED_URLS_PATH)
    return data if isinstance(data, dict) else {}


def save_discarded_urls(rows: dict) -> None:
    save_json(DISCARDED_URLS_PATH, rows)


def record_discarded_url(apply_url: str, reason: str, detail: str = "",
                         company: str = "", title: str = "") -> None:
    """Remember that ``apply_url`` was discarded, so the crawl stops paying to
    rediscover it. Unknown reason codes are stored as-is rather than dropped —
    losing the memory is worse than an unrecognised label — but they won't be
    selectable by a reason-scoped reset, so keep DISCARD_REASONS complete."""
    if not apply_url:
        return
    ledger = load_discarded_urls()
    ledger[apply_url] = {"reason": reason, "detail": detail[:200],
                         "at": now_utc(), "company": company, "title": title}
    save_discarded_urls(ledger)


def is_url_discarded(apply_url: str, ledger: dict | None = None) -> bool:
    ledger = load_discarded_urls() if ledger is None else ledger
    return bool(apply_url) and apply_url in ledger


def clear_discarded_urls(reason: str | None = None) -> int:
    """Drop ledger entries — all of them, or only those with ``reason``. Returns
    the number removed. Run this after loosening the policy that caused them,
    or the crawl will keep skipping roles that are now acceptable."""
    ledger = load_discarded_urls()
    if reason is None:
        n = len(ledger)
        save_discarded_urls({})
        return n
    kept = {u: v for u, v in ledger.items() if v.get("reason") != reason}
    n = len(ledger) - len(kept)
    if n:
        save_discarded_urls(kept)
    return n


def load_drills() -> list:
    """Generated drill records from data/drills.json ([] if missing/invalid)."""
    data = load_json(DRILLS_STORE_PATH)
    return data if isinstance(data, list) else []


def save_drills(rows: list) -> None:
    save_json(DRILLS_STORE_PATH, rows)


def drills_in_language(drills: list | None = None,
                       language: str | None = None) -> list:
    """Only the drills on ONE language's track. Every per-language query goes
    through this so the "absent language means java" rule lives in exactly one
    place (`drill_language_of`)."""
    drills = load_drills() if drills is None else drills
    key = drill_lang(language).key
    return [d for d in drills if drill_language_of(d) == key]


def next_drill_number(language: str | None = None) -> int:
    """The next drill number ON ONE LANGUAGE'S TRACK: one past the highest impl
    file already in that language's directory AND the highest number already in
    the store for that language.

    Scoped per language so each directory reads as an unbroken sequence — Java
    sitting at 9 doesn't push the first Python drill to 10. The filesystem is
    consulted as well as the store so the sequence can't collide with a
    hand-written drill that was never generated (Java 1-2 were)."""
    spec    = drill_lang(language)
    highest = 0
    root    = drill_lang_root(spec.key)
    # Turn the filename template into a capture pattern, so the scan can never
    # drift from the naming the paths use.
    pattern = _re.escape(spec.impl_rel.format(n="\x00")).replace("\x00", r"(\d+)")
    for f in root.rglob("*"):
        if not f.is_file():
            continue
        rel = f.relative_to(root).as_posix()
        m   = _re.fullmatch(pattern, rel)
        if m:
            highest = max(highest, int(m.group(1)))
    for d in drills_in_language(None, spec.key):
        try:
            highest = max(highest, int(d.get("number", 0)))
        except (TypeError, ValueError):
            pass
    return highest + 1


def current_drill(drills: list | None = None,
                  language: str | None = None) -> dict | None:
    """The most recent drill (highest number) on one language's track, or None
    when that track is empty.

    Language-scoped because the tracks advance independently: a new Python drill
    must not make an unfinished Java series unreachable from the UI, which is
    what a global "highest number wins" would do."""
    rows = drills_in_language(drills, language)
    if not rows:
        return None
    return max(rows, key=lambda d: int(d.get("number", 0)))


def find_drill(drills: list | None = None, number: int | None = None,
               language: str | None = None) -> dict | None:
    """One drill by (language, number) — the pair that identifies a drill now
    that each language numbers its own track."""
    if number is None:
        return None
    return next((d for d in drills_in_language(drills, language)
                 if int(d.get("number", 0)) == int(number)), None)


def revert_drill_part(number: int, part: int | None = None,
                      language: str | None = None) -> dict | None:
    """Undo a finish/complete for one part — the misclick escape hatch, and the
    exact parallel of `update_status.revert` for a mis-logged application.

    ``part=None`` reverts the most recently completed part, which is what a
    misclick almost always means. Returns the updated drill record, or ``None``
    when the drill has no such completed part.

    Drops three things besides the status:
      * ``assessment`` — a grade earned by code that never implemented the part
        would otherwise sit in the proficiency profile as the NEWEST and
        therefore highest-weighted sample, dragging the targeting toward a
        weakness that was never demonstrated;
      * ``solution`` — the answer was revealed for work not yet attempted;
      * the most recent ``feedback`` entry — the review that finish produced.

    The drill's own completion is cleared too: an incomplete part means an
    incomplete series. Source-file cleanup (restoring the operator's own attempt
    over the installed reference) belongs to `drills.revert_part` — this owns the
    store only."""
    drills = load_drills()
    lang   = drill_lang(language).key
    for d in drills:
        if (int(d.get("number", 0)) != int(number)
                or drill_language_of(d) != lang):
            continue
        d["parts"] = drill_parts(d)
        if part is None:
            done = [p for p in d["parts"] if p.get("status") == "complete"]
            if not done:
                return None
            target = max(done, key=lambda p: (p.get("completed_at") or ""))
        else:
            target = find_drill_part(d, part)
        if target is None or target.get("status") != "complete":
            return None

        target["status"]       = "active"
        target["completed_at"] = None
        target.pop("assessment", None)
        target.pop("solution", None)
        if target.get("feedback"):
            target["feedback"].pop()
        d["status"]       = "active"
        d["completed_at"] = None
        save_drills(drills)
        return d
    return None


def drill_parts(drill: dict) -> list[dict]:
    """The drill's parts, in order. Pre-parts records (a single prompt +
    interface stored on the record itself) are adapted on READ into one
    equivalent part, so surfaces never branch on schema version and no data
    migration is needed — an old drill simply reads as a one-part series."""
    parts = drill.get("parts")
    if isinstance(parts, list) and parts:
        return parts
    legacy = {
        "part":         1,
        "title":        (drill.get("title") or "").strip(),
        "prompt":       drill.get("prompt", ""),
        "interface":    drill.get("interface") or [],
        "status":       drill.get("status", "active"),
        "completed_at": drill.get("completed_at"),
        "feedback":     drill.get("feedback") or [],
    }
    if drill.get("solution"):
        legacy["solution"] = drill["solution"]
    return [legacy]


def current_drill_part(drill: dict) -> dict:
    """The part the operator is actually on: the first not-yet-complete part,
    or the last one once the whole series is finished."""
    parts = drill_parts(drill)
    return next((p for p in parts if p.get("status") != "complete"), parts[-1])


def find_drill_part(drill: dict, part: int | None) -> dict | None:
    """Look up a part by number; ``None`` means "whichever part is current"."""
    if part is None:
        return current_drill_part(drill)
    return next((p for p in drill_parts(drill)
                 if int(p.get("part", 0)) == int(part)), None)


def drill_part_progress(drill: dict) -> tuple[int, int]:
    """``(parts complete, total parts)`` for one drill."""
    parts = drill_parts(drill)
    return sum(1 for p in parts if p.get("status") == "complete"), len(parts)


def drills_completed_today(drills: list | None = None) -> int:
    """How many drill PARTS were marked complete today (drives the section
    goal). Parts, not whole drills: one part is one sitting, so an ordinary
    hour of practice earns the day's checkmark without having to finish an
    entire series."""
    drills = load_drills() if drills is None else drills
    t = today()
    return sum(1 for d in drills for p in drill_parts(d)
               if p.get("status") == "complete"
               and (p.get("completed_at") or "")[:10] == t)


def mark_drill_part_complete(number: int, part: int | None = None,
                             language: str | None = None) -> dict | None:
    """Mark ONE part of drill ``number`` on one language's track complete
    (idempotent), defaulting to the current part. Completing the last part
    completes the drill itself, which is what lets ``next_drill_number``
    advance. Returns the updated drill record, or ``None`` when the drill or
    part isn't found.

    Mutating a legacy (pre-parts) record materializes its adapted single part
    into ``parts``; the old top-level fields are left in place, so nothing that
    still reads them breaks."""
    drills = load_drills()
    lang   = drill_lang(language).key
    for d in drills:
        if (int(d.get("number", 0)) != int(number)
                or drill_language_of(d) != lang):
            continue
        d["parts"] = drill_parts(d)
        target = find_drill_part(d, part)
        if target is None:
            return None
        if target.get("status") != "complete":
            target["status"]       = "complete"
            target["completed_at"] = now_utc()
        if all(p.get("status") == "complete" for p in d["parts"]):
            d["status"]       = "complete"
            d["completed_at"] = d.get("completed_at") or now_utc()
        save_drills(drills)
        return d
    return None

# ─── Drill proficiency (derived, never stored) ────────────────────────────────
#
# Every review returns a structured assessment alongside its prose, stored on
# the part. The proficiency profile is DERIVED from those assessments on read —
# never persisted — so re-reviewing a part can't leave a stale profile behind.
# Same rule the gov-screen result follows: store the inputs, compute the verdict.
#
# TWO AXES, because they fail independently:
#   skills — how WELL the work was done (0-DRILL_SKILL_MAX per dimension)
#   idioms — WHICH parts of the language were reached for at all
# Someone can score 5/5 on every skill and still never once touch streams (or
# generators). That is a breadth gap, not a quality gap, and only the idiom axis
# can see it — which is the whole point of tracking them separately.
#
# BOTH axes are per-language, and the profile is therefore scoped to ONE track.
# The vocabularies live on the language spec (`DRILL_LANGUAGES`); these
# accessors are the only way to read them, so nothing can accidentally grade a
# Python attempt against Java's idiom list.

DRILL_SKILL_MAX = 5


def drill_skills(language: str | None = None) -> dict[str, str]:
    """The graded skill vocabulary for one language."""
    return drill_lang(language).skills


def drill_idioms(language: str | None = None) -> dict[str, str]:
    """The tracked idiom vocabulary for one language."""
    return drill_lang(language).idioms

# A skill needs this many graded parts before it counts as weak — one bad
# sitting is noise, not a pattern.
DRILL_PROFICIENCY_MIN_SAMPLES = 2
# Mean below this (out of DRILL_SKILL_MAX) is a weak spot worth targeting.
DRILL_WEAK_SKILL_THRESHOLD = 3.5
# An idiom reached for in this many parts or fewer is a breadth gap.
DRILL_RARE_IDIOM_MAX_USES = 1
# How many weak skills the generation brief may name. The profile keeps the full
# truth; the BRIEF is a priority list. Early on a harsh reviewer flags every
# skill at once, and "everything is weak" tells the generator nothing — naming
# only the worst few is what makes the targeting actually aim.
DRILL_MAX_TARGET_SKILLS = 3

# The profile is RECENCY-WEIGHTED: a grade's influence halves every this many
# graded parts. A lifetime average can't show improvement — early drills graded
# 1-2/5 would anchor the mean forever, so the profile would keep aiming at
# weaknesses already fixed, and there'd be no way to see progress. Weighting by
# POSITION rather than wall-clock time is deliberate: a fortnight off shouldn't
# erase the profile, only further practice should move it.
DRILL_GRADE_HALF_LIFE = 5


def _recency_weights(count: int) -> list[float]:
    """Weights for ``count`` assessments in OLDEST-FIRST order (the order
    `drill_assessments` returns). The newest always weighs 1.0 and each
    `DRILL_GRADE_HALF_LIFE` steps back halves it, so old grades fade smoothly
    instead of dropping off a cliff at a window edge."""
    if count <= 0:
        return []
    hl = max(1e-9, float(DRILL_GRADE_HALF_LIFE))
    return [0.5 ** ((count - 1 - i) / hl) for i in range(count)]


def drill_assessments(drills: list | None = None,
                      language: str | None = None) -> list[dict]:
    """Every stored per-part assessment on ONE language's track, oldest first.
    One per part — a re-review overwrites rather than appending, so a part graded
    three times counts once and can't skew the profile."""
    out = []
    for d in sorted(drills_in_language(drills, language),
                    key=lambda r: int(r.get("number", 0))):
        for p in drill_parts(d):
            a = p.get("assessment")
            if isinstance(a, dict) and a.get("skills"):
                out.append(a)
    return out


def drill_proficiency(drills: list | None = None,
                      language: str | None = None) -> dict:
    """Derive the proficiency profile for ONE language from stored assessments.

    Scoped to a single track because neither axis transfers: `idiomatic_java`
    and `idiomatic_python` are different dimensions, and an idiom vocabulary is
    meaningless across languages. Pooling them would report a Python track as
    having never reached for `streams` and aim the next Python drill at a Java
    idiom that doesn't exist.

    Every figure is RECENCY-WEIGHTED (see `DRILL_GRADE_HALF_LIFE`) on BOTH axes,
    so improvement shows up and old grades stop anchoring: a skill you've fixed
    climbs out of `weak_skills`, and an idiom you used ten parts ago but have
    since stopped reaching for decays back into `rare_idioms`.

    Returns ``{"graded": int, "skills": {k: {mean, count, weak}},
    "idioms": {k: {uses, raw, rare}}, "weak_skills": [k, …] (worst first),
    "rare_idioms": [k, …] (least-used first)}``, where `mean` and `uses` are
    weighted while `count` and `raw` are honest sample counts. With nothing
    graded yet every skill is absent and every idiom rare, and
    `drill_proficiency_brief` returns "" so the first drill is untargeted."""
    rows    = drill_assessments(drills, language)
    weights = _recency_weights(len(rows))

    skills: dict[str, dict] = {}
    for key in drill_skills(language):
        graded = [(r["skills"][key], w) for r, w in zip(rows, weights)
                  if isinstance(r.get("skills"), dict) and key in r["skills"]]
        if not graded:
            continue
        wsum = sum(w for _, w in graded) or 1.0
        mean = sum(score * w for score, w in graded) / wsum
        skills[key] = {
            "mean":  round(mean, 2),
            "count": len(graded),
            # The min-samples floor counts RAW parts, not weighted mass: two
            # real gradings is the evidence bar, regardless of their age.
            "weak":  (len(graded) >= DRILL_PROFICIENCY_MIN_SAMPLES
                      and mean < DRILL_WEAK_SKILL_THRESHOLD),
        }

    idioms = {}
    for key in drill_idioms(language):
        hits = [(r, w) for r, w in zip(rows, weights)
                if key in (r.get("idioms_used") or [])]
        uses = sum(w for _, w in hits)
        idioms[key] = {"uses": round(uses, 2), "raw": len(hits),
                       "rare": uses <= DRILL_RARE_IDIOM_MAX_USES}

    return {
        "graded":      len(rows),
        "skills":      skills,
        "idioms":      idioms,
        "weak_skills": sorted((k for k, v in skills.items() if v["weak"]),
                              key=lambda k: skills[k]["mean"]),
        "rare_idioms": sorted((k for k, v in idioms.items() if v["rare"]),
                              key=lambda k: idioms[k]["uses"]),
    }


def drill_proficiency_brief(drills: list | None = None,
                            language: str | None = None) -> str:
    """Plain-text profile summary for the generation prompt, or "" when nothing
    has been graded yet ON THIS TRACK (so the first drill in a newly added
    language isn't targeted using another language's history)."""
    prof = drill_proficiency(drills, language)
    if not prof["graded"]:
        return ""

    lines = [f"Graded parts so far: {prof['graded']} "
             f"(scores are recency-weighted — recent work counts most)."]
    if prof["weak_skills"]:
        # Worst-first, truncated: see DRILL_MAX_TARGET_SKILLS.
        weak = ", ".join(f"{k} ({prof['skills'][k]['mean']}/{DRILL_SKILL_MAX})"
                         for k in prof["weak_skills"][:DRILL_MAX_TARGET_SKILLS])
        lines.append(f"Weakest skills, worst first: {weak}.")
    else:
        lines.append("No skill is measurably weak yet.")
    if prof["rare_idioms"]:
        rare = ", ".join(k for k in prof["rare_idioms"])
        lines.append(f"Idioms rarely or never reached for lately: {rare}.")
    return "\n".join(lines)


# ─── Rules files ──────────────────────────────────────────────────────────────

PROFILE_DIR             = ROOT / "profile"
COVER_LETTER_RULES      = PROFILE_DIR / "cover_letter_rules.md"
RESUME_PATH             = PROFILE_DIR / "resume.md"
SCORING_RUBRIC_PATH     = PROFILE_DIR / "scoring_rubric.md"
STACK_KEYWORDS_PATH     = PROFILE_DIR / "stack_keywords.yaml"
ANSWER_QUESTIONS_RULES  = PROFILE_DIR / "answer_questions_rules.md"


# ─── Drill focus (optional, per language) ─────────────────────────────────────
#
# `profile/drill_focus_<language>.md` steers drill GENERATION toward one
# interview: the domains to draw themes from, and the gotchas worth using as
# later-part twists. Optional and per-language — an absent file means untargeted
# generation, which is the correct default once an interview has passed.
#
# It's a file rather than prompt text for a reason: a focus is temporary by
# nature (it exists for one company's round), and a file the operator deletes
# beats prompt text someone has to remember to rip back out. Editing it needs no
# code change and no doc change.
#
# What it may and may not do is enforced in `drills.py`'s generation prompt: a
# focus constrains the CHOICE of theme and twist, and can never relax the part
# sizing rules, add coaching, or leak later parts into the overview. Otherwise a
# focus file becomes a way to quietly undo the one-method-per-part budget.

def drill_focus_path(language: str | None = None) -> Path:
    """Path to one language's optional focus file."""
    return PROFILE_DIR / f"drill_focus_{drill_lang(language).key}.md"


def drill_focus(language: str | None = None) -> str:
    """The focus text for one language, or "" when the file is absent or empty.

    HTML comments (`<!-- … -->`, including multi-line ones) are stripped, so the
    operator can keep instructions-to-self at the top of the file — what the
    file is for, how to disable it — without feeding any of that to the model."""
    path = drill_focus_path(language)
    if not path.is_file():
        return ""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return _re.sub(r"<!--.*?-->", "", raw, flags=_re.S).strip()

# ─── Resume entry slugs (canonical names for sections of profile/resume.md) ──
#
# Slugs are short stable identifiers the answer-questions generator uses to
# label which resume entries it drew on for a given answer (so the operator
# can override the selection). Display labels are short human-readable
# strings shown in the chip UI. Add a new entry here when adding a new
# project / role to profile/resume.md that the generator should be able to
# cite.

RESUME_ENTRY_SLUGS: dict[str, str] = {
    "haloc_distilled":            "HALOC Distilled (Spark microbatching, petabyte-scale cost reduction)",
    "haloc_flink_distilled":      "HALOC Flink Distilled (Flink streaming framework, Java, petabyte-scale)",
    "jailer":                     "Jailer re-architecture (reverse-engineered, 24x dup pattern, >50% cost reduction)",
    "yaml_ingestion":             "YAML ingestion framework (12+ Spark dataflows, config-only onboarding)",
    "mass_gpc":                   "MASS/GPC (enterprise-wide event-driven initiatives, six-team stakeholder group)",
    "splunk_base":                "Splunk Base queries (pre-aggregation, dashboard restoration)",
    "storm_portal_microservices": "7 Spring Boot microservices (Insight Global, 100% coverage)",
    "storm_portal_arch_docs":     "Storm Portal architecture documentation (Insight Global)",
    "raytheon_consolidation":     "6-repo consolidation + data orchestration program (Raytheon)",
    "ingersoll_crossdomain":      "Cross-domain classification bridge (Ingersoll Consulting)",
    "next_role":                  "next-role AI job search pipeline (Anthropic API, Sonnet+Haiku)",
}

# ─── Output directory for generated cover letters ─────────────────────────────

OUTPUT_DIR = ROOT / "output"
OUTPUT_DIR.mkdir(exist_ok=True)

# ─── Anthropic API key (set as system environment variable) ───────────────────

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
if not ANTHROPIC_API_KEY:
    raise EnvironmentError(
        "ANTHROPIC_API_KEY environment variable is not set.\n"
        "Run: $env:ANTHROPIC_API_KEY = 'sk-ant-...'"
    )

# ─── Node executable resolution (SSOT for every `node` shell-out) ────────────

# generate_cl.js is the only Node script, but it's launched from two places
# (serve.py's /today/cl/generate and run.py:run_node). Both must resolve the
# interpreter the same way, so the lookup lives here.
#
# Why this isn't just the string "node": a bare "node" is resolved against the
# PATH *of the serve.py process*, which is inherited at launch and can be far
# narrower than the machine PATH — a server started from an automation shell
# was seen with a 2-entry PATH that omitted C:\Program Files\nodejs, so every
# cover letter failed with a bare "[WinError 2] The system cannot find the file
# specified" that named neither node nor PATH. Python shell-outs were unaffected
# because they use sys.executable (already absolute).

_NODE_FALLBACK_DIRS = (
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs",
    Path(os.environ.get("ProgramW6432", r"C:\Program Files")) / "nodejs",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "nodejs",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "nodejs",
)


def resolve_node() -> str | None:
    """Absolute path to the `node` executable, or None if it can't be found.

    Tries PATH first (shutil.which), then the standard Windows install dirs so
    a truncated inherited PATH doesn't break cover-letter generation. Callers
    should treat None as "Node isn't installed" and surface NODE_MISSING_MSG.
    """
    found = shutil.which("node")
    if found:
        return found
    for d in _NODE_FALLBACK_DIRS:
        if not str(d).strip() or str(d).startswith(os.sep + os.sep):
            continue
        for exe in ("node.exe", "node"):
            cand = d / exe
            try:
                if cand.is_file():
                    return str(cand)
            except OSError:
                continue
    return None


NODE_MISSING_MSG = (
    "Node.js not found — cannot run generate_cl.js. Checked PATH and the "
    "standard install dirs. Install Node, or restart serve.py from a shell "
    "where `node --version` works (the server inherits PATH at launch)."
)

# ─── Models ───────────────────────────────────────────────────────────────────

CLAUDE_MODEL      = "claude-sonnet-5-5"           # JD scoring
CLAUDE_MODEL_FAST = "claude-haiku-4-5-20251001"   # Company research (10x cheaper)
CL_MODEL          = "claude-sonnet-4-6"           # Cover letters, answer-questions (matches generate_cl.js)

# ─── Scoring constants (loaded from profile/stack_keywords.yaml) ─────────────

def _load_stack_keywords(path: Path) -> tuple[dict, int]:
    if not path.exists():
        raise FileNotFoundError(
            f"Stack keywords not found: {path}\n"
            "Copy profile.example/stack_keywords.yaml to profile/ and fill in your stack."
        )
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    max_score = int(data.get("max_score", 35))
    raw = data.get("keywords") or {}
    keywords = {str(k).lower(): int(v) for k, v in raw.items()}
    return keywords, max_score


STACK_KEYWORDS, STACK_SCORE_MAX = _load_stack_keywords(STACK_KEYWORDS_PATH)

# ─── SCORING SSOT ─────────────────────────────────────────────────────────────
#
# This block is the ONLY place composite-ranking parameters live in code.
# Two weight profiles exist for two distinct ranking purposes:
#
#   FULL composite (``weight`` field, ``COMPOSITE_MAX``)
#     Used for apply-time ranking and cover-letter selection. Sums all
#     seven signals; requires the company record (sponsorship + remote).
#     Computed by ``composite_score(job, company)``.
#
#   PRE-RESEARCH composite (``pre_research_weight`` field, ``PRE_RESEARCH_MAX``)
#     Used ONLY to rank stub companies for the research queue. Zeros out
#     company-derived signals (sponsorship, remote) so stub defaults don't
#     contaminate the ranking. Computed by ``composite_score_pre_research(job)``.
#
# Surfaces (serve.py, dashboard.py, ingest.py, run.py, README, etc.) MUST
# import from here and reference ``COMPONENTS[k].weight`` /
# ``COMPONENTS[k].pre_research_weight`` for display denominators, and
# ``COMPOSITE_MAX`` / ``PRE_RESEARCH_MAX`` for the overall ceilings.
#
# DO NOT:
#   - hardcode "X/25", "/130", "/100", or any score denominator in another file
#   - introduce a parallel ``composite_score`` or ``composite_score_pre_research``
#     function elsewhere — there is exactly one of each, defined in this module
#   - inline a partial composite (e.g. summing stack + seniority + domain +
#     velocity for sort order) — use the canonical function instead
#   - use ``composite_score_pre_research`` for apply-time ranking or
#     cover-letter selection (it ignores sponsorship + remote on purpose)
#   - use ``composite_score`` to rank candidates for the research queue
#     (stub defaults will dominate the ordering)
#
# DO:
#   - extend ``COMPONENTS`` to add a new ranking signal (give it both a
#     ``weight`` and a ``pre_research_weight``; set the latter to 0 if the
#     signal isn't available before research)
#   - update ``native_max`` here if the storage scale of a stored field
#     changes (e.g. if score_jd starts emitting seniority 0-30)
#
# Related SSOTs (each canonical for its own concern):
#   - ``_SENIORITY_BUCKETS`` below — title→cap mapping
#   - ``profile/stack_keywords.yaml`` — keyword scores + pre-filter lists
#   - ``profile/scoring_rubric.md``  — Claude's 0-25 / 0-20 output ranges
#
# Pre-filter (crawl.py, prefilter_staged.py) is INTENTIONALLY pre-LLM and
# reads only the YAML side of this triangle. Do not call ``composite_score``
# OR ``composite_score_pre_research`` from a pre-filter; both require Claude
# scoring on the job and would wreck the cost model.
# ──────────────────────────────────────────────────────────────────────────-

@dataclass(frozen=True)
class ScoringComponent:
    weight:              int   # contribution to full composite (display denominator)
    native_max:          int   # max value the stored field can hold (storage scale)
    pre_research_weight: int   # contribution to pre-research composite (0 for company-derived signals)

    @property
    def multiplier(self) -> float:
        """How much each stored point contributes to the full composite."""
        return self.weight / self.native_max if self.native_max else 0.0

    @property
    def pre_research_multiplier(self) -> float:
        """How much each stored point contributes to the pre-research composite."""
        return self.pre_research_weight / self.native_max if self.native_max else 0.0


COMPONENTS: dict[str, ScoringComponent] = {
    # Stack syncs from profile/stack_keywords.yaml so users tune it as data.
    "stack":       ScoringComponent(weight=STACK_SCORE_MAX, native_max=STACK_SCORE_MAX, pre_research_weight=25),
    "domain":      ScoringComponent(weight=25, native_max=20, pre_research_weight=32),  # Claude rubric 0-20
    "seniority":   ScoringComponent(weight=10, native_max=25, pre_research_weight=18),  # Claude rubric 0-25 (cap applied at storage time)
    "velocity":    ScoringComponent(weight=10, native_max=5,  pre_research_weight=15),  # VELOCITY_TIERS top tier
    "freshness":   ScoringComponent(weight=8,  native_max=8,  pre_research_weight=10),  # FRESHNESS_TIERS top tier
    "sponsorship": ScoringComponent(weight=35, native_max=15, pre_research_weight=0),   # Haiku research output (company-derived)
    "remote":      ScoringComponent(weight=12, native_max=5,  pre_research_weight=0),   # Haiku research output (company-derived)
}

COMPOSITE_MAX:     int = sum(c.weight              for c in COMPONENTS.values())
PRE_RESEARCH_MAX:  int = sum(c.pre_research_weight for c in COMPONENTS.values())

# Pre-research gate: jobs scoring below this on the pre-research composite
# are not researched, regardless of research-queue depth. Spending Haiku +
# 1 web search ($0.03-0.05) on a clearly-mediocre stub doesn't pay off.
RESEARCH_QUEUE_MIN_SCORE: int = 45

# US-role sponsorship floor (native 0-15 scale, the ``sponsorship`` component's
# native_max). For US-derived roles ``composite_score`` substitutes THIS value
# for the company's sponsorship_score, because the operator is a US citizen and
# needs no sponsorship there.
#
# Set to the FULL native_max (15) as of 2026-10-03: US roles carry no handicap.
# It was 3 while the US was a reluctant stop-gap behind CA/IE, which cost a US
# role ~28 of the composite's 130 points against a well-sponsoring foreign one.
# The operator has since pivoted to a primarily US-remote search (foreign
# employers went unresponsive once sponsorship was disclosed), so that thumb on
# the scale now weighs against the primary track. At 15 the substitution is
# simply accurate -- sponsorship is a solved problem for a US role -- and US and
# IE roles compete on stack / seniority / freshness alone.
#
# Still a country-conditional on an existing input: NOT a new component and NOT
# a parallel composite. Tune here only (0 = "zero added from sponsorship"; any
# value below 15 reintroduces a deliberate tilt toward Ireland). Only consulted
# when "US" is in TARGET_COUNTRIES.
US_SPONSORSHIP_SCORE: int = 15


VELOCITY_TIERS = [
    (7,  5),
    (14, 4),
    (21, 3),
    (45, 1),
]  # (days_since_posted, score) — first match wins; default 0. Stays on /5
   # native scale; composite_score multiplies by COMPONENTS["velocity"].multiplier.

# Freshness bonus: extra weight for very recently posted/discovered jobs.
# Stacks on top of VELOCITY_TIERS. Scored natively on the same scale as the
# composite weight so no multiplier work is needed at composite time.
FRESHNESS_TIERS = [
    (0, 8),   # posted today
    (1, 3),   # 1 day ago
    (2, 1),   # 2 days ago
]  # (max_days, bonus); older than the last threshold = 0

STALENESS_TIERS = {
    "fresh":      (0,  29),
    "soft_stale": (30, 59),
    "hard_stale": (60, 9999),
}

GHOSTED_DAYS = 21   # applications with no response after this many days auto-flip to 'ghosted'

# Second-stage aging: a 'ghosted' application still without a response this
# many days after it was submitted auto-converts to a rejection (with
# rejection_reason "ghosted_timeout"). Clears the Ghosted tab of long-dead
# applications while preserving them as rejections for metrics. Must be
# greater than GHOSTED_DAYS. See auto_age_application() below.
GHOSTED_REJECTED_DAYS = 45

# Pipeline expiry: an un-applied job (status active / cover_letter_ready) that
# has sat in the pipeline this many days since it was ingested (date_found)
# auto-archives with reason "stale_pipeline". This is age-of-ingest, distinct
# from STALENESS_TIERS (which key off the employer's date_posted and only feed
# scoring) and from auto_age_application (which ages *applications*, not jobs).
# Applied rows are never swept here — they age via auto_age_application instead.
# See scan_stale_jobs.archive_stale_jobs(), auto-run at the end of every crawl.
PIPELINE_EXPIRY_DAYS = 30

# Rejection-reason SSOT. The key is stored in
# application_tracker.rejection_reason; the value is the human label shown in
# the UI and appended to the application note. Surfaces (serve.py status
# buttons, metrics.py breakdown) import this — never hardcode a reason key or
# label elsewhere.
REJECTION_REASONS: dict[str, str] = {
    "generic":          "Generic rejection",
    "position_filled":  "Position filled",
    "interview_failed": "Interview failed",
    "ghosted_timeout":  "Auto-rejected (ghosted)",
}

# ─── Apply-queue shaping (ordering only — never filtering) ───────────────────
#
# Target mix is a fixed number of applications per country per day. Setting
# quotas "bubbles up" the top N of each country to the head of the apply queue;
# everything else follows underneath in pure rank order. Nothing is hidden or
# removed — this reorders, it never filters. Filtering stays with
# company_block_reason / gov_screen_block_reason.
#
# Set to None to get pure `apply_rank_score` ordering back — byte-identical to
# the behavior before quotas existed, no code change needed.
#
# CA was dropped and the mix retilted to US-primary on 2026-10-03. Ireland is
# capped at 4/day because its inventory is thin and it is no longer the primary
# track; the US takes the other 8 outright, PLUS whatever Ireland cannot fill
# (see APPLY_QUEUE_BACKFILL_COUNTRY).
APPLY_QUEUE_COUNTRY_QUOTAS: dict[str, int] | None = {"IE": 4, "US": 8}

# Country that absorbs any quota the other countries could not fill, so the
# bubbled block reaches DAILY_APPLICATION_GOAL whenever the inventory exists at
# all. Without this an Ireland shortfall just shrank the block: with IE at 4 and
# only one eligible Irish role, the operator saw a 9-role block and had to read
# into the unshaped tail to find their remaining target. Ireland's inventory is
# thin (39 active rows vs 124 US at the time of writing) and varies day to day,
# so the shortfall is the normal case rather than the exception.
#
# Backfill runs as a SECOND PASS over the same ranked list, after the per-country
# pass, and obeys APPLY_QUEUE_MAX_PER_COMPANY exactly as the first pass does.
# Like the quotas themselves it only ever REORDERS — a backfilled role was
# always already in the queue, just below the fold.
#
# Set to None to disable backfill and restore the plain "shrink the block"
# behavior. Ignored entirely when APPLY_QUEUE_COUNTRY_QUOTAS is None.
APPLY_QUEUE_BACKFILL_COUNTRY: str | None = "US"

# Within the bubbled-up block only, how many roles one company may hold. Without
# this a single company with deep inventory takes an entire country's quota —
# Databricks alone held 19% of the active pipeline and would have filled four
# country slots on composite alone, which is the opposite of giving smaller
# companies a look. Applies to the backfill pass too, for the same reason — a
# backfill that ignored it would hand the whole Irish shortfall to one deep-
# inventory US employer. Ignored entirely when quotas are None.
APPLY_QUEUE_MAX_PER_COMPANY: int = 2

# Daily application goal. The /today "Cover letters & apply" section auto-earns
# its green checkmark once this many applications have been logged *today*
# (counted by application_tracker.date_applied == today()). The count resets
# every day because it is derived, never stored. serve.py reads the constant,
# never hardcodes the number.
#
# Derived from the quotas when they're set, so the goal and the queue shape
# can't drift apart; falls back to a flat number under pure ranking.
DAILY_APPLICATION_GOAL_DEFAULT = 10
DAILY_APPLICATION_GOAL = (
    sum(APPLY_QUEUE_COUNTRY_QUOTAS.values())
    if APPLY_QUEUE_COUNTRY_QUOTAS else DAILY_APPLICATION_GOAL_DEFAULT
)

# Daily code-drill goal. The /today "Code drills" section auto-earns its green
# checkmark once this many drills are marked complete *today* (counted by
# drills.json completed_at == today()). Default 1 — drills are deliberate,
# low-volume practice, unlike applications. serve.py reads the constant.
DAILY_DRILL_GOAL = 1

# ─── Study drills: daily Algorithm + Interview sections on /today ─────────────
#
# Two reference docs in profile/ are the question banks; scripts/study_drills.py
# parses them (one `## N. Title` heading per item), picks today's item and
# records completions. Each section auto-earns its /today checkmark at its goal,
# exactly like DAILY_DRILL_GOAL. The banks are the operator's files — edit them
# to add or reword items; numbering is the identity, so don't renumber lightly.
ALGORITHM_REFERENCE_PATH = PROFILE_DIR / "algorithm_reference.md"
BEHAVIORAL_REFERENCE_PATH = PROFILE_DIR / "behavioral_reference.md"
ALGORITHM_DRILLS_PATH    = DATA_DIR / "algorithm_drills.json"
INTERVIEW_DRILLS_PATH    = DATA_DIR / "interview_drills.json"
DAILY_ALGORITHM_GOAL     = 1
DAILY_INTERVIEW_GOAL     = 1

# Inbox scanner look-back window (days). scripts/inbox_scan.py scans INBOX
# messages received within this many days of the scan, regardless of read
# state, and matches them to open applications. Independent of the server-side
# \Seen flag — the scanner keeps its own processed-Message-ID state so reading
# mail in your client neither hides matches from us nor is affected by us.
INBOX_SCAN_WINDOW_DAYS = 14

# ─── JSON helpers ─────────────────────────────────────────────────────────────

def _sanitize(obj):
    """Recursively strip surrogate characters from all strings in a data structure."""
    if isinstance(obj, str):
        return obj.encode("utf-8", errors="ignore").decode("utf-8")
    if isinstance(obj, list):
        return [_sanitize(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _sanitize(v) for k, v in obj.items()}
    return obj


def load_json(path: Path) -> list:
    """Load a JSON array from disk, returning [] if file doesn't exist."""
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: list) -> None:
    """Write a JSON array to disk with readable formatting."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(_sanitize(data), f, indent=2, ensure_ascii=False)


# ─── Answer-text sanitization (for application question outputs) ─────────────
#
# Application forms are typically plain-text inputs that mangle smart quotes,
# em dashes, bullets, and any HTML-ish characters. We strip these at
# generation time so the stored answer is already copy-paste safe. The web UI
# binds the copy button to the stored value, so no second pass is needed.

_ANSWER_SANITIZE_MAP: list[tuple[str, str]] = [
    ("‘", "'"),    # left single quote
    ("’", "'"),    # right single quote
    ("“", '"'),    # left double quote
    ("”", '"'),    # right double quote
    ("•", ""),     # bullet
    ("·", ""),     # middle dot
    (" ", " "),    # non-breaking space
    (">",      ""),
    ("<",      ""),
    ("*",      ""),
    ("#",      ""),
]

# Dash handling lives in regex instead of the char map because:
#   1) ``--`` and `` - `` (single hyphen between spaces) need surrounding-
#      whitespace context, not char-by-char substitution.
#   2) A single hyphen between digits (``5-10``) or inside a compound word
#      (``well-known``) must be preserved -- only prose-em-dash usage should
#      collapse to a comma.
# Every dash variant collapses to ``", "`` because that reads as natural
# prose. If a colon would have been better in a given spot, the operator
# can swap it via the editable answer textarea on the /answer-questions
# card (the manual-edit path also runs through this sanitizer).
import re as _aq_re
_DASH_PROSE_RE  = _aq_re.compile(r"\s*(?:—|–|--)\s*")
_DASH_SINGLE_RE = _aq_re.compile(r"(?<!\d)\s+-\s+(?!\d)")
_COMMA_CHAIN_RE = _aq_re.compile(r",(?:\s*,)+")
_MULTISPACE_RE  = _aq_re.compile(r"  +")


def sanitize_answer_text(text: str) -> str:
    """
    Strip / replace characters unsafe for plain-text application fields,
    and collapse AI-tell dash patterns to commas. Called on every generated
    answer AND on every manual edit before storage; the copy button uses
    the stored (already sanitized) value, so no second pass at copy time.

    Dash policy (applied after char-substitutions, in this order):
      - em / en / double-hyphen with any surrounding whitespace -> ``", "``
      - single hyphen with whitespace on both sides -> ``", "``, but only
        when not flanked by digits (so ``"5 - 10"`` survives intact)
      - chains like ``", , ,"`` collapse to a single ``","``
    """
    if not text:
        return ""
    for char, replacement in _ANSWER_SANITIZE_MAP:
        text = text.replace(char, replacement)
    text = _DASH_PROSE_RE.sub(", ", text)
    text = _DASH_SINGLE_RE.sub(", ", text)
    text = _COMMA_CHAIN_RE.sub(",", text)
    text = _MULTISPACE_RE.sub(" ", text)
    return text.strip()


# ─── Date/time helpers ────────────────────────────────────────────────────────

def today() -> str:
    """Return today's date as ISO string (YYYY-MM-DD). Always use this — never hardcode."""
    return date.today().isoformat()


def now_utc() -> str:
    """Return current UTC datetime as ISO string."""
    return datetime.now(timezone.utc).isoformat()


def days_since(iso_date: str) -> int:
    """Return number of days between iso_date and today."""
    d = date.fromisoformat(iso_date)
    return (date.today() - d).days


# ─── Geography SSOT (re-exported from geography.py) ──────────────────────────
#
# All location → country derivation and the geography pre-filter gate live in
# the dependency-free ``geography`` module (no API key, importable by the Node
# cover-letter generator via subprocess). They are re-exported here so the rest
# of the pipeline keeps using ``from config import derive_country`` etc.
# unchanged. ``TARGET_COUNTRIES`` (the US toggle) lives in geography.py;
# ``US_SPONSORSHIP_SCORE`` (a scoring concern) stays in this module, above.
from geography import (  # noqa: E402
    TARGET_COUNTRIES,
    REMOTE_ONLY_SOURCES,
    derive_country,
    is_remote_role,
    names_foreign_location,
    names_office_requirement,
    location_passes,
)

# Which country's locked work-authorization paragraph an ambiguous-location role
# gets. ``derive_country`` returns OTHER for location-flexible remote postings
# ("Worldwide", "Americas", bare "Remote"); those are worth applying to, and the
# operator would relocate for one, so they get the sponsorship-market paragraph
# rather than none.
#
# SSOT for the fallback. It was hardcoded as "CA" in BOTH
# ``serve.py`` (the /today cover-letter button) and ``run.generate_cover_letters``
# -- two copies that had to be found and changed together when Canada was dropped
# on 2026-10-03, which is exactly the drift this module exists to prevent. A
# stale value here is not cosmetic: it staples a work-permit paragraph for the
# wrong country onto a real application.
#
# Must name a country that (a) is in TARGET_COUNTRIES and (b) has a "###" section
# in profile/cover_letter_rules.md. US is NOT a valid value -- the operator is a
# citizen, so a US role gets no paragraph at all and never reaches this fallback.
COVER_LETTER_FALLBACK_COUNTRY: str = "IE"


# ─── Title-based seniority cap (mechanical, applied after Claude scoring) ───-

# Order matters: more specific patterns must come before broader ones.
# "Senior Principal" / "Sr. Principal" / "Senior Staff" must match before
# "Senior" or "Principal" alone, since substring matches are first-wins.
import re as _re

# ─── Banking rank suffixes ───────────────────────────────────────────────────
#
# Banks append an internal corporate rank to an ordinary engineering title:
# "Sr Software Developer - Assistant Vice President", "Full Stack Java Developer
# – Assistant Vice President". The rank describes pay band and signing authority,
# NOT the job — it's a Senior engineering role.
#
# Untreated this fails twice over: "vice president" is in the YAML title_exclude
# (so the pre-filter rejects the row outright) and matched bucket D (so any row
# that got in anyway had its seniority zeroed). The operator was hand-ingesting
# these to work around it.
#
# The rank is only ever a SUFFIX, after a separator. A real executive role puts
# it at the head ("Vice President, Data Engineering"), which must still be
# excluded — so anchoring to a preceding separator is what distinguishes them.
_BANKING_RANK_RE: _re.Pattern = _re.compile(
    r"\s*[-–—,|/(]\s*"                                   # separator before the rank
    r"(?:assistant\s+|associate\s+|senior\s+|sr\.?\s+|executive\s+|group\s+)?"
    # Spelled out or abbreviated. Bare "vp" is included, but only in this
    # suffix position — an executive title puts it at the head ("VP of
    # Engineering"), where the required preceding separator can't match.
    r"(?:vice\s+president|avp|svp|evp|vp)"
    # Anchored to the end, tolerating a closing paren: banks append the rank
    # last ("… - Assistant Vice President", "… (VP)"). Anchoring keeps the bare
    # "vp" alternative from biting mid-title, e.g. "… - VP Platform Tooling",
    # where the words after it are part of the actual role.
    r"\s*\)?\s*$",
    _re.I,
)


def strip_banking_rank(title: str) -> str:
    """Remove a trailing banking corporate rank from a job title.

    ``"Sr Software Developer - Assistant Vice President"`` → ``"Sr Software
    Developer"``. Leaves an executive title alone, because there the rank is the
    head noun rather than a suffix: ``"Vice President, Data Engineering"`` is
    returned unchanged and still hits the VP exclusion.

    SSOT for this normalization. Applied by ``title_seniority_cap`` and by both
    pre-filters (before the exclude + seniority checks) so one rule covers
    ranking and intake."""
    t = (title or "").strip()
    if not t:
        return t
    stripped = _BANKING_RANK_RE.sub("", t).strip()
    # Refuse to strip the title down to nothing (a bare "Vice President" row):
    # returning "" would make it look like an unclassifiable title instead of
    # the executive role it is.
    return stripped.rstrip(" -–—,|(/") if stripped else t

# Target is **Senior**. Staff sits one step above and plain (unprefixed)
# engineering titles one step below; both are real but slightly weaker fits, so
# they share a single adjacent bucket rather than getting their own tiers.
#
# Senior became the target after a Staff-level interview ended on insufficient
# team-leadership experience — the gap at Staff is scope, not stack. Principal
# is now out of range entirely (also removed from the YAML seniority allowlist
# and added to title_exclude, so these no longer ingest); the D entry here is
# defense-in-depth for a manual paste, which bypasses both pre-filters.
_SENIORITY_BUCKETS: list[tuple[str, _re.Pattern, int]] = [
    # Bucket D — out of range (cap 0). Listed first so they beat the broader
    # Senior / Staff patterns below ("Senior Principal" must not read as Senior).
    ("D", _re.compile(r"\bdistinguished\b",                _re.I), 0),
    ("D", _re.compile(r"\bfellow\b",                       _re.I), 0),
    ("D", _re.compile(r"\bprincipal\b",                    _re.I), 0),
    # A bank rank suffix is stripped before matching, so a surviving VP/SVP here
    # is a genuine executive title.
    ("D", _re.compile(r"\bvp\b",                           _re.I), 0),
    ("D", _re.compile(r"\bvice\s+president\b",             _re.I), 0),
    ("D", _re.compile(r"\bjunior\b",                       _re.I), 0),
    ("D", _re.compile(r"\bjr\.?\b",                        _re.I), 0),
    ("D", _re.compile(r"\bintern\b",                       _re.I), 0),
    ("D", _re.compile(r"\bentry[-\s]level\b",              _re.I), 0),
    ("D", _re.compile(r"\bassociate\s+(software\s+)?engineer\b", _re.I), 0),

    # "Senior Staff" is senior TO Staff, not a Senior role — it must be matched
    # before bucket A's bare \bsenior\b, which would otherwise read it as target.
    ("B", _re.compile(r"\bsenior\s+staff\b",               _re.I), 20),
    ("B", _re.compile(r"\bsr\.?\s+staff\b",                _re.I), 20),

    # Bucket A — at target (no cap): Senior.
    ("A", _re.compile(r"\bsenior\b",                       _re.I), 25),
    ("A", _re.compile(r"\bsr\.?[\s.]",                     _re.I), 25),

    # Bucket B — one step off in either direction (cap 20). Above: Staff, Lead,
    # Tech Lead, Architect.
    ("B", _re.compile(r"\bstaff\b",                        _re.I), 20),
    ("B", _re.compile(r"\blead\s+(engineer|developer)\b",  _re.I), 20),
    ("B", _re.compile(r"\btech\s+lead\b",                  _re.I), 20),
    ("B", _re.compile(r"\barchitecte?\b",                  _re.I), 20),
    # Below: plain, unprefixed engineering titles ("Software Engineer",
    # "Software Engineer III", "Backend Engineer, Data"). Reached only when no
    # Senior/Staff/Principal word matched above, so these really are unprefixed.
    ("B", _re.compile(r"\b(software|backend|back[-\s]end|data|platform|systems?)"
                      r"\s+(engineer|developer)\b",        _re.I), 20),
    ("B", _re.compile(r"\bengineer\s+(?:i{1,3}|[123])\b",  _re.I), 20),
]


def title_seniority_cap(title: str) -> tuple[str, int]:
    """
    Classify a job title and return (bucket_letter, max_seniority_score).

    A banking rank suffix is stripped first (``strip_banking_rank``), so
    "Sr Software Developer - Assistant Vice President" is classified on
    "Sr Software Developer" and lands at target instead of being zeroed as a VP.

    Defaults to ('B', 20) when nothing matches. An unrecognized title is far
    more likely to be an unprefixed engineering role than a Senior one, and the
    old ('A', 25) default silently granted target credit to anything the
    patterns missed.
    """
    t = strip_banking_rank(title)
    for bucket, pat, cap in _SENIORITY_BUCKETS:
        if pat.search(t):
            return bucket, cap
    return "B", 20


def apply_title_cap(raw_seniority: int, title: str) -> int:
    """Cap a raw Claude seniority score by the job title bucket."""
    _, cap = title_seniority_cap(title)
    return max(0, min(cap, int(raw_seniority)))


# ─── Scoring helpers (mechanical — no Claude needed) ─────────────────────────

# Trailing company-boilerplate markers. ATS JDs typically end with About /
# EEO / Benefits / Pay-Range-Transparency blocks that match stack keywords
# incidentally (e.g. "Apache Spark" in Databricks' About blurb appears on
# every Databricks JD, even pure-frontend ones). We truncate the JD at the
# earliest marker before keyword scoring.
#
# Safety: only search the trailing half — a heading like "About this role"
# inside the body description won't trip the heuristic.
_BOILERPLATE_MARKERS: tuple[_re.Pattern, ...] = (
    # Greenhouse structural wrappers
    _re.compile(r'<div\s+class\s*=\s*"content-conclusion"',                              _re.I),
    _re.compile(r'<div\s+class\s*=\s*"content-pay-transparency"',                        _re.I),
    # HTML section headings (<strong>/<b>/<h1-6>)
    _re.compile(r'<(?:strong|b|h[1-6])\b[^>]*>\s*about\s+\w',                            _re.I),
    _re.compile(r'<(?:strong|b|h[1-6])\b[^>]*>\s*(?:our\s+)?commitment\s+to\s+diversity', _re.I),
    _re.compile(r'<(?:strong|b|h[1-6])\b[^>]*>\s*equal\s+(?:opportunity|employment)',    _re.I),
    _re.compile(r'<(?:strong|b|h[1-6])\b[^>]*>\s*e\.?e\.?o',                             _re.I),
    _re.compile(r'<(?:strong|b|h[1-6])\b[^>]*>\s*pay\s+range\s+transparency',            _re.I),
    _re.compile(r'<(?:strong|b|h[1-6])\b[^>]*>\s*compliance\b',                          _re.I),
    _re.compile(r'<(?:strong|b|h[1-6])\b[^>]*>\s*benefits?\s*</',                        _re.I),
    # Plaintext heading patterns (start of line/paragraph)
    _re.compile(r'(?m)^\s*about\s+us\b',                                                 _re.I),
    _re.compile(r'(?m)^\s*about\s+the\s+company\b',                                      _re.I),
    _re.compile(r'(?m)^\s*equal\s+(?:opportunity|employment)\s+employer\b',              _re.I),
    _re.compile(r'(?m)^\s*our\s+commitment\s+to\s+diversity\b',                          _re.I),
    # RemoteOK spam-protector tag (always at very end of those JDs)
    _re.compile(r'\bplease\s+mention\s+the\s+word\s+\*\*',                               _re.I),
)


def strip_company_boilerplate(jd_text: str) -> str:
    """
    Return ``jd_text`` truncated at the earliest trailing-boilerplate marker
    in the trailing half. If no marker matches, returns the input unchanged.
    Used by ``compute_stack_score`` to avoid scoring keywords that only
    appear in the company's About / EEO / Benefits / Pay-Range sections.
    """
    if not jd_text:
        return ""
    n = len(jd_text)
    search_from = n // 2
    earliest = n
    for pat in _BOILERPLATE_MARKERS:
        m = pat.search(jd_text, search_from)
        if m and m.start() < earliest:
            earliest = m.start()
    return jd_text[:earliest]


def compute_stack_score(jd_text: str) -> int:
    """
    Keyword-based stack match score over the role body of ``jd_text``.

    Two filters distinguish this from a naive substring scan:
      1. Trailing company boilerplate (About / EEO / Benefits / Pay Range)
         is dropped via ``strip_company_boilerplate`` so keywords only
         appearing there (e.g. "Apache Spark" in Databricks' About blurb)
         don't count.
      2. Keyword matching uses word-boundary regex (``\\bkw\\b``) so e.g.
         "java" no longer matches "javascript".
    """
    text = strip_company_boilerplate(jd_text).lower()
    score = 0
    for keyword, pts in STACK_KEYWORDS.items():
        if _re.search(rf"\b{_re.escape(keyword)}\b", text):
            score += pts
    return min(STACK_SCORE_MAX, score)


def compute_velocity_score(date_posted: str | None) -> int:
    """
    Hiring velocity score based on days since posting. Recomputed on every
    call (not stored on the record) so the score decays as the job ages.
    Returns 0 when the date is missing or malformed.
    """
    if not date_posted:
        return 0
    try:
        age = days_since(date_posted[:10])
    except ValueError:
        return 0
    for threshold, score in VELOCITY_TIERS:
        if age <= threshold:
            return score
    return 0


def compute_staleness(date_posted: str | None) -> str:
    """Return staleness tier string."""
    if not date_posted:
        return "fresh"
    age = days_since(date_posted)
    if age < 30:
        return "fresh"
    if age < 60:
        return "soft_stale"
    return "hard_stale"


def compute_freshness_bonus(job: dict) -> int:
    """
    Bonus for very recently posted/discovered jobs. Recomputed on every call
    (not stored on the record) so the score decays naturally as the job ages.

    Prefers ``job['date_posted']`` (source-supplied YYYY-MM-DD); falls back to
    ``job['date_found']`` (full ISO ingest timestamp) when posting date is
    unavailable. Only the date portion is used — sub-day precision on
    ``date_found`` is intentionally ignored because source ``date_posted``
    is day-grained, so finer tiers would only be honest for one input.
    """
    raw = job.get("date_posted") or job.get("date_found") or ""
    if not raw:
        return 0
    iso_date = raw[:10]
    try:
        age = days_since(iso_date)
    except ValueError:
        return 0
    for threshold, bonus in FRESHNESS_TIERS:
        if age <= threshold:
            return bonus
    return 0


# ─── JD-level no-sponsorship filter (mechanical, runs at ingest time) ────────-
#
# Some JDs explicitly state the company will not sponsor a visa for the role.
# ``ingest.py`` uses ``detect_no_sponsorship`` to discard those postings before
# the Claude scoring call — saving the API cost and keeping them out of the
# pipeline entirely.
#
# This is a HARD ingest-time discard, parallel to ``ethics_hard_exclude`` on
# the company record but operating per-JD. It is intentionally separate from
# the composite's ``sponsorship`` component (0-15 company-level score based
# on the org's historical sponsorship record) — that score can still be good
# even when an individual posting opts out.
#
# Patterns deliberately err on false negatives over false positives: each
# requires an explicit negation token near the word "sponsor".
# Caught (representative): "we are unable to provide visa sponsorship",
# "we do not sponsor visas", "this role does not offer sponsorship",
# "must be authorized to work without sponsorship", "no visa sponsorship
# available", "sponsorship is not available for this position".
# Intentionally NOT caught: "we sponsor visas", "visa sponsorship available",
# "open to sponsorship".

_NO_SPONSORSHIP_PATTERNS: list[_re.Pattern] = [
    # Subject + negation + (within ~40 chars) the word "sponsor".
    _re.compile(
        r"\b(?:un(?:able|willing)|cannot|can'?t|won'?t|"
        r"(?:do(?:es)?|will|are|is|am)\s+not|"
        r"do(?:es)?n'?t|aren'?t|isn'?t|not\s+able)\b"
        r"[^.!?\n]{0,40}?\bsponsor",
        _re.I,
    ),
    # "without ... sponsor" — implies candidate must already be authorized.
    _re.compile(r"\bwithout\b[^.!?\n]{0,40}?\bsponsor", _re.I),
    # "no (visa|work) sponsorship"
    _re.compile(r"\bno\s+(?:visa\s+|work\s+(?:visa\s+)?)?sponsorship\b", _re.I),
    # "sponsorship ... not available/offered/provided/possible"
    _re.compile(
        r"\bsponsorship\b[^.!?\n]{0,30}?\bnot\s+(?:available|offered|provided|possible)\b",
        _re.I,
    ),
    # "not eligible for ... sponsor[ship]"
    _re.compile(r"\bnot\s+eligible\b[^.!?\n]{0,40}?\bsponsor", _re.I),
]


def detect_no_sponsorship(jd_text: str) -> str | None:
    """
    Scan JD text for an explicit refusal to sponsor a visa. Returns a short
    snippet around the first match (for logging), or None if no refusal
    language is found. Caller owns the discard/log decision.
    """
    if not jd_text:
        return None
    for pat in _NO_SPONSORSHIP_PATTERNS:
        m = pat.search(jd_text)
        if m:
            start = max(0, m.start() - 20)
            end   = min(len(jd_text), m.end() + 20)
            return jd_text[start:end].strip()
    return None


# ─── Inbox email classification (deterministic; used by inbox_scan.py) ────────-
#
# scripts/inbox_scan.py matches inbox messages to open applications, then calls
# ``classify_inbox_email`` to decide whether the message reads like a rejection
# or an interview request. Per the project's "deterministic rules belong in
# code" principle, the phrase rules live here (the SSOT), not in a prompt — the
# scanner never calls an LLM. Matches are *staged* for one-click operator review
# in the /today "Status updates" section; nothing mutates automatically, so the
# rules bias toward recall (a few false positives are harmless — the operator
# confirms or dismisses each).
#
# Ordering matters: rejection is checked FIRST because a rejection email often
# contains the word "interview" ("thank you for interviewing", "we won't be
# advancing you to the interview stage") or "offer" ("not extending an offer"),
# whereas genuine interview/offer messages rarely contain unambiguous rejection
# language. The order is rejection → offer → interview, so a rejection that
# mentions "interview"/"offer" isn't mislabeled.
#
# Application-received confirmations ("Thank you for applying …") are NOT a
# status change and must not be surfaced. Their two boilerplate traps are
# handled without a separate acknowledgment list: (1) conditional rejection
# phrasing ("If you are not selected for this position …") is skipped via the
# ``_CONDITIONAL_LEAD_RE`` guard on the generic-rejection bucket, and (2) social
# invitations ("we'd like to invite you to follow us on LinkedIn") no longer
# trip the interview rules — "invite" only counts when followed by an
# interview/call word.

# Phrases that mark the role itself as closed/filled → rejection_reason
# "position_filled" (checked before the generic rejection bucket).
_POSITION_FILLED_PATTERNS: list[_re.Pattern] = [
    _re.compile(r"\b(?:position|role|vacancy|req(?:uisition)?)\b[^.!?\n]{0,40}?\b(?:has been|was|been|is now)\s+filled\b", _re.I),
    _re.compile(r"\bfilled\s+(?:the|this)\s+(?:position|role|vacancy)\b", _re.I),
    _re.compile(r"\b(?:position|role|vacancy)\b[^.!?\n]{0,30}?\b(?:is\s+)?no\s+longer\s+(?:available|open)\b", _re.I),
    _re.compile(r"\b(?:position|role|req(?:uisition)?)\b[^.!?\n]{0,30}?\b(?:has been|was)\s+closed\b", _re.I),
]

# General rejection phrases → rejection_reason "generic".
_REJECTION_PATTERNS: list[_re.Pattern] = [
    _re.compile(r"\bmov(?:e|ing)\s+forward\s+with\s+other\b", _re.I),
    _re.compile(r"\b(?:decided|chosen)\s+to\s+(?:move\s+forward|proceed|pursue)\s+with\s+other\b", _re.I),
    _re.compile(r"\b(?:will\s+not|won'?t|not)\s+be\s+(?:moving|proceeding|progressing|advancing)\b", _re.I),
    _re.compile(r"\bnot\s+(?:be\s+)?(?:selected|moving\s+forward|progressing)\b", _re.I),
    _re.compile(r"\bregret\s+to\s+inform\b", _re.I),
    _re.compile(r"\bpursue\s+other\s+(?:candidates|applicants)\b", _re.I),
    _re.compile(r"\bno\s+longer\s+(?:be\s+)?(?:considering|under\s+consideration)\b", _re.I),
    _re.compile(r"\bnot\s+(?:be\s+)?extend(?:ing)?\s+an?\s+offer\b", _re.I),
    _re.compile(r"\bdecided\s+not\s+to\s+(?:move|proceed|continue)\b", _re.I),
    # "won't"/"can't"/"unable" as well as "not": Whatnot's rejection reads
    # "Unfortunately, … we won't be able to invite you to the next round", and a
    # bare `not` never matches inside a contraction, so it went unstaged.
    _re.compile(r"\bunfortunately\b[^.!?\n]{0,60}?\b(?:not|won't|can't|cannot|unable|other\s+candidates|another\s+candidate)\b", _re.I),
    _re.compile(r"\b(?:won't|will\s+not|can't|cannot|unable\s+to|not\s+able\s+to)\s+(?:be\s+able\s+to\s+)?(?:invite|move|advance|progress)\s+you\b", _re.I),
    _re.compile(r"\bwish\s+you\s+(?:the\s+best|luck)\s+(?:in|with)\s+your\b", _re.I),
]

# Advancement phrases → email signal "interview". This is only a *signal that
# the process moved forward* (recruiter screen OR interview invitation both land
# here); the concrete status to apply — recruiter_screen vs interview — is a
# function of the application's current status, resolved by
# ``suggest_status_transition``. "invite" only counts when it precedes an
# interview/call word, so "invite you to follow us on LinkedIn" is not a match.
_INTERVIEW_PATTERNS: list[_re.Pattern] = [
    _re.compile(r"\b(?:would|we'?d|like|love)\s+to\s+(?:schedule|set\s+up|arrange|chat|talk|connect|speak)\b", _re.I),
    _re.compile(r"\binvite\s+you\s+(?:to|for)\b[^.!?\n]{0,30}?\b(?:interview|conversation|call|next\s+round|chat|screen|meeting)\b", _re.I),
    _re.compile(r"\bschedule\s+(?:a|an|your|some\s+time\s+for\s+a)\s+(?:call|interview|chat|conversation|screen|time)\b", _re.I),
    _re.compile(r"\bset\s+up\s+(?:a|an|some)\s+(?:call|time|interview|chat|conversation)\b", _re.I),
    _re.compile(r"\byour\s+availabilit(?:y|ies)\b", _re.I),
    _re.compile(r"\b(?:are|when\s+are)\s+you\s+available\b", _re.I),
    # …"screen" OR "interview": a calendar invitation titles itself "Recruiter
    # Phone Interview with <company>" and says nothing else — none of the
    # scheduling phrases above appear in one, because the scheduling already
    # happened.
    _re.compile(r"\b(?:phone|recruiter|technical|initial|onsite|hiring\s+manager)\s+(?:screen|interview)\b", _re.I),
    _re.compile(r"\b(?:book|find|pick)\s+a\s+time\b", _re.I),
    _re.compile(r"\bcalendly\b", _re.I),
    _re.compile(r"\bmov(?:e|ing)\s+(?:you\s+)?forward\s+to\s+(?:the\s+)?(?:next|interview)\b", _re.I),
    _re.compile(r"\bnext\s+steps?\b[^.!?\n]{0,40}?\b(?:schedule|call|interview|availabilit|meet)\b", _re.I),
]

# An application-received confirmation ("Thank you for applying to X") is NOT a
# status change. Its boilerplate trips the two weaker signals almost by design:
#   * future-tense advancement — "if your experience is a match, one of our team
#     members will contact you to schedule a call" reads as an interview invite;
#     Ping Identity's Greenhouse acknowledgement was surfaced as a Recruiter
#     Screen on exactly that sentence.
#   * "questions? just reply to this email" reads as a human asking one.
# Identifying the genre is far more reliable than trying to special-case every
# such sentence, so `detect_status` suppresses BOTH weaker signals once these
# match — but only after rejection/offer, since real rejections routinely open
# with "thank you for applying".
_ACKNOWLEDGEMENT_PATTERNS: list[_re.Pattern] = [
    _re.compile(r"\bthank(?:s|\s+you)\b[^.!?\n]{0,30}?\bfor\s+(?:applying|your\s+application|your\s+recent\s+application)\b", _re.I),
    _re.compile(r"\bwe(?:'ve|\s+have)\s+received\s+your\s+(?:application|submission|resume|cv)\b", _re.I),
    _re.compile(r"\byour\s+application\b[^.!?\n]{0,30}?\b(?:has\s+been|was|is)\s+received\b", _re.I),
    _re.compile(r"\bapplication\s+(?:has\s+been\s+)?received\b", _re.I),
    _re.compile(r"\bthis\s+(?:email|message)\s+confirms\b[^.!?\n]{0,40}?\bapplication\b", _re.I),
]


# A DIRECT invitation beats the acknowledgement bail-out. A genuine screen
# invite routinely OPENS with the very sentence that identifies boilerplate —
# "Thanks for your application to our Senior Software Engineer role" — and then
# invites you; a MongoDB recruiter screen was dropped on exactly that, because
# the bail-out returned "no signal" before the interview patterns ever ran.
#
# What makes these safe to check first is that every one of them is addressed to
# the reader in the PRESENT tense. An acknowledgement's advancement language is
# always conditional future — "if your experience is a match, one of our team
# members will contact you to schedule a call" — so it can't fake them. Keep
# that line when adding a pattern: "a recruiter will reach out to schedule an
# initial phone screen" belongs in `_INTERVIEW_PATTERNS` (suppressible), NOT
# here, or the Ping Identity false positive comes straight back.
_DIRECT_INVITATION_PATTERNS: list[_re.Pattern] = [
    _re.compile(r"\b(?:i|we)(?:'d|\s+would)\s+(?:love|like)\s+to\s+(?:chat|speak|talk|connect|meet)\b", _re.I),
    _re.compile(r"\bself[-\s]?schedule\b", _re.I),
    _re.compile(r"\brequesting\s+that\s+you\s+schedule\b", _re.I),
    _re.compile(r"\bschedule\s+(?:your|an?)\s+(?:interview|screen|phone\s+(?:call|screen|interview))\b", _re.I),
    _re.compile(r"\byour\s+availabilit(?:y|ies)\b", _re.I),
    _re.compile(r"\bcalendly\b", _re.I),
]


def detect_direct_invitation(subject: str, body: str) -> str:
    """Matched snippet if the message invites the candidate to talk *now*, else "".

    SSOT for "this is a real invitation, whatever else the message says". Checked
    by `classify_inbox_email` BEFORE the acknowledgement bail-out — see the
    banner above."""
    return _first_match_evidence(f"{subject or ''}\n{body or ''}",
                                 _DIRECT_INVITATION_PATTERNS,
                                 skip_conditional=True) or ""


def detect_acknowledgement(subject: str, body: str) -> str:
    """Matched snippet if this is an application-received confirmation, else "".

    SSOT for "this is an acknowledgement, not a status change". Used by
    `detect_status` to suppress the interview and needs-reply signals; never to
    suppress a rejection or an offer, which are checked first."""
    return _first_match_evidence(f"{subject or ''}\n{body or ''}",
                                 _ACKNOWLEDGEMENT_PATTERNS) or ""


# Offer phrases → status "offer". Checked AFTER rejection so "we will not be
# extending an offer" resolves to a rejection, not an offer.
_OFFER_PATTERNS: list[_re.Pattern] = [
    _re.compile(r"\b(?:pleased|excited|thrilled|happy|delighted)\s+to\s+(?:offer|extend)\b", _re.I),
    _re.compile(r"\b(?:extend|extending)\s+(?:to\s+you\s+)?an?\s+offer\b", _re.I),
    _re.compile(r"\bwe(?:'d| would)\s+like\s+to\s+offer\s+you\b", _re.I),
    _re.compile(r"\boffer\s+of\s+employment\b", _re.I),
    _re.compile(r"\b(?:formal|written|verbal)\s+offer\b", _re.I),
    _re.compile(r"\boffer\s+letter\b", _re.I),
    _re.compile(r"\byour\s+offer\s+(?:letter|package|details)\b", _re.I),
]

# A rejection phrase embedded in a conditional clause ("If you are not selected
# for this position …") is application-confirmation boilerplate, not a rejection.
_CONDITIONAL_LEAD_RE = _re.compile(
    r"\b(?:if|should|unless|whether|in\s+case|in\s+the\s+event)\b[^.!?\n]{0,25}$", _re.I)

# An offer phrase in a hypothetical or negated clause is not an offer. Life360's
# anti-recruiting-scam footer — appended to every mail it sends, acknowledgements
# included — says "we will never request your bank details … before you've
# received and signed any formal offer", and was staged as an OFFER.
_HYPOTHETICAL_OFFER_LEAD_RE = _re.compile(
    r"\b(?:any|before|until|prior\s+to|never|without|no)\b[^.!?\n]{0,40}$", _re.I)


def _first_match_evidence(text: str, patterns: list[_re.Pattern],
                          skip_conditional: bool = False,
                          skip_lead_re: _re.Pattern | None = None) -> str | None:
    """Return a short snippet around the first matching pattern, or None. When
    ``skip_conditional`` is set, a match whose lead-in is a conditional clause
    ("if you are not selected …") is skipped — that phrasing is confirmation
    boilerplate, not an actual status change. ``skip_lead_re`` adds a further
    lead-in to skip on (see `_HYPOTHETICAL_OFFER_LEAD_RE`).

    Curly apostrophes are folded to straight ones first, so a pattern written
    as ``won't`` also matches the ``won’t`` most HTML mail actually contains."""
    text = text.replace("’", "'").replace("‘", "'")
    for pat in patterns:
        for m in pat.finditer(text):
            lead = text[max(0, m.start() - 50):m.start()]
            if skip_conditional and _CONDITIONAL_LEAD_RE.search(lead[-30:]):
                continue
            if skip_lead_re is not None and skip_lead_re.search(lead):
                continue
            start = max(0, m.start() - 25)
            end   = min(len(text), m.end() + 25)
            return " ".join(text[start:end].split())
    return None


# ─── "Needs a reply" detection ───────────────────────────────────────────────
#
# A recruiter asking a clarifying question — "can you confirm you're open to
# relocating to Ireland?" — is neither a rejection nor an interview invitation,
# so it matched none of the four signals above and `inbox_scan` dropped it on
# the floor. It never reached the staged queue, so a real human waiting on a
# reply looked identical to silence.
#
# Two independent signals must BOTH hold, which is what keeps this off the
# acknowledgement flood:
#   1. a human sender — boilerplate comes from no-reply@ / careers@ / talent@
#   2. the mail actually asks something
# Keyword matching alone would fire on "Questions? Just reply to this email" in
# every automated acknowledgement; the sender test excludes those outright.
_AUTOMATED_SENDER_RE: _re.Pattern = _re.compile(
    r"(?:^|[<\s])(?:"
    r"no[-_.]?reply|do[-_.]?not[-_.]?reply|donotreply|noreply"
    r"|careers?|jobs?|talent|recruit(?:ing|ment)?|hr|people(?:ops)?"
    r"|notifications?|mailer|postmaster|bounce|automated?|system"
    r")[-_.a-z0-9]*@",
    _re.I,
)

# Mail sent BY an applicant-tracking platform is automated whatever the local
# part says. Salesforce's acknowledgement arrives as `salesforce@myworkday.com`,
# whose local part is just the company name and so passed the local-part test
# above — the domain is the reliable signal.
# NOTE: ATS platforms send from dedicated RELAY domains that are not the domain
# you apply on — Greenhouse mails from `us.greenhouse-mail.io`, not
# `greenhouse.io`. Listing only the apply-side domain silently misses every
# message they actually send, which is how a Greenhouse acknowledgement reached
# the needs-reply and status detectors. When adding a platform, add its relay.
# Interview-SCHEDULING platforms belong here too, for the same reason: MongoDB's
# recruiter mails through Guide (`notifications@mail3.guide.co`) and names the
# employer only in the subject, so without the relay listed here
# `inbox_scan.company_matches` has no route to the company at all — which is how
# a recruiter screen went unmatched.
_ATS_SENDER_DOMAIN_RE: _re.Pattern = _re.compile(
    r"@(?:[a-z0-9-]+\.)*(?:"
    r"myworkday\.com|workday\.com|greenhouse\.io|greenhouse-mail\.io"
    r"|greenhousemail\.io|lever\.co|ashbyhq\.com|guide\.co|goodtime\.io"
    r"|icims\.com|taleo\.net|successfactors\.com|smartrecruiters\.com"
    r"|workable\.com|jobvite\.com|bamboohr\.com|breezy\.hr|teamtailor\.com"
    r"|applytojob\.com|recruitee\.com|hire\.lever\.co|myworkdayjobs\.com"
    r"|smartrecruiters\.net|jazzhr\.com|paylocity\.com|dayforcehcm\.com"
    r")\b",
    _re.I,
)


def is_ats_sender(from_header: str) -> bool:
    """True if the From header is an applicant-tracking platform's relay domain.
    Narrower than `is_automated_sender` (which also fires on `no-reply@` style
    local parts) — this one answers "is a hiring system speaking for a company",
    which is what lets `inbox_scan` trust a company name it finds in the
    subject line."""
    return bool(_ATS_SENDER_DOMAIN_RE.search(from_header or ""))


# Words that mark a message as being about a job application at all. The inbox
# matcher requires one, because "from a domain that looks like the employer" is
# not enough on its own: Microsoft Rewards mails from `microsoftrewards.com`,
# whose label contains "microsoft", and a prize-draw promo about Harry Styles
# tickets was matched to a Microsoft application and flagged as needing a reply.
# Kept deliberately narrow — "offer" and "job" are excluded because marketing
# mail is full of both.
_RECRUITING_RELEVANCE_RE: _re.Pattern = _re.compile(
    r"\b(?:applicat\w*|applied|applying|candidat\w*|recruit\w*|hiring"
    r"|interview\w*|position|vacancy|requisition|r[ée]sum[ée]|curriculum\s+vitae"
    r"|talent\s+(?:team|acquisition)|hiring\s+manager|your\s+role)\b",
    _re.I,
)


def looks_like_recruiting_mail(subject: str, body: str) -> bool:
    """True if the message is plausibly about a job application. A relevance
    gate for inbox matching only — never a status signal."""
    return bool(_RECRUITING_RELEVANCE_RE.search(f"{subject or ''}\n{body or ''}"))

_NEEDS_REPLY_PATTERNS: list[_re.Pattern] = [
    _re.compile(r"\b(?:can|could|would)\s+you\s+(?:please\s+)?(?:confirm|clarify|let\s+me\s+know|share|tell\s+me)\b", _re.I),
    _re.compile(r"\bjust\s+(?:to\s+)?(?:confirm|check(?:ing)?|clarify)\b", _re.I),
    _re.compile(r"\bwant(?:ed)?\s+to\s+(?:confirm|check|clarify|make\s+sure)\b", _re.I),
    _re.compile(r"\bare\s+you\s+(?:still\s+)?(?:interested|open\s+to|willing|able)\b", _re.I),
    _re.compile(r"\bwould\s+you\s+be\s+(?:open|willing|able|interested)\b", _re.I),
    _re.compile(r"\bquick\s+question\b", _re.I),
    _re.compile(r"\ba\s+(?:few|couple\s+of)\s+questions?\b", _re.I),
    # Must be a REQUEST to confirm, not a statement containing "confirm that".
    # A bare `confirm\s+that` fired on terms-and-conditions boilerplate — "by
    # redeeming points you confirm that you have reached the age of majority" —
    # which is nobody asking the reader anything. "can/could/would you confirm"
    # is covered by the first pattern above.
    _re.compile(r"\b(?:please|kindly)\s+(?:confirm|clarify)\b", _re.I),
    _re.compile(r"\blet\s+me\s+know\s+(?:if|whether|your)\b", _re.I),
    _re.compile(r"\b(?:require|need)\s+(?:visa\s+)?sponsorship\b", _re.I),
    _re.compile(r"\b(?:willing|open)\s+to\s+relocat", _re.I),
    _re.compile(r"\bwork\s+authoriz(?:ation|ed)\b", _re.I),
    _re.compile(r"\bsalary\s+expectations?\b", _re.I),
    _re.compile(r"\bnotice\s+period\b", _re.I),
]


def is_automated_sender(from_header: str) -> bool:
    """True if the From header looks like an automated mailbox rather than a
    person. SSOT for the human-sender half of the needs-reply check.

    Two tests: a boilerplate local part (``no-reply@``, ``careers@``, …) and an
    ATS platform domain. The domain test exists because Workday sends as
    ``salesforce@myworkday.com`` — a local part that is just the company name,
    which sails past the first test."""
    hdr = from_header or ""
    return bool(_AUTOMATED_SENDER_RE.search(hdr)
                or _ATS_SENDER_DOMAIN_RE.search(hdr))


def detect_needs_reply(subject: str, body: str, from_header: str) -> str:
    """Return the matched snippet if this looks like a human asking a question
    that wants an answer, else "". Requires a non-automated sender AND a
    question — see the banner above for why both."""
    if is_automated_sender(from_header):
        return ""
    # Quoted history is stripped BEFORE any matching, not just before the
    # bare-"?" check: a later message in the thread quotes the original
    # question, and matching that would re-flag something already answered.
    prose    = _strip_quoted_reply(body or "")
    haystack = f"{subject or ''}\n{prose}"
    ev = _first_match_evidence(haystack, _NEEDS_REPLY_PATTERNS)
    if ev:
        return ev
    # A bare question mark from a human still counts, in the new prose only —
    # but the question has to be aimed at the reader. Boilerplate is full of
    # rhetorical ones ("So what's next?", "Questions?", "Why join us?"), and
    # Salesforce's acknowledgement was flagged on exactly that. A question that
    # genuinely wants an answer from the candidate almost always says "you" or
    # "your"; a rhetorical section heading almost never does.
    for line in prose.splitlines():
        s = line.strip()
        if "?" in s and len(s) > 12 and _re.search(r"\byou\b|\byour\b", s, _re.I):
            return s[:200]
    return ""


def _strip_quoted_reply(body: str) -> str:
    """Drop quoted history from a reply chain: '>' quotes, and everything after
    an 'On <date>, <person> wrote:' or '-----Original Message-----' marker."""
    cut = _re.split(
        r"\n\s*(?:-{2,}\s*Original Message|On .{0,80}\bwrote:|From:\s)",
        body or "", maxsplit=1,
    )[0]
    return "\n".join(l for l in cut.splitlines() if not l.lstrip().startswith(">"))


# ─── "Application limit reached" detection ───────────────────────────────────
#
# Some employers cap applications per candidate ("you've reached the maximum
# number of four applications allowed within a 30-day timeframe"). That's a fact
# about the COMPANY, not the status of one application, so it is detected apart
# from classify_inbox_email and becomes a hold (see record_company_hold).
# "Reached/exceeded" is required: a policy footer that merely states the cap must
# not start a timer.
_APPLICATION_LIMIT_PATTERNS: list[_re.Pattern] = [
    _re.compile(r"\bapplications?\s+limit\s+(?:has\s+been\s+|was\s+)?(?:reached|exceeded|met)\b", _re.I),
    _re.compile(r"\b(?:reached|exceeded|hit|met)\b[^.!?\n]{0,40}\bapplications?\s+limit\b", _re.I),
    _re.compile(r"\b(?:reached|exceeded|hit|met)\b[^.!?\n]{0,40}\b(?:maximum|limit)\b[^.!?\n]{0,40}\bapplications\b", _re.I),
]
_LIMIT_HYPOTHETICAL_LEAD_RE = _re.compile(
    r"\b(?:if|once|when|after|until|unless|should|have\s+not|haven't)\b[^.!?\n]{0,40}$", _re.I)

# A duration only counts in a sentence about applying, and never in one about
# keeping data ("we retain applications for 24 months").
_LIMIT_CONTEXT_RE = _re.compile(
    r"\b(?:limit|maximum|re-?apply|apply(?:ing)?|applications?|window|time\s?frame)\b", _re.I)
_LIMIT_NOISE_RE = _re.compile(r"\b(?:retain|retention|privacy|personal\s+data|on\s+file)\b", _re.I)
_NUMBER_WORDS = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split(), 1)}
_LIMIT_PERIOD_RE = _re.compile(
    r"\b(\d{1,3}|" + "|".join(_NUMBER_WORDS) + r")(?:\s*\(\d+\))?[\s-]+"
    r"(?:calendar[\s-]+|consecutive[\s-]+)?(day|week|month|year)s?\b", _re.I)
# Months round up: a day late costs nothing, a day early wastes an application.
_PERIOD_DAYS = {"day": 1, "week": 7, "month": 31, "year": 365}


def detect_application_limit(subject: str, body: str) -> tuple[int | None, str] | None:
    """If the email says you've hit the employer's application limit, return
    ``(days, evidence)``; otherwise None.

    ``days`` is the period the email states — the longest, if it states several —
    or None when it states none. A missing period is never guessed: the caller
    reports it and leaves the email for the operator."""
    text = f"{subject or ''}\n{body or ''}"
    ev = _first_match_evidence(text, _APPLICATION_LIMIT_PATTERNS,
                               skip_lead_re=_LIMIT_HYPOTHETICAL_LEAD_RE)
    if not ev:
        return None
    days, period_ev = None, ev
    for sentence in _re.split(r"[.!?\n]+", text):
        if not _LIMIT_CONTEXT_RE.search(sentence) or _LIMIT_NOISE_RE.search(sentence):
            continue
        for m in _LIMIT_PERIOD_RE.finditer(sentence):
            n = _NUMBER_WORDS.get(m.group(1).lower()) or int(m.group(1))
            d = n * _PERIOD_DAYS[m.group(2).lower()]
            if d and (days is None or d > days):
                days, period_ev = d, " ".join(sentence.split())
    return days, period_ev[:200]


def classify_inbox_email(subject: str, body: str,
                         from_header: str = "") -> tuple[str | None, str | None, str]:
    """
    Deterministically classify an inbox email from its subject + body. Returns
    ``(status, reason, evidence)`` where ``status`` is the *email signal*:

    - ``("rejected", "position_filled", <snippet>)`` — the role was filled/closed.
    - ``("rejected", "generic", <snippet>)`` — a general rejection.
    - ``("offer", None, <snippet>)`` — an offer.
    - ``("interview", None, <snippet>)`` — an advancement signal (recruiter
      screen OR interview invitation).
    - ``("needs_reply", None, <snippet>)`` — a human asked a question that wants
      an answer (relocation, sponsorship, salary, availability, a bare "?").
      Not a status change — see ``suggest_status_transition``, which returns
      nothing for it. Requires ``from_header``; without one this signal can't
      fire, because the human-sender half of the test is what keeps it off
      automated acknowledgements.
    - ``(None, None, "")`` — no signal (includes application-received confirmations).

    This is the email's own signal only. The concrete status the operator should
    apply — e.g. an "interview" signal becomes ``recruiter_screen`` for a still-
    ``applied`` role but ``interview`` for one already in a screen — is resolved
    from the application's current status by ``suggest_status_transition``.
    Order is rejection → offer → direct invitation → acknowledgement bail-out →
    interview → needs_reply, so a rejection mentioning "interview"/"offer" isn't
    mislabeled, and an invitation that opens with "thanks for your application"
    isn't read as an acknowledgement. The evidence snippet is display-only.
    """
    haystack = f"{subject or ''}\n{body or ''}"

    ev = _first_match_evidence(haystack, _POSITION_FILLED_PATTERNS, skip_conditional=True)
    if ev:
        return "rejected", "position_filled", ev

    ev = _first_match_evidence(haystack, _REJECTION_PATTERNS, skip_conditional=True)
    if ev:
        return "rejected", "generic", ev

    # An automated application-received acknowledgement is never an offer, so
    # its boilerplate (anti-scam footers, "offer letter" FAQ text) can't fake
    # one. Unlike rejections — which routinely open with "thank you for
    # applying" — no real offer reads as an application receipt.
    is_auto_ack = bool(is_automated_sender(from_header)
                       and detect_acknowledgement(subject, body))
    if not is_auto_ack:
        ev = _first_match_evidence(haystack, _OFFER_PATTERNS,
                                   skip_lead_re=_HYPOTHETICAL_OFFER_LEAD_RE)
        if ev:
            return "offer", None, ev

    # Everything below is a WEAK signal that acknowledgement boilerplate fakes
    # convincingly — but a real invitation OPENS with that same boilerplate, so
    # the direct-invitation test goes FIRST or the bail-out below eats it.
    ev = detect_direct_invitation(subject, body)
    if ev:
        return "interview", None, ev

    # Now bail out once the message is identified as an acknowledgement. Two
    # guards, both load-bearing:
    #   * only AFTER rejection/offer — a real rejection commonly opens with
    #     "thank you for applying";
    #   * only for an AUTOMATED sender — an acknowledgement is automated by
    #     definition, whereas a human recruiter opening with "Thanks for
    #     applying! Are you open to relocating?" is asking a real question, and
    #     suppressing that would drop the one signal the operator must act on.
    if is_auto_ack:
        return None, None, ""

    ev = _first_match_evidence(haystack, _INTERVIEW_PATTERNS)
    if ev:
        return "interview", None, ev

    # Last, so a rejection or invitation that happens to contain a question is
    # still classified by its stronger signal.
    ev = detect_needs_reply(subject, body, from_header)
    if ev:
        return "needs_reply", None, ev

    return None, None, ""


# Statuses that mean "already in live conversation" — used by
# ``suggest_status_transition`` to decide that a rejection at this point is an
# interview failure, and that a further advancement email promotes the screen.
_ADVANCE_IN_PROGRESS: frozenset = frozenset({"recruiter_screen", "interview"})


def suggest_status_transition(email_status: str | None, email_reason: str | None,
                              current_status: str | None) -> tuple[str | None, str | None]:
    """Map an email signal + the application's current status onto the status
    the operator should apply. Returns ``(suggested_status, suggested_reason)``,
    or ``(None, None)`` when there's nothing actionable.

    - **offer** → ``("offer", None)`` regardless of current status.
    - **rejected** → ``("rejected", "interview_failed")`` if the application is
      already in a recruiter screen / interview (a rejection after real contact
      is an interview failure); otherwise ``("rejected", <email_reason or
      "generic">)``.
    - **interview** (advancement signal) → the first live contact is a recruiter
      screen, so a still-``applied`` (or ``ghosted``) role becomes
      ``recruiter_screen``; a role already at ``recruiter_screen`` is promoted to
      ``interview``; one already at ``interview`` stays ``interview`` (a later
      round).

    ``suggested_status``/``suggested_reason`` line up with ``update_status.py``
    statuses and ``REJECTION_REASONS`` keys.
    """
    if email_status == "offer":
        return "offer", None
    if email_status == "rejected":
        if current_status in _ADVANCE_IN_PROGRESS:
            return "rejected", "interview_failed"
        return "rejected", (email_reason or "generic")
    if email_status == "interview":
        if current_status == "recruiter_screen":
            return "interview", None
        if current_status == "interview":
            return "interview", None
        return "recruiter_screen", None
    # needs_reply is deliberately NOT a transition. A recruiter asking whether
    # you'd relocate is engagement, not a screen — inventing a status change
    # would both overstate progress and corrupt the funnel metrics. It stages
    # for the operator to answer; the status moves only when a real signal
    # arrives.
    return None, None


# ─── Ethics auto-exclude rules (deterministic post-process) ──────────────────
#
# These rules force ``ethics_hard_exclude=True`` on a company regardless of
# the LLM's overall judgment. The principle: Claude returns categorized,
# described ethics flags; we (Python) own the policy decision of which
# categories + descriptions are absolute disqualifiers.
#
# Per the project's "deterministic rules in code" principle: when an LLM
# must apply a hard policy alongside its judgment calls, the policy lives
# in a post-process, not the prompt. Rules added here also apply
# retroactively via a sweep over existing company records.
#
# Single entry point: ``company_auto_exclude_reason(company)``. The
# per-rule predicates beneath it are also exposed so the surfaces / tests
# can introspect *which* rule fired.

# --- Rule 1: employee-targeted surveillance ----------------------------------
# The "surveillance" Haiku category is broad — covers customer data, KYC,
# seller monitoring, ad targeting, AND employee surveillance. Only the
# employee-targeting variant is the policy disqualifier here.
_EMPLOYEE_SURVEILLANCE_RE: _re.Pattern = _re.compile(
    r"\b(?:employee|worker|workforce)\b", _re.I
)

# --- Rule 2: mass surveillance ------------------------------------------------
# Confirmed `surveillance` category flag whose description names law
# enforcement, intelligence agencies, facial recognition, predictive
# policing, spyware sales, or similar — the Palantir / Clearview / NSO
# / ShotSpotter category.
_MASS_SURVEILLANCE_DESC_RE: _re.Pattern = _re.compile(
    r"\bmass\s+surveillance\b"
    r"|\bfacial\s+recognition\b"
    r"|\bpredictive\s+policing\b"
    r"|\blaw\s+enforcement\b"
    r"|\bintelligence\s+agen(?:cy|cies)\b"
    r"|\bborder\s+(?:surveillance|patrol|enforcement)\b"
    r"|\bspyware\b"
    r"|\bgovernment\s+surveillance\b",
    _re.I,
)

# --- Rule 3: direct defense contractor ---------------------------------------
# Industry-field match. Haiku reliably populates ``industry``; defense
# contractors get labels like "Aerospace & Defense", "Defense Technology",
# "Military Systems". Intentionally excludes ambiguous terms like
# "aerospace" alone (would match SpaceX / commercial aviation) and
# "intelligence" alone (would false-positive on Sales-Intelligence SaaS).
_DEFENSE_INDUSTRY_RE: _re.Pattern = _re.compile(
    r"\b(?:defense|defence|military|weapons?|munitions?|armaments?)\b",
    _re.I,
)


def is_employee_surveillance_flag(flag: dict) -> bool:
    """True iff ``flag`` is a confirmed employee-targeted surveillance flag."""
    if not flag or flag.get("status") != "confirmed":
        return False
    if flag.get("category") != "surveillance":
        return False
    return bool(_EMPLOYEE_SURVEILLANCE_RE.search(flag.get("description") or ""))


def is_mass_surveillance_flag(flag: dict) -> bool:
    """True iff ``flag`` is a confirmed mass-surveillance flag (law-enforcement,
    intelligence, spyware, facial-recognition, etc.)."""
    if not flag or flag.get("status") != "confirmed":
        return False
    if flag.get("category") != "surveillance":
        return False
    return bool(_MASS_SURVEILLANCE_DESC_RE.search(flag.get("description") or ""))


def is_defense_contractor(company: dict) -> bool:
    """True iff the company's ``industry`` string names defense/military/weapons."""
    return bool(_DEFENSE_INDUSTRY_RE.search((company or {}).get("industry") or ""))


def company_auto_exclude_reason(company: dict) -> str | None:
    """
    Apply the deterministic ethics_hard_exclude rules to a researched
    company record. Returns a short reason string for the first rule that
    fires, or None if no rule applies. Order is fixed (industry first,
    then per-flag rules) so the reason is reproducible.
    """
    if not company:
        return None
    if is_defense_contractor(company):
        return "defense contractor (industry match)"
    for f in company.get("ethics_flags") or []:
        if is_employee_surveillance_flag(f):
            return "confirmed employee surveillance"
        if is_mass_surveillance_flag(f):
            return "confirmed mass surveillance"
    return None


# ─── Government / defense entanglement screen (Phase 1: surface-only) ─────────
#
# Extends the tier_a defense-contractor exclusion above with a graded
# company-level flag (gov_defense_flag) plus a per-role exposure modifier
# (role_exposure). The surfaced result is a function of BOTH, because the
# concern is personal assignment risk, not mere association: product/infra
# roles are insulated even at a company with government customers; field
# roles (SA / professional services / support) are exposed.
#
# PHASE 1 IS SURFACE-ONLY. We detect, store, and surface the result + the
# interview questions; we do NOT yet apply a composite penalty for a `flag`
# (GOV_SCREEN_FLAG_PENALTY_PCT is reserved for a future scoring phase). `fail`
# still means "exclude", but only tier_a produces it, and tier_a's actual
# hard-exclude continues to flow through the deterministic
# `is_defense_contractor` rule above — Haiku-only tier_a on a non-defense
# industry is surfaced, not newly auto-excluded.
#
# Division of labor (per the "deterministic rules in code" principle):
#   - Detection of gov_defense_flag + flag_evidence  → Haiku research (judgment)
#   - role_exposure read of the JD                    → Sonnet score_jd (judgment)
#   - support-role-is-exposed toggle, the combination matrix, and the tier_a
#     floor                                           → Python here (policy)

# User-editable config. flagged_regions uses ISO 3166-1 alpha-2 codes; the
# region (tier_c) escalation logic ships but stays dormant until populated.
GOV_SCREEN_FLAGGED_REGIONS: list[str] = []
GOV_SCREEN_FLAG_PENALTY_PCT: int = 20            # reserved for Phase 2 scoring; UNUSED in Phase 1
GOV_SCREEN_SUPPORT_ROLES_EXPOSED: bool = True    # treat support engineering as exposed (follow-the-sun routing)

GOV_DEFENSE_FLAGS: tuple[str, ...] = ("none", "tier_c", "tier_b", "tier_a")
ROLE_EXPOSURES:    tuple[str, ...] = ("insulated", "ambiguous", "exposed")

GOV_SCREEN_INTERVIEW_QUESTIONS: list[str] = [
    "How is customer-specific work assigned and scoped for this role?",
    "Does this role involve professional services engagements or customer "
    "escalations, and can engineers opt out of specific engagements?",
    "What does the public-sector side of the business look like, and which "
    "teams touch it?",
]

# Titles that are exposed regardless of JD body text. Support engineering is
# listed separately because it's gated by GOV_SCREEN_SUPPORT_ROLES_EXPOSED.
_ROLE_EXPOSED_TITLE_RE: _re.Pattern = _re.compile(
    r"\b(?:solutions?\s+architect|professional\s+services|forward[-\s]deployed|"
    r"field\s+engineer(?:ing)?|sales\s+engineer(?:ing)?|"
    r"technical\s+account\s+manager|customer\s+engineer|"
    r"implementation\s+(?:engineer|consultant|specialist)|"
    r"deployment\s+strategist|solutions?\s+engineer)\b",
    _re.I,
)
_ROLE_SUPPORT_TITLE_RE: _re.Pattern = _re.compile(
    r"\bsupport\s+engineer(?:ing)?\b", _re.I
)


def classify_role_exposure(title: str, claude_exposure: str | None = None) -> str:
    """Resolve a role's gov-screen exposure (insulated | ambiguous | exposed).

    Deterministic title rules win first (support gated by
    GOV_SCREEN_SUPPORT_ROLES_EXPOSED); otherwise fall back to Claude's
    JD-level judgment, defaulting to 'insulated' when absent/invalid. Called
    by ingest.py with the title that score_jd doesn't see."""
    t = title or ""
    if _ROLE_EXPOSED_TITLE_RE.search(t):
        return "exposed"
    if _ROLE_SUPPORT_TITLE_RE.search(t) and GOV_SCREEN_SUPPORT_ROLES_EXPOSED:
        return "exposed"
    if claude_exposure in ROLE_EXPOSURES:
        return claude_exposure
    return "insulated"


# ─── Work model (remote / hybrid / onsite) — SSOT ────────────────────────────
#
# Same division of labor as the gov screen: Claude describes (score_jd returns a
# `work_model` read of the JD body), Python judges (the two functions below own
# which models are acceptable). Never move the accept/reject decision into the
# rubric — it's policy, not judgment.
#
# Why this exists at all: the US branch of `location_passes` is a cheap
# string-only pre-screen that rejects roles whose JD names an office
# requirement. It is deliberately high-recall and low-precision, so roles the
# JD never describes still reach ingest. This is the accurate second pass, and
# it costs nothing extra — `work_model` rides along on the scoring call that
# ingest already makes.
WORK_MODELS: tuple[str, ...] = ("remote", "hybrid", "onsite", "unstated")

# The tunable knob. Which work models are acceptable for a US-derived role.
# The operator is a US citizen, so US roles need no sponsorship -- but the US
# search is remote-only, so anything that is not CONFIRMED remote is rejected.
#
# Narrowed to {"remote"} on 2026-10-03, at the operator's explicit direction,
# as part of the pivot to a primarily US-remote search. Read the tradeoff before
# widening it back: measured across 14 real boards, ~43% of the US roles the old
# explicit-marker allowlist dropped say nothing at all about work model, and a
# sampled quarter of THOSE turned out to be remote-eligible. Excluding
# 'unstated' therefore discards some genuinely remote roles, and it spends a
# Sonnet scoring call before doing so (the work model is one of that call's
# outputs, so the gate cannot run earlier). That cost is accepted deliberately
# here in exchange for a queue containing only confirmed-remote US roles.
#
# 'unstated' is still a distinct value and must stay distinct from 'onsite'
# everywhere -- the distinction is what makes widening this set a one-line
# change rather than a re-detection project. Add "unstated" back to restore the
# high-recall behavior; add "hybrid" to accept a commute. CA / IE roles are
# NEVER gated on work model (the operator would relocate for those), so this
# applies to the US branch only.
US_ACCEPTED_WORK_MODELS: frozenset[str] = frozenset({"remote"})


def classify_work_model(location: str,
                        source: str | None = None,
                        claude_work_model: str | None = None) -> str:
    """Resolve a role's work model to a value in ``WORK_MODELS``.

    A remote marker in the location string wins outright — ``is_remote_role`` is
    the existing SSOT for that signal and it's stated by the employer in a
    structured field, so it beats a JD-body reading. Otherwise fall back to
    Claude's judgment, defaulting to 'unstated' when absent or invalid.

    'unstated' is deliberately its OWN value rather than being folded into
    'onsite': the two are treated differently by ``work_model_discard_reason``,
    and collapsing them would silently re-create the allowlist behavior this
    replaced (939 US roles dropped, only ~43% of them actually office-bound)."""
    if is_remote_role(location, source):
        return "remote"
    if claude_work_model in WORK_MODELS:
        return claude_work_model
    return "unstated"


def work_model_discard_reason(location: str, work_model: str) -> str | None:
    """Return a short reason if a role must be discarded at ingest for its work
    model, else None. US-only: a US role whose resolved work model isn't in
    ``US_ACCEPTED_WORK_MODELS`` can't be taken. CA / IE / OTHER always return
    None — those are relocation targets, so an office requirement is fine.

    Parallel to ``detect_no_sponsorship``: an ingest-time hard discard, not an
    apply-time throttle. Unlike that one it necessarily runs AFTER the Claude
    call, because the work model is one of that call's outputs — the cheap
    string pre-screen in ``location_passes`` is what keeps the wasted spend
    down."""
    if derive_country(location) != "US" or "US" not in TARGET_COUNTRIES:
        return None
    if work_model in US_ACCEPTED_WORK_MODELS:
        return None
    return f"US role is {work_model}; accepted: {'/'.join(sorted(US_ACCEPTED_WORK_MODELS))}"


def reconcile_gov_defense_flag(company: dict | None) -> str:
    """Resolve a company's gov_defense_flag, forcing it to at least `tier_a`
    for industry-detected defense contractors regardless of the LLM's
    classification (mirrors the ethics_hard_exclude floor). Returns a value in
    GOV_DEFENSE_FLAGS. Called in research_company after the Haiku merge."""
    if is_defense_contractor(company):
        return "tier_a"
    raw = (company or {}).get("gov_defense_flag") or "none"
    return raw if raw in GOV_DEFENSE_FLAGS else "none"


# Part 3 combination matrix. Rows = gov_defense_flag, cols = role_exposure.
# Value = (result, emit_interview_questions). The spec's Part 2 note that
# `ambiguous` is "treated as insulated for scoring" is moot in Phase 1 (no
# scoring); this matrix is authoritative for the surfaced result.
_GOV_SCREEN_MATRIX: dict[str, dict[str, tuple[str, bool]]] = {
    "none":   {"insulated": ("pass", False), "ambiguous": ("pass", True),  "exposed": ("pass", False)},
    "tier_c": {"insulated": ("pass", False), "ambiguous": ("pass", True),  "exposed": ("flag", False)},
    "tier_b": {"insulated": ("pass", True),  "ambiguous": ("flag", False), "exposed": ("flag", False)},
    "tier_a": {"insulated": ("fail", False), "ambiguous": ("fail", False), "exposed": ("fail", False)},
}


def gov_screen_result(gov_defense_flag: str | None,
                      role_exposure: str | None) -> tuple[str, bool]:
    """SSOT for the Part 3 combination matrix. Returns
    ``(result, emit_questions)`` where result is one of pass | flag | fail.
    Unknown inputs degrade safely to `none` / `insulated`. Derived on display
    from the live company flag + the job's stored role_exposure, so a later
    company re-research never leaves a stale result behind."""
    flag = gov_defense_flag if gov_defense_flag in GOV_DEFENSE_FLAGS else "none"
    exp  = role_exposure    if role_exposure    in ROLE_EXPOSURES    else "insulated"
    return _GOV_SCREEN_MATRIX[flag][exp]


# ─── Gov-screen ranking effects (Phase 2) ────────────────────────────────────
#
# A `flag` result reranks (a configurable penalty) but never excludes; a `fail`
# result excludes from apply surfaces. Both effects are APPLY-TIME only and are
# the ONLY places the gov screen touches ordering — the canonical
# ``composite_score`` stays pure (so ``metrics.py``'s "components sum to
# composite" invariant holds). Never bake the penalty into ``composite_score``;
# always go through ``apply_rank_score``.

def gov_screen_penalty_factor(job: dict, company: dict | None) -> float:
    """Multiplier applied to the composite at apply-time ranking:
    ``1 - GOV_SCREEN_FLAG_PENALTY_PCT/100`` when the gov-screen result is
    `flag`, else ``1.0``. `fail` is handled by exclusion, not penalty, so it
    returns 1.0 here (the role is hidden before ranking)."""
    result, _ = gov_screen_result(
        (company or {}).get("gov_defense_flag"),
        (job or {}).get("role_exposure"),
    )
    if result == "flag":
        return max(0.0, 1.0 - GOV_SCREEN_FLAG_PENALTY_PCT / 100.0)
    return 1.0


def apply_rank_score(job: dict, company: dict | None) -> int:
    """Apply-time ranking value: the full composite reduced by the gov-screen
    penalty. Use this ONLY for apply-queue / cover-letter ordering;
    ``composite_score`` remains the canonical displayed score. This is a thin
    wrapper over the SSOT composite (not a parallel/partial composite), plus a
    documented policy factor."""
    return int(composite_score(job, company) * gov_screen_penalty_factor(job, company))


def apply_queue_order(jobs: list[dict], co_by_id: dict) -> list[dict]:
    """**SSOT for apply-surface ordering.** Returns ``jobs`` reordered — never
    filtered, never truncated. Consumed by ``serve.render_cover_letters_body``
    and ``run.generate_cover_letters``; those two must not sort by
    ``apply_rank_score`` themselves, or the shaping applies to one surface only.

    With ``APPLY_QUEUE_COUNTRY_QUOTAS`` set, the top N of each country (by
    ``apply_rank_score``, and at most ``APPLY_QUEUE_MAX_PER_COMPANY`` from any
    one company) are bubbled to the head of the queue; everything else follows
    beneath in pure rank order. The pure ranking is therefore still intact
    underneath — this changes what you see *first*, not what you can see.

    When a country cannot fill its quota and ``APPLY_QUEUE_BACKFILL_COUNTRY`` is
    set, a **second pass** gives the unfilled remainder to that country, so the
    block still reaches ``DAILY_APPLICATION_GOAL`` whenever the inventory
    exists. The second pass walks the same ranked list and honors
    ``APPLY_QUEUE_MAX_PER_COMPANY`` identically, so a thin-inventory day cannot
    hand the whole shortfall to one deep-inventory employer. Backfilled roles
    are appended after the quota block, keeping the whole head in rank order.

    With quotas ``None`` the result is exactly ``sorted(jobs, key=apply_rank_score,
    reverse=True)`` — the pre-quota behavior, restored by config alone."""
    ranked = sorted(
        jobs,
        key=lambda j: apply_rank_score(j, co_by_id.get(j.get("company_id"))),
        reverse=True,
    )
    if not APPLY_QUEUE_COUNTRY_QUOTAS:
        return ranked

    remaining = dict(APPLY_QUEUE_COUNTRY_QUOTAS)
    per_company: dict = {}
    bubbled: list[dict] = []
    rest: list[dict] = []
    for job in ranked:
        country = derive_country(job.get("location") or "")
        cid     = job.get("company_id")
        taken   = per_company.get(cid, 0)
        if remaining.get(country, 0) > 0 and taken < APPLY_QUEUE_MAX_PER_COMPANY:
            remaining[country] -= 1
            per_company[cid] = taken + 1
            bubbled.append(job)
        else:
            rest.append(job)

    # Second pass: hand any quota the other countries could not fill to the
    # backfill country, so a thin day in one market doesn't shrink the block.
    # Walks `rest` (still in rank order) and re-checks the per-company cap
    # against the SAME counters, so the cap spans both passes.
    shortfall = sum(remaining.values()) - remaining.get(APPLY_QUEUE_BACKFILL_COUNTRY, 0)
    if APPLY_QUEUE_BACKFILL_COUNTRY and shortfall > 0:
        deferred: list[dict] = []
        for job in rest:
            if (shortfall > 0
                    and derive_country(job.get("location") or "") == APPLY_QUEUE_BACKFILL_COUNTRY):
                cid   = job.get("company_id")
                taken = per_company.get(cid, 0)
                if taken < APPLY_QUEUE_MAX_PER_COMPANY:
                    per_company[cid] = taken + 1
                    shortfall -= 1
                    bubbled.append(job)
                    continue
            deferred.append(job)
        rest = deferred

    # Both halves stay in rank order because `ranked` is traversed in order.
    return bubbled + rest


def already_applied_block_reason(job: dict, apps: list[dict]) -> str | None:
    """Return a short reason if this role has already been applied to, else None.

    Employers re-list the same opening repeatedly under fresh URLs — NetApp
    re-posted one role 43 times over three weeks — so a role you already applied
    to keeps reappearing as a brand-new row. Worse, freshness and velocity are 18
    of the composite's 130 points, so each re-post ranks *higher* than the copy
    you applied to, and with country quotas it consumes a scarce daily slot.

    Matching is by ``find_duplicate_application`` (same company + normalized
    title, any listing), which already ignores
    ``DUPLICATE_CHECK_IGNORED_STATUSES`` — so a mis-clicked "Mark Applied" that
    was reverted or withdrawn does NOT suppress the role.

    Apply-time only, parallel to ``company_block_reason`` and
    ``gov_screen_block_reason``: the job stays in the pipeline and on
    ``/job/<id>``, it's just kept out of the apply queue. Surfaces count it in
    their suppressed tally rather than hiding it silently."""
    dupe = find_duplicate_application(job.get("company_id"), job.get("title", ""), apps)
    if not dupe:
        return None
    return (f"already applied {dupe.get('date_applied')} "
            f"(status: {dupe.get('status')})")


def gov_screen_block_reason(job: dict, company: dict | None) -> str | None:
    """Return a short reason if a role must be hidden from apply surfaces due
    to the gov-screen (result == `fail`, i.e. tier_a / defense entanglement),
    else None. Apply-time only, parallel to ``company_block_reason`` — consulted
    by ``serve.render_cover_letters_body`` and ``run.generate_cover_letters``."""
    flag = (company or {}).get("gov_defense_flag") or "none"
    result, _ = gov_screen_result(flag, (job or {}).get("role_exposure"))
    if result == "fail":
        return f"gov/defense {flag} (exclude)"
    return None


def composite_score(job: dict, company: dict | None) -> int:
    """
    Full composite score — used for apply-time ranking and cover-letter
    selection. Sums all seven components weighted by COMPONENTS[k].weight.

    Stored fields stay on their native scales (0-25 for Claude seniority, 0-15
    for sponsorship research, etc.); this function applies the per-component
    multiplier to bring each into its share of the COMPOSITE_MAX.

    Use ``composite_score_pre_research(job)`` instead when ranking stub
    companies for the research queue — that variant zeros out the
    company-derived signals so stub defaults don't dominate the order.
    """
    # US roles (operator is a US citizen — no sponsorship needed) substitute a
    # deliberately low US_SPONSORSHIP_SCORE for the company sponsorship_score, so
    # CA/IE roles generally outrank them without hard-flooring US below
    # everything. Only fires when "US" is enabled in TARGET_COUNTRIES; otherwise
    # the company score is used as before (CA/IE composites stay byte-identical).
    us_role = "US" in TARGET_COUNTRIES and derive_country(job.get("location", "")) == "US"
    raw: dict[str, int] = {
        "stack":       (job.get("stack_match_score")     or 0),
        "domain":      (job.get("domain_fit_score")      or 0),
        "seniority":   (job.get("seniority_score")       or 0),
        "velocity":    compute_velocity_score(job.get("date_posted")),
        "freshness":   compute_freshness_bonus(job),
        "sponsorship": (US_SPONSORSHIP_SCORE if us_role
                        else ((company or {}).get("sponsorship_score") or 0)),
        "remote":      ((company or {}).get("remote_fit")        or 0),
    }
    return sum(int(raw[k] * c.multiplier) for k, c in COMPONENTS.items())


def composite_score_pre_research(job: dict) -> int:
    """
    Pre-research composite — used ONLY to rank stub companies for the
    research queue. Sums the components whose data is available at
    ingest time (stack, domain, seniority, velocity, freshness), weighted
    by COMPONENTS[k].pre_research_weight. Sponsorship and remote fit are
    intentionally zero-weighted because their values come from company
    research; including them with stub defaults (sponsorship=7, remote=3)
    creates a constant ~23-point baseline that dominates rankings.

    Returns an int in [0, PRE_RESEARCH_MAX]. Do NOT use this for apply-
    time ranking or cover-letter selection — those need the full
    sponsorship + remote signal via ``composite_score(job, company)``.
    """
    raw: dict[str, int] = {
        "stack":     (job.get("stack_match_score")     or 0),
        "domain":    (job.get("domain_fit_score")      or 0),
        "seniority": (job.get("seniority_score")       or 0),
        "velocity":  compute_velocity_score(job.get("date_posted")),
        "freshness": compute_freshness_bonus(job),
    }
    return sum(
        int(raw[k] * c.pre_research_multiplier)
        for k, c in COMPONENTS.items()
        if c.pre_research_weight > 0
    )


# ─── COMPANY-FILTER SSOT ──────────────────────────────────────────────────────
#
# Single source of truth for "should this company be hidden from apply
# surfaces right now". Anywhere that surfaces jobs for application MUST call
# this; do not implement a parallel rule elsewhere.
#
# Rule: hide companies with MAX_ACTIVE_APPS_PER_COMPANY in-flight applications.
# "In-flight" means status in IN_FLIGHT_STATUSES with no response_date yet.
# A rejection / interview / withdraw / offer flips the status (and/or sets
# response_date in update_status.cmd_status), which immediately frees the slot
# — our own throttle has no time-based cooldown. ``ghosted`` is intentionally
# excluded so silently-dead applications give the slot back.
#
# Second rule: hide companies whose OWN application limit you've hit, until the
# date their email implies (COMPANY_HOLDS_PATH). That date is the employer's
# stated policy, not a cooldown of ours, and it expires by itself.
#
# Surfaces that call this:
#   - serve.py:render_cover_letters_body (the web UI's apply queue)
#   - run.py:generate_cover_letters (legacy CLI surface; kept in sync)
#
# Pre-filters (crawl.py, prefilter_staged.py, ingest.py) DO NOT call this:
# the crawl is intentionally permissive so good roles enter the pipeline even
# at companies already in flight; the ranking surfaces handle suppression.
# (Separate from ``ethics_hard_exclude`` at ingest time, which is an absolute
# "never work here" kill switch.)
# ──────────────────────────────────────────────────────────────────────────-

# Pipeline inventory ceiling per company. Distinct from the apply-time throttle
# below: this bounds how many ACTIVE ROWS one company may hold, not how many
# in-flight APPLICATIONS. Enforced by scan_company_overflow.py, which keeps the
# top N by composite and archives the rest — so it prunes "older / lower fit"
# together, since velocity + freshness are already 18 of the composite's 130
# points. Archived, never deleted, and re-evaluated every crawl: as a company's
# strong roles expire, its slots refill.
MAX_ACTIVE_JOBS_PER_COMPANY: int = 20

MAX_ACTIVE_APPS_PER_COMPANY: int = 3

IN_FLIGHT_STATUSES: frozenset[str] = frozenset({
    "applied",
    "recruiter_screen",
    "interview",
})


def active_company_holds(holds: list[dict]) -> list[dict]:
    """Holds still running today. The ``until`` date itself is open again."""
    today = date.today().isoformat()
    return [h for h in holds if (h.get("until") or "") > today]


def record_company_hold(company_id: str, company_name: str, received: str,
                        days: int, evidence: str, message_id: str) -> tuple[dict, bool]:
    """Store the hold implied by a limit email: ``received`` + ``days``. One row
    per company; the later end date wins, so re-reading an old email can't
    shorten a running hold. Returns ``(hold, changed)``."""
    until = (date.fromisoformat(received) + timedelta(days=days)).isoformat()
    holds = load_json(COMPANY_HOLDS_PATH)
    old   = next((h for h in holds if h.get("company_id") == company_id), None)
    if old and (old.get("until") or "") >= until:
        return old, False
    hold = {
        "company_id":   company_id,
        "company_name": company_name,
        "until":        until,
        "stated_days":  days,
        "received":     received,
        "evidence":     evidence,
        "message_id":   message_id,
        "recorded_at":  now_utc(),
    }
    save_json(COMPANY_HOLDS_PATH, [h for h in holds if h is not old] + [hold])
    return hold, True


def company_block_reason(company_id: str | None, apps: list[dict],
                         holds: list[dict]) -> str | None:
    """
    Return a short reason string if a company should be hidden from apply
    surfaces, or None if it can be shown.

    A company is blocked when MAX_ACTIVE_APPS_PER_COMPANY or more applications
    at it are in-flight (status in IN_FLIGHT_STATUSES, no response_date), or
    while an employer-stated application limit is running (``holds``, the
    contents of COMPANY_HOLDS_PATH).
    """
    if not company_id:
        return None
    for h in active_company_holds(holds):
        if h.get("company_id") == company_id:
            return f"employer application limit until {h['until']}"
    active = sum(
        1 for a in apps
        if a.get("company_id") == company_id
        and a.get("status") in IN_FLIGHT_STATUSES
        and not a.get("response_date")
    )
    if active >= MAX_ACTIVE_APPS_PER_COMPANY:
        return f"{active} active applications"
    return None


# ─── Application aging (time-based status transitions) ───────────────────────
#
# Single source of truth for the two date-driven status transitions. Both the
# web view (serve.py:apply_ghosted_check) and the CLI (update_status.cmd_list)
# call this so the two surfaces never diverge.
#
# These are NOT throttle cooldowns (the company filter has none — see the
# COMPANY-FILTER SSOT banner above). They only advance an application that has
# received no response at all:
#   applied  → ghosted   after GHOSTED_DAYS          (ghosted_flag = True)
#   ghosted  → rejected  after GHOSTED_REJECTED_DAYS (rejection_reason
#                                                     "ghosted_timeout")
#
# An application with a response_date, or whose status is already past these
# states (recruiter_screen / interview / offer / rejected / withdrawn), is left
# untouched. The auto-rejection intentionally does NOT set response_date —
# there was no real response, so it stays out of funnel-speed metrics.

def auto_age_application(app: dict) -> bool:
    """Apply the time-based status transitions to one application in place.
    Returns True iff the record was mutated."""
    if app.get("response_date"):
        return False
    applied = app.get("date_applied")
    if not applied:
        return False
    try:
        age = days_since(applied)
    except ValueError:
        return False

    status  = app.get("status")
    changed = False

    if status == "applied" and age > GHOSTED_DAYS:
        app["status"]       = "ghosted"
        app["ghosted_flag"] = True
        status              = "ghosted"
        changed             = True

    if status == "ghosted" and age > GHOSTED_REJECTED_DAYS:
        app["status"]           = "rejected"
        app["ghosted_flag"]     = False
        app["rejection_reason"] = "ghosted_timeout"
        note = f"Auto-rejected after {GHOSTED_REJECTED_DAYS} days with no response (ghosted)."
        existing = app.get("notes") or ""
        app["notes"] = (existing + ("\n" if existing else "") + note).strip()
        changed = True

    return changed


# ─── Duplicate-application guard (apply-time) ────────────────────────────────
#
# The same role is frequently reposted under a different listing URL (or
# re-ingested after its first copy was archived), becoming a second pipeline
# job. ``ingest.check_duplicate`` only matches the exact apply_url of a
# non-archived job, so it can't see these — and ``cmd_log`` dedups only by
# job_id. This helper detects "same company + same title" so apply surfaces can
# warn before a second application to effectively the same role.
#
# The whole title is compared (punctuation-normalized), so a distinct
# specialization is treated as a DIFFERENT role — "Senior Software Engineer,
# Analytics Platform" does NOT collide with a plain "Senior Software Engineer".
# This trades some recall (a role reposted with a reworded specialization slips
# through) for far fewer false "already applied" flags on genuinely different
# teams at the same company.
#
# It is a WARNING signal, not a hard pipeline gate: ingest stays permissive on
# purpose, and the operator can override with --force / a confirm dialog.

def normalize_role_title(title: str) -> str:
    """Reduce a job title to a comparable form: lowercase, strip punctuation,
    collapse whitespace. The FULL title is compared — including any
    specialization after a comma / parenthesis — so 'Senior Software Engineer,
    Analytics Platform' and plain 'Senior Software Engineer' normalize
    differently and are treated as distinct roles."""
    t = (title or "").lower()
    t = _re.sub(r"[^a-z0-9 ]+", " ", t)
    return _re.sub(r"\s+", " ", t).strip()


# Application statuses that do NOT count as "you already applied to this role"
# for the duplicate check. `withdrawn` is here because in this operator's
# workflow it has only ever meant "I mis-clicked Mark Applied" — there was no
# undo until `update_status.py revert` existed, so withdraw was the workaround.
# Counting those as real applications badged never-applied roles as duplicates.
#
# A genuine withdrawal (applied, then pulled out) would arguably belong in the
# check — if that starts happening, use `revert` for mis-clicks and drop
# `withdrawn` from this set rather than reintroducing the conflation.
DUPLICATE_CHECK_IGNORED_STATUSES: frozenset[str] = frozenset({"withdrawn"})


def find_duplicate_application(
    company_id: str | None,
    title: str,
    apps: list[dict],
    exclude_app_id: str | None = None,
) -> dict | None:
    """Return an existing application at the same company whose normalized
    title matches ``title``, or None. Used to warn before logging or queuing a
    second application to effectively the same role. Matches regardless of the
    prior application's status — a prior rejection is still worth flagging —
    **except** the statuses in ``DUPLICATE_CHECK_IGNORED_STATUSES``."""
    if not company_id:
        return None
    norm = normalize_role_title(title)
    if not norm:
        return None
    for a in apps:
        if exclude_app_id and a.get("application_id") == exclude_app_id:
            continue
        if a.get("status") in DUPLICATE_CHECK_IGNORED_STATUSES:
            continue
        if a.get("company_id") != company_id:
            continue
        if normalize_role_title(a.get("title", "")) == norm:
            return a
    return None
