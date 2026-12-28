"""
serve.py — Local web UI for job ingestion.

Starts a lightweight web server on localhost:5000. Navigate to it in any
browser to ingest jobs without touching the command line.

Handles two cases:
  - Scrapeable pages (Greenhouse, Lever, most direct career pages):
    Paste the URL, hit Submit — server fetches and ingests automatically.
  - JS-rendered pages (Workday, Taleo, etc.):
    Server detects the fetch failed, shows a text box — paste the JD text
    manually, hit Submit — server ingests with the URL and pasted text.

Usage:
    python serve.py
    python serve.py --port 8080
"""

import argparse
import json
import os
import hmac
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# ── stdout encoding (Windows cp1252 → UTF-8) ─────────────────────────────────
for _stream in (sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

import requests
from bs4 import BeautifulSoup

ROOT       = Path(__file__).parent.resolve()
SCRIPTS    = ROOT / "scripts"
DATA_DIR   = ROOT / "data"
OUTPUT_DIR = ROOT / "output"

# Ranking-related symbols come from the scoring SSOT (scripts/config.py).
# Do not redefine composite_score, composite_score_pre_research, score
# weights, or denominators in this file.
sys.path.insert(0, str(SCRIPTS))
from config import (  # noqa: E402
    COMPONENTS,
    COMPOSITE_MAX,
    PRE_RESEARCH_MAX,
    MAX_ACTIVE_APPS_PER_COMPANY,
    GHOSTED_REJECTED_DAYS,
    DAILY_APPLICATION_GOAL,
    DAILY_DRILL_GOAL,
    DAILY_ALGORITHM_GOAL,
    DAILY_INTERVIEW_GOAL,
    DRILL_PART_TARGET_MINUTES,
    INBOX_SCAN_WINDOW_DAYS,
    MANUAL_CODE_DRILLS_DIR,
    EDITOR_CMD,
    NODE_MISSING_MSG,
    resolve_node,
    REJECTION_REASONS,
    GOV_SCREEN_INTERVIEW_QUESTIONS,
    GOV_SCREEN_FLAG_PENALTY_PCT,
    COMPANY_HOLDS_PATH,
    active_company_holds,
    load_json,
    company_block_reason,
    composite_score,
    composite_score_pre_research,
    auto_age_application,
    derive_country,
    COVER_LETTER_FALLBACK_COUNTRY,
    find_duplicate_application,
    gov_screen_result,
    already_applied_block_reason,
    apply_queue_order,
    apply_rank_score,
    gov_screen_block_reason,
    suggest_status_transition,
    strip_correct_code,
    load_drills,
    current_drill,
    current_drill_part,
    DEFAULT_DRILL_LANGUAGE,
    DRILL_GRADE_HALF_LIFE,
    DRILL_LANGUAGES,
    DRILL_SKILL_MAX,
    drill_idioms,
    drill_lang,
    drill_language_of,
    drill_parts,
    drill_part_progress,
    drill_proficiency,
    drill_skills,
    drills_completed_today,
    drills_in_language,
    mark_drill_part_complete,
    drill_class_name,
    drill_focus_path,
    drill_impl_path,
    drill_test_path,
)
from scan_stale_jobs import archive_stale_jobs  # noqa: E402
import study_drills  # noqa: E402
from backup_data import backup_once  # noqa: E402

APPLICATION_TRACKER_PATH = DATA_DIR / "application_tracker.json"


def load_applications() -> list:
    if not APPLICATION_TRACKER_PATH.exists():
        return []
    try:
        return json.loads(APPLICATION_TRACKER_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_applications(apps: list) -> None:
    APPLICATION_TRACKER_PATH.write_text(
        json.dumps(apps, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def days_since_iso(iso_date: str) -> int:
    return (date.today() - date.fromisoformat(iso_date)).days

MIN_JD_LENGTH = 200

# ── Daily checklist sections ──────────────────────────────────────────────────

DAILY_CHECKLIST_PATH = DATA_DIR / "daily_checklist.json"
EMAIL_STAGED_PATH    = DATA_DIR / "email_staged.json"
INBOX_MATCHES_PATH   = DATA_DIR / "inbox_matches.json"

CHECKLIST_SECTIONS = [
    ("status_updates",  "Status updates",
     "Update outcomes on jobs you've already applied to "
     "(rejections, interview requests, position-filled letters)."),
    ("crawl",           "Crawl job boards",
     "Run the crawler across configured aggregators (RemoteOK, Remotive) "
     "and ATS sources (Greenhouse, Lever, Ashby)."),
    ("linkedin_ingest", "LinkedIn alert ingest",
     "Pull LinkedIn job-alert emails from your inbox and ingest the postings."),
    ("cover_letters",   "Cover letters & apply",
     "Generate cover letters for top-scoring jobs and log applications "
     "as you submit them."),
    ("algorithm_drills", "Algorithm drill",
     "One assessment-style algorithm pattern a day from "
     "profile/algorithm_reference.md: how it works, how to solve it, then "
     "write your own solution in Java or Python."),
    ("interview_drills", "Interview drill",
     "One common interview question a day from profile/behavioral_reference.md: "
     "review the question and its model answer."),
    ("code_drills",     "Code drills",
     "Interview-prep coding drills. Rebuild fluency writing clean, idiomatic "
     "code by hand under time pressure, then write a test for it."),
]

# ── JD fetch (mirrors ingest.py logic) ───────────────────────────────────────

def fetch_jd(url: str) -> tuple[str, bool]:
    """
    Attempt to fetch JD text from URL.
    Returns (jd_text, success). success=False means JS rendering required.
    """
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        )
    }
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        if resp.status_code != 200:
            return "", False
        if "/uas/login" in resp.url or "login?session_redirect" in resp.url:
            return "", False

        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer", "aside"]):
            tag.decompose()

        jd_text = ""
        for selector in [
            "div.description__text--rich",
            "section.show-more-less-html",
            "[data-qa='job-description']",
            "#content",
            ".job-description",
            ".job__description",
            ".description",
            "main",
            "article",
        ]:
            el = soup.select_one(selector)
            if el:
                jd_text = el.get_text(separator="\n", strip=True)
                if len(jd_text) >= MIN_JD_LENGTH:
                    break

        if len(jd_text) < MIN_JD_LENGTH:
            jd_text = soup.get_text(separator="\n", strip=True)

        lines   = [l.strip() for l in jd_text.splitlines() if l.strip()]
        jd_text = "\n".join(lines)

        if len(jd_text) < MIN_JD_LENGTH:
            return "", False

        return jd_text, True

    except Exception:
        return "", False


def run_ingest(
    apply_url: str, company: str, title: str,
    location: str, jd_text: str, posted: str
) -> tuple[bool, str]:
    """
    Write JD to a temp file and call ingest.py --paste mode via subprocess.
    Returns (success, output_text).
    """
    tmp = ROOT / "data" / f"_tmp_jd_{uuid.uuid4().hex[:8]}.txt"
    try:
        tmp.write_text(jd_text, encoding="utf-8")
        cmd = [
            sys.executable, str(SCRIPTS / "ingest.py"),
            "--paste",
            "--company",   company,
            "--title",     title,
            "--location",  location,
            "--apply-url", apply_url,
        ]
        if posted:
            cmd += ["--posted", posted]

        result = subprocess.run(
            cmd, input=jd_text, cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace"
        )
        output = (result.stdout or "") + (result.stderr or "")
        return result.returncode == 0, output
    finally:
        if tmp.exists():
            tmp.unlink()


def load_pipeline():
    p = DATA_DIR / "job_pipeline.json"
    if not p.exists():
        return []
    try:
        raw = p.read_text(encoding="utf-8", errors="replace")
        raw = raw.encode("utf-8", errors="ignore").decode("utf-8")
        return json.loads(raw)
    except Exception:
        return []


def load_comp_estimates_by_job() -> dict:
    """Read data/comp_estimates.json once and index by job_id."""
    p = DATA_DIR / "comp_estimates.json"
    if not p.exists():
        return {}
    try:
        records = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}
    return {r["job_id"]: r for r in records if r.get("job_id")}


def load_companies_by_id() -> dict:
    """Read company_registry.json once per page render and index by company_id.

    composite_score() needs the company record to apply sponsorship + remote
    weights. Callers should join job → company via job['company_id'].
    """
    p = DATA_DIR / "company_registry.json"
    if not p.exists():
        return {}
    try:
        raw = p.read_text(encoding="utf-8", errors="replace")
        raw = raw.encode("utf-8", errors="ignore").decode("utf-8")
        return {c["company_id"]: c for c in json.loads(raw)}
    except Exception:
        return {}


def job_score(job: dict, co_by_id: dict) -> int:
    """Convenience: full composite for a single job using a preloaded company map."""
    return composite_score(job, co_by_id.get(job.get("company_id")))


def load_daily_state(date_iso: str) -> dict:
    """Return today's checklist state ({section_id: bool}); {} if no entry."""
    if not DAILY_CHECKLIST_PATH.exists():
        return {}
    try:
        all_state = json.loads(DAILY_CHECKLIST_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return all_state.get(date_iso, {})


def save_daily_state(date_iso: str, state: dict) -> None:
    """Merge today's state into the keyed-by-date checklist file."""
    if DAILY_CHECKLIST_PATH.exists():
        try:
            all_state = json.loads(DAILY_CHECKLIST_PATH.read_text(encoding="utf-8"))
        except Exception:
            all_state = {}
    else:
        all_state = {}
    all_state[date_iso] = state
    DAILY_CHECKLIST_PATH.write_text(
        json.dumps(all_state, indent=2), encoding="utf-8"
    )


def applications_today_count() -> int:
    """Applications logged today, counted from application_tracker.date_applied.
    Derived (never stored), so it resets automatically at midnight. Drives the
    Cover-letters section's daily goal / auto-checkmark."""
    iso = date.today().isoformat()
    return sum(1 for a in load_applications() if a.get("date_applied") == iso)


def section_done(sid: str, state: dict, apps_today: int) -> bool:
    """Whether a checklist section counts as complete for its green checkmark.
    Most sections track a manual toggle in ``state``; the cover_letters section
    ALSO auto-completes once the day's applications reach DAILY_APPLICATION_GOAL
    (the manual toggle still forces it done early)."""
    if state.get(sid):
        return True
    if sid == "cover_letters":
        return apps_today >= DAILY_APPLICATION_GOAL
    if sid == "code_drills":
        return drills_completed_today() >= DAILY_DRILL_GOAL
    if sid in STUDY_SECTION_KINDS:
        k = study_drills.study_kind(STUDY_SECTION_KINDS[sid])
        return study_drills.completed_today(k.key) >= k.goal
    return False


def apply_ghosted_check() -> None:
    """Run the time-based application aging (applied → ghosted → rejected) on
    every record. Delegates to config.auto_age_application — the single source
    of truth shared with scripts/update_status.py:cmd_list — so the web view
    and the CLI never diverge. Called on every /today render."""
    apps = load_applications()
    if not apps:
        return
    updated = False
    for app in apps:
        if auto_age_application(app):
            updated = True
    if updated:
        save_applications(apps)


def apply_stale_job_check() -> None:
    """Expire un-applied jobs that have sat in the pipeline past
    config.PIPELINE_EXPIRY_DAYS (measured from date_found). Delegates to
    scan_stale_jobs.archive_stale_jobs — the same function the crawl runs at
    end-of-run — so the web view and the crawl never diverge. Called on every
    /today render, giving the sweep an at-least-daily cadence without a cron.
    Best-effort: a sweep failure must never block the daily-checklist page."""
    try:
        archive_stale_jobs(apply=True)
    except Exception:
        pass


def apply_data_backup() -> None:
    """Take an at-most-once-per-day local snapshot of the data/ JSON files
    (drills, applications, company research, …) into data/backups/<date>/, so a
    stray delete or corrupt write can be recovered. Delegates to
    backup_data.backup_once (pruned to config.DATA_BACKUP_RETAIN_DAYS). Called on
    every /today render for an at-least-daily cadence without a cron.
    Best-effort: a backup failure must never block the daily-checklist page."""
    try:
        backup_once()
    except Exception:
        pass


# ── Status-update action map (button value → update_status.py args) ─────────-

# Button value → (status, rejection_reason | None). The rejection_reason key
# is the SSOT in config.REJECTION_REASONS; update_status derives the note label
# from it, so labels are never duplicated here.
STATUS_ACTION_MAP = {
    "recruiter_screen":          ("recruiter_screen", None),
    "interview":                 ("interview",        None),
    "offer":                     ("offer",            None),
    "rejected_generic":          ("rejected",         "generic"),
    "rejected_position_filled":  ("rejected",         "position_filled"),
    "rejected_interview_failed": ("rejected",         "interview_failed"),
    "withdrawn":                 ("withdrawn",        None),
}


# ── Crawl background runner ──────────────────────────────────────────────────-

CRAWL_TAIL_MAX  = 50
INGESTED_RE     = re.compile(r"Ingested:\s+(\d+)")
crawl_state_lk  = threading.Lock()
crawl_state     = {
    "state":       "idle",   # idle | running | done | error
    "started_at":  None,
    "ended_at":    None,
    "returncode":  None,
    "ingested":    None,
    "output_tail": [],
    "error":       None,
}


def _crawl_worker() -> None:
    """Run scripts/crawl.py and stream output into crawl_state."""
    cmd = [sys.executable, "-u", str(SCRIPTS / "crawl.py")]
    try:
        proc = subprocess.Popen(
            cmd, cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace",
            bufsize=1,
        )
    except Exception as e:
        with crawl_state_lk:
            crawl_state["state"]    = "error"
            crawl_state["error"]    = f"Failed to launch crawl.py: {e}"
            crawl_state["ended_at"] = time.time()
        return

    last_ingested = None
    try:
        for line in proc.stdout:
            line = line.rstrip("\r\n")
            with crawl_state_lk:
                tail = crawl_state["output_tail"]
                tail.append(line)
                if len(tail) > CRAWL_TAIL_MAX:
                    del tail[: len(tail) - CRAWL_TAIL_MAX]
            m = INGESTED_RE.search(line)
            if m:
                last_ingested = int(m.group(1))
    except Exception as e:
        with crawl_state_lk:
            crawl_state["error"] = f"Stream read error: {e}"

    rc = proc.wait()
    with crawl_state_lk:
        crawl_state["returncode"] = rc
        crawl_state["ended_at"]   = time.time()
        crawl_state["ingested"]   = last_ingested if last_ingested is not None else 0
        if rc == 0:
            crawl_state["state"]  = "done"
        else:
            crawl_state["state"]  = "error"
            if not crawl_state["error"]:
                crawl_state["error"] = f"crawl.py exited with code {rc}"


def start_crawl() -> bool:
    """Kick off a background crawl. Returns False if one is already running."""
    with crawl_state_lk:
        if crawl_state["state"] == "running":
            return False
        crawl_state.update({
            "state":       "running",
            "started_at":  time.time(),
            "ended_at":    None,
            "returncode":  None,
            "ingested":    None,
            "output_tail": [],
            "error":       None,
        })
    threading.Thread(target=_crawl_worker, daemon=True).start()
    return True


def crawl_status_payload() -> dict:
    with crawl_state_lk:
        s        = crawl_state
        elapsed  = None
        if s["started_at"] is not None:
            end     = s["ended_at"] if s["ended_at"] is not None else time.time()
            elapsed = int(end - s["started_at"])
        return {
            "state":     s["state"],
            "elapsed_s": elapsed,
            "ingested":  s["ingested"],
            "tail":      list(s["output_tail"][-8:]),
            "error":     s["error"],
        }


# ── LinkedIn ingest staging ──────────────────────────────────────────────────-

LINKEDIN_REQUIRED_ENV = (
    "NEXTROLE_IMAP_HOST",
    "NEXTROLE_IMAP_USER",
    "NEXTROLE_IMAP_APP_PASSWORD",
)

# One-shot flash message displayed on the next /today render.
_linkedin_flash: dict | None = None


def linkedin_env_missing() -> list[str]:
    return [n for n in LINKEDIN_REQUIRED_ENV if not os.environ.get(n, "").strip()]


def load_staged_emails() -> list[dict]:
    if not EMAIL_STAGED_PATH.exists():
        return []
    try:
        return json.loads(EMAIL_STAGED_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_staged_emails(rows: list[dict]) -> None:
    EMAIL_STAGED_PATH.write_text(
        json.dumps(rows, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def remove_staged(staging_id: str) -> dict | None:
    rows = load_staged_emails()
    target, kept = None, []
    for r in rows:
        if r.get("staging_id") == staging_id:
            target = r
        else:
            kept.append(r)
    if target is not None:
        save_staged_emails(kept)
    return target


STAGED_VIEWS = ("default", "all", "failing")


def staged_view_param(params: dict) -> str:
    """Extract + validate the staged-list view from parsed POST params.
    Falls back to 'default' for missing/unknown values so it's always safe to
    echo into a redirect query string."""
    v = (params.get("view", ["default"])[0] or "default").strip()
    return v if v in STAGED_VIEWS else "default"


def set_linkedin_flash(kind: str, text: str) -> None:
    """kind: 'ok' | 'warn' | 'info'."""
    global _linkedin_flash
    _linkedin_flash = {"kind": kind, "text": text}


def pop_linkedin_flash() -> dict | None:
    global _linkedin_flash
    f, _linkedin_flash = _linkedin_flash, None
    return f


# ── Cover letters & apply (phase 5) ───────────────────────────────────────────-

CL_RENDER_CAP = 30  # rows visible in the cover_letters section by default

_cl_flash: dict | None = None


def set_cl_flash(kind: str, text: str) -> None:
    """kind: 'ok' | 'warn' | 'info'."""
    global _cl_flash
    _cl_flash = {"kind": kind, "text": text}


def pop_cl_flash() -> dict | None:
    global _cl_flash
    f, _cl_flash = _cl_flash, None
    return f


_research_flash: dict | None = None


def set_research_flash(kind: str, text: str) -> None:
    """One-shot flash for 'Research now' actions on stub companies. Surfaces
    on whichever page the user was returned to (cover-letters body or
    /job/<id>)."""
    global _research_flash
    _research_flash = {"kind": kind, "text": text}


def pop_research_flash() -> dict | None:
    global _research_flash
    f, _research_flash = _research_flash, None
    return f


def _flash_notice_html(flash: dict | None, inline: bool = False) -> str:
    """Render a popped flash dict as a .notice div, or empty string. ``inline``
    renders it inside a row, directly above that row's buttons (see
    split_row_flash); the page script scrolls an off-screen inline notice into
    view."""
    if not flash:
        return ""
    kind = flash.get("kind", "info")
    cls  = "notice-warn" if kind == "warn" else ("notice-ok" if kind == "ok" else "notice-info")
    if inline:
        cls += " notice-inline"
    from html import escape as esc
    return f'<div class="notice {cls}">{esc(flash.get("text", ""))}</div>'


# Row-anchored flashes. A row action (Fetch JD, Generate CL, Apply, ...) tags
# its pending flash with the DOM id of the row it came from; the section then
# shows the message inside that row, right above its buttons, instead of at the
# top of the section where it's easy to miss when scrolled down. Section-wide
# actions (Fetch alerts, Pre-filter, Inbox scan) don't anchor and stay on top.


def anchor_flash(flash: dict | None, anchor: str) -> None:
    """Tag a pending flash with the DOM id of the row it belongs to (e.g.
    ``row-<staging_id>``, ``cl-<job_id>``, ``match-<match_id>``). Call right
    after the set_*_flash in a row-action handler. No-op without a flash."""
    if flash is not None and anchor:
        flash["anchor"] = anchor


def split_row_flash(flash: dict | None, row_anchors: set[str]) -> tuple[dict | None, dict | None]:
    """Decide where a popped flash renders: ``(top, inline)``. It goes inline
    only when its anchor is one of the rows actually being rendered; otherwise
    -- no anchor, or the row is gone (ingested, archived, applied) or on another
    page of the queue -- it falls back to the top of the section, so a message
    can never vanish."""
    if flash and flash.get("anchor") in row_anchors:
        return None, flash
    return flash, None


def run_company_research(company_id: str) -> tuple[bool, str]:
    """Shell out to scripts/research_company.py --company-id <id>, then strip
    the stub flag on success (mirrors run.py:_execute_research). Returns
    (ok, message) where message is a short summary suitable for a flash.

    Blocks the request thread for the duration of the research call (Haiku
    + 1 web search, typically 20-30s). Timeout is 120s to match comp_estimate.
    """
    company_registry_path = DATA_DIR / "company_registry.json"
    try:
        companies = json.loads(company_registry_path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return False, f"Could not read company registry: {e}"

    pre = next((c for c in companies if c.get("company_id") == company_id), None)
    if not pre:
        return False, f"Unknown company_id: {company_id}"
    pre_name = pre.get("name", "")

    cmd = [sys.executable, "-u", str(SCRIPTS / "research_company.py"),
           "--company-id", company_id]
    try:
        result = subprocess.run(
            cmd, cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace",
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return False, "Research timed out after 120s."
    except Exception as e:  # noqa: BLE001
        return False, f"Failed to launch research_company.py: {e}"

    if result.returncode != 0:
        tail = "; ".join(
            [l for l in (result.stdout or "").splitlines() if l.strip()][-3:]
        )
        return False, f"Research failed — {tail or 'see server log'}"

    # research_company.py exits 0 even when it just prints "Error: company ID
    # X not found." — guard against that by checking the registry state.
    try:
        companies = json.loads(company_registry_path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return False, f"Researched ok but couldn't re-read registry: {e}"

    post = next((c for c in companies if c.get("company_id") == company_id), None)
    if not post:
        return False, f"Research call exited 0 but {pre_name} is no longer in the registry."
    if post.get("stub") and post.get("record_updated") == pre.get("record_updated"):
        return False, (
            f"Research did not update {pre_name} — check server log "
            f"(stdout tail: {(result.stdout or '').strip().splitlines()[-1][:120]})"
        )

    # Strip the stub flag (same logic as run.py:_execute_research).
    post.pop("stub", None)
    company_registry_path.write_text(
        json.dumps(companies, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return True, f"Researched {pre_name}."


def run_linkedin_fetch() -> tuple[bool, int, str]:
    """Run scripts/linkedin_fetch.py. Returns (ok, n_fetched, output)."""
    cmd = [sys.executable, "-u", str(SCRIPTS / "linkedin_fetch.py")]
    try:
        result = subprocess.run(
            cmd, cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace",
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        return False, 0, "Fetch timed out after 300s."
    except Exception as e:
        return False, 0, f"Failed to launch fetch: {e}"

    output = result.stdout or ""
    n      = 0
    for line in reversed(output.splitlines()):
        m = re.match(r"FETCHED:\s+(\d+)", line.strip())
        if m:
            n = int(m.group(1))
            break
    return result.returncode == 0, n, output


# ── Inbox scan (rejection / interview detection) ─────────────────────────────-

_inbox_flash: dict | None = None


def set_inbox_flash(kind: str, text: str) -> None:
    """One-shot flash for the Status-updates inbox actions. kind: ok|warn|info."""
    global _inbox_flash
    _inbox_flash = {"kind": kind, "text": text}


def pop_inbox_flash() -> dict | None:
    global _inbox_flash
    f, _inbox_flash = _inbox_flash, None
    return f


def load_inbox_matches() -> list[dict]:
    if not INBOX_MATCHES_PATH.exists():
        return []
    try:
        return json.loads(INBOX_MATCHES_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_inbox_matches(rows: list[dict]) -> None:
    INBOX_MATCHES_PATH.write_text(
        json.dumps(rows, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def remove_inbox_match(match_id: str) -> dict | None:
    rows = load_inbox_matches()
    target, kept = None, []
    for r in rows:
        if r.get("match_id") == match_id:
            target = r
        else:
            kept.append(r)
    if target is not None:
        save_inbox_matches(kept)
    return target


# Resolve a staged match's raw email signal against the application's *live*
# status into the concrete (suggested_status, suggested_reason) — so the shown
# suggestion adapts if the status changed between scan and review (e.g. a
# recruiter-screen email now reads as an interview promotion). Delegates to the
# config SSOT. Back-compat: older matches stored suggested_status/suggested_reason
# (the resolved value) instead of the raw email_status/email_reason.
def inbox_match_suggestion(match: dict, current_status: str | None):
    email_status = match.get("email_status", match.get("suggested_status"))
    email_reason = match.get("email_reason", match.get("suggested_reason"))
    return suggest_status_transition(email_status, email_reason, current_status)


# Map a resolved suggestion (suggested_status, suggested_reason) onto the shared
# STATUS_ACTION_MAP key so applying a match reuses the exact same status
# pipeline as the manual buttons. Returns None if the suggestion is unknown.
def inbox_suggestion_action(status: str, reason: str | None) -> str | None:
    if status == "recruiter_screen":
        return "recruiter_screen"
    if status == "interview":
        return "interview"
    if status == "offer":
        return "offer"
    if status == "rejected":
        return f"rejected_{reason}" if reason else "rejected_generic"
    return None


# Human labels for the resolved suggestion badge / apply button.
_INBOX_SUGGESTION_LABELS = {
    "recruiter_screen": "Recruiter screen",
    "interview":        "Interview request",
    "offer":            "Offer",
}


def mail_archive_note(output: str) -> str:
    """Flash suffix for the move mail_archive.py did at the end of a mailbox run."""
    m = re.search(r"^ARCHIVE WARNING: (.+)$", output, re.M)
    if m:
        return f" Emails were not archived ({m.group(1).strip()}); the next run retries."
    m = re.search(r"^ARCHIVED: (\d+)", output, re.M)
    return f" Archived {m.group(1)} email(s)." if m and m.group(1) != "0" else ""


def application_limit_note(output: str) -> str:
    """Flash suffix for "application limit" emails handled by an inbox scan."""
    found = re.findall(r"^LIMIT(?: WARNING)?: (.+)$", output, re.M)
    return "".join(f" Application limit: {f.strip().rstrip('.')}." for f in found)


def run_inbox_scan() -> tuple[bool, int, str]:
    """Run scripts/inbox_scan.py. Returns (ok, n_new_matches, output)."""
    cmd = [sys.executable, "-u", str(SCRIPTS / "inbox_scan.py")]
    try:
        result = subprocess.run(
            cmd, cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace",
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        return False, 0, "Inbox scan timed out after 300s."
    except Exception as e:
        return False, 0, f"Failed to launch inbox scan: {e}"

    output = result.stdout or ""
    n      = 0
    for line in reversed(output.splitlines()):
        m = re.match(r"SCANNED:\s+(\d+)", line.strip())
        if m:
            n = int(m.group(1))
            break
    return result.returncode == 0, n, output


def run_linkedin_prefilter() -> tuple[bool, int, int, int, str]:
    """Run scripts/prefilter_staged.py. Returns (ok, n_passed, n_failed, n_deleted, output).

    ``n_deleted`` counts crawl-covered rows the pre-filter removed outright."""
    cmd = [sys.executable, "-u", str(SCRIPTS / "prefilter_staged.py")]
    try:
        result = subprocess.run(
            cmd, cwd=ROOT,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace",
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return False, 0, 0, 0, "Pre-filter timed out after 60s."
    except Exception as e:
        return False, 0, 0, 0, f"Failed to launch pre-filter: {e}"

    output = result.stdout or ""
    passed, failed, deleted = 0, 0, 0
    for line in reversed(output.splitlines()):
        m = re.match(
            r"PREFILTER:\s+passed=(\d+)\s+failed=(\d+)(?:\s+deleted=(\d+))?",
            line.strip(),
        )
        if m:
            passed  = int(m.group(1))
            failed  = int(m.group(2))
            deleted = int(m.group(3) or 0)
            break
    return result.returncode == 0, passed, failed, deleted, output


def discard_failing_staged() -> int:
    """Remove staged rows where _prefilter_pass is False. Returns count discarded."""
    rows = load_staged_emails()
    kept = [r for r in rows if r.get("_prefilter_pass", True)]
    n_discarded = len(rows) - len(kept)
    if n_discarded:
        save_staged_emails(kept)
    return n_discarded


# ── Resume snippets (Experience & Education) ─────────────────────────────────-

RESUME_MD_PATH = ROOT / "profile" / "resume.md"

PROFILE_LINKS = [
    ("LinkedIn", "linkedin.com/in/johnny-blanton"),
    ("GitHub",   "github.com/JabberwokyStrollin"),
]

_MONTH_ABBREVS = {
    "jan": "01", "feb": "02", "mar": "03", "apr": "04",
    "may": "05", "jun": "06", "jul": "07", "aug": "08",
    "sep": "09", "oct": "10", "nov": "11", "dec": "12",
}

# Date range like "Jan 2020 – Mar 2026", "Mar 2026 – Present", with en/em/hyphen.
_DATE_RANGE_RE = re.compile(
    r"(?P<m1>[A-Za-z]+)\s+(?P<y1>\d{4})"
    r"\s*[–—\-]\s*"
    r"(?P<m2>[A-Za-z]+)\s*(?P<y2>\d{4})?"
)


def _to_mm_yyyy(month_name: str, year: str) -> str:
    if not month_name or not year:
        return ""
    mm = _MONTH_ABBREVS.get(month_name.strip().lower()[:3], "")
    return f"{mm}/{year}" if mm else f"{month_name} {year}"


def _split_date_range(text: str) -> tuple[str, str]:
    m = _DATE_RANGE_RE.search(text or "")
    if not m:
        return "", ""
    frm = _to_mm_yyyy(m.group("m1"), m.group("y1"))
    m2  = m.group("m2") or ""
    if m2.lower().startswith("present"):
        to = "Present"
    else:
        to = _to_mm_yyyy(m2, m.group("y2") or "")
    return frm, to


def _section_block(md: str, heading: str) -> str:
    """Body of a top-level '## {heading}' section, up to the next '## '."""
    pattern = re.compile(
        r"^##\s+" + re.escape(heading) + r"\s*\n(.*?)(?=^##\s)",
        re.MULTILINE | re.DOTALL,
    )
    m = pattern.search(md + "\n## ")  # trailing sentinel so the last section terminates
    return m.group(1) if m else ""


def _split_title_company(head: str) -> tuple[str, str]:
    for sep in ("—", "–", " - "):
        pat = r"^(.+?)\s+" + re.escape(sep.strip()) + r"\s+(.+)$"
        m   = re.match(pat, head)
        if m:
            return m.group(1).strip(), m.group(2).strip()
    return head.strip(), ""


def _coalesce_description(body_lines: list[str]) -> str:
    """
    Join soft-wrapped paragraphs and bullets into single lines. Preserves blank
    lines between bullets/paragraphs. Drops '---' horizontal rules.
    """
    cleaned = [l for l in body_lines if l.strip() != "---"]
    while cleaned and not cleaned[0].strip():
        cleaned.pop(0)
    while cleaned and not cleaned[-1].strip():
        cleaned.pop()

    coalesced: list[str] = []
    for ln in cleaned:
        stripped = ln.strip()
        if not stripped:
            coalesced.append("")
            continue
        if stripped.startswith("- "):
            coalesced.append(stripped)
        elif coalesced and coalesced[-1]:
            coalesced[-1] += " " + stripped
        else:
            coalesced.append(stripped)

    # Collapse runs of blank lines.
    out: list[str] = []
    prev_blank = False
    for ln in coalesced:
        if ln == "":
            if not prev_blank and out:
                out.append("")
            prev_blank = True
        else:
            out.append(ln)
            prev_blank = False
    return "\n".join(out).strip()


def parse_experience(md: str) -> list[dict]:
    block = _section_block(md, "Experience")
    if not block:
        return []
    entries = re.split(r"(?m)^### ", block)
    out: list[dict] = []
    for raw in entries:
        raw = raw.strip()
        if not raw:
            continue
        lines = raw.splitlines()
        title, company = _split_title_company(lines[0].strip())

        date_line  = ""
        body_start = 1
        for i in range(1, len(lines)):
            ln = lines[i].strip()
            if not ln:
                continue
            if "|" in ln and _DATE_RANGE_RE.search(ln):
                date_line  = ln
                body_start = i + 1
                break

        frm, to, location = "", "", ""
        if date_line:
            parts   = [p.strip() for p in date_line.split("|", 1)]
            frm, to = _split_date_range(parts[0])
            if len(parts) > 1:
                location = parts[1]

        description = _coalesce_description(lines[body_start:])

        out.append({
            "title":       title,
            "company":     company,
            "location":    location,
            "from":        frm,
            "to":          to,
            "description": description,
        })
    return out


_STATE_AT_END_RE = re.compile(r"\b[A-Z]{2,3}\s*$")


def parse_education(md: str) -> list[dict]:
    block = _section_block(md, "Education")
    if not block:
        return []

    # Bullets may wrap across lines. Continuations are indented or non-empty
    # non-bullet lines until the next '- ' or blank line.
    entries: list[str] = []
    current: str | None = None
    for line in block.splitlines():
        if line.startswith("- "):
            if current is not None:
                entries.append(current)
            current = line[2:].rstrip()
        elif current is not None and (line.startswith(" ") or line.startswith("\t")):
            current += " " + line.strip()
        elif current is not None and line.strip() == "":
            entries.append(current)
            current = None
    if current is not None:
        entries.append(current)

    out: list[dict] = []
    for entry in entries:
        segments = [s.strip() for s in entry.split("|") if s.strip()]
        if not segments:
            continue

        date_idx = -1
        for i, s in enumerate(segments):
            if _DATE_RANGE_RE.search(s):
                date_idx = i
                break

        frm, to = ("", "")
        if date_idx >= 0:
            frm, to = _split_date_range(segments[date_idx])

        # Institution: nearest segment before the date that ends with a state
        # code, else the segment immediately before the date.
        inst_idx = -1
        if date_idx > 0:
            for i in range(date_idx - 1, -1, -1):
                if _STATE_AT_END_RE.search(segments[i]):
                    inst_idx = i
                    break
            if inst_idx == -1:
                inst_idx = date_idx - 1

        institution, location = "", ""
        if inst_idx >= 0:
            inst_full = segments[inst_idx]
            m = re.match(r"^(.+),\s*([^,]+)$", inst_full)
            if m and _STATE_AT_END_RE.search(m.group(2)):
                institution = m.group(1).strip()
                location    = m.group(2).strip()
            else:
                institution = inst_full

        degree_end = inst_idx if inst_idx >= 0 else (
            date_idx if date_idx >= 0 else len(segments)
        )
        degree_parts = list(segments[:degree_end])
        if date_idx >= 0 and date_idx + 1 < len(segments):
            degree_parts.extend(segments[date_idx + 1:])
        degree = " | ".join(degree_parts).strip()

        out.append({
            "degree":      degree,
            "institution": institution,
            "location":    location,
            "from":        frm,
            "to":          to,
        })
    return out


def parse_resume_snippets() -> dict:
    if not RESUME_MD_PATH.exists():
        return {
            "experience": [],
            "education":  [],
            "error":      "profile/resume.md not found.",
        }
    try:
        md = RESUME_MD_PATH.read_text(encoding="utf-8")
    except Exception as e:
        return {
            "experience": [],
            "education":  [],
            "error":      f"Failed to read resume.md: {e}",
        }
    return {
        "experience": parse_experience(md),
        "education":  parse_education(md),
    }


_SCRIPTS_ON_PATH = False


# After LinkedIn answers a JD fetch with 429, THAT ROW's Fetch JD button is
# greyed out with a countdown for this long, and the server refuses fetches for
# that row until it expires. Other rows are unaffected.
#
# Per-row, not global, because the fetch log says a 429 is a sporadic refusal,
# not a block: after a 429 the next request for a DIFFERENT job within 60s was
# answered 8 of 10 times, and a retry of the SAME job was answered 8 of 8 times
# 30-60s later (10 of 13 under 30s). A global lockout (the first version, 180s)
# blocked fetches that would mostly have worked. The cooldown only exists to
# stop rapid re-clicks on one row -- 9 of 40 fetches were same-URL retries
# inside 60s. In-memory on purpose: a server restart outlasts it anyway.
LINKEDIN_429_COOLDOWN_SECONDS = 60
_linkedin_cooldowns: dict[str, float] = {}  # staging_id -> time.time() deadline


def linkedin_cooldown_remaining(staging_id: str) -> int:
    """Whole seconds left on this staged row's post-429 Fetch JD cooldown; 0
    when none. Expired entries are dropped on read."""
    deadline = _linkedin_cooldowns.get(staging_id)
    if deadline is None:
        return 0
    left = max(0, int(deadline - time.time() + 0.999))
    if not left:
        _linkedin_cooldowns.pop(staging_id, None)
    return left


def _fmt_countdown(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"


def staged_alert_age(row: dict) -> tuple[str, int, bool] | None:
    """When the LinkedIn alert behind a staged row arrived, as
    ``(YYYY-MM-DD, days_ago, exact)``. Prefers ``alert_received_at`` (the email's
    Date header). Rows staged before that field existed, whose alert has since
    left the IMAP window, fall back to ``fetched_at`` with ``exact=False`` -- the
    alert arrived on or before that day. None when neither is parseable."""
    for key, exact in (("alert_received_at", True), ("fetched_at", False)):
        day = (row.get(key) or "")[:10]
        try:
            return day, days_since_iso(day), exact
        except ValueError:
            continue
    return None


# ── "Send JD to next-role" bookmarklet ───────────────────────────────────────
#
# The operator opens a staged row's LinkedIn page in their own (logged-in)
# browser and clicks a bookmarklet, which reads the JD off the page and hands it
# to this server. LinkedIn sees an ordinary page view, so this path never hits
# the 429s that throttle the server-side Fetch JD. Nothing is automated: the
# operator does the browsing, the bookmarklet only copies what's on screen.
#
# Transport: the bookmarklet opens a NEW TAB on this server, /linkedin/receive,
# with the payload in the URL fragment (#...). That page then POSTs it to
# /linkedin/receive-jd from its own origin. Two earlier transports failed on
# the logged-in site:
#   - fetch() from the LinkedIn page: blocked by LinkedIn's CSP connect-src.
#   - a form POST from the LinkedIn page: silently blocked on the logged-in
#     site (the anonymous page sets no form-action, so it tested fine), and the
#     operator saw the bookmark "do nothing".
# Opening a tab isn't governed by either directive. The fragment never goes over
# the wire, so the JD size isn't bound by the server's request-line limit, and
# the receive page strips it from the address bar/history once read.
#
# Both tabs close themselves on a clean save -- possible because they were
# opened by script: "open ↗" opens the LinkedIn tab with window.open, and the
# bookmarklet opens the receive tab the same way. The receive page tells /today
# to refresh over a same-origin BroadcastChannel.
#
# Every step is shown in an on-page status box, and the JD is copied to the
# clipboard first, so a failure is never silent and never loses the text.

# Shared secret carried by every bookmarklet copy and checked by the receiver.
# The receive page will POST whatever its URL fragment holds, and any site can
# open that URL, so without this another site could write text into a staged
# row. Generated once and kept in data/ so it survives restarts (re-dragging
# the bookmark isn't needed after one).
BOOKMARKLET_TOKEN_PATH = DATA_DIR / "bookmarklet_token.txt"

# Seconds an accepted connection may sit idle before Handler drops it. See the
# comment on Handler.timeout: without it a browser preconnect socket stalls the
# single-threaded server and the bookmarklet's receive tab hangs.
HANDLER_SOCKET_TIMEOUT = 3


def bookmarklet_token() -> str:
    """The bookmarklet secret, created on first use."""
    try:
        tok = BOOKMARKLET_TOKEN_PATH.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        tok = ""
    if len(tok) < 20:
        tok = secrets.token_urlsafe(24)
        BOOKMARKLET_TOKEN_PATH.write_text(tok, encoding="utf-8")
    return tok


# Bookmarklet body. __TOKEN__ is filled in when the install link is rendered;
# __ORIGIN__ in the browser from the /today page's own origin, so the bookmark
# follows whatever --port the server runs on.
#
# Finding the JD, in order:
#   1. Text the operator has selected (>= 200 chars) -- an explicit choice, and
#      the fallback that works on any layout.
#   2. The "About the job" heading: take the smallest ancestor whose text is a
#      real description. LinkedIn's logged-in pages use generated class names,
#      so class selectors alone found nothing there; the heading is stable. Found
#      by walking TEXT nodes, so it never reads the text of every element.
#   3. Known class selectors (older logged-in markup, then the guest page).
# Each strategy also searches same-origin iframes. On failure the status box
# lists the headings it saw, so a new layout can be diagnosed from one paste.
LINKEDIN_BOOKMARKLET_JS = r"""(function () {
  var O = '__ORIGIN__', TOKEN = '__TOKEN__', MIN = 200, MAX = 30000;
  var box = document.createElement('div');
  box.style.cssText = 'position:fixed;z-index:2147483647;top:14px;right:14px;' +
    'max-width:400px;padding:10px 14px;background:#1F3864;color:#fff;' +
    'font:13px/1.45 -apple-system,Segoe UI,sans-serif;border-radius:8px;' +
    'box-shadow:0 4px 16px rgba(0,0,0,.35);white-space:pre-wrap;cursor:pointer';
  box.title = 'Click to dismiss';
  box.onclick = function () { box.remove(); };
  var say = function (msg, bad) {
    box.textContent = 'next-role: ' + msg;
    box.style.background = bad ? '#8a3b12' : '#1F3864';
    if (!box.parentNode) document.body.appendChild(box);
  };
  try {
    say('reading the job description...');
    var m = location.pathname.match(/\/jobs\/view\/(\d+)/) ||
            location.search.match(/[?&]currentJobId=(\d+)/);
    if (!m) { say('open a LinkedIn job page first.', true); return; }
    var docs = [document];
    document.querySelectorAll('iframe').forEach(function (f) {
      try { if (f.contentDocument && f.contentDocument.body) docs.push(f.contentDocument); }
      catch (e) {}
    });
    var txt = function (el) { return ((el && (el.innerText || el.textContent)) || '').trim(); };
    var HEAD = /^about (the|this) (job|role)$/i;
    var byHeading = function (d) {
      var w = d.createTreeWalker(d.body, NodeFilter.SHOW_TEXT, null), node;
      while ((node = w.nextNode())) {
        if (!HEAD.test((node.nodeValue || '').trim())) continue;
        var n = node.parentElement;
        for (var k = 0; k < 12 && n; k++) {
          n = n.parentElement;
          var x = txt(n);
          if (x.length >= MIN + 20) {
            return x.length <= MAX ? x.replace(/^about (the|this) (job|role)\s*/i, '') : '';
          }
        }
      }
      return '';
    };
    var sels = ['#job-details', '.jobs-description__content',
                '.jobs-description-content__text', '.jobs-box__html-content',
                '.description__text--rich', '.show-more-less-html__markup'];
    var bySelector = function (d) {
      var best = '';
      for (var i = 0; i < sels.length; i++) {
        var x = txt(d.querySelector(sels[i]));
        if (x.length > best.length) best = x;
        if (best.length >= MIN) break;
      }
      return best;
    };
    var t = '';
    for (var di = 0; di < docs.length; di++) {
      var sel = '';
      try { sel = (docs[di].getSelection() || '').toString().trim(); } catch (e) {}
      if (sel.length >= MIN) { t = sel; break; }
    }
    [byHeading, bySelector].forEach(function (fn) {
      for (var di = 0; di < docs.length && t.length < MIN; di++) {
        var x = fn(docs[di]);
        if (x.length > t.length) t = x;
      }
    });
    var closed = docs.some(function (d) {
      return /no longer accepting applications/i.test(txt(d.body));
    });
    if (t.length < MIN && !closed) {
      var heads = [];
      docs.forEach(function (d) {
        d.querySelectorAll('h1,h2,h3').forEach(function (h) {
          var x = txt(h).replace(/\s+/g, ' ');
          if (x && heads.length < 8) heads.push(x.slice(0, 40));
        });
      });
      say('could not find the job description on this page.\n\n' +
          'Select the description text (drag across it), then click the ' +
          'bookmark again.\n\nDebug - headings seen: ' +
          (heads.join(' | ') || '(none)') + ' | frames: ' + docs.length, true);
      return;
    }
    // Safety net while the click still counts as a user gesture: if anything
    // below is blocked, the JD can simply be pasted into the row.
    try { navigator.clipboard.writeText(t).catch(function () {}); } catch (e) {}
    var payload = encodeURIComponent(JSON.stringify(
      {job_id: m[1], url: location.href, jd_text: t, closed: closed, token: TOKEN}));
    var w = window.open(O + '/linkedin/receive#' + payload, '_blank');
    if (!w) {
      say('the browser blocked the next-role tab. Allow pop-ups for ' +
          'linkedin.com and click the bookmark again. (The JD is also on your ' +
          'clipboard - you can paste it into the row on /today.)', true);
      return;
    }
    say('sent ' + t.length + ' chars to next-role' +
        (closed ? ' (LinkedIn says this job is closed)' : '') + '.');
    // Close this LinkedIn tab if it was opened by "open ↗" (script-opened tabs
    // are script-closable; otherwise this is a no-op and the box stays).
    setTimeout(function () { window.close(); }, 400);
  } catch (e) {
    say('error: ' + (e && e.message ? e.message : e) +
        '\n(The JD may be on your clipboard. Please report this message.)', true);
  }
})();"""


def receive_bookmarklet_jd(job_id: str, jd_text: str, closed: bool) -> tuple[str, dict | None, str]:
    """Store a JD sent by the bookmarklet on the staged row with this LinkedIn
    job id, then ingest it via ``run_ingest`` (the same path as the row's
    Ingest button) unless LinkedIn says the job is closed. Returns
    ``(status, row, message)``; ``status`` is one of
    ``ingested`` (in the pipeline, row removed) /
    ``discarded`` (an ingest gate rejected it, row removed) /
    ``ingest_failed`` (JD stored, ingest errored, row kept for a retry) /
    ``saved`` (JD stored, not ingested: row missing company/title/location/URL) /
    ``saved_closed`` (JD stored, not ingested: LinkedIn says the job is closed) /
    ``closed`` (no JD, job closed) / ``no_row`` / ``short``. Blocks for the
    ingest's scoring call. Sets a LinkedIn flash (anchored to the row when it
    is still there) so /today shows the outcome."""
    rows   = load_staged_emails()
    target = next((r for r in rows if str(r.get("linkedin_job_id") or "") == job_id), None)
    if not target:
        return "no_row", None, (
            f"LinkedIn job {job_id} isn't in your staged list (already ingested, "
            "discarded, or never in an alert). Nothing was saved."
        )
    label  = f"{target.get('company', '?')} — {target.get('title', '?')}"
    anchor = f"row-{target.get('staging_id', '')}"
    if len(jd_text) < MIN_JD_LENGTH:
        if closed:
            msg = (f"LinkedIn shows {label} is no longer accepting applications, "
                   "and no JD was on the page. Discard the row.")
            set_linkedin_flash("warn", msg)
            anchor_flash(_linkedin_flash, anchor)
            return "closed", target, msg
        msg = (f"The page's JD was too short to use ({len(jd_text)} chars, need "
               f"{MIN_JD_LENGTH}+). Nothing was saved for {label}.")
        return "short", target, msg

    target["jd_text"] = jd_text
    save_staged_emails(rows)
    if closed:
        msg = (f"Saved the JD for {label} ({len(jd_text)} chars), but LinkedIn shows "
               "it is no longer accepting applications. Not ingested.")
        set_linkedin_flash("warn", msg)
        anchor_flash(_linkedin_flash, anchor)
        return "saved_closed", target, msg

    # Clean save: ingest straight away, exactly as the row's Ingest button would
    # with the row's stored fields. The JD is already saved, so a failed ingest
    # leaves the row on /today ready for a manual retry -- nothing is lost.
    company   = (target.get("company") or "").strip()
    title     = (target.get("title") or "").strip()
    location  = (target.get("location") or "").strip()
    apply_url = (target.get("apply_url") or "").strip()
    if not (company and title and location and apply_url):
        msg = (f"Saved the JD for {label}, but didn't ingest: the row is missing a "
               "company, title, location, or apply URL. Fill it in and click Ingest.")
        set_linkedin_flash("warn", msg)
        anchor_flash(_linkedin_flash, anchor)
        return "saved", target, msg
    ok, output = run_ingest(apply_url, company, title, location, jd_text, "")
    tail = "; ".join([l for l in output.splitlines() if l.strip()][-3:]) or "see server log"
    if ok:
        # Same as the Ingest button: the row leaves the staged list either way.
        # ingest.py exits 0 on a gate discard too (location, work model, ...),
        # so tell the two apart rather than reporting a discard as "Ingested".
        remove_staged(target.get("staging_id", ""))
        if "not added to pipeline" in output:
            why = "; ".join([l.strip() for l in output.splitlines()
                             if l.strip() and "not added to pipeline" not in l][-2:])
            msg = f"Not ingested: {label} was discarded by ingest — {why or 'see server log'}"
            set_linkedin_flash("warn", msg)
            return "discarded", target, msg
        msg = f"Ingested: {label} ({len(jd_text)} chars, sent from your browser)."
        set_linkedin_flash("ok", msg)
        return "ingested", target, msg
    msg = (f"Saved the JD for {label}, but ingest failed — {tail}. "
           "The row is still on /today; click Ingest to retry.")
    set_linkedin_flash("warn", msg)
    anchor_flash(_linkedin_flash, anchor)
    return "ingest_failed", target, msg


def render_bookmarklet_install() -> str:
    """Draggable "Send JD to next-role" link for the bookmarks bar. The href is
    built in the browser from LINKEDIN_BOOKMARKLET_JS with this page's origin,
    so the bookmarklet always points at the port the server is running on."""
    from html import escape as esc
    return f"""
<div class="bm-install">
  <a id="nr-bookmarklet" class="bm-link" href="#"
     data-src="{esc(LINKEDIN_BOOKMARKLET_JS.replace('__TOKEN__', bookmarklet_token()))}"
     title="Drag me to your bookmarks bar"
     onclick="alert('Drag this link to your bookmarks bar, then click it on a LinkedIn job page.'); return false;">📋 Send JD to next-role</a>
  <span>Drag to your bookmarks bar. Open a row's LinkedIn page with <strong>open ↗</strong>,
  then click the bookmark: it saves the JD, ingests the job and closes the tabs. Avoids LinkedIn's
  rate limit because you're the one loading the page. If it can't find the JD,
  highlight the description and click it again.</span>
  <script>
  (function () {{
    var a = document.getElementById('nr-bookmarklet');
    var src = a.getAttribute('data-src').replace('__ORIGIN__', location.origin);
    a.href = 'javascript:' + encodeURIComponent(src);
  }})();
  </script>
</div>"""


def render_receive_jd_result(status: str, row: dict | None, message: str) -> str:
    """HTML for the outcome of a bookmarklet send, inserted into the receive
    page: the message, plus a Discard button when LinkedIn says the job is
    closed."""
    from html import escape as esc
    cls   = "notice-ok" if status == "ingested" else "notice-warn"
    extra = ""
    if status in ("closed", "saved_closed") and row:
        sid = esc(row.get("staging_id", ""))
        extra = (
            '<form method="POST" action="/today/linkedin/discard" style="margin-top:10px">'
            f'<input type="hidden" name="staging_id" value="{sid}">'
            '<button class="btn btn-secondary" style="margin-top:0">Discard this row</button>'
            '</form>'
        )
    return f'<div class="notice {cls}">{esc(message)}</div>{extra}'


def render_receive_page() -> str:
    """GET /linkedin/receive -- the tab the bookmarklet opens. Reads the payload
    from the URL fragment, strips it from the address bar, POSTs it to
    /linkedin/receive-jd (which saves the JD and ingests it), shows the
    outcome, tells /today to refresh, and on a clean ingest closes itself (it
    was opened by script, so it may)."""
    return page("Send JD", """
<div class="card">
  <div id="nr-result"><div class="notice notice-info">Saving and ingesting the JD… (scoring takes
    up to a minute)</div></div>
  <p style="color:#888;font-size:12px;margin-top:10px">
    You can close this tab; the ingest finishes either way.
    <a href="/today?open=linkedin_ingest">Back to /today</a>
  </p>
</div>
<script>
(function () {
  var out = document.getElementById('nr-result');
  var warn = function (m) {
    out.innerHTML = '';
    var d = document.createElement('div');
    d.className = 'notice notice-warn';
    d.textContent = m;
    out.appendChild(d);
  };
  var raw = location.hash.slice(1);
  try { history.replaceState(null, '', location.pathname); } catch (e) {}
  var p;
  try { p = JSON.parse(decodeURIComponent(raw)); } catch (e) {
    warn('No JD in this link. Click the Send JD bookmarklet on a LinkedIn job page.');
    return;
  }
  fetch('/linkedin/receive-jd', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(p)
  }).then(function (r) { return r.json(); }).then(function (d) {
    out.innerHTML = d.html || '';
    try {
      new BroadcastChannel('nextrole-linkedin').postMessage(
        {type: 'jd-received', staging_id: d.staging_id || '', status: d.status});
    } catch (e) {}
    // Close only on a clean ingest; a discard, closed job or error needs the
    // operator to read it.
    if (d.status === 'ingested') { setTimeout(function () { window.close(); }, 1200); }
  }).catch(function (e) {
    warn('Could not reach next-role: ' + e + '. The JD is on your clipboard; paste it into the row on /today.');
  });
})();
</script>""")


def staged_sort_key(row: dict) -> str:
    """Sort key for newest-alert-first display: ``alert_received_at``, else
    ``fetched_at`` (rows staged before the alert date existed). Both are ISO
    UTC timestamps, so they compare correctly as strings. Rows with neither
    sort last."""
    return row.get("alert_received_at") or row.get("fetched_at") or ""


def staged_alert_label(row: dict) -> str:
    """Human label for staged_alert_age, e.g. 'Alert received Dec 14 (2d ago)'."""
    age = staged_alert_age(row)
    if not age:
        return ""
    day, days, exact = age
    pretty = date.fromisoformat(day).strftime("%b %d").replace(" 0", " ")
    when   = "today" if days == 0 else f"{days}d ago"
    prefix = "Alert received" if exact else "Alert received on or before"
    return f"{prefix} {pretty} ({when})"


def fetch_jd_for_staged(staging_id: str) -> tuple[bool, str]:
    """
    On-demand single-URL JD fetch for one staged row. Updates the row's
    jd_text and persists. Returns (ok, message) for surfacing as a flash.

    Imported lazily so a server start doesn't pull bs4 twice.
    """
    rows   = load_staged_emails()
    target = next((r for r in rows if r.get("staging_id") == staging_id), None)
    if not target:
        return False, "Row not found — already ingested or discarded?"
    if target.get("jd_text") and len(target["jd_text"]) >= MIN_JD_LENGTH:
        return True, "JD already populated."

    url = target.get("apply_url", "").strip()
    if not url:
        return False, "Row has no apply URL."

    # Refuse during this row's post-429 cooldown without touching LinkedIn.
    # The button is greyed out, but a tab rendered before the 429 can submit.
    left = linkedin_cooldown_remaining(staging_id)
    if left:
        return False, (
            f"LinkedIn rate-limited this job a moment ago. Its Fetch JD unlocks "
            f"in {_fmt_countdown(left)}; other jobs can be fetched now."
        )

    global _SCRIPTS_ON_PATH
    if not _SCRIPTS_ON_PATH:
        sys.path.insert(0, str(SCRIPTS))
        _SCRIPTS_ON_PATH = True
    from linkedin_fetch import _fetch_jd_text  # noqa: WPS433

    text, ok, reason = _fetch_jd_text(url)
    if ok:
        target["jd_text"] = text
        save_staged_emails(rows)
        return True, f"Fetched {len(text)} chars."

    if reason == "auth_wall":
        return False, (
            "LinkedIn returned a login page — likely IP-throttled. "
            "Wait a few hours and retry, or open the URL and paste manually."
        )
    if reason == "expired":
        return False, (
            "LinkedIn redirected to a similar-jobs page — posting is likely "
            "expired. Open the apply URL to confirm, then discard the row."
        )
    if reason == "short":
        return False, "Page loaded but JD body was too short to use. Paste manually."
    if reason == "not_found":
        age = staged_alert_age(target)
        aged = f" The alert is {age[1]} days old." if age and age[1] else ""
        return False, (
            "LinkedIn says this posting doesn't exist (404). It's most likely "
            f"closed.{aged} Open the apply URL to confirm, then discard the row."
        )
    if reason == "rate_limited":
        _linkedin_cooldowns[staging_id] = time.time() + LINKEDIN_429_COOLDOWN_SECONDS
        return False, (
            "LinkedIn rate-limited this fetch (429). This doesn't mean the job "
            f"is closed. This job's Fetch JD unlocks in "
            f"{_fmt_countdown(LINKEDIN_429_COOLDOWN_SECONDS)}; other jobs aren't "
            "affected. Or use the Send JD bookmarklet, which isn't rate-limited."
        )
    if reason == "http_error":
        return False, "HTTP error from LinkedIn. Try again, or paste manually."
    if reason == "exception":
        return False, "Network/timeout error. Try again, or paste manually."
    return False, f"Fetch failed ({reason})."


# ── HTML templates ────────────────────────────────────────────────────────────

STYLE = """
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
         background: #f5f5f3; color: #1a1a18; font-size: 14px; }
  .wrap { max-width: 760px; margin: 0 auto; padding: 32px 20px; }
  /* The /today page opts into a wider column so the status-update button row
     (7 buttons) fits on one line on a maximized browser without wrapping. */
  .wrap.wide { max-width: 1100px; }
  h1 { font-size: 20px; font-weight: 500; color: #1F3864; margin-bottom: 4px; }
  .sub { color: #888; font-size: 12px; margin-bottom: 28px; }
  .nav-bar { display: flex; align-items: center; gap: 16px;
             margin-bottom: 28px; flex-wrap: wrap; }
  .nav-bar .sub { flex: 1; min-width: 260px; }
  .nav-search { display: flex; align-items: center; gap: 6px;
                margin: 0; }
  .nav-search input[type=search] {
    width: 220px; padding: 5px 8px; font-size: 12px;
    border: 0.5px solid rgba(0,0,0,0.2); border-radius: 5px;
    background: #fff; font-family: inherit;
  }
  .nav-search .btn-mini { margin: 0; }
  .card { background: #fff; border: 0.5px solid rgba(0,0,0,0.12);
          border-radius: 10px; padding: 24px; margin-bottom: 20px; }
  label { display: block; font-size: 11px; font-weight: 500;
          color: #666; margin-bottom: 4px; margin-top: 14px; }
  label:first-child { margin-top: 0; }
  input, textarea, select {
    width: 100%; padding: 8px 10px; font-size: 13px;
    border: 0.5px solid rgba(0,0,0,0.2); border-radius: 6px;
    background: #fff; color: #1a1a18; font-family: inherit;
  }
  textarea { min-height: 160px; resize: vertical; }
  .row { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .btn { display: inline-block; padding: 9px 20px; font-size: 13px;
         font-weight: 500; border-radius: 6px; border: none;
         cursor: pointer; margin-top: 16px; }
  .btn-primary { background: #2E75B6; color: #fff; }
  .btn-primary:hover { background: #245f99; }
  .btn-secondary { background: #f0f0ee; color: #333; margin-left: 8px; }
  .notice { padding: 10px 14px; border-radius: 8px; font-size: 12px;
            margin-bottom: 16px; }
  .notice-warn { background: #fef3cd; color: #7a4f00;
                 border: 0.5px solid rgba(200,150,50,0.3); }
  .notice-info { background: #e6f1fb; color: #0c447c;
                 border: 0.5px solid rgba(46,117,182,0.3); }
  .notice-ok   { background: #e6f4ec; color: #1a5c2e;
                 border: 0.5px solid rgba(26,92,46,0.3); }
  .notice-inline { margin: 8px 0; }
  .bm-install { display: flex; align-items: center; gap: 10px; margin: 10px 0;
                font-size: 11px; color: #666; }
  .bm-link    { flex: none; font-size: 12px; padding: 4px 10px; border-radius: 4px;
                background: #e6f1fb; color: #0c447c; text-decoration: none;
                border: 0.5px dashed rgba(46,117,182,0.5); cursor: grab; }
  .pipeline { margin-top: 8px; }
  .job-row { display: flex; align-items: center; gap: 12px;
             padding: 8px 0; border-bottom: 0.5px solid rgba(0,0,0,0.08); }
  .job-row:last-child { border-bottom: none; }
  .score { font-variant-numeric: tabular-nums; font-weight: 500;
           min-width: 36px; color: #2E75B6; }
  .company { font-weight: 500; min-width: 140px; }
  .title-cell { color: #555; flex: 1; }
  .apply-link { font-size: 11px; color: #2E75B6; text-decoration: none; }
  .apply-link:hover { text-decoration: underline; }
  pre { background: #f8f8f6; border-radius: 6px; padding: 12px;
        font-size: 11px; overflow-x: auto; white-space: pre-wrap;
        color: #333; margin-top: 12px; max-height: 200px; overflow-y: auto; }
  h2 { font-size: 15px; font-weight: 500; margin-bottom: 12px; color: #1a1a18; }
  .section-label { font-size: 11px; font-weight: 500; text-transform: uppercase;
                   letter-spacing: 0.06em; color: #888; margin-bottom: 8px; }
  .checklist-summary { color: #444; font-size: 13px; margin-bottom: 18px;
                       display: flex; align-items: center; gap: 12px; }
  .progress-bar { display: inline-block; flex: 1; max-width: 200px;
                  height: 6px; background: #f0f0ee; border-radius: 3px;
                  overflow: hidden; }
  .progress-fill { display: block; height: 100%; background: #2E75B6; }
  .apps-goal { display: flex; align-items: center; gap: 12px; margin: 4px 0 14px;
               font-size: 13px; color: #444; }
  .apps-goal .progress-fill { background: #2E75B6; }
  .apps-goal.apps-goal-met .progress-fill { background: #1a5c2e; }
  .apps-goal-check { color: #1a5c2e; font-weight: 600; margin-left: 6px; }
  .checklist-section { background: #fff; border: 0.5px solid rgba(0,0,0,0.12);
                       border-radius: 10px; padding: 14px 20px;
                       margin-bottom: 10px; }
  .checklist-section[open] { padding-bottom: 20px; }
  .checklist-section summary { cursor: pointer; list-style: none;
                               display: flex; align-items: center; gap: 12px;
                               padding: 2px 0; font-size: 14px; font-weight: 500; }
  .checklist-section summary::-webkit-details-marker { display: none; }
  .section-badge { display: inline-flex; align-items: center;
                   justify-content: center; width: 22px; height: 22px;
                   border-radius: 50%; font-size: 12px; font-weight: 500;
                   flex-shrink: 0; }
  .badge-done   { background: #1a5c2e; color: #fff; }
  .badge-undone { background: #f0f0ee; color: #999;
                  border: 0.5px solid rgba(0,0,0,0.15); }
  .section-title { color: #1a1a18; flex: 1; }
  .section-hint { color: #666; font-size: 12px; margin-top: 0;
                  margin-bottom: 4px; }
  .section-placeholder { color: #aaa; font-size: 11px; font-style: italic;
                         margin: 8px 0 14px 0; }
  .checklist-section .section-body { margin-top: 14px; padding-top: 12px;
                                     border-top: 0.5px solid rgba(0,0,0,0.08); }
  .app-list { margin-top: 4px; }
  .app-row { padding: 12px 0;
             border-bottom: 0.5px solid rgba(0,0,0,0.08); }
  .app-row:last-child { border-bottom: none; }
  .app-meta { display: flex; align-items: center; gap: 12px;
              font-size: 13px; flex-wrap: wrap; }
  .app-company { font-weight: 500; min-width: 120px; }
  .app-title   { color: #555; flex: 1; min-width: 200px; }
  .app-applied { color: #888; font-size: 11px; white-space: nowrap; }
  .app-status  { font-size: 10px; padding: 2px 8px; border-radius: 4px;
                 text-transform: uppercase; letter-spacing: 0.04em;
                 font-weight: 500; white-space: nowrap; }
  .app-status-applied          { background: #e6f1fb; color: #0c447c; }
  .app-status-recruiter_screen { background: #fef3cd; color: #7a4f00; }
  .app-status-interview        { background: #d4edda; color: #155724; }
  .app-status-ghosted          { background: #f0f0ee; color: #888; }
  .app-status-offer            { background: #d1f2d9; color: #0b6b2f; }
  .app-status-rejected         { background: #fdecec; color: #a12622; }
  .app-status-complete         { background: #d4edda; color: #155724; }
  .app-buttons { display: flex; flex-wrap: wrap; gap: 6px;
                 margin: 8px 0 0 0; padding: 0; }
  .btn-status  { font-size: 11px; padding: 4px 10px; background: #f0f0ee;
                 color: #333; border: 0.5px solid rgba(0,0,0,0.12);
                 border-radius: 4px; cursor: pointer; font-family: inherit; }
  .btn-status:hover { background: #e8e8e6; }
  /* Undo is destructive-ish (deletes the application row), so it reads apart
     from the status transitions next to it rather than blending in. */
  .btn-status-undo { margin-left: auto; background: #fdf6f6; color: #8a3a3a;
                     border-color: rgba(138,58,58,0.22); }
  .btn-status-undo:hover { background: #f7e9e9; }
  /* A pending human question is the one inbox row that needs action from the
     operator rather than a click-to-log, so it reads warmer than the rest. */
  .inbox-needs-reply { background: #fff4e0 !important; color: #8a5300 !important;
                       border: 0.5px solid rgba(138,83,0,0.25); }
  .crawl-status   { display: flex; align-items: center; gap: 10px;
                    flex-wrap: wrap; margin-bottom: 8px; }
  .crawl-badge    { font-size: 11px; padding: 3px 9px; border-radius: 4px;
                    text-transform: uppercase; letter-spacing: 0.04em;
                    font-weight: 500; }
  .crawl-badge-running { background: #fef3cd; color: #7a4f00; }
  .crawl-badge-done    { background: #d4edda; color: #155724; }
  .crawl-badge-error   { background: #f8d7da; color: #721c24; }
  .crawl-elapsed  { color: #888; font-size: 11px; font-variant-numeric: tabular-nums; }
  .crawl-tail     { font-size: 11px; max-height: 160px; }
  .staged-list    { margin-top: 10px; }
  .staged-row     { background: #fafaf8; border: 0.5px solid rgba(0,0,0,0.1);
                    border-radius: 8px; padding: 14px 16px; margin-bottom: 10px; }
  .staged-grid    { display: grid; grid-template-columns: 1fr 1fr;
                    gap: 8px 12px; margin-bottom: 6px; }
  .staged-form label { font-size: 10.5px; }
  .staged-form input, .staged-form textarea { font-size: 12px; padding: 6px 8px; }
  .staged-form textarea { min-height: 90px; }
  .staged-actions { display: flex; align-items: center; gap: 8px;
                    margin-top: 10px; flex-wrap: wrap; }
  .staged-alert-date { color: #666; font-size: 11px; margin-left: 8px; }
  .staged-source  { color: #888; font-size: 11px; margin-left: auto;
                    overflow: hidden; text-overflow: ellipsis;
                    white-space: nowrap; max-width: 50%; }
  .jd-status      { font-size: 10px; padding: 1px 6px; border-radius: 3px;
                    text-transform: none; letter-spacing: 0;
                    font-weight: 400; margin-left: 6px; }
  .jd-ok          { background: #d4edda; color: #155724; }
  .jd-empty       { background: #fef3cd; color: #7a4f00; }
  .linkedin-actions { display: flex; gap: 8px; align-items: center;
                      margin-bottom: 4px; flex-wrap: wrap; }
  .staged-summary { display: flex; align-items: center; gap: 8px;
                    flex-wrap: wrap; margin: 14px 0 8px;
                    color: #555; font-size: 12px; }
  .staged-count   { color: #555; }
  .staged-summary a { color: #2E75B6; text-decoration: none; }
  .staged-summary a:hover { text-decoration: underline; }
  .staged-row-head { display: flex; gap: 8px; align-items: center;
                     margin-bottom: 6px; min-height: 16px; }
  .pf-badge       { font-size: 10.5px; padding: 2px 7px; border-radius: 3px;
                    font-weight: 500; }
  .pf-pass        { background: #d4edda; color: #155724; }
  .pf-fail        { background: #f8d7da; color: #721c24; }
  .btn-mini       { font-size: 11px; padding: 5px 12px; background: #f0f0ee;
                    color: #333; border: 0.5px solid rgba(0,0,0,0.15);
                    border-radius: 4px; cursor: pointer; font-family: inherit; }
  .btn-mini:hover { background: #e8e8e6; }
  .btn-mini[disabled] { opacity: 0.5; cursor: wait; }
  .btn-mini.fetch-cooldown[disabled] { cursor: not-allowed;
                    font-variant-numeric: tabular-nums; }
  .cl-list        { margin-top: 10px; }
  .cl-row         { background: #fafaf8; border: 0.5px solid rgba(0,0,0,0.1);
                    border-radius: 8px; padding: 12px 14px; margin-bottom: 10px; }
  .cl-meta        { display: flex; align-items: center; gap: 10px;
                    font-size: 13px; flex-wrap: wrap; }
  .cl-meta .score { color: #2E75B6; font-weight: 500; min-width: 30px;
                    font-variant-numeric: tabular-nums; }
  .cl-meta .score-suffix { color: #888; font-weight: 400; font-size: 10px;
                           margin-left: 1px; }
  .cl-meta .score-secondary { color: #888; font-size: 10.5px; font-weight: 400;
                              font-variant-numeric: tabular-nums; cursor: help; }
  .pf-stub        { background: #fef3cd; color: #7a4f00; cursor: help; }
  .cl-meta .company { font-weight: 500; min-width: 130px; }
  .cl-meta .title-cell { color: #555; flex: 1; min-width: 220px; }
  .cl-location    { color: #888; font-size: 11px; }
  .cl-file-line   { font-size: 11px; color: #1a5c2e; margin-top: 6px;
                    font-family: ui-monospace, Consolas, monospace; }
  .cl-file-name   { background: #e6f4ec; padding: 2px 6px; border-radius: 3px; }
  .cl-breakdown   { font-size: 11px; color: #666; margin-top: 6px;
                    font-variant-numeric: tabular-nums; }
  .cl-breakdown strong { color: #1a1a18; font-weight: 500; }
  .cl-notes       { margin-top: 4px; }
  .cl-notes summary { font-size: 11px; color: #2E75B6; cursor: pointer;
                      list-style: none; padding: 2px 0; user-select: none; }
  .cl-notes summary::-webkit-details-marker { display: none; }
  .cl-notes summary::before { content: '▸ '; color: #888; }
  .cl-notes[open] summary::before { content: '▾ '; }
  .cl-notes-body  { font-size: 12px; color: #444; line-height: 1.45;
                    padding: 6px 10px; margin-top: 4px;
                    background: #f8f8f6; border-radius: 6px;
                    border-left: 2px solid #2E75B6; }
  .cl-actions     { display: flex; align-items: center; gap: 6px;
                    margin-top: 10px; flex-wrap: wrap; }
  .cl-actions .apply-link { font-size: 11px; }
  .snippet-entry  { background: #fafaf8; border: 0.5px solid rgba(0,0,0,0.1);
                    border-radius: 8px; padding: 0; margin-bottom: 10px; }
  .snippet-entry summary { padding: 12px 16px; cursor: pointer;
                           display: flex; align-items: center; gap: 8px;
                           list-style: none; font-size: 13px; flex-wrap: wrap; }
  .snippet-entry summary::-webkit-details-marker { display: none; }
  .snippet-entry summary::before { content: '▸'; color: #888; margin-right: 2px; }
  .snippet-entry[open] summary::before { content: '▾'; }
  .snippet-entry summary strong { font-weight: 500; color: #1a1a18; }
  .snippet-entry summary .snippet-meta { color: #888; font-size: 11px; }
  .snippet-fields { padding: 4px 16px 14px;
                    border-top: 0.5px solid rgba(0,0,0,0.06); }
  .snippet-field  { display: flex; align-items: flex-start; gap: 8px;
                    margin-top: 10px; }
  .snippet-field-col { flex: 1; min-width: 0; }
  .snippet-field label { margin-top: 0; margin-bottom: 4px; }
  .snippet-field input, .snippet-field textarea {
    font-size: 12px; padding: 6px 8px;
    font-family: ui-monospace, Consolas, monospace;
    background: #fff;
  }
  .snippet-field textarea { min-height: 140px; }
  .snippet-copy   { font-size: 11px; padding: 6px 12px; background: #f0f0ee;
                    color: #333; border: 0.5px solid rgba(0,0,0,0.15);
                    border-radius: 4px; cursor: pointer; font-family: inherit;
                    margin-top: 18px; white-space: nowrap; flex-shrink: 0; }
  .snippet-copy:hover { background: #e8e8e6; }
  .snippet-copy.copied { background: #1a5c2e; color: #fff;
                         border-color: #1a5c2e; }
  /* Comp estimate panel (inline within cover-letter row) */
  .comp-panel        { background: #f8fbfc; border: 0.5px solid rgba(46,117,182,0.25);
                       border-radius: 8px; padding: 12px 14px; margin-top: 10px; }
  .comp-summary-bar  { display: flex; align-items: center; gap: 8px;
                       margin-bottom: 10px; flex-wrap: wrap; }
  .comp-summary-label{ font-size: 10px; text-transform: uppercase; letter-spacing: 0.06em;
                       color: #555; font-weight: 500; }
  .comp-summary-value{ flex: 1; font-size: 12.5px; color: #1a1a18;
                       font-variant-numeric: tabular-nums;
                       background: #fff; padding: 4px 8px; border-radius: 4px;
                       border: 0.5px solid rgba(0,0,0,0.08); min-width: 240px; }
  .comp-table        { width: 100%; border-collapse: collapse; font-size: 12px;
                       font-variant-numeric: tabular-nums; }
  .comp-table td     { padding: 6px 8px; border-bottom: 0.5px solid rgba(0,0,0,0.06);
                       vertical-align: middle; }
  .comp-table tr:last-child td { border-bottom: none; }
  .comp-label        { color: #555; font-weight: 500; min-width: 120px; }
  .comp-range        { color: #666; }
  .comp-target       { color: #1a5c2e; font-weight: 500; white-space: nowrap; }
  .comp-badge        { display: inline-block; font-size: 9.5px; padding: 1px 6px;
                       border-radius: 3px; text-transform: uppercase;
                       letter-spacing: 0.04em; font-weight: 500;
                       margin-right: 4px; vertical-align: middle; }
  .comp-badge-expected   { background: #d4edda; color: #155724; }
  .comp-badge-possible   { background: #fef3cd; color: #7a4f00; }
  .comp-badge-statedinjd { background: #cfe2ff; color: #084298; }
  .comp-badge-unusual    { background: #f0f0ee; color: #888; }
  .comp-reason       { color: #888; font-size: 10.5px; font-style: italic; }
  .comp-unusual      { margin-top: 8px; }
  .comp-unusual summary { font-size: 11px; color: #2E75B6; cursor: pointer;
                          list-style: none; padding: 2px 0; user-select: none; }
  .comp-unusual summary::-webkit-details-marker { display: none; }
  .comp-unusual summary::before { content: '▸ '; color: #888; }
  .comp-unusual[open] summary::before { content: '▾ '; }
  .comp-unusual-body { padding: 8px 10px; margin-top: 4px;
                       background: #fafaf8; border-radius: 6px; }
  .comp-unusual-item { padding: 3px 0; font-size: 11px; color: #555; }
  .comp-unusual-item strong { color: #1a1a18; font-weight: 500; }
  .comp-footer       { display: flex; align-items: flex-start; gap: 10px;
                       margin-top: 10px; padding-top: 8px;
                       border-top: 0.5px solid rgba(0,0,0,0.06);
                       font-size: 11px; flex-wrap: wrap; }
  .comp-conf         { font-weight: 500; padding: 2px 6px; border-radius: 3px;
                       text-transform: uppercase; letter-spacing: 0.04em;
                       font-size: 9.5px; white-space: nowrap; }
  .comp-conf-high    { background: #d4edda; color: #155724; }
  .comp-conf-med     { background: #fef3cd; color: #7a4f00; }
  .comp-conf-low     { background: #f8d7da; color: #721c24; }
  .comp-reasoning    { color: #666; flex: 1; min-width: 200px; line-height: 1.45; }
  .comp-stale        { color: #888; font-size: 10px; margin-left: auto;
                       white-space: nowrap; }
  /* Metrics page (/metrics) */
  .metrics-summary   { display: flex; gap: 20px; flex-wrap: wrap;
                       margin-bottom: 4px; }
  .metrics-stat      { flex: 1; min-width: 120px; }
  .metrics-stat .stat-label { font-size: 10px; text-transform: uppercase;
                              letter-spacing: 0.06em; color: #888;
                              font-weight: 500; }
  .metrics-stat .stat-value { font-size: 22px; color: #1F3864;
                              font-weight: 500; font-variant-numeric: tabular-nums;
                              margin-top: 2px; }
  .metrics-stat .stat-sub   { font-size: 11px; color: #666; margin-top: 2px; }
  .metrics-table     { width: 100%; border-collapse: collapse; font-size: 12.5px;
                       font-variant-numeric: tabular-nums; }
  .metrics-table th  { text-align: left; padding: 8px 10px;
                       border-bottom: 0.5px solid rgba(0,0,0,0.15);
                       font-weight: 500; color: #555; }
  .metrics-table th.num { text-align: right; }
  .metrics-table td  { padding: 6px 10px;
                       border-bottom: 0.5px solid rgba(0,0,0,0.06); }
  .metrics-table td.num { text-align: right; color: #1a1a18; }
  .metrics-table td.label { color: #555; font-weight: 500; }
  .metrics-table tr:last-child td { border-bottom: none; }
  .metrics-na        { color: #aaa; font-style: italic; }
  .hist              { margin-top: 4px; }
  .hist-row          { display: flex; align-items: center; gap: 10px;
                       padding: 3px 0; font-size: 11.5px;
                       font-variant-numeric: tabular-nums; }
  .hist-band         { width: 60px; color: #555; flex-shrink: 0; }
  .hist-bar          { flex: 1; height: 14px; display: flex;
                       background: #f0f0ee; border-radius: 3px; overflow: hidden;
                       min-width: 80px; }
  .hist-seg          { height: 100%; }
  .hist-seg-flight   { background: #2E75B6; }
  .hist-seg-dead     { background: #c75050; }
  .hist-seg-positive { background: #1a5c2e; }
  .hist-seg-other    { background: #aaa; }
  .hist-count        { color: #555; font-size: 11px; width: 60px;
                       text-align: right; flex-shrink: 0; }
  .hist-legend       { display: flex; gap: 14px; margin-top: 10px;
                       font-size: 11px; color: #666; }
  .hist-legend span::before { content: '■ '; }
  .hist-legend .leg-flight::before  { color: #2E75B6; }
  .hist-legend .leg-dead::before    { color: #c75050; }
  .hist-legend .leg-positive::before { color: #1a5c2e; }

  /* ── Answer Questions page ──────────────────────────────────────────── */
  .aq-add-form     { margin-bottom: 14px; }
  .aq-new-text     { width: 100%; padding: 8px; font-size: 13px;
                     border: 0.5px solid rgba(0,0,0,0.2); border-radius: 5px;
                     font-family: inherit; resize: vertical; }
  .aq-new-cap      { padding: 5px 8px; font-size: 12px;
                     border: 0.5px solid rgba(0,0,0,0.2); border-radius: 5px; }
  .aq-list         { display: flex; flex-direction: column; gap: 14px;
                     margin-top: 12px; }
  .aq-card         { border: 0.5px solid rgba(0,0,0,0.12); border-radius: 8px;
                     padding: 14px; background: #fafaf9; }
  .aq-card.aq-busy { opacity: 0.7; pointer-events: none; }
  .aq-card-head    { display: flex; gap: 8px; align-items: center;
                     margin-bottom: 8px; flex-wrap: wrap; }
  .aq-class        { text-transform: capitalize; }
  .aq-cap          { font-size: 11px; color: #666; }
  .aq-question-text{ font-size: 13.5px; font-weight: 500; color: #1F3864;
                     margin-bottom: 12px; line-height: 1.4; }
  .aq-section      { margin-top: 10px; }
  .aq-chips        { display: flex; gap: 6px; flex-wrap: wrap;
                     align-items: center; margin-top: 6px; }
  .aq-chip         { display: inline-flex; align-items: center; gap: 4px;
                     padding: 3px 6px 3px 8px; border-radius: 12px;
                     background: #e6f1fb; color: #0c447c; font-size: 11px; }
  .aq-chip-remove  { border: none; background: transparent; cursor: pointer;
                     color: #0c447c; font-size: 13px; padding: 0 2px;
                     line-height: 1; }
  .aq-chip-remove:hover { color: #c75050; }
  .aq-chip-add     { font-size: 11px; padding: 3px 6px;
                     border: 0.5px solid rgba(0,0,0,0.2); border-radius: 4px;
                     background: #fff; }
  .aq-override-text{ width: 100%; min-height: 48px; padding: 6px 8px;
                     font-size: 12px; font-family: inherit;
                     border: 0.5px solid rgba(0,0,0,0.15); border-radius: 5px;
                     resize: vertical; background: #fff; margin-top: 4px; }
  .aq-controls     { display: flex; gap: 8px; align-items: center;
                     flex-wrap: wrap; margin-bottom: 8px; }
  .aq-version-picker { font-size: 11px; padding: 4px 6px;
                       border: 0.5px solid rgba(0,0,0,0.2); border-radius: 4px;
                       background: #fff; }
  .aq-version-meta { font-size: 11px; color: #666; }
  .aq-answer-text  { width: 100%; min-height: 120px; padding: 10px;
                     font-size: 13px; font-family: ui-monospace, Consolas, monospace;
                     border: 0.5px solid rgba(0,0,0,0.2); border-radius: 5px;
                     resize: vertical; background: #fff; line-height: 1.45; }
  .aq-empty-answer { padding: 14px; background: #fff;
                     border: 0.5px dashed rgba(0,0,0,0.2); border-radius: 5px;
                     color: #888; font-size: 12px; }
  .aq-finalized    { margin-top: 12px; padding: 10px; border-radius: 6px;
                     background: #d4edda; border: 0.5px solid #b7d8c0; }
  .aq-finalized-label { font-size: 11px; font-weight: 500; color: #155724;
                        margin-bottom: 4px; text-transform: uppercase; }
  .aq-finalized-text { width: 100%; min-height: 100px; padding: 8px;
                       font-size: 13px; font-family: ui-monospace, Consolas, monospace;
                       background: #fff; border: 0.5px solid rgba(0,0,0,0.15);
                       border-radius: 4px; line-height: 1.45; }
  .aq-notes-grid   { display: grid; grid-template-columns: 1fr; gap: 10px;
                     margin-top: 12px; }
  .aq-note-row     { display: flex; flex-direction: column; gap: 4px; }
  .aq-note-label   { font-size: 11.5px; color: #1F3864; font-weight: 500; }
  .aq-note-text    { width: 100%; min-height: 40px; padding: 6px 8px;
                     font-size: 12px; font-family: inherit;
                     border: 0.5px solid rgba(0,0,0,0.15); border-radius: 4px;
                     resize: vertical; background: #fff; }
</style>
"""

def page(title: str, body: str, nav_query: str = "", wide: bool = False) -> str:
    from html import escape as esc
    q_val = esc(nav_query)
    search_form = (
        '<form method="GET" action="/search" class="nav-search">'
        f'<input name="q" type="search" value="{q_val}" placeholder="search company or role…" autocomplete="off">'
        '<button class="btn-mini" type="submit">Search</button>'
        '</form>'
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — next-role</title>{STYLE}</head>
<body><div class="wrap{' wide' if wide else ''}">
<h1>next-role</h1>
<div class="nav-bar">
  <p class="sub" style="margin-bottom:0">Job search pipeline · <a href="/today">Today</a> · <a href="/">Ingest</a> · <a href="/pipeline">Pipeline</a> · <a href="/resume">Snippets</a> · <a href="/metrics">Metrics</a></p>
  {search_form}
</div>
{body}
</div>
<script>
// A row-anchored flash renders above that row's buttons. If it landed off
// screen (the action reloaded the page at the top, or the row is far down),
// bring it into view. Runs after load so scroll-restore scripts go first.
window.addEventListener('load', function () {{
  setTimeout(function () {{
    var n = document.querySelector('.notice-inline');
    if (!n) return;
    var r = n.getBoundingClientRect();
    if (r.top < 0 || r.bottom > window.innerHeight) {{
      n.scrollIntoView({{block: 'center'}});
    }}
  }}, 0);
}});
</script>
</body></html>"""


def ingest_form(
    url: str = "", company: str = "", title: str = "",
    location: str = "", posted: str = "", jd_text: str = "",
    notice: str = "", show_paste: bool = False
) -> str:
    today = date.today().isoformat()
    notice_html = f'<div class="notice notice-warn">{notice}</div>' if notice else ""
    paste_section = ""
    if show_paste:
        paste_section = f"""
        <label>Job description text
          <span style="color:#888;font-weight:400">
            — paste from the job posting page
          </span>
        </label>
        <textarea name="jd_text" placeholder="Paste the full job description here...">{jd_text}</textarea>
        """
    return page("Ingest job", f"""
<div class="card">
  <h2>Add job to pipeline</h2>
  {notice_html}
  <form method="POST" action="/ingest">
    <label>Job posting URL</label>
    <input name="url" type="url" value="{url}"
           placeholder="https://boards.greenhouse.io/company/jobs/123456" required>
    <div class="row">
      <div>
        <label>Company name</label>
        <input name="company" value="{company}" placeholder="Stripe" required>
      </div>
      <div>
        <label>Date posted (optional)</label>
        <input name="posted" type="date" value="{posted or today}">
      </div>
    </div>
    <label>Job title</label>
    <input name="title" value="{title}"
           placeholder="Staff Software Engineer" required>
    <label>Location</label>
    <input name="location" value="{location}"
           placeholder="Remote - United States" required>
    {paste_section}
    <button class="btn btn-primary" type="submit">
      {'Ingest job' if not show_paste else 'Ingest with pasted JD'}
    </button>
    <a href="/" class="btn btn-secondary">Clear</a>
  </form>
</div>
{pipeline_card()}
""")


def pipeline_card() -> str:
    jobs     = load_pipeline()
    co_by_id = load_companies_by_id()
    active   = [j for j in jobs if j.get("pipeline_status") != "archived"]
    if not active:
        return '<div class="card"><h2>Pipeline</h2><p style="color:#888">No jobs yet.</p></div>'

    rows = ""
    for job in sorted(active, key=lambda j: job_score(j, co_by_id), reverse=True)[:10]:
        score      = job_score(job, co_by_id)
        apply_url  = job.get("apply_url", "")
        apply_link = f'<a class="apply-link" href="{apply_url}" target="_blank">Apply ↗</a>' if apply_url else ""
        rows += f"""
        <div class="job-row">
          <span class="score">{score}</span>
          <span class="company">{job['company_name'][:18]}</span>
          <span class="title-cell">{job['title'][:40]}</span>
          {apply_link}
        </div>"""

    return f"""
<div class="card">
  <h2>Pipeline <span style="color:#888;font-weight:400;font-size:12px">
    ({len(active)} active) — <a href="/pipeline">view all</a>
  </span></h2>
  <div class="pipeline">{rows}</div>
</div>"""


def pipeline_page() -> str:
    from html import escape as esc

    jobs     = load_pipeline()
    co_by_id = load_companies_by_id()
    apps     = load_applications()
    active   = [j for j in jobs if j.get("pipeline_status") != "archived"]

    # ── Upcoming interviews (from application_tracker.json) ──────────────────
    interview_apps = [
        a for a in apps
        if a.get("status") in ("recruiter_screen", "interview", "offer")
    ]
    interview_card = ""
    if interview_apps:
        interview_rows = ""
        for app in interview_apps:
            job_id  = esc(app.get("job_id", ""))
            status  = app.get("status", "")
            cls     = _STATUS_LABEL_CLASS.get(status, "pf-badge")
            company = esc((app.get("company_name") or "?")[:30])
            title   = esc((app.get("title") or "?")[:50])
            applied = esc(app.get("date_applied", "") or "—")
            interview_rows += f"""
            <a href="/job/{job_id}" style="text-decoration:none;color:inherit">
              <div class="job-row" style="cursor:pointer">
                <span class="company">{company}</span>
                <span class="title-cell">{title}</span>
                <span class="app-status {cls}">{esc(status.replace('_',' '))}</span>
                <span style="color:#888;font-size:11px">applied {applied}</span>
              </div>
            </a>"""
        interview_card = f"""
<div class="card" style="background:#f8fbfc;border-color:rgba(46,117,182,0.35)">
  <h2>Upcoming interviews ({len(interview_apps)})
    <span style="color:#888;font-weight:400;font-size:12px">— click a row for the prep page (JD, comp, cover letter)</span>
  </h2>
  <div class="pipeline">{interview_rows}</div>
</div>
"""

    # ── All active jobs ──────────────────────────────────────────────────────
    rows = ""
    for job in sorted(active, key=lambda j: job_score(j, co_by_id), reverse=True):
        score      = job_score(job, co_by_id)
        job_id     = job.get("job_id", "")
        apply_url  = job.get("apply_url", "")
        apply_link = f'<a class="apply-link" href="{apply_url}" target="_blank">Apply ↗</a>' if apply_url else ""
        details_link = f'<a class="apply-link" href="/job/{job_id}">Details →</a>'
        cl = "✓" if job.get("cover_letter_generated") else ""
        # Mark Applied for anything not yet applied — the apply queue on /today
        # only shows the top of the ranking, so this is how a lower-ranked role
        # gets logged. Same form + duplicate guard as the queue rows.
        dupe_badge, applied_form = ("", "")
        if job.get("pipeline_status") in ("active", "cover_letter_ready"):
            dupe_badge, applied_form = mark_applied_form(job, apps, return_to="/pipeline")
        rows += f"""
        <div class="job-row">
          <span class="score">{score}</span>
          <span class="company">{job['company_name'][:20]}</span>
          <span class="title-cell">{job['title'][:45]}</span>
          <span style="color:#888;font-size:11px">{job.get('pipeline_status','')}</span>
          <span style="color:#1a5c2e;font-size:11px">{cl}</span>
          {dupe_badge}
          {apply_link}
          {details_link}
          {applied_form}
        </div>"""

    flash      = pop_cl_flash()
    flash_html = ""
    if flash:
        cls = {"ok": "notice notice-ok", "warn": "notice notice-warn"}.get(
            flash["kind"], "notice notice-info")
        flash_html = f'<div class="{cls}">{esc(flash["text"])}</div>'

    return page("Pipeline", f"""
{flash_html}
{interview_card}
<div class="card">
  <h2>All active jobs ({len(active)})</h2>
  <div class="pipeline">{rows or '<p style="color:#888">No jobs yet.</p>'}</div>
</div>
<p><a href="/">← Add job</a></p>
""")


# ── /search — find a role by company or title ────────────────────────────────

def search_page(query: str) -> str:
    """Find a role by company name or job title across non-archived pipeline
    entries (active + applied + in-flight + post-response). Built for
    recruiter-call prep: type the company, click the role, land on /job/<id>
    with the JD, company research, comp estimate, and application timeline.

    Match: case-insensitive substring against company_name and title.
    Sort:  jobs with an application first (date_applied desc), then the rest
           by composite score desc.
    Empty query: browse all (still sorted the same way), capped so the page
    stays light."""
    from html import escape as esc

    q       = (query or "").strip()
    q_lower = q.lower()
    jobs    = load_pipeline()
    apps    = load_applications()
    co_by_id = load_companies_by_id()

    apps_by_job = {a.get("job_id"): a for a in apps if a.get("job_id")}

    candidates = [j for j in jobs if j.get("pipeline_status") != "archived"]

    if q_lower:
        def matches(j: dict) -> bool:
            return (
                q_lower in (j.get("company_name") or "").lower()
                or q_lower in (j.get("title") or "").lower()
            )
        candidates = [j for j in candidates if matches(j)]

    with_app    = [j for j in candidates if apps_by_job.get(j.get("job_id"))]
    without_app = [j for j in candidates if not apps_by_job.get(j.get("job_id"))]
    with_app.sort(
        key=lambda j: apps_by_job[j["job_id"]].get("date_applied", ""),
        reverse=True,
    )
    without_app.sort(key=lambda j: job_score(j, co_by_id), reverse=True)

    BROWSE_CAP = 40
    truncated  = False
    if not q_lower:
        combined = with_app + without_app
        if len(combined) > BROWSE_CAP:
            combined  = combined[:BROWSE_CAP]
            truncated = True
    else:
        combined = with_app + without_app

    n = len(combined)
    if q_lower:
        header_text = (
            f'<strong>{n}</strong> result{"s" if n != 1 else ""} '
            f'for <span style="font-family:ui-monospace,Consolas,monospace">{esc(q)}</span>'
        )
    else:
        header_text = (
            f'Showing <strong>{n}</strong> non-archived role{"s" if n != 1 else ""}'
            + (' — top 40, type a query to narrow.' if truncated else '')
        )

    if not combined:
        if q_lower:
            empty = (
                '<p style="color:#888;font-size:13px">'
                'No matches. Try a shorter or different query — match is '
                'case-insensitive substring against company name and job title.'
                '</p>'
            )
        else:
            empty = (
                '<p style="color:#888;font-size:13px">'
                'No active or in-flight jobs in the pipeline yet.'
                '</p>'
            )
        body = f"""
<div class="card">
  <h2>Search</h2>
  <form method="GET" action="/search" style="margin-bottom:12px">
    <input name="q" type="search" value="{esc(q)}" placeholder="company name or job title…"
           autocomplete="off" style="font-size:13px">
    <button class="btn btn-primary" type="submit" style="margin-top:10px">Search</button>
  </form>
  {empty}
</div>"""
        return page("Search", body, nav_query=q)

    rows = []
    for job in combined:
        job_id     = esc(job.get("job_id", ""))
        score      = job_score(job, co_by_id)
        company    = esc((job.get("company_name") or "?")[:30])
        title      = esc((job.get("title") or "?")[:55])
        location   = esc((job.get("location") or "")[:30])
        apply_url  = esc(job.get("apply_url", ""))
        apply_link = (
            f'<a class="apply-link" href="{apply_url}" target="_blank" rel="noopener">Apply ↗</a>'
            if apply_url else ""
        )

        app = apps_by_job.get(job.get("job_id"))
        if app:
            status     = app.get("status", "applied")
            applied    = app.get("date_applied", "")
            sub_label  = f'applied {applied}' if applied else 'applied'
        else:
            status    = job.get("pipeline_status", "active")
            sub_label = status.replace("_", " ")
        status_cls = _STATUS_LABEL_CLASS.get(status, "pf-badge")

        rows.append(f"""
        <a href="/job/{job_id}" style="text-decoration:none;color:inherit">
          <div class="job-row" style="cursor:pointer">
            <span class="score">{score}</span>
            <span class="company">{company}</span>
            <span class="title-cell">{title}</span>
            <span style="color:#888;font-size:11px">{location}</span>
            <span class="app-status {status_cls}">{esc(sub_label)}</span>
            {apply_link}
          </div>
        </a>""")

    body = f"""
<div class="card">
  <h2>Search</h2>
  <form method="GET" action="/search" style="margin-bottom:14px">
    <input name="q" type="search" value="{esc(q)}" placeholder="company name or job title…"
           autocomplete="off" autofocus style="font-size:13px">
    <button class="btn btn-primary" type="submit" style="margin-top:10px">Search</button>
  </form>
  <p style="color:#666;font-size:12px;margin-bottom:10px">{header_text}</p>
  <div class="pipeline">{"".join(rows)}</div>
</div>"""

    return page("Search", body, nav_query=q)


# ── /metrics — read-only analytics ────────────────────────────────────────────

def _fmt_num(v, suffix: str = "") -> str:
    """Render a number, or '—' (in a muted span) if None."""
    if v is None:
        return '<span class="metrics-na">—</span>'
    if isinstance(v, float):
        return f"{v:g}{suffix}"
    return f"{v}{suffix}"


def _hist_row(band: str, by_cohort: dict, max_count: int) -> str:
    """One row of the score-distribution histogram. Stacked bar across cohorts."""
    in_flight = by_cohort.get("in_flight", 0)
    dead      = by_cohort.get("dead", 0)
    positive  = by_cohort.get("positive", 0)
    total     = in_flight + dead + positive

    # Each cohort gets a slice proportional to its count within the row's
    # total, scaled overall by row-total / max-row-total. So a band with
    # the most apps fills the bar; smaller bands fill proportionally.
    width_pct = (total / max_count * 100) if max_count else 0
    segs = ""
    if total > 0:
        f_pct = in_flight / total * width_pct
        d_pct = dead      / total * width_pct
        p_pct = positive  / total * width_pct
        if f_pct > 0:
            segs += f'<span class="hist-seg hist-seg-flight" style="width:{f_pct:.2f}%"></span>'
        if d_pct > 0:
            segs += f'<span class="hist-seg hist-seg-dead"   style="width:{d_pct:.2f}%"></span>'
        if p_pct > 0:
            segs += f'<span class="hist-seg hist-seg-positive" style="width:{p_pct:.2f}%"></span>'

    parts = []
    if in_flight: parts.append(f"{in_flight} in-flight")
    if dead:      parts.append(f"{dead} dead")
    if positive:  parts.append(f"{positive} offer")
    label = ", ".join(parts) if parts else ""

    return (
        f'<div class="hist-row">'
        f'  <span class="hist-band">{band}</span>'
        f'  <span class="hist-bar">{segs}</span>'
        f'  <span class="hist-count">{label}</span>'
        f'</div>'
    )


def metrics_page() -> str:
    """Render the /metrics page from metrics.build_metrics()."""
    from metrics import build_metrics  # local import keeps cold-start light

    m = build_metrics()
    total          = m["total_apps"]
    cohort_sizes   = m["cohort_sizes"]
    status_counts  = m["status_counts"]
    rejection_reasons = m["rejection_reasons"]
    avg_composite  = m["avg_composite"]
    avg_components = m["avg_components"]
    component_max  = m["component_max"]
    composite_max  = m["composite_max"]
    score_dist     = m["score_distribution"]
    funnel_speed   = m["funnel_speed"]
    band_size      = m["score_band_size"]
    components_order = m["components_ordered"]

    # ── Overview card ─────────────────────────────────────────────────────────
    overview = f"""
    <div class="card">
      <h2>Overview</h2>
      <div class="metrics-summary">
        <div class="metrics-stat">
          <div class="stat-label">Total applications</div>
          <div class="stat-value">{total}</div>
        </div>
        <div class="metrics-stat">
          <div class="stat-label">In-flight</div>
          <div class="stat-value">{cohort_sizes['in_flight']}</div>
          <div class="stat-sub">applied · recruiter · interview</div>
        </div>
        <div class="metrics-stat">
          <div class="stat-label">Dead</div>
          <div class="stat-value">{cohort_sizes['dead']}</div>
          <div class="stat-sub">rejected · ghosted</div>
        </div>
        <div class="metrics-stat">
          <div class="stat-label">Offers</div>
          <div class="stat-value">{cohort_sizes['positive']}</div>
          <div class="stat-sub">offer</div>
        </div>
      </div>
    </div>"""

    # ── Status breakdown ──────────────────────────────────────────────────────
    if status_counts:
        status_rows = "".join(
            f'<tr><td class="label">{s}</td>'
            f'<td class="num">{n}</td>'
            f'<td class="num">{(n / total * 100):.1f}%</td></tr>'
            for s, n in sorted(status_counts.items(), key=lambda x: -x[1])
        )
        status_card = f"""
        <div class="card">
          <h2>Status breakdown</h2>
          <table class="metrics-table">
            <thead><tr><th>Status</th><th class="num">Count</th><th class="num">Share</th></tr></thead>
            <tbody>{status_rows}</tbody>
          </table>
        </div>"""
    else:
        status_card = ""

    # ── Rejection-reason breakdown ────────────────────────────────────────────
    if rejection_reasons:
        total_rej = sum(rejection_reasons.values())
        rej_rows = "".join(
            f'<tr><td class="label">{REJECTION_REASONS.get(r, r.replace("_", " "))}</td>'
            f'<td class="num">{n}</td>'
            f'<td class="num">{(n / total_rej * 100):.1f}%</td></tr>'
            for r, n in sorted(rejection_reasons.items(), key=lambda x: -x[1])
        )
        rejection_card = f"""
        <div class="card">
          <h2>Rejection reasons</h2>
          <p style="color:#666;font-size:12px;margin-bottom:8px">
            Breakdown of the {total_rej} rejected application(s) by reason.
            <code>interview_failed</code> means you reached an interview and
            were turned down there — the highest-signal rejection.
            <code>ghosted_timeout</code> is an auto-conversion after no response.
          </p>
          <table class="metrics-table">
            <thead><tr><th>Reason</th><th class="num">Count</th><th class="num">Share</th></tr></thead>
            <tbody>{rej_rows}</tbody>
          </table>
        </div>"""
    else:
        rejection_card = ""

    # ── Average composite by cohort ───────────────────────────────────────────
    composite_card = f"""
    <div class="card">
      <h2>Average composite score by cohort</h2>
      <table class="metrics-table">
        <thead><tr>
          <th>Cohort</th>
          <th class="num">Count</th>
          <th class="num">Avg composite (/{composite_max})</th>
        </tr></thead>
        <tbody>
          <tr><td class="label">In-flight</td>
              <td class="num">{cohort_sizes['in_flight']}</td>
              <td class="num">{_fmt_num(avg_composite['in_flight'])}</td></tr>
          <tr><td class="label">Dead</td>
              <td class="num">{cohort_sizes['dead']}</td>
              <td class="num">{_fmt_num(avg_composite['dead'])}</td></tr>
          <tr><td class="label">Offer</td>
              <td class="num">{cohort_sizes['positive']}</td>
              <td class="num">{_fmt_num(avg_composite['positive'])}</td></tr>
        </tbody>
      </table>
    </div>"""

    # ── Per-component contribution averages ───────────────────────────────────
    comp_rows = ""
    for key in components_order:
        max_w = component_max[key]
        comp_rows += (
            f'<tr>'
            f'  <td class="label">{key.capitalize()}</td>'
            f'  <td class="num">{_fmt_num(avg_components["in_flight"].get(key))}</td>'
            f'  <td class="num">{_fmt_num(avg_components["dead"].get(key))}</td>'
            f'  <td class="num">{_fmt_num(avg_components["positive"].get(key))}</td>'
            f'  <td class="num" style="color:#888">/{max_w}</td>'
            f'</tr>'
        )
    components_card = f"""
    <div class="card">
      <h2>Component contribution averages</h2>
      <p style="color:#666;font-size:12px;margin-bottom:8px">
        Each cell is the average weighted contribution to the composite — same
        math as <code>composite_score</code>, so the rows sum to the cohort's
        average composite shown above.
      </p>
      <table class="metrics-table">
        <thead><tr>
          <th>Component</th>
          <th class="num">In-flight</th>
          <th class="num">Dead</th>
          <th class="num">Offer</th>
          <th class="num">Max</th>
        </tr></thead>
        <tbody>{comp_rows}</tbody>
      </table>
    </div>"""

    # ── Score-distribution histogram ──────────────────────────────────────────
    # Only render bands with at least one data point so empty leading/trailing
    # 0-9 / 130 bands don't dominate the chart vertically.
    non_empty_bands = {b: counts for b, counts in score_dist.items()
                       if counts["total"] > 0}
    if non_empty_bands:
        max_total = max(counts["total"] for counts in non_empty_bands.values())
        hist_rows = "".join(
            _hist_row(band, counts, max_total)
            for band, counts in non_empty_bands.items()
        )
        legend = (
            '<div class="hist-legend">'
            '<span class="leg-flight">In-flight</span>'
            '<span class="leg-dead">Dead</span>'
            '<span class="leg-positive">Offer</span>'
            '</div>'
        )
        histogram_card = f"""
        <div class="card">
          <h2>Composite-score distribution</h2>
          <p style="color:#666;font-size:12px;margin-bottom:8px">
            Apps grouped by composite score in bands of {band_size}.
            Bar width is the band's count; segments split it across cohorts.
          </p>
          <div class="hist">{hist_rows}</div>
          {legend}
        </div>"""
    else:
        histogram_card = ""

    # ── Funnel speed ──────────────────────────────────────────────────────────
    def _fmt_speed(s: dict | None) -> str:
        if not s:
            return '<span class="metrics-na">no data</span>'
        return (
            f'{s["count"]} response(s) · '
            f'median {s["median"]}d · mean {s["mean"]}d · '
            f'range {s["min"]}–{s["max"]}d'
        )
    funnel_card = f"""
    <div class="card">
      <h2>Funnel speed (days to first response)</h2>
      <table class="metrics-table">
        <thead><tr><th>Cohort</th><th>Days-to-response</th></tr></thead>
        <tbody>
          <tr><td class="label">In-flight</td><td>{_fmt_speed(funnel_speed.get('in_flight'))}</td></tr>
          <tr><td class="label">Dead</td><td>{_fmt_speed(funnel_speed.get('dead'))}</td></tr>
          <tr><td class="label">Offer</td><td>{_fmt_speed(funnel_speed.get('positive'))}</td></tr>
        </tbody>
      </table>
      <p style="color:#888;font-size:11px;margin-top:8px">
        Only counts applications with a <code>response_date</code> set —
        the in-flight cohort generally has none until status moves out of
        <code>applied</code>.
      </p>
    </div>"""

    body = overview + status_card + rejection_card + composite_card + components_card + histogram_card + funnel_card

    if total == 0:
        body = (
            '<div class="card">'
            '<h2>Metrics</h2>'
            '<p style="color:#888">No applications logged yet. Submit one via '
            '<code>scripts/update_status.py log</code> or the /today UI and '
            'come back here.</p>'
            '</div>'
        )

    return page("Metrics", body)


_SNIPPETS_JS = """
<script>
(function () {
  document.querySelectorAll('.snippet-copy').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var sel = btn.getAttribute('data-target');
      var el  = sel ? document.getElementById(sel) : null;
      if (!el) return;
      var text = (el.value !== undefined) ? el.value : el.textContent;
      var ok = function () {
        var orig = btn.textContent;
        btn.textContent = 'Copied!';
        btn.classList.add('copied');
        setTimeout(function () {
          btn.textContent = orig;
          btn.classList.remove('copied');
        }, 1200);
      };
      var fail = function () {
        var orig = btn.textContent;
        btn.textContent = 'Copy failed';
        setTimeout(function () { btn.textContent = orig; }, 1500);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(ok, function () {
          // Fallback for non-secure contexts.
          try { el.select(); document.execCommand('copy'); ok(); }
          catch (e) { fail(); }
        });
      } else {
        try { el.select(); document.execCommand('copy'); ok(); }
        catch (e) { fail(); }
      }
    });
  });
})();
</script>
"""


_SNIPPET_STRIP_RE = re.compile(r"[\[\]{}<>]")
_SNIPPET_WS_RUN_RE = re.compile(r"[ \t]{2,}")


def _sanitize_snippet(value: str) -> str:
    """Strip characters that ATS forms commonly mangle or reject."""
    if not value:
        return value
    s = value.replace("—", "-").replace("–", "-")
    s = _SNIPPET_STRIP_RE.sub("", s)
    lines = [_SNIPPET_WS_RUN_RE.sub(" ", ln).rstrip() for ln in s.split("\n")]
    return "\n".join(lines)


def _snippet_field(field_id: str, label: str, value: str, multiline: bool = False) -> str:
    from html import escape as esc
    value = _sanitize_snippet(value)
    if multiline:
        input_el = (
            f'<textarea id="{field_id}" readonly '
            f'rows="{max(3, min(value.count(chr(10)) + 2, 18))}">'
            f'{esc(value)}</textarea>'
        )
    else:
        input_el = (
            f'<input id="{field_id}" type="text" '
            f'value="{esc(value)}" readonly>'
        )
    return f"""
    <div class="snippet-field">
      <div class="snippet-field-col">
        <label for="{field_id}">{esc(label)}</label>
        {input_el}
      </div>
      <button class="snippet-copy" type="button" data-target="{field_id}">Copy</button>
    </div>
    """


def render_experience_entry(idx: int, exp: dict) -> str:
    from html import escape as esc
    pfx      = f"exp{idx}"
    title    = exp.get("title", "")
    company  = exp.get("company", "")
    location = exp.get("location", "")
    frm      = exp.get("from", "")
    to       = exp.get("to", "")
    desc     = exp.get("description", "")

    head = f'<strong>{esc(title)}</strong>'
    if company:
        head += f' <span class="snippet-meta">· {esc(company)}</span>'
    if frm or to:
        head += f' <span class="snippet-meta">({esc(frm)} – {esc(to)})</span>'

    fields_html = "".join([
        _snippet_field(f"{pfx}-title",    "Title",           title),
        _snippet_field(f"{pfx}-company",  "Company",         company),
        _snippet_field(f"{pfx}-location", "Location",        location),
        _snippet_field(f"{pfx}-from",     "From (MM/YYYY)",  frm),
        _snippet_field(f"{pfx}-to",       "To (MM/YYYY)",    to),
        _snippet_field(f"{pfx}-desc",     "Job description", desc, multiline=True),
    ])

    return f"""
    <details class="snippet-entry">
      <summary>{head}</summary>
      <div class="snippet-fields">{fields_html}</div>
    </details>
    """


def render_education_entry(idx: int, edu: dict) -> str:
    from html import escape as esc
    pfx         = f"edu{idx}"
    degree      = edu.get("degree", "")
    institution = edu.get("institution", "")
    location    = edu.get("location", "")
    frm         = edu.get("from", "")
    to          = edu.get("to", "")

    head = f'<strong>{esc(degree[:80])}</strong>'
    if institution:
        head += f' <span class="snippet-meta">· {esc(institution)}</span>'
    if frm or to:
        head += f' <span class="snippet-meta">({esc(frm)} – {esc(to)})</span>'

    fields_html = "".join([
        _snippet_field(f"{pfx}-degree",      "Degree",          degree,
                       multiline=len(degree) > 60),
        _snippet_field(f"{pfx}-institution", "Institution",     institution),
        _snippet_field(f"{pfx}-location",    "Location",        location),
        _snippet_field(f"{pfx}-from",        "From (MM/YYYY)",  frm),
        _snippet_field(f"{pfx}-to",          "To (MM/YYYY)",    to),
    ])

    return f"""
    <details class="snippet-entry">
      <summary>{head}</summary>
      <div class="snippet-fields">{fields_html}</div>
    </details>
    """


def render_links_card() -> str:
    fields_html = "".join(
        _snippet_field(f"link-{label.lower()}", label, url)
        for label, url in PROFILE_LINKS
    )
    return f"""
    <div class="card">
      <h2>Links</h2>
      <div class="snippet-fields">{fields_html}</div>
    </div>
    """


_STATUS_LABEL_CLASS = {
    "applied":          "app-status-applied",
    "recruiter_screen": "app-status-recruiter_screen",
    "interview":        "app-status-interview",
    "ghosted":          "app-status-ghosted",
    "rejected":         "pf-fail",
    "withdrawn":        "app-status-ghosted",
    "offer":            "pf-pass",
    "active":           "pf-badge",
    "cover_letter_ready": "pf-pass",
}


def render_company_card(company: dict | None, return_to: str = "") -> str:
    """Researched company fields, surfaced on /job/<id> for recruiter prep.
    Reads sponsorship + remote denominators from COMPONENTS so the values
    stay in sync with the scoring SSOT (see CLAUDE.md). When the record is
    a stub, renders a 'Research now' button that POSTs to
    /today/company/research and brings the user back to ``return_to``."""
    from html import escape as esc

    if not company:
        return (
            '<div class="card"><h2>Company</h2>'
            '<p style="color:#888;font-size:12px">No company record on file.</p>'
            '</div>'
        )

    company_id  = esc(company.get("company_id", ""))
    name        = esc(company.get("name", "?"))
    industry    = esc(company.get("industry") or "—")
    size        = esc(company.get("size_tier") or "—")
    country     = esc(company.get("country_hq") or "—")
    portal      = (company.get("job_portal_url") or "").strip()
    portal_html = (
        f'<a href="{esc(portal)}" target="_blank" rel="noopener">careers ↗</a>'
        if portal else "—"
    )
    is_stub = bool(company.get("stub"))

    spons_score = company.get("sponsorship_score")
    spons_notes = esc((company.get("sponsorship_notes") or "").strip())
    remote      = company.get("remote_fit")
    layoffs     = bool(company.get("recent_layoffs"))
    layoff_notes = esc((company.get("layoff_notes") or "").strip())
    gd_rating   = company.get("glassdoor_rating")
    gd_sent     = esc(company.get("glassdoor_engineering_sentiment") or "unknown")
    blind       = esc(company.get("blind_sentiment") or "unknown")

    spons_max   = COMPONENTS["sponsorship"].native_max
    remote_max  = COMPONENTS["remote"].native_max

    if is_stub and company_id:
        rt_input = (
            f'<input type="hidden" name="return_to" value="{esc(return_to)}">'
            if return_to else ''
        )
        stub_banner = f"""
        <div class="notice notice-warn" style="margin-bottom:12px">
          <div style="margin-bottom:8px">
            Stub record — not researched yet. Fields below are neutral defaults.
          </div>
          <form method="POST" action="/today/company/research" class="cl-form" style="display:inline">
            <input type="hidden" name="company_id" value="{company_id}">
            {rt_input}
            <button class="btn-mini" type="submit">Research now</button>
          </form>
          <span style="color:#888;font-size:11px;margin-left:8px">~20–30s · Haiku + 1 web search</span>
        </div>
        """
    else:
        stub_banner = ""

    spons_val = (
        f'<strong>{spons_score}</strong> / {spons_max}'
        if spons_score is not None else "—"
    )
    if spons_notes:
        spons_val += f' — <span style="color:#555">{spons_notes}</span>'

    remote_val = (
        f'<strong>{remote}</strong> / {remote_max}'
        if remote is not None else "—"
    )

    gd_val = (
        f'{gd_rating if gd_rating is not None else "—"}'
        f' · engineering: {gd_sent}'
    )

    layoff_row = ""
    if layoffs:
        layoff_row = (
            '<tr><td class="comp-label">Recent layoffs</td>'
            f'<td><span class="app-status pf-fail">yes</span> '
            f'<span style="color:#555">{layoff_notes}</span></td></tr>'
        )

    ethics_flags = company.get("ethics_flags") or []
    ethics_notes = esc((company.get("ethics_notes") or "").strip())
    ethics_block = ""
    if ethics_flags:
        flag_items = []
        for flag in ethics_flags:
            cat  = esc(flag.get("category", "") or "—")
            stat = esc(flag.get("status", "") or "—")
            desc = esc(flag.get("description", "") or "")
            src  = esc(flag.get("source", "") or "")
            sd   = esc(flag.get("source_date", "") or "")
            src_line = ""
            if src:
                src_line = f' <span style="color:#888;font-size:11px">— {src}{(", " + sd) if sd else ""}</span>'
            stat_cls = "pf-fail" if stat == "confirmed" else "pf-badge"
            flag_items.append(
                '<li style="padding:6px 0;border-bottom:0.5px solid rgba(0,0,0,0.06);font-size:12.5px">'
                f'<span class="app-status {stat_cls}">{stat}</span> '
                f'<strong>{cat}</strong> — {desc}{src_line}'
                '</li>'
            )
        notes_html = (
            f'<p style="color:#666;font-size:11.5px;margin-top:8px">{ethics_notes}</p>'
            if ethics_notes else ""
        )
        ethics_block = (
            '<div style="margin-top:14px">'
            '<div class="section-label">Ethics flags</div>'
            f'<ul style="list-style:none;padding:0;margin:0">{"".join(flag_items)}</ul>'
            f'{notes_html}'
            '</div>'
        )

    # Government/defense screen — company-level flag + evidence (Phase 1:
    # surface-only). The per-role result (flag/role exposure combination) is
    # rendered separately on the job-detail page where the role is known.
    gov_block = _render_gov_company_block(company)

    return f"""
    <div class="card">
      <h2>Company <span style="color:#888;font-weight:400;font-size:12px">— {name}</span></h2>
      {stub_banner}
      <table class="comp-table">
        <tr><td class="comp-label">Industry</td><td>{industry}</td></tr>
        <tr><td class="comp-label">Size</td><td>{size}</td></tr>
        <tr><td class="comp-label">HQ</td><td>{country}</td></tr>
        <tr><td class="comp-label">Careers page</td><td>{portal_html}</td></tr>
        <tr><td class="comp-label">Sponsorship</td><td>{spons_val}</td></tr>
        <tr><td class="comp-label">Remote fit</td><td>{remote_val}</td></tr>
        <tr><td class="comp-label">Glassdoor</td><td>{gd_val}</td></tr>
        <tr><td class="comp-label">Blind sentiment</td><td>{blind}</td></tr>
        {layoff_row}
      </table>
      {ethics_block}
      {gov_block}
    </div>
    """


# Government/defense screen labels (Phase 1: surface-only). SSOT for the badge
# colors + human text used across the company card and job detail.
_GOV_FLAG_LABEL = {
    "tier_a": ("defense contractor (tier A)",          "#8a1c13", "#fde2e1"),
    "tier_b": ("government/public-sector business (tier B)", "#7a4f00", "#fef3cd"),
    "tier_c": ("in-region GTM presence (tier C)",      "#555",    "#f0f0ee"),
}
_GOV_RESULT_LABEL = {
    "fail": ("exclude — defense entanglement", "#8a1c13", "#fde2e1"),
    "flag": ("review — gov/defense exposure",  "#7a4f00", "#fef3cd"),
}


def _render_gov_company_block(company: dict) -> str:
    """Company-level gov/defense flag + evidence list. Empty string for `none`."""
    from html import escape as esc
    flag = (company or {}).get("gov_defense_flag") or "none"
    if flag == "none" or flag not in _GOV_FLAG_LABEL:
        return ""
    label, color, bg = _GOV_FLAG_LABEL[flag]
    evidence = company.get("flag_evidence") or []
    ev_html = ""
    if evidence:
        items = "".join(
            f'<li style="padding:3px 0;font-size:11.5px;color:#555">{esc(str(e))}</li>'
            for e in evidence
        )
        ev_html = f'<ul style="list-style:disc;margin:6px 0 0 18px;padding:0">{items}</ul>'
    return (
        '<div style="margin-top:14px">'
        '<div class="section-label">Government / defense screen</div>'
        f'<span class="app-status" style="background:{bg};color:{color}">{esc(label)}</span>'
        f'{ev_html}'
        '</div>'
    )


def _render_gov_job_block(job: dict, company: dict | None) -> str:
    """Per-role gov/defense screen card for the job-detail page: combines the
    company flag with this role's exposure (config.gov_screen_result) and shows
    the result plus the interview question set when emitted. Returns '' when
    there's nothing to surface (pass with no questions)."""
    from html import escape as esc
    flag     = (company or {}).get("gov_defense_flag") or "none"
    exposure = job.get("role_exposure") or "insulated"
    result, emit_q = gov_screen_result(flag, exposure)

    if result == "pass" and not emit_q and flag == "none":
        return ""

    # Result badge
    if result in _GOV_RESULT_LABEL:
        rlabel, rcolor, rbg = _GOV_RESULT_LABEL[result]
    else:
        rlabel, rcolor, rbg = ("no concern", "#1a5c2e", "#d4edda")
    result_badge = f'<span class="app-status" style="background:{rbg};color:{rcolor}">{esc(rlabel)}</span>'

    flag_label = _GOV_FLAG_LABEL.get(flag, (flag.replace("_", " "), "#555", "#f0f0ee"))[0]

    # Apply-rank effect row (Phase 2): flag penalizes, fail excludes.
    effect_row = ""
    if result == "flag":
        base = composite_score(job, company)
        adj  = apply_rank_score(job, company)
        effect_row = (
            f'<tr><td class="comp-label">Apply-rank</td>'
            f'<td>{base} → {adj} / {COMPOSITE_MAX} '
            f'(−{GOV_SCREEN_FLAG_PENALTY_PCT}% gov flag)</td></tr>'
        )
    elif result == "fail":
        effect_row = (
            '<tr><td class="comp-label">Apply-rank</td>'
            '<td>excluded from apply queue &amp; cover-letter generation</td></tr>'
        )

    questions_html = ""
    if emit_q:
        items = "".join(f'<li style="padding:4px 0;font-size:12.5px;color:#444">{esc(q)}</li>'
                        for q in GOV_SCREEN_INTERVIEW_QUESTIONS)
        questions_html = (
            '<div style="margin-top:10px">'
            '<div class="section-label">Role-clarity questions to ask</div>'
            f'<ol style="margin:6px 0 0 18px;padding:0">{items}</ol>'
            '</div>'
        )

    return f"""
    <div class="card">
      <h2>Government / defense screen</h2>
      <table class="comp-table">
        <tr><td class="comp-label">Company flag</td><td>{esc(flag_label)}</td></tr>
        <tr><td class="comp-label">Role exposure</td><td>{esc(exposure)}</td></tr>
        <tr><td class="comp-label">Result</td><td>{result_badge}</td></tr>
        {effect_row}
      </table>
      <p style="color:#888;font-size:11px;margin-top:8px">
        The composite score itself is unchanged — the gov screen only adjusts
        <em>apply-time ranking</em>: a <code>flag</code> applies a
        −{GOV_SCREEN_FLAG_PENALTY_PCT}% penalty to the apply-rank, and a
        <code>fail</code> hides the role from the apply queue.
      </p>
      {questions_html}
    </div>
    """


def job_detail_page(job_id: str) -> str:
    """Per-job detail surface: pulls together JD, comp estimate, cover letter,
    application timeline. The compensation card is pinned at the top when the
    job is in an interview-stage status — that's when the user needs the
    negotiation numbers most."""
    from html import escape as esc

    jobs = load_pipeline()
    job  = next((j for j in jobs if j.get("job_id") == job_id), None)
    if not job:
        return page("Job not found", (
            '<div class="card">'
            '<p>No job with that id in the pipeline. '
            'It may have been archived or never ingested.</p>'
            '<p><a href="/pipeline">← Pipeline</a> · <a href="/today">Today</a></p>'
            '</div>'
        ))

    co_by_id  = load_companies_by_id()
    company   = co_by_id.get(job.get("company_id")) or {}
    comp_rec  = load_comp_estimates_by_job().get(job_id)
    apps      = load_applications()
    app       = next((a for a in apps if a.get("job_id") == job_id), None)

    if app:
        status = app.get("status", "applied")
    elif job.get("pipeline_status") == "archived":
        status = "archived"
    else:
        status = job.get("pipeline_status", "active")
    is_interview_stage = status in ("recruiter_screen", "interview", "offer")

    company_name = esc(job.get("company_name", "?"))
    title        = esc(job.get("title", "?"))
    location     = esc(job.get("location", ""))
    apply_url    = esc(job.get("apply_url", ""))
    score        = job_score(job, co_by_id)

    status_class = _STATUS_LABEL_CLASS.get(status, "pf-badge")
    apply_link_html = (
        f'<a class="apply-link" href="{apply_url}" target="_blank" rel="noopener">Open posting ↗</a>'
        if apply_url else ''
    )

    header_card = f"""
    <div class="card">
      <div class="cl-meta" style="margin-bottom:8px">
        <span class="score">{score}</span>
        <span class="company" style="font-size:15px">{company_name}</span>
        <span class="app-status {status_class}">{esc(status.replace('_',' '))}</span>
      </div>
      <div style="color:#555;font-size:14px;margin-bottom:4px">{title}</div>
      <div style="color:#888;font-size:12px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
        <span>{location}</span>
        {apply_link_html}
      </div>
    </div>
    """

    # ── Compensation card ────────────────────────────────────────────────────
    if comp_rec:
        comp_inner = render_comp_panel(comp_rec, job_id)
        title_suffix = (
            ' <span style="color:#888;font-weight:400;font-size:11px">'
            '— review before recruiter call</span>'
            if is_interview_stage else ''
        )
        comp_card = f"""
    <div class="card">
      <h2>Compensation{title_suffix}</h2>
      {comp_inner}
      <div style="margin-top:10px">
        <form method="POST" action="/today/comp/estimate" class="cl-form" style="display:inline">
          <input type="hidden" name="job_id" value="{esc(job_id)}">
          <input type="hidden" name="return_to" value="/job/{esc(job_id)}">
          <button class="btn-mini" type="submit">Re-estimate</button>
        </form>
      </div>
    </div>
        """
    else:
        comp_card = f"""
    <div class="card">
      <h2>Compensation</h2>
      <p style="color:#888;font-size:12px">
        No estimate generated yet. Run one to get a salary range and bonus structure
        you can use in the application form and at negotiation time.
      </p>
      <form method="POST" action="/today/comp/estimate" class="cl-form" style="display:inline">
        <input type="hidden" name="job_id" value="{esc(job_id)}">
        <input type="hidden" name="return_to" value="/job/{esc(job_id)}">
        <button class="btn btn-primary" type="submit">Estimate compensation</button>
      </form>
    </div>
        """

    # ── Application timeline card (only if applied) ──────────────────────────
    timeline_card = ""
    if app:
        applied_date = esc(app.get("date_applied", "") or "—")
        status_upd   = esc((app.get("status_updated", "") or "")[:10])
        response     = esc((app.get("response_date", "") or "")[:10] or "—")
        notes        = (app.get("notes") or "").strip()
        notes_html   = (
            f'<p style="color:#444;font-size:12px;line-height:1.5;margin-top:8px">{esc(notes)}</p>'
            if notes else ''
        )
        timeline_card = f"""
    <div class="card">
      <h2>Application timeline</h2>
      <table class="comp-table">
        <tr><td class="comp-label">Applied</td><td>{applied_date}</td></tr>
        <tr><td class="comp-label">Current status</td><td><span class="app-status {status_class}">{esc(status.replace('_',' '))}</span> · last updated {status_upd or '—'}</td></tr>
        <tr><td class="comp-label">Response date</td><td>{response}</td></tr>
      </table>
      {notes_html}
    </div>
        """

    # ── Cover letter card ────────────────────────────────────────────────────
    cl_done    = bool(job.get("cover_letter_generated"))
    cl_relpath = (job.get("cover_letter_path") or "")
    cl_abspath = str(ROOT / cl_relpath) if cl_relpath else ""
    cl_filename = cl_relpath.split("/")[-1] if cl_relpath else ""
    if cl_done:
        cl_card = f"""
    <div class="card">
      <h2>Cover letter</h2>
      <div class="cl-file-line"><span class="cl-file-name">{esc(cl_filename)}</span></div>
      <div style="margin-top:10px;display:flex;gap:6px;flex-wrap:wrap">
        <form method="POST" action="/today/cl/open" class="cl-form" style="display:inline">
          <input type="hidden" name="job_id" value="{esc(job_id)}">
          <input type="hidden" name="return_to" value="/job/{esc(job_id)}">
          <button class="btn-mini" type="submit">Open</button>
        </form>
        <button class="btn-mini cl-copy-path" type="button" data-path="{esc(cl_abspath)}">Copy Path</button>
        <form method="POST" action="/today/cl/generate" class="cl-form" style="display:inline">
          <input type="hidden" name="job_id" value="{esc(job_id)}">
          <input type="hidden" name="return_to" value="/job/{esc(job_id)}">
          <button class="btn-mini" type="submit">Regenerate</button>
        </form>
      </div>
    </div>
        """
    else:
        cl_card = f"""
    <div class="card">
      <h2>Cover letter</h2>
      <p style="color:#888;font-size:12px">Not generated yet.</p>
      <form method="POST" action="/today/cl/generate" class="cl-form" style="display:inline">
        <input type="hidden" name="job_id" value="{esc(job_id)}">
        <input type="hidden" name="return_to" value="/job/{esc(job_id)}">
        <button class="btn btn-primary" type="submit">Generate cover letter</button>
      </form>
    </div>
        """

    # ── JD card ──────────────────────────────────────────────────────────────
    jd_text = (job.get("jd_text") or "").strip()
    if jd_text:
        jd_card = f"""
    <div class="card">
      <h2>Job description <span style="color:#888;font-weight:400;font-size:12px">— {len(jd_text):,} chars</span></h2>
      <pre style="max-height:480px;background:#fafaf8;padding:14px;font-size:12px;line-height:1.55">{esc(jd_text)}</pre>
    </div>
        """
    else:
        jd_card = """
    <div class="card">
      <h2>Job description</h2>
      <p style="color:#888;font-size:12px">No JD text on record for this job.</p>
    </div>
        """

    # ── Score breakdown card ────────────────────────────────────────────────
    from config import compute_freshness_bonus, compute_velocity_score  # local import to match render_cl_row pattern
    sponsor_co = co_by_id.get(job.get("company_id"), {}) or {}
    NM = {k: c.native_max for k, c in COMPONENTS.items()}
    rows = [
        ("Stack",       job.get("stack_match_score") or 0,     NM["stack"]),
        ("Seniority",   job.get("seniority_score") or 0,       NM["seniority"]),
        ("Domain",      job.get("domain_fit_score") or 0,      NM["domain"]),
        ("Velocity",    compute_velocity_score(job.get("date_posted")), NM["velocity"]),
        ("Freshness",   compute_freshness_bonus(job),          NM["freshness"]),
        ("Sponsorship", sponsor_co.get("sponsorship_score") or 0, NM["sponsorship"]),
        ("Remote fit",  sponsor_co.get("remote_fit") or 0,     NM["remote"]),
    ]
    score_rows_html = "".join(
        f'<tr><td class="comp-label">{esc(label)}</td>'
        f'<td><strong>{value}</strong> / {denom}</td></tr>'
        for label, value, denom in rows
    )
    notes_text = (job.get("score_notes") or "").strip()
    notes_block = (
        f'<details class="cl-notes" style="margin-top:10px"><summary>rationale</summary>'
        f'<div class="cl-notes-body">{esc(notes_text)}</div></details>'
        if notes_text else ''
    )
    score_card = f"""
    <div class="card">
      <h2>Score breakdown <span style="color:#888;font-weight:400;font-size:12px">— composite {score} / {COMPOSITE_MAX}</span></h2>
      <table class="comp-table">{score_rows_html}</table>
      {notes_block}
    </div>
    """

    # ── Company card (recruiter-prep payload) ──────────────────────────────
    company_card = render_company_card(company, return_to=f"/job/{job_id}")

    # ── Government/defense screen (per-role result) ────────────────────────
    gov_card = _render_gov_job_block(job, company)

    # ── Assemble (comp + company cards pinned high for interview-stage) ────
    nav = '<p style="margin-bottom:14px"><a href="/pipeline">← Pipeline</a> · <a href="/today">Today</a></p>'
    flash = _flash_notice_html(pop_research_flash())

    if is_interview_stage:
        body = nav + flash + header_card + comp_card + company_card + gov_card + timeline_card + jd_card + cl_card + score_card
    else:
        body = nav + flash + header_card + company_card + gov_card + timeline_card + cl_card + comp_card + jd_card + score_card

    # Reuse the cover-letters JS so Copy buttons + form debounce work on this page.
    body += """
<script>
(function () {
  document.querySelectorAll('.cl-copy-path').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var p = btn.getAttribute('data-path') || '';
      if (!p) return;
      navigator.clipboard.writeText(p).then(function () {
        var orig = btn.textContent;
        btn.textContent = 'Copied!';
        setTimeout(function () { btn.textContent = orig; }, 1000);
      });
    });
  });
  document.querySelectorAll('.snippet-copy').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var sel = btn.getAttribute('data-target');
      var el  = sel ? document.getElementById(sel) : null;
      if (!el) return;
      var text = (el.value !== undefined) ? el.value : el.textContent;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function () {
          var orig = btn.textContent;
          btn.textContent = 'Copied!';
          btn.classList.add('copied');
          setTimeout(function () {
            btn.textContent = orig;
            btn.classList.remove('copied');
          }, 1200);
        });
      }
    });
  });
  document.querySelectorAll('.cl-form').forEach(function (f) {
    f.addEventListener('submit', function () {
      var btns = f.querySelectorAll('button[type=submit]');
      setTimeout(function () { btns.forEach(function (b) { b.disabled = true; }); }, 0);
      setTimeout(function () { btns.forEach(function (b) { b.disabled = false; }); }, 60000);
    });
  });
})();
</script>
"""

    return page(f"{job.get('company_name','?')} — {job.get('title','?')}", body)


def resume_page() -> str:
    from html import escape as esc
    data  = parse_resume_snippets()
    parts = []

    err = data.get("error")
    if err:
        parts.append(f'<div class="notice notice-warn">{esc(err)}</div>')

    parts.append('<div class="card">')
    parts.append(
        '<h2>Experience '
        '<span style="color:#888;font-weight:400;font-size:12px">'
        '— click a row to expand, then copy individual fields'
        '</span></h2>'
    )
    if not data["experience"]:
        parts.append('<p style="color:#888">No experience entries found in profile/resume.md.</p>')
    else:
        for i, exp in enumerate(data["experience"]):
            parts.append(render_experience_entry(i, exp))
    parts.append('</div>')

    parts.append('<div class="card">')
    parts.append('<h2>Education</h2>')
    if not data["education"]:
        parts.append('<p style="color:#888">No education entries found in profile/resume.md.</p>')
    else:
        for i, edu in enumerate(data["education"]):
            parts.append(render_education_entry(i, edu))
    parts.append('</div>')

    parts.append(render_links_card())

    parts.append(_SNIPPETS_JS)

    return page("Resume snippets", "\n".join(parts))


# ── Code drills (interview prep) ─────────────────────────────────────────────
#
# A daily "Code drills" checklist section. Drills are GENERATED by Claude
# (scripts/drills.py) as a MULTI-PART SERIES: one small theme split into
# config.DRILL_MIN_PARTS..DRILL_MAX_PARTS parts, each a short, deliberately
# underspecified interview-style prompt with a partial interface (method names +
# params, no return types — deciding the return shape is part of the drill) and
# no "watch for" hints. Part 1 is the plain working version; each later part adds
# one gotcha to the same class. The operator implements the impl + test file by
# hand in the sibling drills project (config.MANUAL_CODE_DRILLS_DIR, opened in
# the editor via config.EDITOR_CMD, default "code"), then asks next-role to
# review the attempt.
#
# MULTI-LANGUAGE. Each language in config.DRILL_LANGUAGES is a separate track
# with its own numbering, its own current drill and its own graded vocabularies.
# The section renders language sub-tabs and the ``view`` query param IS the
# language key, so an unfinished series in one language is never hidden by
# generating in another. Every drill form posts a `language` field, because
# (language, number) is what identifies a drill.
#
# This section shows ONE part at a time — later parts are deliberately not
# rendered, so a sitting always looks like the ~hour it is. A parts-per-day
# goal (config.DAILY_DRILL_GOAL, default 1) auto-earns the section checkmark,
# mirroring the applications-per-day meter, and counts parts across ALL
# languages. Store + helpers live in config.py; nothing here compiles, runs or
# lints the operator's code.

_drill_flash: dict | None = None


def set_drill_flash(kind: str, text: str) -> None:
    """kind: 'ok' | 'warn' | 'info'. One-shot flash for the Code drills section."""
    global _drill_flash
    _drill_flash = {"kind": kind, "text": text}


def pop_drill_flash() -> dict | None:
    global _drill_flash
    f, _drill_flash = _drill_flash, None
    return f


def run_drill_command(*args: str, timeout: int = 180) -> tuple[bool, str]:
    """Shell out to scripts/drills.py (generate / review / solve / finish).
    Returns (ok, output). Blocks the request thread for the Claude call
    (~15-30s), like the inbox scan and company-research actions. ``finish``
    makes TWO calls back to back, so it passes a longer timeout."""
    cmd = [sys.executable, "-u", str(SCRIPTS / "drills.py"), *args]
    try:
        result = subprocess.run(
            cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"Timed out after {timeout}s."
    except Exception as e:  # noqa: BLE001
        return False, f"Failed to launch drills.py: {e}"
    return result.returncode == 0, (result.stdout or "")


def drill_comment_block(drill: dict, part: dict) -> str:
    """Format ONE part of a drill as a ready-to-paste class-description comment,
    in the three layers the operator needs to start typing: the drill-level
    **overview** (the standing brief, repeated every part), **this part's**
    prompt and its numbered sitting tasks, then the methods that part introduces
    (return types intentionally omitted). All as word-wrapped line comments in
    the drill's own language (``//`` for Java, ``#`` for Python). Comment only —
    no class stub — so it drops in above whatever class declaration you write, or
    gets appended when a later part extends a class that already exists. Later
    parts are never included — seeing them is the whole thing the parts split is
    avoiding."""
    import textwrap
    c       = drill_lang(drill_language_of(drill)).comment
    num     = drill.get("number")
    title   = (drill.get("title") or "").strip()
    total   = len(drill_parts(drill))
    pnum    = int(part.get("part", 1))
    ptitle  = (part.get("title") or "").strip()
    premise = (drill.get("premise") or "").strip()
    prompt  = (part.get("prompt") or "").strip()
    tasks   = part.get("tasks") or []
    iface   = part.get("interface", [])

    def wrap_into(lines: list, text: str) -> None:
        for para in text.split("\n"):
            para = para.strip()
            if not para:
                lines.append(c)
                continue
            lines.extend(f"{c} {wl}" for wl in textwrap.wrap(para, width=76))

    header = f"{c} Drill {num}: {title}"
    if total > 1:
        header += f" — part {pnum} of {total}"
        if ptitle:
            header += f": {ptitle}"
    lines = [header.rstrip(), c]
    # The standing brief first, labelled, so it reads as context rather than as
    # more of this sitting's task.
    if premise:
        lines.append(f"{c} The drill:")
        wrap_into(lines, premise)
        lines.append(c)
    part_label = f"Part {pnum}" + (f" — {ptitle}" if ptitle else "")
    lines.append(f"{c} {part_label}:" if total > 1 else f"{c} This sitting:")
    wrap_into(lines, prompt)
    if tasks:
        lines.append(c)
        lines.append(f"{c} This sitting:")
        for i, t in enumerate(tasks, 1):
            wrapped = textwrap.wrap(t, width=72) or [""]
            lines.append(f"{c}   {i}. {wrapped[0]}")
            lines.extend(f"{c}      {w}" for w in wrapped[1:])
    if iface:
        lines.append(c)
        label = ("Methods this part adds (you decide the return types):"
                 if pnum > 1 else "Interface (you decide the return types):")
        lines.append(f"{c} {label}")
        lines.extend(f"{c} - {sig}" for sig in iface)
    return "\n".join(lines)


def _render_clarify_block(num: int, part: dict,
                          language: str | None = None) -> str:
    """The mid-sitting "Ask about this part" box, plus any answers so far.

    Sits with the prompt rather than with the actions because its value is
    entirely in the timing: hiding later parts is what keeps a sitting to an
    hour, but it also means a design decision can be foreclosed by an interface
    the operator isn't allowed to see. Asking at minute five saves the sitting;
    finding out at grading time does not. Answers give the constraint, never the
    later parts."""
    from html import escape as esc
    pnum = int(part.get("part", 1))
    rows = part.get("clarifications") or []

    out = [f'<details style="margin-top:10px"{" open" if rows else ""}>'
           f'<summary style="cursor:pointer;font-size:12px;color:#0366d6">'
           f'Ask about this part'
           f'{f" ({len(rows)} asked)" if rows else " — stuck on an ambiguity?"}'
           f'</summary>']
    for c in rows:
        out.append(
            f'<div style="margin-top:8px;font-size:12px">'
            f'<div style="color:#666"><strong>You:</strong> '
            f'{esc(c.get("question",""))}</div>'
            f'<div class="notice notice-info" style="white-space:pre-wrap;'
            f'margin-top:4px">{esc(c.get("answer",""))}</div></div>')
    out.append(
        f'<form method="POST" action="/today/drill/clarify" style="margin-top:8px">'
        f'<input type="hidden" name="number" value="{num}">'
        f'<input type="hidden" name="part" value="{pnum}">'
        f'<input type="hidden" name="language" '
        f'value="{esc(drill_lang(language).key)}">'
        f'<textarea name="question" rows="2" required placeholder="e.g. claim() '
        f'only takes a name, so two passengers with the same name are '
        f'indistinguishable — should it return an id instead?" '
        f'style="width:100%;box-sizing:border-box;font-size:12px;padding:6px;'
        f'border:1px solid #e1e4e8;border-radius:6px"></textarea>'
        f'<button class="btn btn-secondary" style="margin-top:4px;padding:2px 10px;'
        f'font-size:12px">Ask</button>'
        f'<span style="font-size:11px;color:#888;margin-left:8px">Answers give '
        f'you the constraint, never the later parts. Shown to the reviewer so a '
        f'sanctioned assumption is never marked down.</span></form></details>')
    return "".join(out)


def _latest_reviewed_part(drill: dict) -> dict | None:
    """The part reviewed most recently, or None if none has been. Used so the
    grade stays on screen after finishing a part advances the view to the next
    one — otherwise the feedback you just paid for disappears on redirect."""
    best, best_at = None, ""
    for p in drill_parts(drill):
        fb = p.get("feedback") or []
        at = (fb[-1].get("at") or "") if fb else ""
        if fb and at >= best_at:
            best, best_at = p, at
    return best


def _render_assessment_html(assessment: dict,
                            language: str | None = None) -> str:
    """The grade for one part: a bar per skill plus the idioms actually reached
    for. Rendered from the stored assessment; the cross-drill profile is a
    separate, derived thing (`_render_proficiency_html`). The vocabularies are
    the drill's own language's."""
    from html import escape as esc
    skills = assessment.get("skills") or {}
    if not skills:
        return ""
    used = set(assessment.get("idioms_used") or [])

    rows = []
    for key, label in drill_skills(language).items():
        if key not in skills:
            continue
        score = skills[key]
        pct   = int(round(100 * score / DRILL_SKILL_MAX))
        colour = "#d73a49" if score <= 2 else ("#dbab09" if score < 4 else "#2c974b")
        rows.append(
            f'<div style="display:flex;align-items:center;gap:8px;margin:3px 0">'
            f'<span style="width:130px;font-size:12px" title="{esc(label)}">'
            f'{esc(key.replace("_"," "))}</span>'
            f'<span style="flex:0 0 90px;height:7px;background:#eee;border-radius:4px;'
            f'overflow:hidden"><span style="display:block;width:{pct}%;height:100%;'
            f'background:{colour}"></span></span>'
            f'<span style="font-size:12px;color:#666">{score}/{DRILL_SKILL_MAX}</span>'
            f'</div>')

    idioms = (", ".join(esc(k.replace("_", " "))
                        for k in drill_idioms(language) if k in used)
              or "<em>none detected</em>")
    return (f'<div style="margin-top:8px">{"".join(rows)}'
            f'<div style="font-size:12px;color:#666;margin-top:6px">'
            f'<strong>Idioms you reached for:</strong> {idioms}</div></div>')


def _render_proficiency_html(language: str | None = None) -> str:
    """Cross-drill proficiency for ONE language, derived from every stored
    assessment on that track (`config.drill_proficiency` — nothing persisted).
    Collapsed by default: it's a progress record, not part of today's sitting.
    Shows the skill means, the idioms rarely reached for, and says plainly that
    both feed the next drill's generation, so the targeting is never a black box.

    Scoped per language because the profile is: a fresh Python track starts
    untargeted no matter how much Java history exists."""
    from html import escape as esc
    spec = drill_lang(language)
    prof = drill_proficiency(None, spec.key)
    if not prof["graded"]:
        return (f'<p style="font-size:12px;color:#888;margin-top:12px">No graded '
                f'{esc(spec.label)} parts yet — finish a part (or use '
                f'<em>Grade only</em>) and the {esc(spec.label)} proficiency '
                f'profile starts building.</p>')

    skill_rows = []
    for key, label in drill_skills(spec.key).items():
        s = prof["skills"].get(key)
        if not s:
            skill_rows.append(
                f'<tr><td style="padding:2px 10px 2px 0">{esc(key.replace("_"," "))}</td>'
                f'<td style="color:#bbb">not yet graded</td><td></td></tr>')
            continue
        colour = "#d73a49" if s["weak"] else ("#dbab09" if s["mean"] < 4 else "#2c974b")
        flag = ' <span style="color:#d73a49;font-size:11px">← weak</span>' if s["weak"] else ""
        skill_rows.append(
            f'<tr><td style="padding:2px 10px 2px 0">{esc(key.replace("_"," "))}</td>'
            f'<td style="color:{colour};font-weight:600">{s["mean"]}/{DRILL_SKILL_MAX}'
            f'</td><td style="color:#888;font-size:12px">{s["count"]} part(s){flag}</td>'
            f'</tr>')

    rare = ", ".join(
        f'{esc(k.replace("_"," "))}'
        + (f' <span style="color:#bbb">({prof["idioms"][k]["raw"]}×, faded)</span>'
           if prof["idioms"][k]["raw"] else "")
        for k in prof["rare_idioms"])
    targeting = []
    if prof["weak_skills"]:
        targeting.append("themes that exercise "
                         + ", ".join(esc(k.replace("_", " "))
                                     for k in prof["weak_skills"]))
    if prof["rare_idioms"]:
        targeting.append("one re-implementation part forcing an idiom you avoid")
    aim = ("The next drill will target " + " and ".join(targeting) + "."
           if targeting else
           "Nothing is weak enough to target yet — the next drill is untargeted.")

    return (
        f'<details style="margin-top:14px"><summary style="cursor:pointer;'
        f'font-size:13px"><strong>{esc(spec.label)} proficiency</strong> '
        f'<span style="color:#888">— {prof["graded"]} graded part(s)</span>'
        f'</summary>'
        f'<div style="font-size:12px;color:#888;margin-top:8px">Recency-weighted '
        f'— a grade\'s influence halves every {DRILL_GRADE_HALF_LIFE} graded '
        f'parts, so improvement shows up and old work stops anchoring.</div>'
        f'<table style="font-size:13px;margin-top:6px;border-collapse:collapse">'
        f'{"".join(skill_rows)}</table>'
        f'<div style="font-size:12px;color:#666;margin-top:8px">'
        f'<strong>Rarely or never reached for lately:</strong> '
        f'{rare or "<em>nothing — good coverage</em>"}</div>'
        f'<div style="font-size:12px;color:#888;margin-top:6px">{aim}</div>'
        f'</details>')


def render_drills_body(view: str = "default") -> str:
    """Code-drills section: language sub-tabs, a parts-completed-today meter, a
    stepper showing where the operator is in the current drill's series, the
    CURRENT PART's prompt rendered as a copy-pasteable class comment, and the
    generate / open / review / correct-answer / complete actions. Later parts are
    shown as numbers only — never their prompts or titles — so a drill always
    reads as the one sitting it is. The current part's latest review feedback and
    its reference solution (if generated) render inline.

    ``view`` IS the language key (see `config.DRILL_LANGUAGES`); "default" means
    `config.DEFAULT_DRILL_LANGUAGE`. Each language is a separate track with its
    own numbering and its own current drill, so an unfinished series in one
    language is never hidden by generating in another."""
    from html import escape as esc

    spec    = drill_lang(None if view == "default" else view)
    lang    = spec.key
    parts   = [_flash_notice_html(pop_drill_flash())]
    drills  = load_drills()
    done    = drills_completed_today(drills)
    goal    = DAILY_DRILL_GOAL

    # Language sub-tabs (same pattern as the status-updates tabs). The count is
    # ACTIVE drills on that track, which is the thing worth knowing before
    # switching: it's how an unfinished series announces itself.
    def _lang_tab(key: str) -> str:
        s      = drill_lang(key)
        rows   = drills_in_language(drills, key)
        active = sum(1 for d in rows if d.get("status") != "complete")
        text   = esc(s.label) + (f" ({active} active)" if active else "")
        if key == lang:
            return f"<strong>{text}</strong>"
        qs = "code_drills" + ("" if key == DEFAULT_DRILL_LANGUAGE
                              else f"&view={key}")
        return f'<a href="/today?open={qs}">{text}</a>'

    parts.append('<div class="lk-views" style="margin-bottom:10px">'
                 + " · ".join(_lang_tab(k) for k in DRILL_LANGUAGES)
                 + '</div>')

    # Parts-completed-today meter (mirrors the applications meter). Counts
    # PARTS, not whole drills — one sitting is meant to earn the checkmark — and
    # counts them across ALL languages: a sitting is a sitting.
    met = done >= goal
    parts.append(
        f'<div class="notice {"notice-ok" if met else "notice-info"}" '
        f'style="margin-bottom:12px">Drill parts completed today: '
        f'<strong>{done}</strong> / {goal}{" · ✓ goal met" if met else ""}'
        f'<span style="color:#888"> · all languages</span></div>')

    cur = current_drill(drills, lang)

    # Every drill action posts the language along with the number, since the two
    # together identify a drill now.
    lang_field = f'<input type="hidden" name="language" value="{esc(lang)}">'

    # Generate button. A reroll replaces the current drill at the same number
    # only while none of its parts are banked; once a sitting is done,
    # generating starts a NEW drill instead (see drills.generate_drill).
    banked, total = drill_part_progress(cur) if cur else (0, 0)
    # Mirror drills.generate_drill: code written against this drill counts as
    # banked even before a part is ticked off, so the label never promises an
    # in-place reroll that would orphan the operator's file.
    cur_impl = (drill_impl_path(int(cur.get("number", 0)), lang)
                if cur else None)
    has_code = bool(cur_impl) and cur_impl.exists() and bool(strip_correct_code(
        cur_impl.read_text(encoding="utf-8", errors="replace")).strip())
    can_reroll = (bool(cur) and cur.get("status") == "active"
                  and banked == 0 and not has_code)
    gen_label  = (f"Regenerate Drill {cur.get('number')} prompt" if can_reroll
                  else f"Generate new {spec.label} drill prompt")
    gen_form = (
        '<form method="POST" action="/today/drill/generate" style="display:inline">'
        f'{lang_field}'
        f'<button class="btn btn-secondary" style="margin-top:0">'
        f'{esc(gen_label)}</button></form>')
    ide_form = (
        '<form method="POST" action="/today/drill/open-ide" style="display:inline">'
        f'{lang_field}'
        '<button class="btn btn-secondary" style="margin-top:0">'
        'Open manual-code-drills</button></form>')

    # A focus file aimed at a specific interview is invisible otherwise, and an
    # operator who forgot it exists would read its steer as the generator
    # misbehaving.
    focus_p = drill_focus_path(lang)
    if focus_p.is_file():
        parts.append(
            f'<div style="font-size:12px;color:#888;margin-bottom:10px">'
            f'Generation is focused by <code>profile/{esc(focus_p.name)}</code>'
            f' — delete or edit that file to change what these drills aim at.'
            f'</div>')

    if not cur:
        parts.append(
            f'<p class="section-placeholder">No {esc(spec.label)} drills yet. '
            f'Generate your first prompt — {esc(spec.label)} drills are numbered '
            f'on their own track, in '
            f'<code>{esc(spec.subdir)}/</code>.</p>'
            f'<div class="app-buttons" style="margin-top:10px">{gen_form}{ide_form}</div>')
        return "".join(parts)

    num      = cur.get("number")
    complete = cur.get("status") == "complete"
    part     = current_drill_part(cur)
    pnum     = int(part.get("part", 1))
    pdone    = part.get("status") == "complete"
    status_badge = ('<span class="app-status app-status-complete">complete</span>'
                    if complete else
                    '<span class="app-status app-status-applied">active</span>')

    parts.append(
        f'<div style="color:#888;font-size:12px;text-transform:uppercase;'
        f'letter-spacing:.04em">Current drill</div>'
        f'<h3 style="margin:2px 0 6px">Drill {num}: {esc(cur.get("title","?"))} '
        f'<span class="pf-badge">{esc(cur.get("language","java"))}</span> '
        f'{status_badge}</h3>')

    # Series stepper. Completed parts show their titles; the current part is
    # highlighted; later parts are numbers only — naming them would hand over
    # the gotcha ahead of time and put the whole series back in one sitting.
    if total > 1:
        steps = []
        for p in drill_parts(cur):
            i, t = int(p.get("part", 0)), esc(p.get("title", "") or "")
            if p.get("status") == "complete":
                steps.append(f'<span style="color:#2c974b">✓ {i}. {t}</span>')
            elif i == pnum:
                steps.append(f'<strong style="color:#0366d6">▶ {i}. {t}</strong>')
            else:
                steps.append(f'<span style="color:#bbb">{i}. not yet revealed</span>')
        parts.append(
            f'<div style="font-size:12px;margin:0 0 10px;line-height:1.7">'
            f'{" &nbsp;·&nbsp; ".join(steps)}</div>')

    # The premise + this part's prompt + the methods it adds, formatted as a
    # ready-to-paste class comment in the drill's own language, with a copy button.
    impl_p = drill_impl_path(int(num), lang)
    test_p = drill_test_path(int(num), lang)
    block  = drill_comment_block(cur, part)
    rows   = min(max(block.count("\n") + 1, 6), 30)
    where  = ("Paste this at the top of" if pnum == 1 else
              "Append this above the methods you add to")
    parts.append(
        f'<p style="font-size:12px;color:#888;margin:6px 0">{where} '
        f'<code>{esc(impl_p.name)}</code> — the prompt is the class description; '
        f'you decide the return types.</p>'
        f'<textarea id="drill-comment" readonly rows="{rows}" wrap="off" '
        f'style="width:100%;box-sizing:border-box;font-family:ui-monospace,'
        f'Consolas,monospace;font-size:12px;background:#f6f8fa;border:1px solid '
        f'#e1e4e8;border-radius:6px;padding:10px">{esc(block)}</textarea>'
        f'<button type="button" class="btn btn-secondary drill-copy" '
        f'data-target="drill-comment" style="margin-top:6px">'
        f'Copy prompt comment</button>'
        f'<script>(function(){{'
        f'var b=document.querySelector(".drill-copy");if(!b||b._bound)return;'
        f'b._bound=true;b.addEventListener("click",function(){{'
        f'var el=document.getElementById(b.getAttribute("data-target"));'
        f'if(!el)return;el.focus();el.select();'
        f'var ok=function(){{var o=b.textContent;b.textContent="Copied!";'
        f'setTimeout(function(){{b.textContent=o;}},1200);}};'
        f'if(navigator.clipboard&&navigator.clipboard.writeText)'
        f'{{navigator.clipboard.writeText(el.value).then(ok,function(){{'
        f'try{{document.execCommand("copy");ok();}}catch(e){{}}}});}}'
        f'else{{try{{document.execCommand("copy");ok();}}catch(e){{}}}}'
        f'}});}})();</script>')

    parts.append(_render_clarify_block(num, part, lang))

    # Where to write the attempt. All parts share one file — later parts extend
    # the class part 1 created rather than starting a new one.
    extend = ("" if pnum == 1 else
              " Keep extending the class you already wrote — same file.")
    parts.append(
        f'<p style="font-size:12px;color:#888;margin:6px 0">Implement '
        f'<code>{esc(impl_p.name)}</code> (class '
        f'<code>{esc(drill_class_name(int(num), lang))}</code>) and '
        f'<code>{esc(test_p.name)}</code> in '
        f'<code>{esc(str(impl_p.parent))}</code>, then check your work.'
        f'{extend} Budget about {DRILL_PART_TARGET_MINUTES} minutes for this '
        f'part — if it is running long, mark it complete and pick up the next '
        f'part tomorrow.</p>')

    # Actions: open IDE, review, complete, generate next. Review / solve /
    # complete are all scoped to the CURRENT part of the CURRENT language.
    part_field = (f'<input type="hidden" name="number" value="{num}">'
                  f'<input type="hidden" name="part" value="{pnum}">'
                  f'{lang_field}')
    # PRIMARY action: grade + reference answer + mark complete, one click. The
    # separate "mark complete" step was the one that got forgotten, leaving
    # parts open and under-counting the daily goal.
    finish_form = (
        '<form method="POST" action="/today/drill/finish" style="display:inline">'
        f'{part_field}'
        '<button class="btn" style="margin-top:0">'
        f'{"Finish part " + str(pnum) if total > 1 else "Finish drill"} '
        '— grade, answer &amp; complete</button></form>')
    # Secondary: grade WITHOUT finishing, for iterating on feedback before
    # committing the sitting.
    review_form = (
        '<form method="POST" action="/today/drill/review" style="display:inline">'
        f'{part_field}'
        '<button class="btn btn-secondary" style="margin-top:0">'
        'Grade only (keep working)</button></form>')

    parts.append('<div class="app-buttons" style="margin-top:10px">'
                 + (finish_form if not pdone else "") + ide_form + review_form
                 + gen_form + '</div>')

    # Once the last part is banked the series is done; the next generate takes
    # a fresh number.
    if complete:
        parts.append(
            f'<div class="notice notice-ok" style="margin-top:10px">Series '
            f'complete — all {total} part(s) of Drill {num} are done. Generate '
            f'a new drill when you are ready.</div>')

    # Latest review feedback for THIS part, if any.
    # Finishing a part advances the view to the NEXT part, which would hide the
    # grade just earned. So fall back to the most recently reviewed part when
    # the current one has no feedback of its own.
    fb_part = part if (part.get("feedback")) else _latest_reviewed_part(cur)
    fb = (fb_part.get("feedback") or []) if fb_part else []
    if fb:
        latest = fb[-1]
        fp     = int(fb_part.get("part", 1))
        scope  = (f" on part {fp}" if total > 1 else "")
        done   = (' <span class="app-status app-status-complete">completed</span>'
                  if fb_part is not part else "")
        # Undo for a mis-clicked Finish. Named with the part number because it
        # always targets the most recently completed part, and confirmed
        # because a stray click is precisely what it exists to repair.
        undo = ""
        if fb_part.get("status") == "complete":
            undo = (
                '<form method="POST" action="/today/drill/revert" '
                'style="display:inline;margin-left:8px" onsubmit="return confirm('
                f"'Undo the finish of part {fp}? Its grade, reference answer and "
                "last review are discarded and the part reopens. Your own code is "
                "not touched.');\">"
                f'<input type="hidden" name="number" value="{num}">'
                f'<input type="hidden" name="part" value="{fp}">'
                f'{lang_field}'
                '<button class="btn btn-secondary" style="margin-top:0;padding:1px 8px;'
                f'font-size:11px">Undo finish of part {fp}</button></form>')
        parts.append(
            f'<div style="font-size:13px;margin-top:12px"><strong>Feedback'
            f'{scope}</strong>{done} '
            f'<span style="color:#888">— {esc((latest.get("at") or "")[:16])} · '
            f'{len(fb)} review(s)</span>{undo}</div>'
            f'<div class="notice notice-info" style="white-space:pre-wrap;'
            f'margin-top:4px">{esc(latest.get("text",""))}</div>')
    if fb_part and fb_part.get("assessment"):
        parts.append(_render_assessment_html(fb_part["assessment"], lang))

    # Reference solution ("correct answer"), same fallback as the feedback so it
    # stays visible after finishing advances the view.
    sol_part = part if part.get("solution") else fb_part
    sol = sol_part.get("solution") if sol_part else None
    if sol:
        scope = (f" through part {int(sol_part.get('part', 1))}" if total > 1 else "")
        parts.append(
            f'<details style="margin-top:12px"><summary style="cursor:pointer;'
            f'font-size:13px"><strong>Correct answer{scope}</strong> '
            f'<span style="color:#888">— senior/staff reference · '
            f'{esc((sol.get("at") or "")[:16])} (try it yourself first)</span>'
            f'</summary>'
            f'<div class="notice notice-info" style="white-space:pre-wrap;'
            f'margin-top:6px;font-size:13px">{esc(sol.get("text",""))}</div>'
            f'</details>')

    parts.append(_render_proficiency_html(lang))
    return "".join(parts)


# ── Study drills: Algorithm + Interview sections ─────────────────────────────
#
# Two daily sections that sit right before Code drills. Their question banks are
# profile/algorithm_reference.md and profile/behavioral_reference.md; parsing,
# the daily pick, completions and the cached Claude explanation all live in
# scripts/study_drills.py. This block only renders and routes.

# /today section id -> study_drills kind key.
STUDY_SECTION_KINDS = {"algorithm_drills": "algorithm",
                       "interview_drills": "interview"}

_study_flash: dict[str, dict] = {}


def set_study_flash(kind: str, level: str, text: str) -> None:
    """One-shot flash for one study section. level: 'ok' | 'warn' | 'info'."""
    _study_flash[kind] = {"kind": level, "text": text}


def pop_study_flash(kind: str) -> dict | None:
    return _study_flash.pop(kind, None)


def esc_html(text) -> str:
    from html import escape
    return escape(str(text))


_MD_MARKER_RE = re.compile(r"\[(CONFIRM|FROM JD):[^\]]*\]")


def _study_inline(text: str) -> str:
    """Escape, then apply the few inline marks the reference docs use: `code`,
    **bold**, and the behavioral doc's fill-in markers ([CONFIRM: ...],
    [FROM JD: ...], STATUS: NEEDS STORY), which are highlighted so an
    unfinished answer can't be mistaken for a finished one."""
    from html import escape as esc
    out = esc(text, quote=False)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    out = _MD_MARKER_RE.sub(
        lambda m: f'<mark style="background:#fff3bf">{m.group(0)}</mark>', out)
    out = out.replace("STATUS: NEEDS STORY",
                      '<mark style="background:#ffd8a8">STATUS: NEEDS STORY</mark>')
    return out


def study_md_html(md: str) -> str:
    """Minimal markdown -> HTML for the reference docs and cached explanations:
    headings, paragraphs (hard-wrapped lines joined), bullet / numbered lists,
    fenced code. Lines opening with ``**`` start a new paragraph, because the
    behavioral doc puts each **Label:** on its own line with no blank between."""
    from html import escape as esc
    html: list[str] = []
    para: list[str] = []
    items: list[str] = []
    list_tag = ""

    def flush_para():
        if para:
            html.append(f'<p style="margin:6px 0">{_study_inline(" ".join(para))}</p>')
            para.clear()

    def flush_list():
        nonlocal list_tag
        if items:
            lis = "".join(f"<li>{_study_inline(i)}</li>" for i in items)
            html.append(f'<{list_tag} style="margin:6px 0 6px 20px;padding:0">'
                        f'{lis}</{list_tag}>')
            items.clear()
        list_tag = ""

    lines = md.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith("```"):
            flush_para()
            flush_list()
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith("```"):
                j += 1
            code = "\n".join(lines[i + 1:j])
            html.append('<pre style="background:#f6f8fa;border:1px solid #e1e4e8;'
                        'border-radius:6px;padding:8px;overflow-x:auto;'
                        f'font-size:12px">{esc(code)}</pre>')
            i = j + 1
            continue
        heading = re.match(r"^(#{2,4})\s+(.*)$", s)
        bullet  = re.match(r"^[-*]\s+(.*)$", s)
        number  = re.match(r"^\d+\.\s+(.*)$", s)
        if not s or s == "---":
            flush_para()
            flush_list()
        elif heading:
            flush_para()
            flush_list()
            html.append(f'<h4 style="margin:12px 0 4px">'
                        f'{_study_inline(heading.group(2))}</h4>')
        elif bullet or number:
            flush_para()
            tag = "ul" if bullet else "ol"
            if list_tag and list_tag != tag:
                flush_list()
            list_tag = tag
            items.append((bullet or number).group(1))
        elif items and line[:1] in (" ", "\t"):
            items[-1] += " " + s          # wrapped list item
        elif s.startswith("|"):
            flush_para()
            flush_list()
            html.append(f'<pre style="font-size:12px">{esc(s)}</pre>')
        else:
            flush_list()
            if s.startswith("**"):
                flush_para()
            para.append(s)
        i += 1
    flush_para()
    flush_list()
    return "".join(html)


def _study_meter(kind: str) -> str:
    k    = study_drills.study_kind(kind)
    done = study_drills.completed_today(kind)
    met  = done >= k.goal
    tail = (" · ✓ goal met — another one is below if you want to keep going"
            if met else "")
    return (f'<div class="notice {"notice-ok" if met else "notice-info"}" '
            f'style="margin-bottom:12px">{esc_html(k.label)}s completed today: '
            f'<strong>{done}</strong> / {k.goal}{tail}</div>')


def _study_action_form(kind: str, action: str, number: int, label: str,
                       secondary: bool = True, confirm: str = "") -> str:
    onsubmit = (f' onsubmit="return confirm(\'{esc_html(confirm)}\');"'
                if confirm else "")
    cls = "btn btn-secondary" if secondary else "btn"
    return (f'<form method="POST" action="/today/study/{kind}/{action}" '
            f'style="display:inline"{onsubmit}>'
            f'<input type="hidden" name="number" value="{number}">'
            f'<button class="{cls}" style="margin-top:0">{esc_html(label)}</button>'
            f'</form>')


def _study_undo_html(kind: str) -> str:
    """Undo for today's most recent completion — a mis-click is cheap to make."""
    rec = study_drills.last_completed_today(kind)
    if not rec:
        return ""
    n = int(rec.get("number", 0))
    return (f'<div style="font-size:12px;color:#888;margin-top:12px">'
            f'Last completed today: #{n} {esc_html(rec.get("title", ""))} '
            + _study_action_form(kind, "revert", n, f"Undo completion of #{n}",
                                 confirm=f"Undo today's completion of #{n}?")
            + '</div>')


def _missing_bank_html(kind: str) -> str:
    k = study_drills.study_kind(kind)
    return (f'<p class="section-placeholder">No items found in '
            f'<code>profile/{esc_html(k.reference.name)}</code>. Each item needs a '
            f'<code>## N. Title</code> heading.</p>')


_ALGO_EDITOR_JS = (
    '<script>(function(){'
    'var sel=document.getElementById("algo-lang");if(!sel||sel._bound)return;'
    'sel._bound=true;sel.addEventListener("change",function(){'
    'document.querySelectorAll(".algo-lang").forEach(function(d){'
    'd.hidden=d.getAttribute("data-lang")!==sel.value;});});'
    'document.querySelectorAll(".algo-code").forEach(function(t){'
    't.addEventListener("keydown",function(e){if(e.key!=="Tab")return;'
    'e.preventDefault();var s=t.selectionStart,en=t.selectionEnd;'
    't.value=t.value.slice(0,s)+"    "+t.value.slice(en);'
    't.selectionStart=t.selectionEnd=s+4;});});})();</script>')


def render_algorithm_body() -> str:
    """Algorithm drill: today's pattern as a question, an in-depth explanation
    (generated once per pattern, cached), an editor for the operator's own
    Java or Python solution, and the reference solutions + gotchas behind a
    reveal so they can attempt it first."""
    kind = "algorithm"
    out  = [_flash_notice_html(pop_study_flash(kind)), _study_meter(kind)]
    item = study_drills.current_item(kind)
    if not item:
        return "".join(out) + _missing_bank_html(kind)

    n     = item["number"]
    total = len(study_drills.reference_items(kind))
    split = study_drills.split_algorithm_item(item["body"])
    rec   = study_drills.get_record(kind, n)
    times = len(rec.get("completions") or [])
    before = f" · completed {times}x before" if times else ""

    out.append(
        f'<div style="color:#888;font-size:12px;text-transform:uppercase;'
        f'letter-spacing:.04em">Pattern {n} of {total}{before}</div>'
        f'<h3 style="margin:2px 0 6px">{esc_html(item["title"])}</h3>'
        f'<div style="font-size:14px">{study_md_html(split["prompt"])}</div>')

    # In-depth explanation: cached per pattern; a button generates it once.
    exp = rec.get("explanation") or {}
    if exp:
        stale_html = ""
        if study_drills.explanation_is_stale(rec, item):
            stale_html = (
                '<div class="notice notice-warn" style="margin:6px 0">This entry '
                'changed in the reference since the explanation was written. '
                + _study_action_form(kind, "explain", n, "Regenerate explanation")
                + '</div>')
        out.append(
            f'<details style="margin-top:12px"><summary style="cursor:pointer;'
            f'font-size:14px"><strong>How it works &amp; how to solve it</strong> '
            f'<span style="color:#888;font-size:12px">— in-depth explanation · '
            f'{esc_html((exp.get("at") or "")[:10])}</span></summary>'
            f'{stale_html}<div style="font-size:14px;margin-top:6px">'
            f'{study_md_html(exp.get("text", ""))}</div></details>')
    else:
        out.append(
            '<div style="margin-top:12px">'
            + _study_action_form(kind, "explain", n,
                                 "Generate in-depth explanation", secondary=False)
            + '<span style="font-size:12px;color:#888;margin-left:8px">One Sonnet '
              'call (~30s), cached for this pattern from then on.</span></div>')

    # Coding section: one textarea per language, switched by the select, so a
    # half-written Java answer survives a look at the Python one.
    attempts = rec.get("attempts") or {}
    last = max(attempts, key=lambda l: attempts[l].get("saved_at", ""),
               default=DEFAULT_DRILL_LANGUAGE)
    opts = "".join(
        f'<option value="{l}"{" selected" if l == last else ""}>'
        f'{esc_html(DRILL_LANGUAGES[l].label)}</option>' for l in DRILL_LANGUAGES)
    areas = []
    for l in DRILL_LANGUAGES:
        att   = attempts.get(l) or {}
        code  = att.get("code") or split["stubs"].get(l, "")
        saved = att.get("saved_at")
        when  = ("Saved " + esc_html(saved[:16].replace("T", " ")) + " UTC"
                 if saved else "Not saved yet")
        areas.append(
            f'<div class="algo-lang" data-lang="{l}"'
            f'{"" if l == last else " hidden"}>'
            f'<textarea name="code_{l}" rows="18" spellcheck="false" wrap="off" '
            f'class="algo-code" style="width:100%;box-sizing:border-box;'
            f'font-family:ui-monospace,Consolas,monospace;font-size:13px;'
            f'border:1px solid #e1e4e8;border-radius:6px;padding:10px;'
            f'tab-size:4">{esc_html(code)}</textarea>'
            f'<div style="font-size:11px;color:#888">{when}</div></div>')
    out.append(
        '<h4 style="margin:16px 0 6px">Your solution</h4>'
        f'<form method="POST" action="/today/study/{kind}/save">'
        f'<input type="hidden" name="number" value="{n}">'
        f'<label style="font-size:13px">Language '
        f'<select name="language" id="algo-lang">{opts}</select></label>'
        f'<div style="margin-top:6px">{"".join(areas)}</div>'
        '<div class="app-buttons" style="margin-top:8px">'
        '<button class="btn" name="action" value="complete" style="margin-top:0">'
        'Save &amp; mark complete</button>'
        '<button class="btn btn-secondary" name="action" value="save" '
        'style="margin-top:0">Save code</button></div></form>'
        + _ALGO_EDITOR_JS)

    # Reference answer, behind a reveal.
    sols = "".join(
        f'<div style="font-size:13px;margin-top:8px"><strong>'
        f'{esc_html(DRILL_LANGUAGES[l].label if l in DRILL_LANGUAGES else l)}'
        f'</strong></div>' + study_md_html(f"```{l}\n{code}\n```")
        for l, code in split["solutions"].items())
    out.append(
        '<details style="margin-top:14px"><summary style="cursor:pointer;'
        'font-size:14px"><strong>Reference solution, complexity &amp; gotchas'
        '</strong> <span style="color:#888;font-size:12px">— try it yourself '
        'first</span></summary>'
        f'{sols}<div style="font-size:14px">{study_md_html(split["notes"])}</div>'
        '</details>')

    out.append('<div class="app-buttons" style="margin-top:12px">'
               + _study_action_form(kind, "skip", n, "Skip to the next pattern")
               + '</div>')
    out.append(_study_undo_html(kind))
    return "".join(out)


def render_interview_body() -> str:
    """Interview drill: today's question with its model answer, read straight
    from the behavioral reference, and a single "reviewed" action."""
    kind = "interview"
    out  = [_flash_notice_html(pop_study_flash(kind)), _study_meter(kind)]
    item = study_drills.current_item(kind)
    if not item:
        return "".join(out) + _missing_bank_html(kind)
    n      = item["number"]
    total  = len(study_drills.reference_items(kind))
    times  = len(study_drills.get_record(kind, n).get("completions") or [])
    before = f" · reviewed {times}x before" if times else ""
    out.append(
        f'<div style="color:#888;font-size:12px;text-transform:uppercase;'
        f'letter-spacing:.04em">Question {n} of {total}{before}</div>'
        f'<h3 style="margin:2px 0 6px">{esc_html(item["title"])}</h3>'
        f'<div style="font-size:14px">{study_md_html(item["body"])}</div>'
        '<p style="font-size:12px;color:#888;margin-top:10px">Highlighted '
        'markers are details only you can fill in. Say the answer out loud once '
        'before marking it reviewed.</p>'
        '<div class="app-buttons" style="margin-top:8px">'
        + _study_action_form(kind, "complete", n, "Mark reviewed", secondary=False)
        + _study_action_form(kind, "skip", n, "Skip to the next question")
        + '</div>')
    out.append(_study_undo_html(kind))
    return "".join(out)


def render_section_body(sid: str, view: str = "default", cl_page: int = 1) -> str:
    # A single ``view`` query param is shared across sections; only the open
    # section interprets it (status_updates: active|ghosted; linkedin:
    # default|all|failing; code_drills: java|python). Each renderer treats
    # unrecognized values as its own default, so cross-section bleed is harmless.
    if sid == "status_updates":
        return render_status_updates_body(view)
    if sid == "crawl":
        return render_crawl_body()
    if sid == "linkedin_ingest":
        return render_linkedin_body(view)
    if sid == "cover_letters":
        return render_cover_letters_body(cl_page)
    if sid == "code_drills":
        return render_drills_body(view)
    if sid == "algorithm_drills":
        return render_algorithm_body()
    if sid == "interview_drills":
        return render_interview_body()
    return '<p class="section-placeholder">Section content arrives in a later phase.</p>'


RENDER_ROW_CAP = 60


def render_linkedin_body(view: str = "default") -> str:
    """
    view: 'default' | 'all' | 'failing'
        default — show passing rows after pre-filter has run, otherwise all
        all     — show every staged row regardless of pre-filter state
        failing — show only rows that failed pre-filter
    """
    from html import escape as esc

    parts = []

    # Rendered at the top unless it belongs to a row shown below; that's only
    # known once the visible rows are, so keep the slot and fill it later.
    flash     = pop_linkedin_flash()
    flash_idx = len(parts)
    parts.append(_flash_notice_html(flash))

    missing = linkedin_env_missing()
    if missing:
        names = ", ".join(missing)
        parts.append(
            '<div class="notice notice-warn">'
            f'Missing env var(s): <code>{esc(names)}</code>. '
            'For Gmail, generate an app password at '
            '<a href="https://myaccount.google.com/apppasswords" target="_blank">'
            'myaccount.google.com/apppasswords</a> and set '
            '<code>NEXTROLE_IMAP_HOST=imap.gmail.com</code>, '
            '<code>NEXTROLE_IMAP_USER</code>=your address, '
            '<code>NEXTROLE_IMAP_APP_PASSWORD</code>=the app password.'
            '</div>'
        )

    fetch_disabled = ' disabled title="Set IMAP env vars first"' if missing else ""
    view_field = f'<input type="hidden" name="view" value="{esc(view)}">'
    parts.append(
        '<div class="linkedin-actions">'
        '<form method="POST" action="/today/linkedin/fetch" style="display:inline">'
        f'{view_field}'
        f'<button class="btn btn-primary" style="margin-top:0"{fetch_disabled}>'
        'Fetch LinkedIn alerts</button>'
        '</form>'
        '<form method="POST" action="/today/linkedin/prefilter" style="display:inline">'
        f'{view_field}'
        '<button class="btn btn-secondary" style="margin-top:0">Run pre-filter</button>'
        '</form>'
        '</div>'
    )
    parts.append(render_bookmarklet_install())

    staged = load_staged_emails()
    if not staged:
        parts.append(
            '<p class="section-placeholder">'
            'No staged jobs. Click <strong>Fetch LinkedIn alerts</strong> to pull '
            'unread emails from senders in <code>data/email_config.json</code>.'
            '</p>'
        )
        return "\n".join(parts)

    has_filter_run = any("_prefilter_pass" in r for r in staged)
    n_pass         = sum(1 for r in staged if r.get("_prefilter_pass") is True)
    n_fail         = sum(1 for r in staged if r.get("_prefilter_pass") is False)
    n_unfiltered   = sum(1 for r in staged if "_prefilter_pass" not in r)

    summary_bits = [f"{len(staged)} total"]
    if has_filter_run:
        summary_bits.append(f"<strong>{n_pass} passing</strong>")
        summary_bits.append(f"{n_fail} failing")
        if n_unfiltered:
            summary_bits.append(f"{n_unfiltered} unfiltered")
    summary = " · ".join(summary_bits)

    if has_filter_run:
        view_links = []
        for label, vname in (("Passing", "default"), ("Failing", "failing"), ("All", "all")):
            if vname == view or (view == "default" and vname == "default"):
                view_links.append(f'<strong>{label}</strong>')
            else:
                qs = "linkedin_ingest"
                if vname != "default":
                    qs += f"&view={vname}"
                view_links.append(f'<a href="/today?open={qs}">{label}</a>')
        view_html = " · ".join(view_links)
    else:
        view_html = ""

    bulk_html = ""
    if has_filter_run and n_fail > 0:
        bulk_html = (
            '<form method="POST" action="/today/linkedin/discard_failing" '
            f'onsubmit="return confirm(\'Discard {n_fail} failing row(s)?\')" '
            'style="display:inline;margin-left:auto">'
            f'<input type="hidden" name="view" value="{esc(view)}">'
            f'<button class="btn btn-secondary" style="margin-top:0;font-size:11px;padding:4px 10px">'
            f'Discard {n_fail} failing</button>'
            '</form>'
        )

    parts.append(
        '<div class="staged-summary">'
        f'<span class="staged-count">{summary}</span>'
        f'{("&nbsp;&nbsp;|&nbsp;&nbsp;" + view_html) if view_html else ""}'
        f'{bulk_html}'
        '</div>'
    )

    if view == "all":
        visible = list(staged)
    elif view == "failing":
        visible = [r for r in staged if r.get("_prefilter_pass") is False]
    else:  # default
        if has_filter_run:
            visible = [r for r in staged if r.get("_prefilter_pass") is not False]
        else:
            visible = list(staged)

    if not visible:
        parts.append('<p class="section-placeholder">Nothing to show in this view.</p>')
        return "\n".join(parts)

    # Newest alert first. Sorted before the cap so a long list shows the newest
    # rows, not the oldest. Stable, so jobs from one alert keep the email's order.
    visible.sort(key=staged_sort_key, reverse=True)

    capped  = visible[:RENDER_ROW_CAP]
    overage = len(visible) - len(capped)

    top_flash, row_flash = split_row_flash(
        flash, {f"row-{r.get('staging_id', '')}" for r in capped})
    parts[flash_idx] = _flash_notice_html(top_flash)

    parts.append(
        '<div id="nr-jd-arrived" class="notice notice-info" style="display:none">'
        'A JD arrived from the bookmarklet. <a href="javascript:location.reload()">'
        'Reload</a> to see it (not done automatically while you were typing).</div>')
    parts.append('<div class="staged-list">')
    for row in capped:
        notice = ""
        if row_flash and row_flash.get("anchor") == f"row-{row.get('staging_id', '')}":
            notice = _flash_notice_html(row_flash, inline=True)
        parts.append(render_staged_row(row, view, notice=notice))
    parts.append('</div>')

    if overage > 0:
        parts.append(
            f'<p style="color:#888;font-size:11px;margin-top:8px">'
            f'Showing first {len(capped)} of {len(visible)} rows. '
            f'Discard, ingest, or pre-filter further to see the rest.'
            '</p>'
        )

    parts.append("""
<script>
(function () {
  var SCROLL_KEY = 'li_scroll';

  // Restore scroll position after a LinkedIn action reloads the page, so acting
  // on a row (Ingest / Discard / Fetch JD / bulk discard) keeps you where you
  // were instead of jumping to the top. Runs even when the acted-on row was
  // removed (the browser clamps to the new document height). The redirect also
  // preserves the active view (Passing/Failing/All) server-side, so the list
  // content matches the saved position.
  try {
    var y = sessionStorage.getItem(SCROLL_KEY);
    if (y !== null) {
      sessionStorage.removeItem(SCROLL_KEY);
      window.scrollTo(0, parseInt(y, 10) || 0);
    }
  } catch (e) {}

  // Save scroll position on submit of any LinkedIn action form.
  document.querySelectorAll('form[action^="/today/linkedin/"]').forEach(function (f) {
    f.addEventListener('submit', function () {
      try { sessionStorage.setItem(SCROLL_KEY, String(window.scrollY)); } catch (e) {}
    });
  });

  // 3s submit-debounce on staged-row forms — guards against double-clicks on
  // Fetch JD / Ingest / Discard while the server is still processing the first.
  document.querySelectorAll('.staged-form').forEach(function (f) {
    f.addEventListener('submit', function () {
      var btns = f.querySelectorAll('button');
      setTimeout(function () { btns.forEach(function (b) { b.disabled = true; }); }, 0);
      setTimeout(function () {
        btns.forEach(function (b) {
          // A button still counting down a 429 cooldown stays locked.
          if (!b.hasAttribute('data-cooldown')) { b.disabled = false; }
        });
      }, 3000);
    });
  });

  // "open ↗" opens LinkedIn with window.open, not a plain target=_blank link:
  // a script-opened tab may be closed by script, which is what lets the
  // bookmarklet's result page close itself. noopener keeps LinkedIn from
  // reaching back into this page.
  document.querySelectorAll('a[data-nr-open]').forEach(function (a) {
    a.addEventListener('click', function (e) {
      e.preventDefault();
      window.open(a.href, '_blank', 'noopener');
    });
  });

  // The bookmarklet's result page announces each save. Refresh to show the JD
  // (scroll position is restored above) -- unless you're typing in a field,
  // where a reload would lose your edits; then just say a JD arrived.
  try {
    new BroadcastChannel('nextrole-linkedin').onmessage = function () {
      var el = document.activeElement;
      if (el && (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT')) {
        var b = document.getElementById('nr-jd-arrived');
        if (b) { b.style.display = 'block'; }
        return;
      }
      try { sessionStorage.setItem(SCROLL_KEY, String(window.scrollY)); } catch (e) {}
      location.reload();
    };
  } catch (e) {}

  // Post-429 cooldown: tick each greyed-out Fetch JD button (only rows that
  // got a 429) down to zero, then unlock it. Each button has its own deadline,
  // computed from its seconds-remaining at load.
  document.querySelectorAll('button[data-cooldown]').forEach(function (b) {
    var deadline = Date.now() + parseInt(b.getAttribute('data-cooldown'), 10) * 1000;
    var tick = function () {
      var left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      if (left > 0) {
        b.textContent = 'Fetch JD (' + Math.floor(left / 60) + ':' +
                        String(left % 60).padStart(2, '0') + ')';
        setTimeout(tick, 1000);
      } else {
        b.textContent = 'Fetch JD';
        b.removeAttribute('data-cooldown');
        b.classList.remove('fetch-cooldown');
        b.disabled = false;
        b.removeAttribute('title');
      }
    };
    tick();
  });
})();
</script>
""")

    return "\n".join(parts)


def render_staged_row(row: dict, view: str = "default", notice: str = "") -> str:
    from html import escape as esc

    sid       = esc(row.get("staging_id", ""))
    company   = esc(row.get("company", ""))
    title     = esc(row.get("title", ""))
    location  = esc(row.get("location", ""))
    apply_url = esc(row.get("apply_url", ""))
    subject   = esc(row.get("source_subject", ""))[:120]
    jd_text   = row.get("jd_text", "") or ""

    alert_label = esc(staged_alert_label(row))
    alert_badge = f'<span class="staged-alert-date">{alert_label}</span>' if alert_label else ""

    pf_pass   = row.get("_prefilter_pass")
    pf_reason = esc(str(row.get("_prefilter_reason", "")))[:80]
    if pf_pass is True:
        pf_badge = f'<span class="pf-badge pf-pass">✓ {pf_reason}</span>'
    elif pf_pass is False:
        pf_badge = f'<span class="pf-badge pf-fail">✗ {pf_reason}</span>'
    else:
        pf_badge = ""

    if jd_text and len(jd_text) >= MIN_JD_LENGTH:
        jd_label    = f'Job description <span class="jd-status jd-ok">{len(jd_text)} chars — review and edit if needed</span>'
        jd_textarea = f'<textarea name="jd_text" rows="8">{esc(jd_text)}</textarea>'
        fetch_jd_btn = ""
    else:
        jd_label = (
            'Job description <span class="jd-status jd-empty">empty — '
            'click <strong>Fetch JD</strong> to auto-load, or paste manually</span>'
        )
        jd_textarea = (
            f'<textarea name="jd_text" rows="6" '
            f'placeholder="Paste JD here, or click Fetch JD. {MIN_JD_LENGTH}+ chars required."></textarea>'
        )
        left = linkedin_cooldown_remaining(row.get("staging_id", ""))
        if left:
            # Greyed out with a live countdown; the page script re-enables it
            # at zero. data-cooldown carries seconds REMAINING, not a deadline,
            # so the browser's clock never has to agree with the server's.
            fetch_jd_btn = (
                '<button class="btn-mini fetch-cooldown" type="submit" '
                'formaction="/today/linkedin/fetchjd" formnovalidate disabled '
                f'data-cooldown="{left}" '
                'title="LinkedIn rate-limited the last fetch of this job (429)">'
                f'Fetch JD ({_fmt_countdown(left)})</button>'
            )
        else:
            fetch_jd_btn = (
                '<button class="btn-mini" type="submit" '
                'formaction="/today/linkedin/fetchjd" '
                'formnovalidate>Fetch JD</button>'
            )

    return f"""
    <div class="staged-row" id="row-{sid}">
      <form method="POST" action="/today/linkedin/ingest" class="staged-form">
        <input type="hidden" name="staging_id" value="{sid}">
        <input type="hidden" name="view" value="{esc(view)}">
        <div class="staged-row-head">{pf_badge}{alert_badge}</div>
        <div class="staged-grid">
          <div>
            <label>Company</label>
            <input name="company" value="{company}">
          </div>
          <div>
            <label>Title</label>
            <input name="title" value="{title}">
          </div>
          <div>
            <label>Location</label>
            <input name="location" value="{location}">
          </div>
          <div>
            <label>Posted</label>
            <input name="posted" placeholder="YYYY-MM-DD (optional)">
          </div>
        </div>
        <label>Apply URL <a href="{apply_url}" target="_blank" class="apply-link" data-nr-open>open ↗</a></label>
        <input name="apply_url" value="{apply_url}">
        <label>{jd_label}</label>
        {jd_textarea}
        {notice}
        <div class="staged-actions">
          <button class="btn btn-primary" style="margin-top:0">Ingest</button>
          {fetch_jd_btn}
          <button class="btn btn-secondary" formaction="/today/linkedin/discard" style="margin-top:0">Discard</button>
          <span class="staged-source">from: {subject}</span>
        </div>
      </form>
    </div>
    """


def render_crawl_body() -> str:
    from html import escape as esc
    s     = crawl_status_payload()
    state = s["state"]

    if state == "idle":
        return (
            '<form method="POST" action="/today/crawl/start">'
            '<button class="btn btn-primary" style="margin-top:0">Run crawl</button>'
            '</form>'
        )

    if state == "running":
        badge = '<span class="crawl-badge crawl-badge-running">Running…</span>'
    elif state == "done":
        n     = s["ingested"] or 0
        badge = f'<span class="crawl-badge crawl-badge-done">✓ {n} new job{"" if n == 1 else "s"} ingested</span>'
    else:  # error
        err   = esc(s["error"] or "see output")
        badge = f'<span class="crawl-badge crawl-badge-error">✗ {err}</span>'

    elapsed = f'<span class="crawl-elapsed">{s["elapsed_s"] or 0}s</span>'
    tail    = "\n".join(s["tail"]) or "(no output yet)"
    pre     = f'<pre class="crawl-tail">{esc(tail)}</pre>'

    rerun = ""
    if state in ("done", "error"):
        rerun = (
            '<form method="POST" action="/today/crawl/start" style="margin-top:10px">'
            '<button class="btn btn-secondary" style="margin-top:0">Run again</button>'
            '</form>'
        )

    poll_js = ""
    if state == "running":
        poll_js = """
<script>
(function () {
  var el = document.getElementById('crawl-section-status');
  if (!el) return;
  function poll() {
    fetch('/today/crawl/status')
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (j.state !== 'running') { window.location.reload(); return; }
        var t = el.querySelector('.crawl-elapsed');
        if (t) t.textContent = (j.elapsed_s || 0) + 's';
        var pre = el.querySelector('.crawl-tail');
        if (pre) pre.textContent = (j.tail || []).join('\\n') || '(no output yet)';
        setTimeout(poll, 2000);
      })
      .catch(function () { setTimeout(poll, 4000); });
  }
  setTimeout(poll, 2000);
})();
</script>"""

    return (
        f'<div id="crawl-section-status" data-state="{state}">'
        f'<div class="crawl-status">{badge}{elapsed}</div>'
        f'{pre}{rerun}{poll_js}'
        f'</div>'
    )


def render_status_updates_body(view: str = "active") -> str:
    """Status-updates section with two sub-tabs:
        active  — applications still awaiting a real response (excludes ghosted)
        ghosted — applications auto-flipped to 'ghosted' (no response past
                  GHOSTED_DAYS); these auto-convert to rejections after
                  GHOSTED_REJECTED_DAYS. Surfaced separately so the main list
                  stays focused on live applications.
    Terminal outcomes (rejected / offer / withdrawn) never appear here.
    """
    apps = load_applications()

    inbox_block = render_inbox_matches_block(apps)

    active  = [a for a in apps
               if a.get("status") not in ("rejected", "offer", "withdrawn", "ghosted")]
    ghosted = [a for a in apps if a.get("status") == "ghosted"]

    is_ghosted_view = (view == "ghosted")
    shown = ghosted if is_ghosted_view else active
    shown.sort(key=lambda a: a.get("date_applied", ""))

    # Sub-tab links (mirror the LinkedIn section's view links).
    def _tab(label: str, vname: str, count: int) -> str:
        active_tab = (vname == "ghosted") == is_ghosted_view
        text = f"{label} ({count})"
        if active_tab:
            return f"<strong>{text}</strong>"
        qs = "status_updates" + ("" if vname == "active" else f"&view={vname}")
        return f'<a href="/today?open={qs}">{text}</a>'

    tabs = (
        '<div class="lk-views" style="margin-bottom:10px">'
        + " · ".join([_tab("Active", "active", len(active)),
                      _tab("Ghosted", "ghosted", len(ghosted))])
        + '</div>'
    )

    if not shown:
        empty = ("No ghosted applications." if is_ghosted_view
                 else "No applications need check-in.")
        return inbox_block + tabs + f'<p style="color:#888;font-size:13px">{empty}</p>'

    note = ""
    if is_ghosted_view:
        note = (
            '<p style="color:#888;font-size:12px;margin:0 0 8px">'
            'No response past the ghost threshold. These auto-convert to a '
            'rejection (reason: ghosted) once they pass '
            f'{GHOSTED_REJECTED_DAYS} days since applied.</p>'
        )

    rows = "".join(render_app_row(a) for a in shown)
    return inbox_block + tabs + note + f'<div class="app-list">{rows}</div>'


def render_inbox_matches_block(apps: list[dict]) -> str:
    """Top-of-section panel: a 'Scan inbox' button plus any staged rejection /
    interview emails detected by scripts/inbox_scan.py, each with one-click
    Apply (reuses the manual status pipeline) / Dismiss. Staged suggestions
    only — applying is always an explicit operator action."""
    from html import escape as esc

    parts = []

    flash     = pop_inbox_flash()
    flash_idx = len(parts)
    parts.append(_flash_notice_html(flash))

    missing = linkedin_env_missing()
    scan_disabled = ' disabled title="Set IMAP env vars first"' if missing else ""
    parts.append(
        '<div class="linkedin-actions" style="margin-bottom:10px">'
        '<form method="POST" action="/today/inbox/scan" style="display:inline">'
        f'<button class="btn btn-secondary" style="margin-top:0"{scan_disabled}>'
        'Scan inbox for replies</button>'
        '</form>'
        '<span class="section-placeholder" style="font-style:normal">'
        'Detects rejections &amp; interview requests from the last '
        f'{INBOX_SCAN_WINDOW_DAYS} days and matches them to your open applications.'
        '</span>'
        '</div>'
    )

    if missing:
        parts.append(
            '<div class="notice notice-warn">'
            f'Inbox scan needs the same IMAP env vars as LinkedIn ingest: '
            f'<code>{esc(", ".join(missing))}</code>.</div>'
        )

    matches = load_inbox_matches()
    # Only surface matches whose application is still open (skip any that were
    # resolved via another path since the scan). Compare against live statuses.
    app_by_id = {a.get("application_id"): a for a in apps}
    live = []
    for m in matches:
        a = app_by_id.get(m.get("application_id"))
        if a and a.get("status") not in ("rejected", "offer", "withdrawn"):
            live.append(m)

    if not live:
        return "".join(parts)

    # Needs-reply rows first: they're the only ones waiting on the operator to
    # write something, and a question buried under a dozen click-to-log
    # rejections is exactly how one gets missed.
    live.sort(key=lambda m: 0 if m.get("email_status") == "needs_reply" else 1)
    n_reply = sum(1 for m in live if m.get("email_status") == "needs_reply")

    top_flash, row_flash = split_row_flash(
        flash, {f"match-{m.get('match_id', '')}" for m in live})
    parts[flash_idx] = _flash_notice_html(top_flash)

    def _match_notice(m: dict) -> str:
        if row_flash and row_flash.get("anchor") == f"match-{m.get('match_id', '')}":
            return _flash_notice_html(row_flash, inline=True)
        return ""

    rows = "".join(
        render_inbox_match_row(m, (app_by_id.get(m.get("application_id")) or {}).get("status"),
                               notice=_match_notice(m))
        for m in live)
    reply_note = (f' <strong>{n_reply}</strong> need a reply from you.'
                  if n_reply else '')
    parts.append(
        f'<div class="notice notice-info" style="margin-bottom:8px">'
        f'<strong>{len(live)}</strong> inbox match(es) detected — review and apply.'
        f'{reply_note}'
        f'</div>'
        f'<div class="app-list">{rows}</div>'
    )
    return "".join(parts)


def render_inbox_match_row(m: dict, current_status: str | None = None,
                           notice: str = "") -> str:
    from html import escape as esc
    company  = esc(m.get("company_name", "?"))[:30]
    title    = esc(m.get("title", ""))[:60]
    subject  = esc(m.get("subject", ""))[:90]
    from_a   = esc(m.get("from_addr", ""))[:70]
    evidence = esc(m.get("evidence", ""))
    received = esc(m.get("received", "") or "")
    match_id = esc(m.get("match_id", ""))

    # Resolve the email signal against the application's live status.
    status, reason = inbox_match_suggestion(m, current_status)
    action   = inbox_suggestion_action(status, reason)
    # needs_reply resolves to no status on purpose — a recruiter's question is
    # engagement, not a screen. It gets its own label and badge so it doesn't
    # render as a generic "Update" with no button and read like a dead row.
    if m.get("email_status") == "needs_reply":
        sug_label = "Needs reply"
        sug_cls   = "pf-badge inbox-needs-reply"
    elif status == "rejected":
        sug_label = REJECTION_REASONS.get(reason or "", "Rejection")
        sug_cls   = f"app-status-{status}"
    else:
        sug_label = _INBOX_SUGGESTION_LABELS.get(status or "", "Update")
        sug_cls   = f"app-status-{status}" if status else "pf-badge"
    # A question is from a person, so show who — "David Mullen" beats an address.
    if m.get("email_status") == "needs_reply" and m.get("from_name"):
        from_a = esc(m.get("from_name"))[:70]

    apply_btn = ""
    if action:
        apply_btn = (
            '<form method="POST" action="/today/inbox/apply" style="display:inline">'
            f'<input type="hidden" name="match_id" value="{match_id}">'
            f'<button class="btn-status" type="submit">Apply: {esc(sug_label)}</button>'
            '</form>'
        )

    meta_bits = " · ".join(x for x in (f"from {from_a}", received) if x)
    return f"""
    <div class="app-row" id="match-{match_id}">
      <div class="app-meta">
        <span class="app-company">{company}</span>
        <span class="app-title">{title}</span>
        <span class="app-status {sug_cls}">{esc(sug_label)}</span>
      </div>
      <div style="font-size:12px;color:#555;margin:2px 0 4px">
        <span style="color:#888">{meta_bits}</span><br>
        <strong>Subject:</strong> {subject}
        {f'<br><em>“{evidence}”</em>' if evidence else ''}
      </div>
      {notice}
      <div class="app-buttons">
        {apply_btn}
        <form method="POST" action="/today/inbox/dismiss" style="display:inline">
          <input type="hidden" name="match_id" value="{match_id}">
          <button class="btn-status" type="submit">Dismiss</button>
        </form>
      </div>
    </div>
    """


def render_app_row(app: dict) -> str:
    from html import escape as esc
    company    = esc(app.get("company_name", "?"))[:30]
    title      = esc(app.get("title", ""))[:60]
    applied    = app.get("date_applied", "")
    days_label = f"Applied {days_since_iso(applied)}d ago" if applied else "Applied —"
    status     = app.get("status", "applied")
    status_lbl = status.replace("_", " ")
    app_id     = esc(app.get("application_id", ""))

    return f"""
    <div class="app-row">
      <div class="app-meta">
        <span class="app-company">{company}</span>
        <span class="app-title">{title}</span>
        <span class="app-applied">{days_label}</span>
        <span class="app-status app-status-{status}">{status_lbl}</span>
      </div>
      <form method="POST" action="/today/status" class="app-buttons">
        <input type="hidden" name="app_id" value="{app_id}">
        <button class="btn-status" type="submit" name="action" value="recruiter_screen">Recruiter screen</button>
        <button class="btn-status" type="submit" name="action" value="interview">Interview request</button>
        <button class="btn-status" type="submit" name="action" value="rejected_generic">Rejected (generic)</button>
        <button class="btn-status" type="submit" name="action" value="rejected_position_filled">Rejected (position filled)</button>
        <button class="btn-status" type="submit" name="action" value="rejected_interview_failed">Rejected (interview failed)</button>
        <button class="btn-status" type="submit" name="action" value="offer">Offer</button>
        <button class="btn-status" type="submit" name="action" value="withdrawn">Withdrawn</button>
        <button class="btn-status btn-status-undo" type="submit" name="action" value="revert"
                title="Mis-clicked Mark Applied? Deletes this application and returns the job to the pipeline.">Not applied (undo)</button>
      </form>
    </div>
    """


def render_cover_letters_body(cl_page: int = 1) -> str:
    """
    Cover letters & apply section. Eligible rows in apply_queue_order, shown
    CL_RENDER_CAP per page (``cl_page`` is 1-based and clamped to the valid range;
    Prev/Next links page through the full queue). Each row has state-dependent
    buttons:

      active (CL not yet generated):
        [Generate CL]  [Open Apply]  [Mark Applied]  [Archive]

      cover_letter_ready (CL generated):
        [Open]  [Copy Path]  [Open Apply]  [Regenerate]  [Mark Applied]  [Archive]
    """
    from html import escape as esc

    parts = []

    # Both flashes render at the top unless they belong to a queue row on this
    # page; that's only known once the page's rows are, so fill the slot later.
    flashes   = [pop_cl_flash(), pop_research_flash()]
    flash_idx = len(parts)
    parts.append("".join(_flash_notice_html(f) for f in flashes))

    # Applications-sent-today meter. Counted from application_tracker
    # (date_applied == today) so it resets daily; hitting DAILY_APPLICATION_GOAL
    # auto-earns this section's green checkmark (see section_done).
    apps_today = applications_today_count()
    goal       = DAILY_APPLICATION_GOAL
    goal_met   = apps_today >= goal
    fill_pct   = min(100, int(apps_today / goal * 100)) if goal else 0
    meter_cls  = "apps-goal-met" if goal_met else ""
    goal_tag   = ' <span class="apps-goal-check">✓ goal met</span>' if goal_met else ""
    parts.append(
        f'<div class="apps-goal {meter_cls}">'
        f'<span class="apps-goal-label">Applications sent today: '
        f'<strong>{apps_today}</strong> / {goal}{goal_tag}</span>'
        f'<span class="progress-bar"><span class="progress-fill" '
        f'style="width:{fill_pct}%"></span></span>'
        f'</div>'
    )

    jobs     = load_pipeline()
    co_by_id = load_companies_by_id()
    apps     = load_applications()

    holds    = load_json(COMPANY_HOLDS_PATH)

    # Status-side eligibility (job has not yet been applied/archived).
    raw_eligible = [
        j for j in jobs
        if j.get("pipeline_status") in ("active", "cover_letter_ready")
    ]

    # Company-side eligibility (≤ MAX_ACTIVE_APPS_PER_COMPANY in-flight at
    # the company). The rule lives in config.company_block_reason — do not
    # reimplement it here. See SCORING/COMPANY-FILTER SSOT banners in
    # scripts/config.py.
    eligible     = []
    suppressed   = 0
    sup_applied  = 0
    for j in raw_eligible:
        if company_block_reason(j.get("company_id"), apps, holds):
            suppressed += 1
            continue
        # Gov-screen fail (tier_a / defense entanglement) is hidden too, same
        # apply-time handling as the company throttle. SSOT: config.
        if gov_screen_block_reason(j, co_by_id.get(j.get("company_id"))):
            suppressed += 1
            continue
        # Already applied to this role under some other listing. Counted apart
        # from the throttle because it's the one an operator most often wants
        # to inspect — employers re-list the same opening under fresh URLs, and
        # a re-post outranks the copy that was applied to. SSOT: config.
        if already_applied_block_reason(j, apps):
            sup_applied += 1
            continue
        eligible.append(j)
    # Order via the apply-queue SSOT: ranked by the gov-screen-adjusted score
    # (flag roles take the penalty), then country quotas bubble the day's target
    # mix to the head. The row still DISPLAYS the pure composite via job_score.
    # SSOT: config.apply_queue_order (do not sort by apply_rank_score here).
    eligible = apply_queue_order(eligible, co_by_id)

    # Named, not just counted: this one is dated, and you may want to know when
    # the company comes back.
    running = sorted(active_company_holds(holds), key=lambda h: h["until"])
    if running:
        parts.append(
            '<div class="staged-summary"><span class="staged-count">'
            'Hidden by the employer\'s application limit: '
            + ", ".join(f'{esc(h.get("company_name") or "?")} until {esc(h["until"])}'
                        for h in running)
            + '</span></div>'
        )

    if not eligible:
        parts.append(
            '<p class="section-placeholder">'
            'No eligible jobs in the pipeline. Run the crawl or LinkedIn ingest to add some.'
            '</p>'
        )
        return "\n".join(parts)

    n_pages = max(1, -(-len(eligible) // CL_RENDER_CAP))
    cl_page = min(max(1, cl_page), n_pages)
    start   = (cl_page - 1) * CL_RENDER_CAP
    visible = eligible[start:start + CL_RENDER_CAP]
    # Actions on a later page return to that page; page 1 keeps the plain
    # /today redirect it always had.
    row_return_to = f"/today?open=cover_letters&page={cl_page}" if cl_page > 1 else ""

    n_ready = sum(1 for j in eligible if j.get("pipeline_status") == "cover_letter_ready")
    n_new   = len(eligible) - n_ready
    suppressed_html = (
        f' · <span class="staged-count">{suppressed} suppressed '
        f'(≥{MAX_ACTIVE_APPS_PER_COMPANY} active apps at company / employer limit / gov screen)</span>'
        if suppressed else ''
    )
    applied_html = (
        f' · <span class="staged-count">{sup_applied} hidden '
        f'(already applied to that role)</span>'
        if sup_applied else ''
    )
    parts.append(
        '<div class="staged-summary">'
        f'<span class="staged-count">{n_new} need CL · {n_ready} CL ready to apply · {len(eligible)} eligible</span>'
        f'{suppressed_html}'
        f'{applied_html}'
        '</div>'
    )

    comp_by_job = load_comp_estimates_by_job()

    pager_html = render_cl_pager(cl_page, n_pages, start, len(visible), len(eligible))
    parts.append(pager_html)
    row_anchors = {f"cl-{j.get('job_id', '')}" for j in visible}
    top_html, row_flashes = "", []
    for f in flashes:
        top, inline = split_row_flash(f, row_anchors)
        top_html += _flash_notice_html(top)
        if inline:
            row_flashes.append(inline)
    parts[flash_idx] = top_html

    parts.append('<div class="cl-list">')
    for job in visible:
        anchor = f"cl-{job.get('job_id', '')}"
        notice = "".join(_flash_notice_html(f, inline=True)
                         for f in row_flashes if f.get("anchor") == anchor)
        parts.append(render_cl_row(job, co_by_id, comp_by_job.get(job.get("job_id", "")), apps,
                                   return_to=row_return_to, notice=notice))
    parts.append('</div>')
    parts.append(pager_html)

    # Clipboard handler + form-submit debounce. Wrapped in an IIFE to avoid
    # leaking globals; re-attaches every render since the page reloads on each form post.
    parts.append("""
<script>
(function () {
  document.querySelectorAll('.cl-copy-path').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var p = btn.getAttribute('data-path') || '';
      if (!p) return;
      navigator.clipboard.writeText(p).then(function () {
        var orig = btn.textContent;
        btn.textContent = 'Copied!';
        setTimeout(function () { btn.textContent = orig; }, 1000);
      }, function () {
        btn.textContent = 'Copy failed';
        setTimeout(function () { btn.textContent = 'Copy Path'; }, 1500);
      });
    });
  });
  document.querySelectorAll('.snippet-copy').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var sel = btn.getAttribute('data-target');
      var el  = sel ? document.getElementById(sel) : null;
      if (!el) return;
      var text = (el.value !== undefined) ? el.value : el.textContent;
      var ok = function () {
        var orig = btn.textContent;
        btn.textContent = 'Copied!';
        btn.classList.add('copied');
        setTimeout(function () {
          btn.textContent = orig;
          btn.classList.remove('copied');
        }, 1200);
      };
      var fail = function () {
        var orig = btn.textContent;
        btn.textContent = 'Copy failed';
        setTimeout(function () { btn.textContent = orig; }, 1500);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(ok, fail);
      } else { fail(); }
    });
  });
  document.querySelectorAll('.cl-form').forEach(function (f) {
    f.addEventListener('submit', function () {
      var btns = f.querySelectorAll('button[type=submit]');
      setTimeout(function () { btns.forEach(function (b) { b.disabled = true; }); }, 0);
      // Generate CL / comp estimate take ~30s; leave buttons disabled longer.
      setTimeout(function () { btns.forEach(function (b) { b.disabled = false; }); }, 60000);
    });
  });
})();
</script>
""")

    return "\n".join(parts)


def _fmt_currency(value, currency: str) -> str:
    if value is None:
        return ""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return ""
    return f"{currency} {n:,}"


_COMP_BADGE_CLASS = {
    "Expected":      "comp-badge-expected",
    "Possible":      "comp-badge-possible",
    "Stated-in-JD":  "comp-badge-statedinjd",
    "Unusual":       "comp-badge-unusual",
}


def render_comp_panel(comp_record: dict, job_id: str) -> str:
    """Render the inline compensation-estimate panel for one job row."""
    from html import escape as esc

    est       = comp_record.get("estimate", {}) or {}
    currency  = est.get("currency", "USD")
    base      = est.get("base", {}) or {}
    confidence = est.get("confidence", "")
    reasoning = est.get("reasoning", "") or ""

    bonus_specs = [
        # (key,             label,            target field name,  short suffix)
        ("year_end_bonus", "Year-end bonus", "target_amount",    ""),
        ("signon",         "Sign-on bonus",  "target",           ""),
        ("relocation",     "Relocation",     "target",           ""),
        ("equity",         "Equity / RSU",   "target_annual",    "/yr"),
    ]

    # ── Build the one-line summary (target-asks for visible items only) ──────
    summary_bits = []
    base_target = base.get("target")
    if base_target:
        summary_bits.append(f"{currency} {int(base_target):,} base")
    for key, label, tgt_key, suffix in bonus_specs:
        comp = est.get(key, {}) or {}
        if comp.get("classification") == "Unusual":
            continue
        v = comp.get(tgt_key)
        if v is None:
            continue
        short_label = label.lower().replace(" bonus", "").replace(" / rsu", "")
        summary_bits.append(f"{currency} {int(v):,} {short_label}{suffix}")
    summary_text = " + ".join(summary_bits) if summary_bits else "(estimate has no actionable targets)"

    # ── Base salary row ──────────────────────────────────────────────────────
    base_min = _fmt_currency(base.get("min"), currency)
    base_max = _fmt_currency(base.get("max"), currency)
    base_tgt_fmt = _fmt_currency(base_target, currency)

    base_row_html = f"""
      <tr>
        <td class="comp-label">Base salary</td>
        <td class="comp-range">{esc(base_min)} – {esc(base_max)}</td>
        <td class="comp-target">TARGET: <span id="comp-base-{esc(job_id)}">{esc(base_tgt_fmt)}</span></td>
        <td><button class="snippet-copy btn-mini" type="button" data-target="comp-base-{esc(job_id)}">Copy</button></td>
      </tr>
    """

    # ── Bonus rows (Expected / Possible / Stated-in-JD visible) ─────────────
    visible_rows = []
    unusual_items = []
    for key, label, tgt_key, suffix in bonus_specs:
        comp = est.get(key, {}) or {}
        cls  = comp.get("classification", "")
        reason = (comp.get("reason") or "").strip()
        if cls == "Unusual":
            unusual_items.append((label, reason))
            continue

        badge_class = _COMP_BADGE_CLASS.get(cls, "")
        badge_html  = f'<span class="comp-badge {badge_class}">{esc(cls)}</span>'

        # Build value display
        target_amount = comp.get(tgt_key)
        if key == "year_end_bonus":
            pct = comp.get("target_pct")
            pct_str = f"~{pct}%" if pct else ""
            amt_fmt = _fmt_currency(target_amount, currency)
            value_display = " ".join(s for s in [pct_str, f"(~{amt_fmt})" if amt_fmt and pct_str else amt_fmt] if s)
        else:
            value_display = _fmt_currency(target_amount, currency)

        copy_id = f"comp-{key}-{esc(job_id)}"
        if target_amount is not None:
            copy_btn = f'<button class="snippet-copy btn-mini" type="button" data-target="{copy_id}">Copy</button>'
            target_cell = f'<span id="{copy_id}">{esc(_fmt_currency(target_amount, currency))}</span>'
        else:
            copy_btn = ""
            target_cell = '<span style="color:#888">—</span>'

        visible_rows.append(f"""
      <tr>
        <td class="comp-label">{esc(label)}</td>
        <td class="comp-range">{badge_html}{esc(value_display) if value_display else ""}<br><span class="comp-reason">{esc(reason)}</span></td>
        <td class="comp-target">{target_cell}</td>
        <td>{copy_btn}</td>
      </tr>
        """)

    # ── Unusual (collapsed by default; "Show all" toggle) ────────────────────
    unusual_html = ""
    if unusual_items:
        items_html = "".join(
            f'<div class="comp-unusual-item"><strong>{esc(label)}</strong> · '
            f'<span class="comp-badge comp-badge-unusual">Unusual</span> '
            f'<span class="comp-reason">{esc(reason)}</span></div>'
            for label, reason in unusual_items
        )
        skipped_names = ", ".join(label for label, _ in unusual_items)
        unusual_html = f"""
      <details class="comp-unusual">
        <summary>Not customary for this role — skipped: {esc(skipped_names.lower())} ({len(unusual_items)})</summary>
        <div class="comp-unusual-body">{items_html}</div>
      </details>
        """

    # ── Confidence + reasoning footer ────────────────────────────────────────
    conf_class = {"HIGH": "comp-conf-high", "MED": "comp-conf-med",
                  "LOW": "comp-conf-low"}.get(confidence, "")
    generated_at = comp_record.get("generated_at", "")
    stale_marker = (
        f'<span class="comp-stale">generated {esc(generated_at[:10])}</span>'
        if generated_at else ""
    )
    footer_html = f"""
      <div class="comp-footer">
        <span class="comp-conf {conf_class}">Confidence: {esc(confidence)}</span>
        <span class="comp-reasoning">{esc(reasoning)}</span>
        {stale_marker}
      </div>
    """

    summary_id = f"comp-summary-{esc(job_id)}"
    return f"""
    <div class="comp-panel">
      <div class="comp-summary-bar">
        <span class="comp-summary-label">Target ask</span>
        <span class="comp-summary-value" id="{summary_id}">{esc(summary_text)}</span>
        <button class="snippet-copy btn-mini" type="button" data-target="{summary_id}">Copy</button>
      </div>
      <table class="comp-table">
        {base_row_html}
        {''.join(visible_rows)}
      </table>
      {unusual_html}
      {footer_html}
    </div>
    """


def mark_applied_form(job: dict, apps: list | None, return_to: str = "",
                      form_style: str = "display:inline") -> tuple[str, str]:
    """``(dupe_badge_html, form_html)`` for one job's **Mark Applied** button,
    shared by the apply queue (`render_cl_row`) and `/pipeline` so the two can't
    drift. Duplicate-application guard: if we've already applied to effectively
    this same role (same company + core title) under another listing, return a
    warning badge and gate the button behind a confirm, posting ``force=1``.
    SSOT: config.find_duplicate_application. ``return_to`` sends the post-submit
    redirect back to the calling page instead of /today."""
    from html import escape as esc

    job_id = esc(job.get("job_id", ""))
    dupe = find_duplicate_application(
        job.get("company_id"), job.get("title", ""), apps or []
    ) if apps else None
    dupe_badge = ""
    onsubmit   = ""
    if dupe:
        d_title  = esc((dupe.get("title") or "")[:50])
        d_status = esc(dupe.get("status") or "")
        d_date   = esc(dupe.get("date_applied") or "")
        dupe_badge = (
            '<span class="pf-badge" style="background:#fde2e1;color:#8a1c13" '
            f'title="Already applied: {d_title} (status: {d_status}, {d_date}). '
            'Likely the same role under a different listing.">⚠ already applied</span>'
        )
        onsubmit = (
            f' onsubmit="return confirm(\'You already applied to a similar role at this '
            f'company ({d_title}, {d_status}, {d_date}). Log this one anyway?\');"'
        )
    form = (
        f'<form method="POST" action="/today/apply/log" class="cl-form" '
        f'style="{form_style}"{onsubmit}>'
        f'<input type="hidden" name="job_id" value="{job_id}">'
        + ('<input type="hidden" name="force" value="1">' if dupe else '')
        + (f'<input type="hidden" name="return_to" value="{esc(return_to)}">' if return_to else '')
        + '<button class="btn-mini" type="submit">Mark Applied</button>'
        '</form>'
    )
    return dupe_badge, form


def _strip_row_fragment(params: dict) -> None:
    """Rewrite ``params['return_to']`` from ``…#cl-<id>`` to ``…#cover_letters``
    for actions that remove the row (archive, mark applied)."""
    rt = (params.get("return_to", [""])[0] or "").strip()
    if rt:
        params["return_to"] = [rt.split("#", 1)[0] + "#cover_letters"]


def with_return_to(html: str, return_to: str) -> str:
    """Add a hidden ``return_to`` field to every POST form in ``html``. Handlers
    that redirect via ``redirect_or_today`` then land back on ``return_to``."""
    from html import escape as esc
    field = f'<input type="hidden" name="return_to" value="{esc(return_to)}">'
    return re.sub(r'(<form\b[^>]*\bmethod="POST"[^>]*>)', lambda m: m.group(1) + field, html)


def render_cl_pager(cl_page: int, n_pages: int, start: int, n_visible: int,
                    n_total: int) -> str:
    """Prev/Next links for the apply queue. Empty when everything fits on one
    page. The queue order is the same on every page — the country-quota block
    bubbles to the head of page 1, and later pages continue in pure rank order."""
    if n_pages <= 1:
        return ""
    def link(p: int, label: str) -> str:
        return (f'<a class="btn-mini" style="text-decoration:none" '
                f'href="/today?open=cover_letters&page={p}#cover_letters">{label}</a>')
    prev_html = link(cl_page - 1, "← Prev") if cl_page > 1 else ""
    next_html = link(cl_page + 1, "Next →") if cl_page < n_pages else ""
    return (
        '<div class="cl-pager" style="display:flex;gap:8px;align-items:center;'
        'margin:8px 0;color:#888;font-size:11px">'
        f'{prev_html}<span>Page {cl_page} of {n_pages} · rows {start + 1}–'
        f'{start + n_visible} of {n_total}</span>{next_html}</div>'
    )


def render_cl_row(job: dict, co_by_id: dict | None = None,
                  comp_record: dict | None = None,
                  apps: list | None = None, return_to: str = "",
                  notice: str = "") -> str:
    from html import escape as esc

    job_id    = esc(job.get("job_id", ""))
    company   = esc(job.get("company_name", "?"))[:30]
    title     = esc(job.get("title", "?"))[:60]
    location  = esc(job.get("location", ""))[:35]
    apply_url = esc(job.get("apply_url", ""))
    score     = job_score(job, co_by_id or {})
    pre_score = composite_score_pre_research(job)

    # Is the company a stub? Stub records are inflating the full composite
    # with default sponsorship/remote values; surface that to the operator
    # so they can choose to research before applying.
    company_rec = (co_by_id or {}).get(job.get("company_id")) if co_by_id else None
    is_stub     = bool(company_rec and company_rec.get("stub"))

    dupe_badge, mark_applied_html = mark_applied_form(
        job, apps, form_style="display:inline;margin-left:auto")

    # Government/defense screen badge. A `flag` reduces the apply-rank (shown);
    # `fail` roles are excluded upstream so they don't reach here.
    gov_flag = (company_rec or {}).get("gov_defense_flag") or "none"
    gov_result, _gov_q = gov_screen_result(gov_flag, job.get("role_exposure") or "insulated")
    gov_badge = ""
    if gov_result in _GOV_RESULT_LABEL:
        glabel, gcolor, gbg = _GOV_RESULT_LABEL[gov_result]
        adj = apply_rank_score(job, company_rec)
        rank_note = f" · rank {adj}/{COMPOSITE_MAX}" if (gov_result == "flag" and adj != score) else ""
        explain = ("reduces apply-rank by the gov penalty" if gov_result == "flag"
                   else "exclude recommended")
        gov_badge = (
            f'<span class="pf-badge" style="background:{gbg};color:{gcolor}" '
            f'title="Company flag: {esc(gov_flag)}; role exposure: '
            f'{esc(job.get("role_exposure") or "insulated")}. {explain}. See Details.">'
            f'gov/defense: {esc(gov_result)}{rank_note}</span>'
        )

    cl_done    = bool(job.get("cover_letter_generated"))
    cl_version = job.get("cover_letter_version", 0)
    cl_relpath = job.get("cover_letter_path", "") or ""
    cl_abspath = str(ROOT / cl_relpath) if cl_relpath else ""
    cl_filename = cl_relpath.split("/")[-1] if cl_relpath else ""

    state_pill = (
        f'<span class="pf-badge pf-pass">CL v{cl_version} ready</span>'
        if cl_done
        else '<span class="pf-badge" style="background:#fef3cd;color:#7a4f00">needs CL</span>'
    )

    apply_link = (
        f'<a class="apply-link" href="{apply_url}" target="_blank" rel="noopener">Open Apply ↗</a>'
        if apply_url else ''
    )
    detail_link = f'<a class="apply-link" href="/job/{job_id}" style="margin-left:6px">Details →</a>'

    # ── Score breakdown ──────────────────────────────────────────────────────
    # Denominators read from the SSOT (scripts/config.py:COMPONENTS) so they
    # stay correct if weights ever change. Shows the native (raw) stored
    # value for each component; the row's headline score is the weighted
    # full composite via composite_score(). Pre-research composite is shown
    # alongside for transparency — and is the only meaningful score when
    # the company is a stub.
    from config import compute_freshness_bonus, compute_velocity_score  # local import to avoid cycle at top
    sponsor_co = company_rec or {}
    stack_s     = job.get("stack_match_score")        or 0
    seniority   = job.get("seniority_score")          or 0
    domain      = job.get("domain_fit_score")         or 0
    velocity    = compute_velocity_score(job.get("date_posted"))
    freshness   = compute_freshness_bonus(job)
    sponsorship = sponsor_co.get("sponsorship_score") or 0
    remote      = sponsor_co.get("remote_fit")        or 0
    staleness   = esc(job.get("staleness_status", "") or "")
    notes       = (job.get("score_notes") or "").strip()

    NM = {k: c.native_max for k, c in COMPONENTS.items()}
    breakdown_line = (
        '<div class="cl-breakdown">'
        f'<span>Stack <strong>{stack_s}</strong>/{NM["stack"]}</span> · '
        f'<span>Sen <strong>{seniority}</strong>/{NM["seniority"]}</span> · '
        f'<span>Dom <strong>{domain}</strong>/{NM["domain"]}</span> · '
        f'<span>Vel <strong>{velocity}</strong>/{NM["velocity"]}</span> · '
        f'<span>Fresh <strong>{freshness}</strong>/{NM["freshness"]}</span> · '
        f'<span>Spons <strong>{sponsorship}</strong>/{NM["sponsorship"]}</span> · '
        f'<span>Rem <strong>{remote}</strong>/{NM["remote"]}</span>'
        f'{f" · <span>staleness: {staleness}</span>" if staleness else ""}'
        '</div>'
    )

    notes_block = ""
    if notes:
        notes_block = (
            '<details class="cl-notes">'
            '<summary>rationale</summary>'
            f'<div class="cl-notes-body">{esc(notes)}</div>'
            '</details>'
        )

    # Generate vs Regenerate button text changes; same endpoint.
    gen_label = "Regenerate" if cl_done else "Generate CL"
    gen_class = "btn-mini" if cl_done else "btn btn-primary"
    gen_style = "margin-top:0" if cl_done else "margin-top:0"

    cl_file_block = ""
    open_copy = ""
    if cl_done:
        cl_file_block = (
            f'<div class="cl-file-line">'
            f'<span class="cl-file-name">{esc(cl_filename)}</span>'
            f'</div>'
        )
        open_copy = (
            f'<form method="POST" action="/today/cl/open" class="cl-form" style="display:inline">'
            f'<input type="hidden" name="job_id" value="{job_id}">'
            f'<button class="btn-mini" type="submit">Open</button>'
            f'</form>'
            f'<button class="btn-mini cl-copy-path" type="button" '
            f'data-path="{esc(cl_abspath)}">Copy Path</button>'
        )

    comp_done   = comp_record is not None
    comp_label  = "Re-estimate Comp" if comp_done else "Estimate Comp"
    comp_panel  = render_comp_panel(comp_record, job_id) if comp_done else ""

    # ── Score pills ──────────────────────────────────────────────────────────
    # Researched company: full composite is the primary, pre-research is shown
    # alongside as context.
    # Stub company: full composite is unreliable (sponsorship + remote at stub
    # defaults), so de-emphasize it and surface pre-research as primary plus
    # a "research pending" badge so the operator knows to research first.
    if is_stub:
        stub_company_id = esc(company_rec.get("company_id", "")) if company_rec else ""
        research_form = (
            f'<form method="POST" action="/today/company/research" class="cl-form" '
            f'style="display:inline;margin:0">'
            f'<input type="hidden" name="company_id" value="{stub_company_id}">'
            f'<input type="hidden" name="job_id" value="{job_id}">'
            f'<button class="btn-mini pf-stub" type="submit" '
            f'title="Run Haiku research now (~20–30s). Sponsorship + remote-fit '
            f'are at stub defaults until this completes.">research now</button>'
            f'</form>'
        ) if stub_company_id else (
            f'<span class="pf-badge pf-stub" title="Sponsorship + remote-fit are at '
            f'stub defaults; run --research-queue to refine.">research pending</span>'
        )
        score_block = (
            f'<span class="score" title="Pre-research composite — ranks only on signals '
            f'available before company research.">{pre_score}<span class="score-suffix">'
            f' /{PRE_RESEARCH_MAX} pre</span></span>'
            f'<span class="score-secondary" title="Full composite — unreliable until '
            f'company is researched (sponsorship + remote at stub defaults).">'
            f'{score}/{COMPOSITE_MAX} full*</span>'
            + research_form
        )
    else:
        score_block = (
            f'<span class="score" title="Full composite — apply-time ranking signal.">'
            f'{score}<span class="score-suffix"> /{COMPOSITE_MAX}</span></span>'
            f'<span class="score-secondary" title="Pre-research composite (for '
            f'context — this is what the research queue ranks by).">'
            f'{pre_score}/{PRE_RESEARCH_MAX} pre</span>'
        )

    row_html = f"""
    <div class="cl-row" id="cl-{job_id}">
      <div class="cl-meta">
        {score_block}
        <span class="company">{company}</span>
        <span class="title-cell">{title}</span>
        <span class="cl-location">{location}</span>
        {state_pill}
        {dupe_badge}
        {gov_badge}
      </div>
      {breakdown_line}
      {notes_block}
      {cl_file_block}
      {comp_panel}
      {notice}
      <div class="cl-actions">
        <form method="POST" action="/today/cl/generate" class="cl-form" style="display:inline">
          <input type="hidden" name="job_id" value="{job_id}">
          <button class="{gen_class}" type="submit" style="{gen_style}">{gen_label}</button>
        </form>
        <form method="POST" action="/today/comp/estimate" class="cl-form" style="display:inline">
          <input type="hidden" name="job_id" value="{job_id}">
          <button class="btn-mini" type="submit">{comp_label}</button>
        </form>
        <a class="btn-mini" href="/answer-questions?job_id={job_id}"
           style="text-decoration:none;display:inline-flex;align-items:center">Answer Questions</a>
        {open_copy}
        {apply_link}
        {detail_link}
        {mark_applied_html}
        <form method="POST" action="/today/cl/archive" class="cl-form" style="display:inline">
          <input type="hidden" name="job_id" value="{job_id}">
          <button class="btn-mini" type="submit">Archive</button>
        </form>
      </div>
    </div>
    """
    # Rows on a later page of the queue send every action back to that page
    # (and to this row), instead of snapping to page 1.
    if return_to:
        row_html = with_return_to(row_html, f"{return_to}#cl-{job_id}")
    return row_html


# ── /answer-questions — ad-hoc application question answers ──────────────────
#
# Full page surfaced from the cover-letters apply queue. Driven by
# scripts/answer_questions.py for all generation/persistence; the renderer
# below only assembles HTML. POST handlers below return JSON
# ({"ok": bool, "card_html": str|None, "error": str|None}) so the client can
# swap a single card's outerHTML without a full reload — generate is too slow
# (15-30s Sonnet call) to tolerate a reload-on-every-action UX.

def _aq_chip_html(slug: str, label: str) -> str:
    from html import escape as esc
    return (
        f'<span class="aq-chip" data-slug="{esc(slug)}" title="{esc(label)}">'
        f'<span class="aq-chip-label">{esc(slug)}</span>'
        f'<button type="button" class="aq-chip-remove" aria-label="Remove">×</button>'
        f'</span>'
    )


def _aq_card_html(job_id: str, question: dict) -> str:
    """Render a single question card. Used both for initial page render and
    for the JSON response after any mutation so the client can swap
    outerHTML with the freshest server-rendered card."""
    from html import escape as esc
    from config import RESUME_ENTRY_SLUGS

    qid     = esc(question.get("question_id", ""))
    qtext   = esc(question.get("question_text", ""))
    qclass  = esc(question.get("question_class", ""))
    cap     = question.get("char_cap")
    status  = question.get("status", "draft")
    is_final = status == "finalized"
    override = esc(question.get("question_override_notes", "") or "")
    history  = question.get("draft_history") or []
    used     = question.get("resume_entries_used") or []

    cap_label = f"{cap} char cap" if cap else "no cap"
    status_cls = "pf-pass" if is_final else "pf-badge"
    status_lbl = "finalized" if is_final else f"draft (v{len(history)})" if history else "draft (empty)"

    chips_html = "".join(
        _aq_chip_html(slug, RESUME_ENTRY_SLUGS.get(slug, slug))
        for slug in used
    )
    add_options = "".join(
        f'<option value="{esc(slug)}">{esc(slug)} — {esc(label)}</option>'
        for slug, label in RESUME_ENTRY_SLUGS.items()
        if slug not in used
    )
    chip_picker = (
        f'<select class="aq-chip-add"><option value="">+ add entry</option>{add_options}</select>'
        if add_options else ""
    )

    # Embed full draft history as JSON for client-side version switching.
    history_json = esc(json.dumps([
        {"v": h.get("version"), "answer": h.get("answer", ""),
         "chars": h.get("char_count", 0), "at": h.get("generated_at", "")}
        for h in history
    ]))

    if history:
        latest = history[-1]
        latest_answer = latest.get("answer", "")
        latest_chars  = latest.get("char_count", 0)
        cap_warn = ""
        if cap and latest_chars > cap:
            cap_warn = f' <span class="pf-fail">over by {latest_chars - cap}</span>'
        version_opts = "".join(
            f'<option value="{h.get("version")}"{" selected" if h is latest else ""}>'
            f'v{h.get("version")} ({h.get("char_count", 0)} chars'
            f'{" · edit" if h.get("source") == "manual_edit" else ""})</option>'
            for h in history
        )
        version_picker = (
            f'<select class="aq-version-picker">{version_opts}</select>'
            f' <span class="aq-version-meta">{latest_chars} chars{cap_warn}</span>'
        )
        # Editable so the operator can tweak wording inline. Save runs the
        # text through sanitize_answer_text and appends a new draft version
        # (source=manual_edit) — never mutates a prior version.
        answer_block = (
            f'<textarea class="aq-answer-text">{esc(latest_answer)}</textarea>'
        )
        copy_btn      = '<button type="button" class="btn-mini aq-copy">Copy</button>'
        save_edit_btn = (
            '<button type="button" class="btn-mini aq-save-edit" disabled '
            'title="Save edits as a new draft version">Save edit</button>'
        )
        gen_label = "Regenerate"
    else:
        version_picker = '<span style="color:#888;font-size:11px">no drafts yet</span>'
        answer_block = (
            '<div class="aq-empty-answer">'
            'No answer generated yet. Click <strong>Generate</strong> to produce a draft.'
            '</div>'
        )
        copy_btn      = ""
        save_edit_btn = ""
        gen_label     = "Generate"

    if is_final:
        finalized_text = esc(question.get("finalized_answer") or "")
        final_block = (
            '<div class="aq-finalized">'
            '<div class="aq-finalized-label">Finalized answer (locked):</div>'
            f'<textarea class="aq-finalized-text" readonly>{finalized_text}</textarea>'
            '<button type="button" class="btn-mini aq-copy-finalized">Copy finalized</button>'
            '</div>'
        )
        finalize_btn = '<button type="button" class="btn-mini aq-unfinalize">Unfinalize</button>'
        delete_btn   = ''
    else:
        final_block  = ''
        finalize_btn = (
            '<button type="button" class="btn-mini aq-finalize">Finalize</button>'
            if history else ''
        )
        delete_btn   = '<button type="button" class="btn-mini aq-delete">Delete</button>'

    return f"""
<div class="aq-card" data-question-id="{qid}" data-job-id="{esc(job_id)}" data-class="{qclass}">
  <div class="aq-card-head">
    <span class="aq-class pf-badge">{qclass}</span>
    <span class="aq-cap">{cap_label}</span>
    <span class="app-status {status_cls}">{status_lbl}</span>
  </div>
  <div class="aq-question-text">{qtext}</div>

  <div class="aq-section">
    <div class="section-label">Resume entries used</div>
    <div class="aq-chips" data-question-id="{qid}">{chips_html}{chip_picker}</div>
  </div>

  <div class="aq-section">
    <div class="section-label">For this question only (one-shot notes)</div>
    <textarea class="aq-override-text"
              placeholder="Per-question hints — e.g. 'Lead with Jailer here.'"
              >{override}</textarea>
  </div>

  <div class="aq-section">
    <div class="aq-controls">
      <button type="button" class="btn btn-primary aq-generate">{gen_label}</button>
      {version_picker}
      {save_edit_btn}
      {copy_btn}
      {finalize_btn}
      {delete_btn}
    </div>
    <div class="aq-history" data-history='{history_json}'></div>
    <div class="aq-answer-wrap">{answer_block}</div>
    {final_block}
  </div>
</div>
"""


def render_answer_questions_page(job_id: str) -> str:
    """Full page: motivation + behavioral question lists for one job, plus
    the global resume-entry-notes editor."""
    from html import escape as esc

    # Lazy-import so the answer_questions module's config-time API-key check
    # doesn't fire on server startup (matches the pattern other scripts/
    # modules follow in this file).
    sys.path.insert(0, str(SCRIPTS))
    import answer_questions as aq
    from config import RESUME_ENTRY_SLUGS

    jobs = load_pipeline()
    job  = next((j for j in jobs if j.get("job_id") == job_id), None)
    if not job:
        return page("Not found", "<div class='card'><h2>Job not found</h2></div>")

    co_by_id = load_companies_by_id()
    company  = co_by_id.get(job.get("company_id")) or {}

    buckets     = aq.get_job_questions(job_id)
    entry_notes = aq.load_entry_notes()

    title    = esc(job.get("title", "?"))
    company_name = esc(job.get("company_name") or company.get("name") or "?")
    score    = job_score(job, co_by_id)
    location = esc(job.get("location", "") or "")

    def render_bucket(class_key: str, heading: str, hint: str) -> str:
        cards = "".join(_aq_card_html(job_id, q) for q in buckets.get(class_key, []))
        empty = (
            '<p style="color:#888;font-size:12px;margin:6px 0 0 0">'
            'No questions yet — paste one above and click Add.'
            '</p>'
        ) if not buckets.get(class_key) else ""
        return f"""
<div class="card">
  <h2>{heading}</h2>
  <p style="color:#666;font-size:12px;margin-top:-4px">{hint}</p>
  <form class="aq-add-form" data-class="{class_key}" data-job-id="{esc(job_id)}">
    <textarea name="question_text" class="aq-new-text" rows="2"
              placeholder="Paste the question text here…" required></textarea>
    <div style="display:flex;gap:8px;align-items:center;margin-top:6px">
      <input type="number" name="char_cap" class="aq-new-cap"
             placeholder="char cap (optional)" min="100" max="5000"
             style="width:200px">
      <button type="submit" class="btn-mini">Add question</button>
    </div>
  </form>
  <div class="aq-list" data-class="{class_key}">{cards}{empty}</div>
</div>
"""

    motivation_section = render_bucket(
        "motivation",
        "Why this company / role? (Motivation)",
        "Connect a specific thing in the JD to a specific thing in the resume. "
        "No emotional or culture claims.",
    )
    behavioral_section = render_bucket(
        "behavioral",
        "Behavioral / Experience (Describe a time you…)",
        "One project per answer. Build-to-win narrative arc — context, choice, outcome.",
    )

    notes_rows = "".join(
        f"""
<div class="aq-note-row" data-slug="{esc(slug)}">
  <div class="aq-note-label" title="{esc(slug)}">{esc(label)}</div>
  <textarea class="aq-note-text" data-slug="{esc(slug)}"
            placeholder="Optional correction/constraint — applies to every answer using this entry."
            >{esc(entry_notes.get(slug, '') or '')}</textarea>
</div>"""
        for slug, label in RESUME_ENTRY_SLUGS.items()
    )

    notes_section = f"""
<div class="card">
  <h2>Resume entry notes (global)</h2>
  <p style="color:#666;font-size:12px;margin-top:-4px">
    These notes are injected into <strong>every</strong> question's prompt for
    the entry they belong to. Treat them as authoritative overrides — corrections
    or constraints the model must respect. Auto-saves on blur.
  </p>
  <div class="aq-notes-grid">{notes_rows}</div>
  <div class="aq-notes-saved" style="color:#888;font-size:11px;margin-top:6px"></div>
</div>
"""

    header = f"""
<p style="margin-bottom:14px">
  <a href="/today?open=cover_letters">← Back to Apply Queue</a> ·
  <a href="/job/{esc(job_id)}">Job detail</a>
</p>
<div class="card">
  <h1 style="margin-bottom:6px">{company_name} — {title}</h1>
  <p class="sub" style="margin:0">
    {location} · composite <strong>{score}</strong>/{COMPOSITE_MAX}
  </p>
</div>
"""

    body = header + motivation_section + behavioral_section + notes_section + _AQ_PAGE_JS
    return page(f"Answer Questions — {company_name}", body)


# Page-local JS. Event-delegated so dynamically-replaced cards rebind for
# free. All mutating endpoints return {"ok": bool, "card_html": str|None,
# "error": str|None}; the client swaps the matching card's outerHTML.
_AQ_PAGE_JS = """
<script>
(function() {
  function postJSON(path, body) {
    return fetch(path, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body || {}),
    }).then(r => r.json());
  }
  function findCard(el) { return el.closest('.aq-card'); }
  function currentCard(questionId) {
    return document.querySelector('.aq-card[data-question-id="' + questionId + '"]');
  }
  function replaceCard(card, html) {
    const tmp = document.createElement('div');
    tmp.innerHTML = html.trim();
    const fresh = tmp.firstElementChild;
    if (fresh) card.replaceWith(fresh);
    return fresh;
  }
  function isDirtyEdit(card) {
    const ta = card.querySelector('.aq-answer-text');
    return !!(ta && ta.dataset.savedValue !== undefined
              && ta.value !== ta.dataset.savedValue);
  }
  function flashErr(msg) { alert(msg || 'Error'); }
  function showCopied(btn, label) {
    const orig = btn.textContent;
    btn.textContent = label || 'Copied';
    setTimeout(() => { btn.textContent = orig; }, 1200);
  }
  function setBusy(card, busy, label) {
    card.classList.toggle('aq-busy', !!busy);
    const btn = card.querySelector('.aq-generate');
    if (btn) {
      if (busy) {
        btn.dataset.origLabel = btn.textContent;
        btn.textContent = label || 'Generating…';
        btn.disabled = true;
      } else {
        if (btn.dataset.origLabel) btn.textContent = btn.dataset.origLabel;
        btn.disabled = false;
      }
    }
  }

  // ── Add question
  document.addEventListener('submit', function(e) {
    const form = e.target.closest('.aq-add-form');
    if (!form) return;
    e.preventDefault();
    const textEl = form.querySelector('.aq-new-text');
    const capEl  = form.querySelector('.aq-new-cap');
    const text   = (textEl.value || '').trim();
    if (!text) return;
    const cap = capEl.value ? parseInt(capEl.value, 10) : null;
    postJSON('/answer-questions/add', {
      job_id: form.dataset.jobId,
      question_text: text,
      question_class: form.dataset.class,
      char_cap: cap,
    }).then(r => {
      if (!r.ok) return flashErr(r.error);
      const list = document.querySelector(`.aq-list[data-class="${form.dataset.class}"]`);
      const tmp = document.createElement('div');
      tmp.innerHTML = r.card_html.trim();
      // Drop any 'no questions yet' placeholder.
      const placeholder = list.querySelector('p');
      if (placeholder) placeholder.remove();
      list.appendChild(tmp.firstElementChild);
      textEl.value = '';
      capEl.value  = '';
    }).catch(e => flashErr(String(e)));
  });

  // ── Generate / Regenerate
  document.addEventListener('click', function(e) {
    const btn = e.target.closest('.aq-generate');
    if (!btn) return;
    const card = findCard(btn);
    if (!card) return;
    setBusy(card, true, 'Generating… (15-30s)');
    postJSON('/answer-questions/generate', {
      job_id: card.dataset.jobId,
      question_id: card.dataset.questionId,
    }).then(r => {
      if (!r.ok) { setBusy(card, false); return flashErr(r.error); }
      replaceCard(card, r.card_html);
    }).catch(err => { setBusy(card, false); flashErr(String(err)); });
  });

  // ── Finalize / Unfinalize / Delete
  function cardAction(path, btnSelector, confirmMsg) {
    document.addEventListener('click', function(e) {
      const btn = e.target.closest(btnSelector);
      if (!btn) return;
      const card = findCard(btn);
      if (!card) return;
      if (confirmMsg && !confirm(confirmMsg)) return;
      postJSON(path, {
        job_id: card.dataset.jobId,
        question_id: card.dataset.questionId,
      }).then(r => {
        if (!r.ok) return flashErr(r.error);
        if (r.card_html) replaceCard(card, r.card_html);
        else card.remove();  // delete returns no html
      }).catch(err => flashErr(String(err)));
    });
  }
  cardAction('/answer-questions/unfinalize', '.aq-unfinalize', null);
  cardAction('/answer-questions/delete',     '.aq-delete',     'Delete this question? Drafts will be lost.');

  // ── Finalize: if the answer textarea has unsaved edits, persist them as a
  // new draft version FIRST so the finalized snapshot reflects what the
  // operator sees on screen (otherwise finalize_answer locks in the last
  // saved draft and silently drops the in-flight edit).
  document.addEventListener('click', async function(e) {
    const btn = e.target.closest('.aq-finalize');
    if (!btn) return;
    const card = findCard(btn);
    if (!card) return;
    const jid = card.dataset.jobId;
    const qid = card.dataset.questionId;

    if (isDirtyEdit(card)) {
      const ta = card.querySelector('.aq-answer-text');
      const r = await postJSON('/answer-questions/save-edit', {
        job_id: jid, question_id: qid, answer: ta.value,
      });
      if (!r.ok) return flashErr(r.error);
      const after = currentCard(qid);
      if (after && r.card_html) replaceCard(after, r.card_html);
    }

    const r2 = await postJSON('/answer-questions/finalize', {
      job_id: jid, question_id: qid,
    });
    if (!r2.ok) return flashErr(r2.error);
    const after2 = currentCard(qid);
    if (after2 && r2.card_html) replaceCard(after2, r2.card_html);
  });

  // ── Override notes auto-save on blur
  document.addEventListener('blur', function(e) {
    const ta = e.target.closest('.aq-override-text');
    if (!ta) return;
    const card = findCard(ta);
    if (!card) return;
    postJSON('/answer-questions/override', {
      job_id: card.dataset.jobId,
      question_id: card.dataset.questionId,
      override_notes: ta.value,
    });  // fire-and-forget
  }, true);

  // ── Resume entries chips: add via picker, remove via × button
  document.addEventListener('change', function(e) {
    const sel = e.target.closest('.aq-chip-add');
    if (!sel) return;
    const slug = sel.value;
    if (!slug) return;
    const card = findCard(sel);
    if (!card) return;
    const current = Array.from(card.querySelectorAll('.aq-chip[data-slug]')).map(el => el.dataset.slug);
    if (current.includes(slug)) return;
    current.push(slug);
    postJSON('/answer-questions/entries', {
      job_id: card.dataset.jobId,
      question_id: card.dataset.questionId,
      slugs: current,
    }).then(r => {
      if (!r.ok) return flashErr(r.error);
      replaceCard(card, r.card_html);
    });
  });
  document.addEventListener('click', function(e) {
    const x = e.target.closest('.aq-chip-remove');
    if (!x) return;
    const chip = x.closest('.aq-chip');
    const card = findCard(chip);
    if (!card) return;
    const removeSlug = chip.dataset.slug;
    const current = Array.from(card.querySelectorAll('.aq-chip[data-slug]'))
                         .map(el => el.dataset.slug)
                         .filter(s => s !== removeSlug);
    postJSON('/answer-questions/entries', {
      job_id: card.dataset.jobId,
      question_id: card.dataset.questionId,
      slugs: current,
    }).then(r => {
      if (!r.ok) return flashErr(r.error);
      replaceCard(card, r.card_html);
    });
  });

  // ── Version picker: swap displayed answer client-side from embedded JSON
  document.addEventListener('change', function(e) {
    const sel = e.target.closest('.aq-version-picker');
    if (!sel) return;
    const card = findCard(sel);
    if (!card) return;
    const histEl = card.querySelector('.aq-history');
    if (!histEl) return;
    let history;
    try { history = JSON.parse(histEl.dataset.history || '[]'); } catch (err) { return; }
    const want = parseInt(sel.value, 10);
    const entry = history.find(h => h.v === want);
    if (!entry) return;
    const ta = card.querySelector('.aq-answer-text');
    if (ta) {
      ta.value = entry.answer;
      ta.dataset.savedValue = entry.answer;  // reset dirty baseline
    }
    const saveBtn = card.querySelector('.aq-save-edit');
    if (saveBtn) saveBtn.disabled = true;
    const meta = card.querySelector('.aq-version-meta');
    if (meta) meta.firstChild.textContent = entry.chars + ' chars';
  });

  // ── Manual edit: typing in the answer textarea enables "Save edit"
  document.addEventListener('input', function(e) {
    const ta = e.target.closest('.aq-answer-text');
    if (!ta) return;
    const card = findCard(ta);
    if (!card) return;
    const saveBtn = card.querySelector('.aq-save-edit');
    if (!saveBtn) return;
    // Capture baseline on first input event so we can detect a real diff.
    if (ta.dataset.savedValue === undefined) ta.dataset.savedValue = ta.defaultValue;
    saveBtn.disabled = (ta.value === ta.dataset.savedValue);
  });
  document.addEventListener('click', function(e) {
    const btn = e.target.closest('.aq-save-edit');
    if (!btn || btn.disabled) return;
    const card = findCard(btn);
    if (!card) return;
    const ta = card.querySelector('.aq-answer-text');
    if (!ta) return;
    postJSON('/answer-questions/save-edit', {
      job_id:      card.dataset.jobId,
      question_id: card.dataset.questionId,
      answer:      ta.value,
    }).then(r => {
      if (!r.ok) return flashErr(r.error);
      replaceCard(card, r.card_html);
    });
  });

  // ── Copy buttons
  function bindCopy(btnClass, sourceClass) {
    document.addEventListener('click', function(e) {
      const btn = e.target.closest(btnClass);
      if (!btn) return;
      const card = findCard(btn);
      if (!card) return;
      const src = card.querySelector(sourceClass);
      if (!src) return;
      navigator.clipboard.writeText(src.value).then(() => showCopied(btn));
    });
  }
  bindCopy('.aq-copy',           '.aq-answer-text');
  bindCopy('.aq-copy-finalized', '.aq-finalized-text');

  // ── Resume-entry-notes panel autosave on blur (whole dict)
  let savedTimer = null;
  document.addEventListener('blur', function(e) {
    const ta = e.target.closest('.aq-note-text');
    if (!ta) return;
    const notes = {};
    document.querySelectorAll('.aq-note-text').forEach(el => {
      notes[el.dataset.slug] = el.value;
    });
    const status = document.querySelector('.aq-notes-saved');
    postJSON('/answer-questions/entry-notes', {notes: notes}).then(r => {
      if (!r.ok) { if (status) status.textContent = 'Save failed: ' + (r.error || '?'); return; }
      if (status) {
        status.textContent = 'Saved.';
        clearTimeout(savedTimer);
        savedTimer = setTimeout(() => { status.textContent = ''; }, 1500);
      }
    });
  }, true);
})();
</script>
"""


def daily_checklist_page(open_section: str | None = None, view: str = "default",
                         cl_page: int = 1) -> str:
    apply_ghosted_check()
    apply_stale_job_check()
    apply_data_backup()
    today_iso = date.today().isoformat()
    state     = load_daily_state(today_iso)

    apps_today   = applications_today_count()
    done_count   = sum(1 for sid, _, _ in CHECKLIST_SECTIONS
                       if section_done(sid, state, apps_today))
    total        = len(CHECKLIST_SECTIONS)
    progress_pct = int(done_count / total * 100) if total else 0

    valid_sids    = {sid for sid, _, _ in CHECKLIST_SECTIONS}
    explicit_open = open_section if open_section in valid_sids else None
    first_undone  = next(
        (sid for sid, _, _ in CHECKLIST_SECTIONS
         if not section_done(sid, state, apps_today)),
        None,
    )

    summary_html = (
        f'<div class="checklist-summary">'
        f'<strong>{today_iso}</strong> — {done_count} of {total} sections complete'
        f'<span class="progress-bar">'
        f'<span class="progress-fill" style="width:{progress_pct}%"></span>'
        f'</span></div>'
    )

    sections_html = ""
    for i, (sid, title, hint) in enumerate(CHECKLIST_SECTIONS, 1):
        done         = section_done(sid, state, apps_today)
        badge_char   = "✓" if done else "○"
        badge_class  = "badge-done" if done else "badge-undone"
        is_open      = (sid == explicit_open) or (explicit_open is None and sid == first_undone)
        open_attr    = "open" if is_open else ""
        # The cover_letters checkmark can be auto-earned by the daily goal; the
        # manual toggle still forces it done early but can't un-earn the goal.
        auto_done = done and not state.get(sid)
        if auto_done:
            if sid == "code_drills":
                auto_msg = (f"✓ Auto-completed — {drills_completed_today()} of "
                            f"{DAILY_DRILL_GOAL} drill part(s) completed today.")
            elif sid in STUDY_SECTION_KINDS:
                k = study_drills.study_kind(STUDY_SECTION_KINDS[sid])
                auto_msg = (f"✓ Auto-completed — {study_drills.completed_today(k.key)}"
                            f" of {k.goal} {k.label.lower()}(s) completed today.")
            else:
                auto_msg = (f"✓ Auto-completed — {apps_today} of "
                            f"{DAILY_APPLICATION_GOAL} applications logged today.")
            toggle_html = (
                '<p class="section-placeholder" style="margin-top:14px">'
                f'{auto_msg}</p>'
            )
        else:
            toggle_label = "Mark section incomplete" if done else "Mark section done"
            toggle_html = (
                '<form method="POST" action="/today/toggle" style="margin-top:14px">'
                f'<input type="hidden" name="section" value="{sid}">'
                f'<button class="btn btn-secondary" style="margin-top:0">{toggle_label}</button>'
                '</form>'
            )

        sections_html += f"""
        <details {open_attr} class="checklist-section" id="{sid}">
          <summary>
            <span class="section-badge {badge_class}">{badge_char}</span>
            <span class="section-title">{i}. {title}</span>
          </summary>
          <div class="section-body">
            <p class="section-hint">{hint}</p>
            {render_section_body(sid, view=view, cl_page=cl_page)}
            {toggle_html}
          </div>
        </details>
        """

    return page("Today", summary_html + sections_html, wide=True)


# ── Request handler ───────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):

    # Per-socket timeout (seconds). The server is single-threaded, and browsers
    # open speculative "preconnect" sockets that never send a request; without a
    # timeout the server sits in readline() on one of those and every real
    # request queues behind it until the browser gives up on the socket -- the
    # bookmarklet's receive tab "hung" until clicked again. With it, an idle
    # socket is dropped after HANDLER_SOCKET_TIMEOUT and the queue moves on.
    # Real localhost requests send their bytes immediately, so this never cuts
    # one off; it applies to socket I/O only, not to a slow ingest subprocess.
    timeout = HANDLER_SOCKET_TIMEOUT

    def log_message(self, fmt, *args):
        pass  # suppress default access log

    def send_html(self, html: str, status: int = 200):
        encoded = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", len(encoded))
        self.end_headers()
        self.wfile.write(encoded)

    def send_json(self, payload: dict, status: int = 200):
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", len(encoded))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        parsed = urlparse(self.path)
        path   = parsed.path
        if path == "/linkedin/receive":
            self.send_html(render_receive_page())
            return
        if path == "/":
            self.send_html(ingest_form())
        elif path == "/today":
            qs           = parse_qs(parsed.query)
            open_section = qs.get("open", [None])[0]
            view         = qs.get("view", ["default"])[0]
            # Apply-queue page (cover_letters section only). Bad input → page 1.
            try:
                cl_page = int(qs.get("page", ["1"])[0])
            except ValueError:
                cl_page = 1
            self.send_html(daily_checklist_page(open_section, view, cl_page))
        elif path == "/today/crawl/status":
            self.send_json(crawl_status_payload())
        elif path == "/pipeline":
            self.send_html(pipeline_page())
        elif path == "/search":
            qs = parse_qs(parsed.query)
            self.send_html(search_page(qs.get("q", [""])[0]))
        elif path == "/metrics":
            self.send_html(metrics_page())
        elif path == "/resume":
            self.send_html(resume_page())
        elif path == "/answer-questions":
            qs     = parse_qs(parsed.query)
            job_id = qs.get("job_id", [""])[0].strip()
            self.send_html(render_answer_questions_page(job_id))
        elif path.startswith("/job/"):
            job_id = path[len("/job/"):].strip("/")
            self.send_html(job_detail_page(job_id))
        else:
            self.send_html("<h1>Not found</h1>", 404)

    def redirect_today(self, open_section: str | None = None, fragment: str | None = None,
                       view: str | None = None):
        location = "/today"
        params = []
        if open_section:
            params.append(f"open={open_section}")
        if view and view != "default":
            params.append(f"view={view}")
        if params:
            location += "?" + "&".join(params)
        if fragment:
            location += f"#{fragment}"
        self.send_response(303)
        self.send_header("Location", location)
        self.end_headers()

    def redirect_or_today(self, params: dict, open_section: str | None = None,
                          fragment: str | None = None, view: str | None = None):
        """Redirect to params['return_to'] if it's a safe same-origin path, else
        /today. ``view`` re-opens the section on the same sub-tab — without it a
        section with tabs snaps back to its default after every action, which for
        the drills section means losing the language you were working in."""
        return_to = (params.get("return_to", [""])[0] or "").strip()
        if return_to.startswith("/") and not return_to.startswith("//"):
            self.send_response(303)
            self.send_header("Location", return_to)
            self.end_headers()
            return
        self.redirect_today(open_section, fragment, view)

    def _read_json_body(self) -> dict:
        """Parse a JSON-encoded request body. Returns {} on missing / invalid."""
        length = int(self.headers.get("Content-Length", 0))
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}

    def _aq_handle(self, fn) -> None:
        """Shared shell for /answer-questions/* JSON handlers. Loads
        answer_questions lazily, calls ``fn(aq, body)`` which returns a tuple
        ``(ok, card_html_or_none, error_or_none)``. Always responds with JSON."""
        sys.path.insert(0, str(SCRIPTS))
        try:
            import answer_questions as aq
        except Exception as e:  # noqa: BLE001
            self.send_json({"ok": False, "error": f"answer_questions import failed: {e}"})
            return
        body = self._read_json_body()
        try:
            ok, card_html, error = fn(aq, body)
        except Exception as e:  # noqa: BLE001
            self.send_json({"ok": False, "error": str(e)})
            return
        self.send_json({"ok": ok, "card_html": card_html, "error": error})

    def do_POST(self):
        path = urlparse(self.path).path

        # ── Bookmarklet: JD sent from the operator's own LinkedIn tab ────────
        # Posted by the /linkedin/receive page (same origin). The shared token
        # is the gate: any site can open the receive page with a crafted
        # fragment, but not with the secret that only the installed bookmark
        # (and /today) carries.
        if path == "/linkedin/receive-jd":
            body   = self._read_json_body()
            token  = str(body.get("token") or "")
            if not hmac.compare_digest(token, bookmarklet_token()):
                self.send_json({"status": "rejected", "staging_id": "", "html": (
                    '<div class="notice notice-warn">Rejected: this bookmark is out of '
                    'date or not from next-role. Drag a fresh Send JD link from '
                    '/today to your bookmarks bar.</div>')}, status=403)
                return
            job_id = str(body.get("job_id") or "").strip()
            if not job_id.isdigit():
                self.send_json({"status": "bad_request", "staging_id": "", "html": (
                    '<div class="notice notice-warn">No LinkedIn job id in the '
                    'request.</div>')}, status=400)
                return
            status, row, msg = receive_bookmarklet_jd(
                job_id, str(body.get("jd_text") or "").strip(), bool(body.get("closed")))
            self.send_json({
                "status":     status,
                "staging_id": (row or {}).get("staging_id", ""),
                "message":    msg,
                "html":       render_receive_jd_result(status, row, msg),
            })
            return

        # ── /answer-questions/* — JSON in, JSON out ─────────────────────────
        if path == "/answer-questions/add":
            def _do(aq, body):
                job_id   = (body.get("job_id") or "").strip()
                qtext    = (body.get("question_text") or "").strip()
                qclass   = (body.get("question_class") or "").strip()
                cap      = body.get("char_cap")
                if not job_id or not qtext or qclass not in ("motivation", "behavioral"):
                    return False, None, "missing job_id / question_text / question_class"
                rec = aq.add_question(job_id, qtext, qclass, cap)
                return True, _aq_card_html(job_id, rec), None
            self._aq_handle(_do); return

        if path == "/answer-questions/delete":
            def _do(aq, body):
                job_id = (body.get("job_id") or "").strip()
                qid    = (body.get("question_id") or "").strip()
                if not job_id or not qid:
                    return False, None, "missing job_id / question_id"
                removed = aq.delete_question(job_id, qid)
                if not removed:
                    return False, None, "question not found"
                return True, None, None
            self._aq_handle(_do); return

        if path == "/answer-questions/generate":
            def _do(aq, body):
                job_id = (body.get("job_id") or "").strip()
                qid    = (body.get("question_id") or "").strip()
                if not job_id or not qid:
                    return False, None, "missing job_id / question_id"
                rec = aq.generate_answer(job_id, qid)
                return True, _aq_card_html(job_id, rec), None
            self._aq_handle(_do); return

        if path == "/answer-questions/save-edit":
            def _do(aq, body):
                job_id = (body.get("job_id") or "").strip()
                qid    = (body.get("question_id") or "").strip()
                text   = body.get("answer") or ""
                if not job_id or not qid:
                    return False, None, "missing job_id / question_id"
                rec = aq.save_edit(job_id, qid, text)
                return True, _aq_card_html(job_id, rec), None
            self._aq_handle(_do); return

        if path == "/answer-questions/finalize":
            def _do(aq, body):
                job_id = (body.get("job_id") or "").strip()
                qid    = (body.get("question_id") or "").strip()
                if not job_id or not qid:
                    return False, None, "missing job_id / question_id"
                rec = aq.finalize_answer(job_id, qid)
                return True, _aq_card_html(job_id, rec), None
            self._aq_handle(_do); return

        if path == "/answer-questions/unfinalize":
            def _do(aq, body):
                job_id = (body.get("job_id") or "").strip()
                qid    = (body.get("question_id") or "").strip()
                if not job_id or not qid:
                    return False, None, "missing job_id / question_id"
                rec = aq.unfinalize_answer(job_id, qid)
                return True, _aq_card_html(job_id, rec), None
            self._aq_handle(_do); return

        if path == "/answer-questions/override":
            def _do(aq, body):
                job_id = (body.get("job_id") or "").strip()
                qid    = (body.get("question_id") or "").strip()
                if not job_id or not qid:
                    return False, None, "missing job_id / question_id"
                aq.update_question_override(job_id, qid, body.get("override_notes") or "")
                return True, None, None  # silent autosave, no card swap
            self._aq_handle(_do); return

        if path == "/answer-questions/entries":
            def _do(aq, body):
                job_id = (body.get("job_id") or "").strip()
                qid    = (body.get("question_id") or "").strip()
                slugs  = body.get("slugs") or []
                if not job_id or not qid:
                    return False, None, "missing job_id / question_id"
                if not isinstance(slugs, list):
                    return False, None, "slugs must be a list"
                rec = aq.update_resume_entries(job_id, qid, slugs)
                return True, _aq_card_html(job_id, rec), None
            self._aq_handle(_do); return

        if path == "/answer-questions/entry-notes":
            def _do(aq, body):
                notes = body.get("notes")
                if not isinstance(notes, dict):
                    return False, None, "notes must be a dict"
                aq.save_entry_notes(notes)
                return True, None, None
            self._aq_handle(_do); return

        if path == "/today/crawl/start":
            length = int(self.headers.get("Content-Length", 0))
            if length:
                self.rfile.read(length)
            start_crawl()
            self.redirect_today("crawl")
            return

        if path == "/today/linkedin/fetch":
            length = int(self.headers.get("Content-Length", 0))
            raw    = self.rfile.read(length).decode("utf-8") if length else ""
            view   = staged_view_param(parse_qs(raw))
            ok, n, output = run_linkedin_fetch()
            if ok:
                set_linkedin_flash("ok", f"Fetched {n} new job(s).{mail_archive_note(output)}")
            else:
                tail_lines = [l for l in output.splitlines() if l.strip()][-3:]
                tail = "; ".join(tail_lines) or "see server log"
                set_linkedin_flash("warn", f"Fetch failed — {tail}")
            self.redirect_today("linkedin_ingest", view=view)
            return

        if path == "/today/linkedin/ingest":
            length     = int(self.headers.get("Content-Length", 0))
            raw        = self.rfile.read(length).decode("utf-8")
            params     = parse_qs(raw)
            def g(k):  return params.get(k, [""])[0].strip()
            view       = staged_view_param(params)
            staging_id = g("staging_id")
            company    = g("company")
            title      = g("title")
            location   = g("location")
            apply_url  = g("apply_url")
            posted     = g("posted")
            jd_text    = g("jd_text")

            if not staging_id:
                set_linkedin_flash("warn", "Ingest failed — missing staging_id.")
            elif len(jd_text) < MIN_JD_LENGTH:
                set_linkedin_flash(
                    "warn",
                    f"Ingest failed — JD must be at least {MIN_JD_LENGTH} chars "
                    f"(got {len(jd_text)}). Paste the full description.",
                )
            elif not (company and title and apply_url):
                set_linkedin_flash("warn", "Ingest failed — company, title, and apply URL are required.")
            else:
                success, output = run_ingest(apply_url, company, title, location, jd_text, posted)
                if success:
                    remove_staged(staging_id)
                    set_linkedin_flash("ok", f"Ingested: {company} — {title}")
                else:
                    tail_lines = [l for l in output.splitlines() if l.strip()][-3:]
                    tail = "; ".join(tail_lines) or "see server log"
                    set_linkedin_flash("warn", f"Ingest failed — {tail}")

            if staging_id:
                anchor_flash(_linkedin_flash, f"row-{staging_id}")
            self.redirect_today("linkedin_ingest", view=view)
            return

        if path == "/today/linkedin/prefilter":
            length = int(self.headers.get("Content-Length", 0))
            raw    = self.rfile.read(length).decode("utf-8") if length else ""
            view   = staged_view_param(parse_qs(raw))
            ok, n_pass, n_fail, n_deleted, output = run_linkedin_prefilter()
            if ok:
                msg = f"Pre-filter applied — {n_pass} passing, {n_fail} failing."
                if n_deleted:
                    msg += f" {n_deleted} crawl-covered row(s) deleted."
                set_linkedin_flash("ok", msg)
            else:
                tail_lines = [l for l in output.splitlines() if l.strip()][-3:]
                tail = "; ".join(tail_lines) or "see server log"
                set_linkedin_flash("warn", f"Pre-filter failed — {tail}")
            self.redirect_today("linkedin_ingest", view=view)
            return

        if path == "/today/linkedin/discard_failing":
            length = int(self.headers.get("Content-Length", 0))
            raw    = self.rfile.read(length).decode("utf-8") if length else ""
            view   = staged_view_param(parse_qs(raw))
            n = discard_failing_staged()
            set_linkedin_flash("info", f"Discarded {n} failing row(s).")
            self.redirect_today("linkedin_ingest", view=view)
            return

        if path == "/today/linkedin/fetchjd":
            length     = int(self.headers.get("Content-Length", 0))
            raw        = self.rfile.read(length).decode("utf-8")
            params     = parse_qs(raw)
            view       = staged_view_param(params)
            staging_id = params.get("staging_id", [""])[0].strip()

            if not staging_id:
                set_linkedin_flash("warn", "Fetch JD failed — missing staging_id.")
                self.redirect_today("linkedin_ingest", view=view)
                return

            ok, msg = fetch_jd_for_staged(staging_id)
            kind    = "ok" if ok else "warn"
            set_linkedin_flash(kind, f"Fetch JD: {msg}")
            anchor_flash(_linkedin_flash, f"row-{staging_id}")
            self.redirect_today("linkedin_ingest", fragment=f"row-{staging_id}", view=view)
            return

        if path == "/today/linkedin/discard":
            length     = int(self.headers.get("Content-Length", 0))
            raw        = self.rfile.read(length).decode("utf-8")
            params     = parse_qs(raw)
            view       = staged_view_param(params)
            staging_id = params.get("staging_id", [""])[0].strip()
            if staging_id:
                target = remove_staged(staging_id)
                if target:
                    set_linkedin_flash(
                        "info",
                        f"Discarded: {target.get('company','?')} — {target.get('title','?')}",
                    )
            self.redirect_today("linkedin_ingest", view=view)
            return

        if path == "/today/cl/generate":
            length = int(self.headers.get("Content-Length", 0))
            raw    = self.rfile.read(length).decode("utf-8")
            params = parse_qs(raw)
            job_id = params.get("job_id", [""])[0].strip()

            node_bin = resolve_node()
            if not job_id:
                set_cl_flash("warn", "Generate CL failed — missing job_id.")
            elif not node_bin:
                set_cl_flash("warn", NODE_MISSING_MSG)
            else:
                cmd = [node_bin, str(SCRIPTS / "generate_cl.js"), "--job-id", job_id]
                # Pass --country from the Python SSOT (config.derive_country) so
                # the locked visa paragraph is applied. Don't rely on
                # generate_cl.js's own JS location derivation — it doesn't know
                # city/province forms ("Galway", "London, ON"). Mirrors
                # run.generate_cover_letters: US gets no paragraph (citizen),
                # OTHER falls back to config.COVER_LETTER_FALLBACK_COUNTRY.
                _j = next((j for j in load_pipeline() if j.get("job_id") == job_id), None)
                if _j:
                    _ctry = derive_country(_j.get("location", ""))
                    if _ctry != "US":
                        cmd += ["--country",
                                COVER_LETTER_FALLBACK_COUNTRY if _ctry == "OTHER" else _ctry]
                try:
                    result = subprocess.run(
                        cmd, cwd=ROOT,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        encoding="utf-8", errors="replace",
                        timeout=120,
                    )
                    if result.returncode == 0:
                        # Re-load to find the new filename for the flash.
                        jobs = load_pipeline()
                        job  = next((j for j in jobs if j.get("job_id") == job_id), None)
                        fname = (job or {}).get("cover_letter_path", "").split("/")[-1]
                        set_cl_flash(
                            "ok",
                            f"Cover letter generated: {fname}" if fname else "Cover letter generated.",
                        )
                    else:
                        tail = "; ".join([l for l in (result.stdout or "").splitlines() if l.strip()][-3:])
                        set_cl_flash("warn", f"Generate CL failed — {tail or 'see server log'}")
                except subprocess.TimeoutExpired:
                    set_cl_flash("warn", "Generate CL timed out after 120s.")
                except Exception as e:
                    set_cl_flash("warn", f"Failed to launch generate_cl.js: {e}")

            if job_id:
                anchor_flash(_cl_flash, f"cl-{job_id}")
            self.redirect_or_today(params, "cover_letters", fragment=f"cl-{job_id}")
            return

        if path == "/today/company/research":
            length = int(self.headers.get("Content-Length", 0))
            raw    = self.rfile.read(length).decode("utf-8")
            params = parse_qs(raw)
            company_id = params.get("company_id", [""])[0].strip()

            if not company_id:
                set_research_flash("warn", "Research failed — missing company_id.")
            else:
                ok, msg = run_company_research(company_id)
                set_research_flash("ok" if ok else "warn", msg)

            job_id = params.get("job_id", [""])[0].strip()
            if job_id:
                anchor_flash(_research_flash, f"cl-{job_id}")
            self.redirect_or_today(params, "cover_letters")
            return

        if path == "/today/comp/estimate":
            length = int(self.headers.get("Content-Length", 0))
            raw    = self.rfile.read(length).decode("utf-8")
            params = parse_qs(raw)
            job_id = params.get("job_id", [""])[0].strip()

            if not job_id:
                set_cl_flash("warn", "Comp estimate failed — missing job_id.")
            else:
                cmd = [sys.executable, str(SCRIPTS / "comp_estimate.py"), "--job-id", job_id]
                try:
                    result = subprocess.run(
                        cmd, cwd=ROOT,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        encoding="utf-8", errors="replace",
                        timeout=120,
                    )
                    if result.returncode == 0:
                        ests = load_comp_estimates_by_job()
                        rec  = ests.get(job_id)
                        if rec:
                            est = rec.get("estimate", {})
                            cur = est.get("currency", "")
                            tgt = (est.get("base") or {}).get("target")
                            conf = est.get("confidence", "")
                            if tgt:
                                set_cl_flash("ok",
                                    f"Comp estimate: {cur} {tgt:,} target ({conf} confidence).")
                            else:
                                set_cl_flash("ok", "Comp estimate generated.")
                        else:
                            set_cl_flash("ok", "Comp estimate generated.")
                    else:
                        tail = "; ".join([l for l in (result.stdout or "").splitlines() if l.strip()][-3:])
                        set_cl_flash("warn", f"Comp estimate failed — {tail or 'see server log'}")
                except subprocess.TimeoutExpired:
                    set_cl_flash("warn", "Comp estimate timed out after 120s.")
                except Exception as e:
                    set_cl_flash("warn", f"Failed to launch comp_estimate.py: {e}")

            if job_id:
                anchor_flash(_cl_flash, f"cl-{job_id}")
            self.redirect_or_today(params, "cover_letters", fragment=f"cl-{job_id}")
            return

        if path == "/today/cl/open":
            length = int(self.headers.get("Content-Length", 0))
            raw    = self.rfile.read(length).decode("utf-8")
            params = parse_qs(raw)
            job_id = params.get("job_id", [""])[0].strip()

            jobs = load_pipeline()
            job  = next((j for j in jobs if j.get("job_id") == job_id), None)
            rel  = (job or {}).get("cover_letter_path", "")
            if not job:
                set_cl_flash("warn", "Open failed — job not found.")
            elif not rel:
                set_cl_flash("warn", "Open failed — no cover_letter_path on this job. Generate first.")
            else:
                file_path = ROOT / rel
                if not file_path.exists():
                    set_cl_flash("warn", f"Open failed — file missing: {file_path}")
                else:
                    try:
                        os.startfile(str(file_path))   # Windows; launches default app
                    except Exception as e:
                        set_cl_flash("warn", f"Open failed — {e}")

            if job_id:
                anchor_flash(_cl_flash, f"cl-{job_id}")
            self.redirect_or_today(params, "cover_letters", fragment=f"cl-{job_id}")
            return

        if path == "/today/cl/archive":
            length = int(self.headers.get("Content-Length", 0))
            raw    = self.rfile.read(length).decode("utf-8")
            params = parse_qs(raw)
            job_id = params.get("job_id", [""])[0].strip()

            if job_id:
                p = DATA_DIR / "job_pipeline.json"
                if p.exists():
                    jobs = json.loads(p.read_text(encoding="utf-8"))
                    target = next((j for j in jobs if j.get("job_id") == job_id), None)
                    if target:
                        target["pipeline_status"] = "archived"
                        p.write_text(
                            json.dumps(jobs, indent=2, ensure_ascii=False),
                            encoding="utf-8",
                        )
                        set_cl_flash(
                            "info",
                            f"Archived: {target.get('company_name','?')} — {target.get('title','?')}",
                        )
                    else:
                        set_cl_flash("warn", "Archive failed — job not found.")

            # The row is gone after this, so drop its #cl-<id> fragment and land
            # on the section instead (same page of the queue via return_to).
            _strip_row_fragment(params)
            if job_id:
                anchor_flash(_cl_flash, f"cl-{job_id}")
            self.redirect_or_today(params, "cover_letters")
            return

        if path == "/today/apply/log":
            length = int(self.headers.get("Content-Length", 0))
            raw    = self.rfile.read(length).decode("utf-8")
            params = parse_qs(raw)
            job_id = params.get("job_id", [""])[0].strip()
            force  = params.get("force", [""])[0].strip() == "1"

            if not job_id:
                set_cl_flash("warn", "Mark Applied failed — missing job_id.")
            else:
                cmd = [
                    sys.executable, str(SCRIPTS / "update_status.py"), "log",
                    "--job-id", job_id, "--method", "direct",
                ]
                if force:
                    cmd.append("--force")
                try:
                    result = subprocess.run(
                        cmd, cwd=ROOT,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        encoding="utf-8", errors="replace",
                        timeout=60,
                    )
                    if result.returncode == 0:
                        set_cl_flash("ok", "Application logged. Row moves to Status updates section.")
                    else:
                        tail = "; ".join([l for l in (result.stdout or "").splitlines() if l.strip()][-3:])
                        set_cl_flash("warn", f"Mark Applied failed — {tail or 'see server log'}")
                except Exception as e:
                    set_cl_flash("warn", f"Failed to launch update_status.py: {e}")

            # The row is gone after this, so drop its #cl-<id> fragment and land
            # on the section instead (same page of the queue via return_to).
            _strip_row_fragment(params)
            if job_id:
                anchor_flash(_cl_flash, f"cl-{job_id}")
            self.redirect_or_today(params, "cover_letters")
            return

        if path == "/today/toggle":
            length  = int(self.headers.get("Content-Length", 0))
            raw     = self.rfile.read(length).decode("utf-8")
            params  = parse_qs(raw)
            section = params.get("section", [""])[0].strip()

            valid = {sid for sid, _, _ in CHECKLIST_SECTIONS}
            if section in valid:
                today_iso      = date.today().isoformat()
                state          = load_daily_state(today_iso)
                state[section] = not state.get(section, False)
                save_daily_state(today_iso, state)

            self.redirect_today(section if section in valid else None)
            return

        if path.startswith("/today/study/"):
            # /today/study/<kind>/<action> — kind: algorithm | interview;
            # action: save | complete | skip | revert | explain.
            length = int(self.headers.get("Content-Length", 0))
            params = parse_qs(self.rfile.read(length).decode("utf-8"),
                              keep_blank_values=True)
            _, _, _, kind, action = (path.split("/") + [""] * 5)[:5]
            sid = next((s for s, k in STUDY_SECTION_KINDS.items() if k == kind),
                       None)
            num_raw = params.get("number", [""])[0].strip()
            if sid is None or not num_raw.isdigit():
                self.redirect_today()
                return
            number = int(num_raw)
            item   = study_drills.find_item(kind, number)
            title  = item["title"] if item else f"#{number}"

            if action == "save" and kind == "algorithm":
                # Store every language whose textarea changed. An untouched
                # starter stub isn't an attempt, so it's never saved.
                rec   = study_drills.get_record(kind, number)
                stubs = (study_drills.split_algorithm_item(item["body"])["stubs"]
                         if item else {})
                saved = []
                for lang in DRILL_LANGUAGES:
                    code = params.get(f"code_{lang}", [None])[0]
                    if code is None:
                        continue
                    code = code.replace("\r\n", "\n")
                    prev = ((rec.get("attempts") or {}).get(lang) or {}).get("code")
                    if code == (prev if prev is not None else stubs.get(lang, "")):
                        continue
                    if study_drills.save_attempt(number, lang, code):
                        saved.append(DRILL_LANGUAGES[lang].label)
                if params.get("action", [""])[0] == "complete":
                    study_drills.mark_complete(kind, number)
                    set_study_flash(kind, "ok",
                                    f"Completed #{number} {title}"
                                    + (f" — saved your {' and '.join(saved)} code"
                                       if saved else "")
                                    + ". Next pattern is showing.")
                else:
                    set_study_flash(kind, "ok" if saved else "info",
                                    f"Saved your {' and '.join(saved)} code."
                                    if saved else "No changes to save.")
            elif action == "complete":
                if study_drills.mark_complete(kind, number):
                    set_study_flash(kind, "ok", f"Reviewed #{number} {title}. "
                                                f"Next question is showing.")
                else:
                    set_study_flash(kind, "warn", f"Unknown item #{number}.")
            elif action == "skip":
                if study_drills.skip_item(kind, number):
                    set_study_flash(kind, "info", f"Skipped #{number} {title} — "
                                                  f"it moved to the back of the rotation.")
            elif action == "revert":
                if study_drills.revert_complete(kind, number):
                    set_study_flash(kind, "ok", f"Undid today's completion of "
                                                f"#{number} {title}.")
                else:
                    set_study_flash(kind, "warn", f"Nothing to undo for #{number}.")
            elif action == "explain" and kind == "algorithm":
                cmd = [sys.executable, "-u", str(SCRIPTS / "study_drills.py"),
                       "explain", "--number", str(number)]
                try:
                    r = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, encoding="utf-8",
                                       errors="replace", timeout=180)
                    ok, outp = r.returncode == 0, r.stdout or ""
                except Exception as e:  # noqa: BLE001
                    ok, outp = False, str(e)
                if ok:
                    set_study_flash(kind, "ok", f"Explanation ready for #{number} "
                                                f"{title} — open “How it works”.")
                else:
                    tail = "; ".join([l for l in outp.splitlines() if l.strip()][-2:])
                    set_study_flash(kind, "warn",
                                    f"Explanation failed — {tail or 'see server log'}")
            self.redirect_today(sid)
            return

        if path == "/today/drill/generate":
            length = int(self.headers.get("Content-Length", 0))
            params = parse_qs(self.rfile.read(length).decode("utf-8"))
            # Each language is its own numbering track, so every drill action
            # carries the language the form was rendered for.
            lang    = drill_lang(params.get("language", [""])[0].strip()).key
            ok, out = run_drill_command("generate", "--language", lang)
            if ok:
                num = next((l.split(":", 1)[1].strip()
                            for l in out.splitlines() if l.startswith("GENERATED:")), "?")
                set_drill_flash("ok", f"Generated {drill_lang(lang).label} "
                                      f"Drill {num}.")
            else:
                tail = "; ".join([l for l in out.splitlines() if l.strip()][-2:])
                set_drill_flash("warn", f"Generate failed — {tail or 'see server log'}")
            self.redirect_or_today(params, "code_drills", view=lang)
            return

        if path == "/today/drill/review":
            length = int(self.headers.get("Content-Length", 0))
            params = parse_qs(self.rfile.read(length).decode("utf-8"))
            number = params.get("number", [""])[0].strip()
            part   = params.get("part", [""])[0].strip()
            lang   = drill_lang(params.get("language", [""])[0].strip()).key
            if not number:
                set_drill_flash("warn", "Review failed — missing drill number.")
            else:
                args = (["review", "--number", number, "--language", lang]
                        + (["--part", part] if part else []))
                ok, out = run_drill_command(*args)
                if ok:
                    where = f" part {part}" if part else ""
                    set_drill_flash("ok", f"Feedback ready for Drill {number}{where} (below).")
                else:
                    tail = "; ".join([l for l in out.splitlines() if l.strip()][-2:])
                    set_drill_flash("warn", f"Review failed — {tail or 'see server log'}")
            self.redirect_or_today(params, "code_drills", view=lang)
            return

        if path == "/today/drill/solve":
            length = int(self.headers.get("Content-Length", 0))
            params = parse_qs(self.rfile.read(length).decode("utf-8"))
            number = params.get("number", [""])[0].strip()
            part   = params.get("part", [""])[0].strip()
            lang   = drill_lang(params.get("language", [""])[0].strip()).key
            if not number:
                set_drill_flash("warn", "Correct answer failed — missing drill number.")
            else:
                args = (["solve", "--number", number, "--language", lang]
                        + (["--part", part] if part else []))
                ok, out = run_drill_command(*args)
                if ok:
                    where = f" part {part}" if part else ""
                    # solve only stores + displays; the source files are rewritten
                    # by Finish, never by generating the answer on its own.
                    set_drill_flash("ok", f"Correct answer ready for Drill "
                                          f"{number}{where} (below).")
                else:
                    tail = "; ".join([l for l in out.splitlines() if l.strip()][-2:])
                    set_drill_flash("warn", f"Correct answer failed — {tail or 'see server log'}")
            self.redirect_or_today(params, "code_drills", view=lang)
            return

        if path == "/today/drill/finish":
            length = int(self.headers.get("Content-Length", 0))
            params = parse_qs(self.rfile.read(length).decode("utf-8"))
            number = params.get("number", [""])[0].strip()
            part   = params.get("part", [""])[0].strip()
            lang   = drill_lang(params.get("language", [""])[0].strip()).key
            if not number:
                set_drill_flash("warn", "Finish failed — missing drill number.")
            else:
                # Grade + reference answer + mark complete, in one step. Two
                # Claude calls back to back, hence the longer timeout.
                args = (["finish", "--number", number, "--language", lang]
                        + (["--part", part] if part else []))
                ok, out = run_drill_command(*args, timeout=420)
                if ok:
                    files = [l.split(": ", 1)[1].strip() for l in out.splitlines()
                             if l.startswith("Rewrote with reference solution: ")]
                    extra = (" " + ", ".join(f.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
                                             for f in files)
                             + " rewritten with the reference solution — a clean "
                               "base for the next part. Your attempt is saved and "
                               "restorable via Undo.") if files else ""
                    warn = [l for l in out.splitlines() if l.startswith("WARNING:")]
                    set_drill_flash(
                        "ok" if not warn else "warn",
                        f"Part {part or ''} graded and marked complete.{extra}"
                        + (f" {warn[0]}" if warn else
                           " Feedback and the answer are below."))
                else:
                    tail = "; ".join([l for l in out.splitlines() if l.strip()][-2:])
                    set_drill_flash("warn", f"Finish failed — {tail or 'see server log'}. "
                                            f"The part is still open.")
            self.redirect_or_today(params, "code_drills", view=lang)
            return

        if path == "/today/drill/clarify":
            length = int(self.headers.get("Content-Length", 0))
            params = parse_qs(self.rfile.read(length).decode("utf-8"))
            number   = params.get("number", [""])[0].strip()
            part     = params.get("part", [""])[0].strip()
            question = params.get("question", [""])[0].strip()
            lang     = drill_lang(params.get("language", [""])[0].strip()).key
            if not number or not question:
                set_drill_flash("warn", "Ask failed — missing question.")
            else:
                args = (["clarify", "--number", number, "--question", question,
                         "--language", lang]
                        + (["--part", part] if part else []))
                ok, out = run_drill_command(*args, timeout=120)
                if ok:
                    set_drill_flash("ok", "Answered — see below the prompt.")
                else:
                    tail = "; ".join([l for l in out.splitlines() if l.strip()][-2:])
                    set_drill_flash("warn", f"Ask failed — {tail or 'see server log'}")
            self.redirect_or_today(params, "code_drills", view=lang)
            return

        if path == "/today/drill/revert":
            length = int(self.headers.get("Content-Length", 0))
            params = parse_qs(self.rfile.read(length).decode("utf-8"))
            number = params.get("number", [""])[0].strip()
            part   = params.get("part", [""])[0].strip()
            lang   = drill_lang(params.get("language", [""])[0].strip()).key
            if not number:
                set_drill_flash("warn", "Undo failed — missing drill number.")
            else:
                # No Claude call: this only removes what finish added.
                args = (["revert", "--number", number, "--language", lang]
                        + (["--part", part] if part else []))
                ok, out = run_drill_command(*args, timeout=60)
                if ok:
                    set_drill_flash(
                        "ok", f"Undid the finish of Drill {number} part {part or ''} — "
                              f"it's open again, and its grade, reference answer and "
                              f"last review were dropped. Your own code is untouched.")
                else:
                    tail = "; ".join([l for l in out.splitlines() if l.strip()][-2:])
                    set_drill_flash("warn", f"Undo failed — {tail or 'see server log'}")
            self.redirect_or_today(params, "code_drills", view=lang)
            return

        if path == "/today/drill/complete":
            length = int(self.headers.get("Content-Length", 0))
            params = parse_qs(self.rfile.read(length).decode("utf-8"))
            number = params.get("number", [""])[0].strip()
            part   = params.get("part", [""])[0].strip()
            lang   = drill_lang(params.get("language", [""])[0].strip()).key
            # Completing the LAST part completes the drill; until then the next
            # part is simply revealed in its place.
            rec = (mark_drill_part_complete(int(number),
                                            int(part) if part else None, lang)
                   if number else None)
            if rec:
                banked, total = drill_part_progress(rec)
                if rec.get("status") == "complete":
                    set_drill_flash("ok", f"Drill {number} complete — all {total} "
                                          f"part(s) done. Generate a new drill next.")
                else:
                    set_drill_flash("ok", f"Drill {number} part {part or banked} "
                                          f"complete — {banked} of {total} done. "
                                          f"Next part is now showing.")
            else:
                set_drill_flash("warn", "Complete failed — unknown drill or part.")
            self.redirect_or_today(params, "code_drills", view=lang)
            return

        if path == "/today/drill/open-ide":
            import shutil
            length = int(self.headers.get("Content-Length", 0))
            params = parse_qs(self.rfile.read(length).decode("utf-8"))
            lang   = drill_lang(params.get("language", [""])[0].strip()).key
            # The ROOT, not the per-language subdirectory: one editor window
            # holding every track is the point of the shared project.
            folder = str(MANUAL_CODE_DRILLS_DIR)
            if not MANUAL_CODE_DRILLS_DIR.is_dir():
                set_drill_flash("warn", f"Folder not found: {folder}")
            else:
                # Resolve the editor launcher (default "code"). On Windows the VS
                # Code CLI is code.cmd, which CreateProcess can't run directly, so
                # route .cmd/.bat through cmd /c.
                launcher = shutil.which(EDITOR_CMD) or EDITOR_CMD
                if launcher.lower().endswith((".cmd", ".bat")):
                    cmd = ["cmd", "/c", launcher, folder]
                else:
                    cmd = [launcher, folder]
                try:
                    subprocess.Popen(cmd)
                    set_drill_flash("ok", "Opening manual-code-drills in your editor…")
                except Exception as e:  # noqa: BLE001
                    # Editor launch failed — fall back to the OS file manager.
                    try:
                        os.startfile(folder)   # Windows
                        set_drill_flash(
                            "info",
                            f"Editor launch failed ({e}); opened the folder in "
                            "Explorer instead. Set NEXTROLE_EDITOR_CMD if your "
                            "editor CLI isn't 'code'.")
                    except Exception as e2:  # noqa: BLE001
                        set_drill_flash("warn", f"Open failed — {e2}")
            self.redirect_or_today(params, "code_drills", view=lang)
            return

        if path == "/today/status":
            length = int(self.headers.get("Content-Length", 0))
            raw    = self.rfile.read(length).decode("utf-8")
            params = parse_qs(raw)
            app_id = params.get("app_id", [""])[0].strip()
            action = params.get("action", [""])[0].strip()

            # "revert" is an undo, not a status transition: it deletes the
            # application and returns the job to the pipeline. Handled before
            # STATUS_ACTION_MAP because it deliberately isn't in it.
            if app_id and action == "revert":
                subprocess.run(
                    [sys.executable, str(SCRIPTS / "update_status.py"),
                     "revert", "--app-id", app_id],
                    cwd=ROOT,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    encoding="utf-8", errors="replace",
                )
            elif app_id and action in STATUS_ACTION_MAP:
                status, reason = STATUS_ACTION_MAP[action]
                cmd = [
                    sys.executable, str(SCRIPTS / "update_status.py"),
                    "status",
                    "--app-id", app_id,
                    "--status", status,
                ]
                if reason:
                    cmd += ["--rejection-reason", reason]
                subprocess.run(
                    cmd, cwd=ROOT,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    encoding="utf-8", errors="replace",
                )

            self.redirect_today("status_updates")
            return

        if path == "/today/inbox/scan":
            length = int(self.headers.get("Content-Length", 0))
            if length:
                self.rfile.read(length)
            ok, n, output = run_inbox_scan()
            if ok:
                set_inbox_flash("ok", f"Inbox scan complete — {n} new match(es).{application_limit_note(output)}{mail_archive_note(output)}")
            else:
                tail = "; ".join([l for l in output.splitlines() if l.strip()][-3:])
                set_inbox_flash("warn", f"Inbox scan failed — {tail or 'see server log'}")
            self.redirect_today("status_updates")
            return

        if path == "/today/inbox/apply":
            length   = int(self.headers.get("Content-Length", 0))
            raw      = self.rfile.read(length).decode("utf-8")
            params   = parse_qs(raw)
            match_id = params.get("match_id", [""])[0].strip()

            match = next((m for m in load_inbox_matches()
                          if m.get("match_id") == match_id), None)
            if not match:
                set_inbox_flash("warn", "Apply failed — match not found.")
            else:
                app_id = match.get("application_id")
                live   = next((a for a in load_applications()
                               if a.get("application_id") == app_id), None)
                current = live.get("status") if live else match.get("app_status")
                sug_status, sug_reason = inbox_match_suggestion(match, current)
                action = inbox_suggestion_action(sug_status, sug_reason)
                if not app_id or action not in STATUS_ACTION_MAP:
                    set_inbox_flash("warn", "Apply failed — unknown suggestion.")
                else:
                    status, reason = STATUS_ACTION_MAP[action]
                    cmd = [
                        sys.executable, str(SCRIPTS / "update_status.py"),
                        "status", "--app-id", app_id, "--status", status,
                        "--notes", "Applied from inbox scan.",
                    ]
                    if reason:
                        cmd += ["--rejection-reason", reason]
                    result = subprocess.run(
                        cmd, cwd=ROOT,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        encoding="utf-8", errors="replace",
                    )
                    if result.returncode == 0:
                        remove_inbox_match(match_id)
                        set_inbox_flash(
                            "ok",
                            f"{match.get('company_name','?')} → "
                            f"{status.replace('_', ' ')}.",
                        )
                    else:
                        tail = "; ".join(
                            [l for l in (result.stdout or "").splitlines() if l.strip()][-3:])
                        set_inbox_flash("warn", f"Apply failed — {tail or 'see server log'}")

            if match_id:
                anchor_flash(_inbox_flash, f"match-{match_id}")
            self.redirect_today("status_updates")
            return

        if path == "/today/inbox/dismiss":
            length   = int(self.headers.get("Content-Length", 0))
            raw      = self.rfile.read(length).decode("utf-8")
            params   = parse_qs(raw)
            match_id = params.get("match_id", [""])[0].strip()
            if match_id:
                target = remove_inbox_match(match_id)
                if target:
                    set_inbox_flash(
                        "info", f"Dismissed match for {target.get('company_name','?')}.")
            if match_id:
                anchor_flash(_inbox_flash, f"match-{match_id}")
            self.redirect_today("status_updates")
            return

        if path != "/ingest":
            self.send_html("<h1>Not found</h1>", 404)
            return

        length  = int(self.headers.get("Content-Length", 0))
        raw     = self.rfile.read(length).decode("utf-8")
        params  = parse_qs(raw)

        def get(key): return params.get(key, [""])[0].strip()

        url      = get("url")
        company  = get("company")
        title    = get("title")
        location = get("location")
        posted   = get("posted")
        jd_text  = get("jd_text")

        # If JD was pasted directly, skip fetch
        if jd_text and len(jd_text) >= MIN_JD_LENGTH:
            print(f"  Ingesting (paste mode): {company} — {title}")
            success, output = run_ingest(url, company, title, location, jd_text, posted)
            notice = (
                f'<div class="notice notice-ok">✓ Job ingested successfully.</div>'
                if success else
                f'<div class="notice notice-warn">Ingest failed — see output below.</div>'
            )
            html = page("Ingested", f"""
            <div class="card">
              {notice}
              <pre>{output}</pre>
              <a href="/" class="btn btn-primary" style="margin-top:12px">Add another</a>
              <a href="/pipeline" class="btn btn-secondary">View pipeline</a>
            </div>""")
            self.send_html(html)
            return

        # Try to fetch JD from URL
        print(f"  Fetching: {url}")
        jd_text, fetched = fetch_jd(url)

        if fetched:
            # Auto-ingest
            print(f"  Ingesting: {company} — {title}")
            success, output = run_ingest(url, company, title, location, jd_text, posted)
            notice = (
                '<div class="notice notice-ok">✓ Job ingested successfully.</div>'
                if success else
                '<div class="notice notice-warn">Ingest failed — see output below.</div>'
            )
            html = page("Ingested", f"""
            <div class="card">
              {notice}
              <pre>{output}</pre>
              <a href="/" class="btn btn-primary" style="margin-top:12px">Add another</a>
              <a href="/pipeline" class="btn btn-secondary">View pipeline</a>
            </div>""")
        else:
            # JS-rendered page — show paste form
            notice = (
                "This page requires JavaScript to load (e.g. Workday). "
                "Open the job posting in your browser, select all the job description "
                "text, copy it, and paste it below."
            )
            html = ingest_form(
                url=url, company=company, title=title,
                location=location, posted=posted,
                notice=notice, show_paste=True
            )

        self.send_html(html)


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Local web UI for job ingestion.")
    parser.add_argument("--port", type=int, default=5000, metavar="PORT")
    parser.add_argument("--no-browser", action="store_true",
                        help="Don't auto-open browser")
    args = parser.parse_args()

    server      = HTTPServer(("localhost", args.port), Handler)
    url         = f"http://localhost:{args.port}"
    landing_url = f"{url}/today"

    print(f"next-role server running at {url}")
    print(f"Daily checklist: {landing_url}")
    print("Press Ctrl+C to stop.\n")

    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(landing_url)).start()

    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping server...")
        server.shutdown()
        server.server_close()
        print("Server stopped.")


if __name__ == "__main__":
    main()
