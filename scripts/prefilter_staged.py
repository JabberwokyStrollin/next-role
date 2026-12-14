"""
prefilter_staged.py — Apply crawl-style pre-filter to staged LinkedIn jobs.

LinkedIn alert ingest produces many rows but most won't make it through the
seniority/location/stack filters. This script runs each staged row through
crawl.py's pre_filter logic, mutating data/email_staged.json in place to add:

    _prefilter_pass:   bool
    _prefilter_reason: str

Rows for crawl-covered companies (an ATS board already in target_boards.json)
are DELETED from the staged file rather than marked failed — the ATS crawl
covers them comprehensively, so keeping them here would only clutter the
failing queue.

The stack-score component is skipped for rows that don't have a JD body yet
(typical for LinkedIn URLs, which auth-wall) — so the filter degrades to
title + location matching, which still narrows hundreds of rows down quickly.
Once a JD is pasted, re-running this script applies the full filter including
stack scoring.

Usage:
    python scripts/prefilter_staged.py

Output (last line of stdout, machine-readable):
    PREFILTER: passed=<n_pass> failed=<n_fail> deleted=<n_crawl_covered>
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(Path(__file__).parent))

from crawl import load_crawl_config, title_excluded, SUPPORTED_ATSES  # noqa: E402

STAGED_PATH   = ROOT / "data" / "email_staged.json"
MIN_JD_LENGTH = 200


def _normalize_company(name: str) -> str:
    """Lowercase + whitespace-collapse a company name for matching."""
    return " ".join((name or "").lower().split())


def crawl_covered_companies() -> set[str]:
    """Normalized names of companies that already have a *crawlable* ATS board
    (ats in SUPPORTED_ATSES) in target_boards.json. LinkedIn staged rows for
    these companies are DELETED (not just marked failed) by ``main`` — the ATS
    crawl already covers them comprehensively (full-JD scored), so keeping them
    here is duplicate work that clutters the failing queue. Conservative
    exact-name match (misses fuzzy variants rather than over-suppressing).
    Workday/SmartRecruiters boards don't count as covered until they're in
    SUPPORTED_ATSES (i.e. once a fetcher exists)."""
    from config import TARGET_BOARDS_PATH, load_json  # defer — keep import light
    boards = load_json(TARGET_BOARDS_PATH)
    return {
        _normalize_company(b.get("company", ""))
        for b in boards
        if b.get("company") and b.get("ats", "").lower() in SUPPORTED_ATSES
    }


def pre_filter_relaxed(title: str, location: str, jd_text: str, cfg: dict) -> tuple[bool, str]:
    """
    Title + location + (optional) stack-score filter for LinkedIn-staged rows.

    INTENTIONALLY pre-LLM, same rationale as scripts/crawl.py:pre_filter — see
    that file's banner. Do NOT call composite_score from here; signals come
    from profile/stack_keywords.yaml only.

    If jd_text is shorter than MIN_JD_LENGTH, the stack-score check is skipped
    so rows without a JD body don't all get rejected for missing stack keywords
    that should appear in the JD, not the title.
    """
    # Banking rank suffix stripped first — same reason as crawl.pre_filter.
    from config import strip_banking_rank  # defer (heavy import)
    t = strip_banking_rank(title).lower()
    l = location.lower()

    if not any(kw in t for kw in cfg["seniority_titles"]):
        return False, "title seniority miss"

    bad = title_excluded(t, cfg.get("title_exclude", []))
    if bad:
        return False, f"title excluded by '{bad}'"

    # Positive location gate: YAML allowlist OR derive_country resolves to a
    # target country (so "Galway"/"Montreal"/province codes the allowlist doesn't
    # list aren't dropped). Same as crawl.pre_filter.
    from config import derive_country, TARGET_COUNTRIES, location_passes  # defer
    if not (any(kw in l for kw in cfg["location_allow"])
            or derive_country(location) in TARGET_COUNTRIES):
        return False, f"location miss ({location[:40]})"

    # Subtractive geography gate (config SSOT): US office-bound and
    # foreign-pinned remote rejected. CA/IE always pass.
    # jd_text is forwarded only when the body is long enough to carry real
    # evidence — a stub row with no JD yet must not be admitted on the strength
    # of "we found no office language in 20 characters". MIN_JD_LENGTH already
    # owns that threshold here, so location_passes stays free of it.
    if not location_passes(location,
                           jd_text=jd_text if len(jd_text) >= MIN_JD_LENGTH else None):
        return False, f"location US-gated (off / office-bound) ({location[:40]})"

    if len(jd_text) >= MIN_JD_LENGTH:
        from config import compute_stack_score  # heavy import — defer
        # Full JD (compute_stack_score strips boilerplate + caps), not a prefix —
        # matches crawl.pre_filter and ingest, which score the whole JD.
        score = compute_stack_score(f"{title} {jd_text}")
        if score < cfg["min_pre_filter_score"]:
            return False, f"stack score {score} < {cfg['min_pre_filter_score']}"
        return True, f"stack {score}"

    return True, "title+location ok (no JD yet)"


def main() -> None:
    if not STAGED_PATH.exists():
        print("No staged file. Nothing to do.")
        print("PREFILTER: passed=0 failed=0")
        return

    rows = json.loads(STAGED_PATH.read_text(encoding="utf-8"))
    if not rows:
        print("Staged file is empty.")
        print("PREFILTER: passed=0 failed=0")
        return

    cfg     = load_crawl_config()
    covered = crawl_covered_companies()
    passed  = 0
    failed  = 0
    deleted = 0
    kept    = []
    for row in rows:
        company  = row.get("company", "")
        # Coverage check first: if the ATS crawl already pulls this company's
        # board, DELETE the LinkedIn row entirely (don't append to ``kept``) so
        # it never enters the review/failing queue. The crawl handles it
        # comprehensively; a duplicate row here is pure clutter.
        if _normalize_company(company) in covered:
            deleted += 1
            continue

        title    = row.get("title")    or ""
        location = row.get("location") or ""
        jd_text  = row.get("jd_text",  "") or ""
        ok, reason = pre_filter_relaxed(title, location, jd_text, cfg)
        row["_prefilter_pass"]   = ok
        row["_prefilter_reason"] = reason
        if ok:
            passed += 1
        else:
            failed += 1
        kept.append(row)

    STAGED_PATH.write_text(
        json.dumps(kept, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"Pre-filter applied to {len(rows)} rows: passed={passed} failed={failed} "
          f"({deleted} crawl-covered row(s) deleted)")
    print(f"PREFILTER: passed={passed} failed={failed} deleted={deleted}")


if __name__ == "__main__":
    main()
