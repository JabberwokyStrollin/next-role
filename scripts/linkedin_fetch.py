"""
linkedin_fetch.py — IMAP fetch of LinkedIn job-alert emails.

Connects via IMAP, searches the inbox for messages from senders in
data/email_config.json received within the last FETCH_WINDOW_DAYS days, parses
each message's HTML for job listings, and writes them to data/email_staged.json
for the /today UI to render.

Read-flag independence. The server \\Seen flag is neither consulted nor set:
the search has no UNSEEN term, every fetch uses BODY.PEEK, and no STORE is
issued. Harvested alerts are then moved out of the inbox (mail_archive.py). Opening an alert in your mail client therefore can't hide it from us
(it used to — the search was UNSEEN-only), and we never change what you've
read. Dedup is data/email_state.json's Message-ID list alone, the same model
inbox_scan.py uses.

Credentials via env vars (matches scripts/config.py ANTHROPIC_API_KEY pattern):
    NEXTROLE_IMAP_HOST          (e.g. imap.gmail.com)
    NEXTROLE_IMAP_USER          (full email address)
    NEXTROLE_IMAP_APP_PASSWORD  (Gmail/provider app password — NOT login password)

Usage:
    python scripts/linkedin_fetch.py
    python scripts/linkedin_fetch.py --dry-run     # parse only, no state write
    python scripts/linkedin_fetch.py --sample FILE # parse a local .eml (no IMAP)

Output (last line of stdout, machine-readable):
    FETCHED: <n_new_jobs>      on success
    ERROR: <message>           on failure
"""

import argparse
import email
import imaplib
import json
import os
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from mail_archive import (
    LINKEDIN_ARCHIVE_FOLDER,
    archive_alerts,
    quote,
    select_folder,
)

ROOT         = Path(__file__).parent.parent
DATA_DIR     = ROOT / "data"
EMAIL_CFG    = DATA_DIR / "email_config.json"
EMAIL_STATE  = DATA_DIR / "email_state.json"
STAGED_PATH  = DATA_DIR / "email_staged.json"
JD_FETCH_LOG = DATA_DIR / "jd_fetch_log.jsonl"

DEFAULT_SENDERS = ["jobalerts-noreply@linkedin.com"]

# Minimum JD length to count an auto-fetch as successful (mirrors serve.py).
MIN_JD_LENGTH = 200

JD_FETCH_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}


# ── Config / state I/O ────────────────────────────────────────────────────────

def load_allowlist() -> list[str]:
    if not EMAIL_CFG.exists():
        EMAIL_CFG.write_text(
            json.dumps({"senders": DEFAULT_SENDERS}, indent=2),
            encoding="utf-8",
        )
        return list(DEFAULT_SENDERS)
    try:
        cfg = json.loads(EMAIL_CFG.read_text(encoding="utf-8"))
    except Exception:
        return list(DEFAULT_SENDERS)
    senders = cfg.get("senders") or []
    return [s.strip() for s in senders if s.strip()] or list(DEFAULT_SENDERS)


def load_seen_ids() -> set[str]:
    if not EMAIL_STATE.exists():
        return set()
    try:
        data = json.loads(EMAIL_STATE.read_text(encoding="utf-8"))
        return set(data.get("seen_message_ids", []))
    except Exception:
        return set()


def add_seen_ids(new_ids: set[str]) -> None:
    if not new_ids:
        return
    existing = load_seen_ids() | new_ids
    EMAIL_STATE.write_text(
        json.dumps({"seen_message_ids": sorted(existing)}, indent=2),
        encoding="utf-8",
    )


def load_staged() -> list[dict]:
    if not STAGED_PATH.exists():
        return []
    try:
        return json.loads(STAGED_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_staged(rows: list[dict]) -> None:
    STAGED_PATH.write_text(
        json.dumps(rows, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


# ── HTML parsing ──────────────────────────────────────────────────────────────

def _decode_subject(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        return str(make_header(decode_header(raw)))
    except Exception:
        return raw


def _alert_received_at(raw_date: str | None) -> str | None:
    """The alert email's ``Date`` header as an ISO UTC timestamp, or None when
    it is missing or unparseable. This is when LinkedIn sent the alert -- the
    closest signal we have to the posting's age, since alert emails carry no
    posting date. Distinct from ``fetched_at`` (when we harvested it)."""
    if not raw_date:
        return None
    try:
        dt = parsedate_to_datetime(raw_date)
    except (TypeError, ValueError, IndexError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _extract_html(msg: email.message.Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                payload = part.get_payload(decode=True) or b""
                charset = part.get_content_charset() or "utf-8"
                return payload.decode(charset, errors="replace")
    elif msg.get_content_type() == "text/html":
        payload = msg.get_payload(decode=True) or b""
        charset = msg.get_content_charset() or "utf-8"
        return payload.decode(charset, errors="replace")
    return ""


def _normalize_linkedin_url(url: str) -> str:
    """
    LinkedIn alert emails embed two kinds of tracker URLs that break
    unauthenticated GETs:

      1. /comm/jobs/view/<id>/ — auth-walls (307 → login). The /jobs/view/
         variant (same path with /comm/ stripped) serves the public page.
      2. /jobs/view/<id>/?...&otpToken=... — the otpToken query param
         triggers a passwordless-email-login redirect to /ssr-login/.
         The resulting 200 body is a "we're signing you in" placeholder,
         not the JD, so a vanilla GET sees ~150 chars of useless text.

    Strip the /comm/ prefix and the entire query string for /jobs/view/
    URLs. Applied at parse time so auto-fetch and the user's "open ↗"
    link both land on the no-auth, no-otp variant.
    """
    url = url.replace("/comm/jobs/view/", "/jobs/view/")
    if "/jobs/view/" in url:
        url = url.split("?", 1)[0]
    return url


def parse_linkedin_alert(html: str) -> list[dict]:
    """
    Extract jobs from a LinkedIn job-alert HTML email.

    Each job appears in a <td> whose multi-line text follows:
        line 0: Title
        line 1: Company · Location          (separator U+00B7 middle dot)
        line 2+: badges ('Easy Apply', '6 company alumni', etc.) — ignored

    Multiple anchors point at the same /jobs/view/<id>; pick the one whose
    parent <td> has the richest text.
    """
    soup = BeautifulSoup(html, "html.parser")

    by_id: dict[str, list] = {}
    for a in soup.find_all("a", href=True):
        m = re.search(r"/jobs/view/(\d+)", a["href"])
        if m:
            by_id.setdefault(m.group(1), []).append(a)

    jobs = []
    for jid, anchors in by_id.items():
        best, best_lines = None, []
        for a in anchors:
            parent = a.find_parent("td")
            if not parent:
                continue
            lines = [
                ln.strip()
                for ln in parent.get_text("\n").splitlines()
                if ln.strip()
            ]
            if len(lines) > len(best_lines):
                best, best_lines = a, lines

        if not best or len(best_lines) < 2:
            continue

        title       = best_lines[0]
        meta        = best_lines[1]
        company, _, location = meta.partition("·")
        company  = company.strip()
        location = location.strip()
        if not company:
            # Fallback if separator missing: leave full meta in company
            company = meta

        jobs.append({
            "linkedin_job_id": jid,
            "title":           title[:200],
            "company":         company[:120],
            "location":        location[:120],
            "apply_url":       _normalize_linkedin_url(best["href"]),
        })

    return jobs


# ── Best-effort JD auto-fetch ────────────────────────────────────────────────-

def _log_jd_fetch(record: dict) -> None:
    """Append a single fetch outcome to JD_FETCH_LOG. Best-effort; never raises."""
    try:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **record,
        }
        with JD_FETCH_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _fetch_jd_text(url: str) -> tuple[str, bool, str]:
    """
    Best-effort GET of the apply URL; extract JD text if the page is plain HTML.

    Returns (text, ok, reason). reason ∈ {ok, auth_wall, expired, not_found,
    rate_limited, http_error, exception, short} so callers can show a specific
    message instead of a generic failure. "expired" means LinkedIn redirected
    the /jobs/view/<id>/ URL to a similar-jobs search page (typical for closed
    postings). "not_found" is a 404/410 -- LinkedIn's other way of answering for
    a removed posting. "rate_limited" is a 429, which says nothing about the job
    -- LinkedIn is throttling us. "http_error" is any other non-200.

    Each call appends a diagnostic record to data/jd_fetch_log.jsonl so
    failure modes can be told apart after the fact.
    """
    try:
        resp = requests.get(url, headers=JD_FETCH_HEADERS, timeout=15,
                            allow_redirects=True)
    except Exception as e:
        _log_jd_fetch({
            "url_in":   url,
            "reason":   "exception",
            "exc_type": type(e).__name__,
            "exc_msg":  str(e)[:200],
        })
        return "", False, "exception"

    base = {
        "url_in":       url,
        "url_resolved": resp.url,
        "status":       resp.status_code,
        "raw_html_len": len(resp.text),
        "content_type": resp.headers.get("Content-Type", ""),
    }

    if resp.status_code != 200:
        if resp.status_code in (404, 410):
            reason = "not_found"
        elif resp.status_code == 429:
            reason = "rate_limited"
        else:
            reason = "http_error"
        record = {**base, "reason": reason}
        if reason == "rate_limited":
            # Logged so serve.LINKEDIN_429_COOLDOWN_SECONDS can be tuned against
            # what LinkedIn actually asks for (None when it sends no header).
            record["retry_after"] = resp.headers.get("Retry-After")
        _log_jd_fetch(record)
        return "", False, reason

    # Detect login-wall redirects:
    #   /uas/login              — classic auth wall
    #   login?session_redirect  — older variant
    #   /ssr-login/             — passwordless-email-login (otpToken trigger).
    #                             We strip otpToken at parse time, but keep
    #                             this as defense-in-depth for any new token
    #                             param LinkedIn introduces.
    if (
        "/uas/login"             in resp.url
        or "login?session_redirect" in resp.url
        or "/ssr-login/"            in resp.url
    ):
        _log_jd_fetch({**base, "reason": "auth_wall"})
        return "", False, "auth_wall"

    # Detect LinkedIn redirecting /jobs/view/<id>/ away from the JD path —
    # most commonly to /jobs/<title>-jobs?trk=expired_jd_redirect for an
    # expired posting. Body is a "similar jobs" search page, not the JD.
    if (
        "linkedin.com" in url
        and "/jobs/view/" in url
        and "/jobs/view/" not in resp.url
    ):
        _log_jd_fetch({**base, "reason": "expired"})
        return "", False, "expired"

    soup = BeautifulSoup(resp.text, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer", "aside"]):
        tag.decompose()

    # On LinkedIn pages, only the JD-specific containers are trustworthy.
    # Generic <main>/<article>/#content selectors on LinkedIn /jobs/view/
    # pages frequently match sign-in chrome or similar-jobs panels with
    # >200 chars of noise — we'd return reason="ok" with garbage content.
    is_linkedin           = "linkedin.com" in resp.url
    linkedin_jd_selectors = {"div.description__text--rich", "section.show-more-less-html"}

    jd_text          = ""
    winning_selector = None
    selector_hits    = []  # [selector, stripped_len] for any element actually present
    for selector in [
        # LinkedIn public job-view markup (most reliable for our staged URLs)
        "div.description__text--rich",
        "section.show-more-less-html",
        # Generic ATS / careers-page fallbacks
        "[data-qa='job-description']",
        "#content",
        ".job-description",
        ".job__description",
        ".description",
        "main",
        "article",
    ]:
        if is_linkedin and selector not in linkedin_jd_selectors:
            continue
        el = soup.select_one(selector)
        if el:
            jd_text = el.get_text(separator="\n", strip=True)
            selector_hits.append([selector, len(jd_text)])
            if len(jd_text) >= MIN_JD_LENGTH:
                winning_selector = selector
                break

    # Generic full-page fallback only for non-LinkedIn URLs. LinkedIn's
    # chrome (sign-in prompt, similar-jobs lists) routinely yields >200
    # chars of noise that would falsely classify as a successful JD fetch.
    if not is_linkedin and len(jd_text) < MIN_JD_LENGTH:
        jd_text = soup.get_text(separator="\n", strip=True)

    lines   = [ln.strip() for ln in jd_text.splitlines() if ln.strip()]
    jd_text = "\n".join(lines)

    record = {
        **base,
        "stripped_text_len": len(jd_text),
        "winning_selector":  winning_selector,
        "selector_hits":     selector_hits,
    }
    if len(jd_text) < MIN_JD_LENGTH:
        _log_jd_fetch({**record, "reason": "short", "body_snippet": jd_text[:300]})
        return "", False, "short"
    _log_jd_fetch({**record, "reason": "ok"})
    return jd_text, True, "ok"


# ── IMAP fetch ────────────────────────────────────────────────────────────────

# Socket timeout (seconds) for every IMAP connection in the project — this
# module's fetch/reset and, imported alongside get_creds, inbox_scan.py's scan.
# Without one, a stalled TCP connect or a mid-run server stall blocks forever:
# serve.py's subprocess kill is then the only thing that ends the run, and it
# reports a bare "timed out", giving the operator no way to tell a slow mailbox
# from a dead network. Bounds a single blocking socket operation, not the whole
# run, so it stays well under serve.py's per-action subprocess caps.
IMAP_TIMEOUT_SECONDS = 60

# Look-back window (days) for alert fetches. Read state is ignored, so this —
# plus seen_message_ids — is what bounds a fetch. Long enough to cover a week or
# more away from the pipeline; an alert older than this is stale anyway.
FETCH_WINDOW_DAYS = 14


def get_creds() -> tuple[str, str, str]:
    host = os.environ.get("NEXTROLE_IMAP_HOST", "").strip()
    user = os.environ.get("NEXTROLE_IMAP_USER", "").strip()
    pw   = os.environ.get("NEXTROLE_IMAP_APP_PASSWORD", "").strip()
    missing = [
        n for n, v in (
            ("NEXTROLE_IMAP_HOST", host),
            ("NEXTROLE_IMAP_USER", user),
            ("NEXTROLE_IMAP_APP_PASSWORD", pw),
        ) if not v
    ]
    if missing:
        sys.stderr.write(
            "Missing env var(s): " + ", ".join(missing) + "\n"
            "Set them before running. For Gmail, generate an app password at\n"
            "  https://myaccount.google.com/apppasswords\n"
            "and use imap.gmail.com as NEXTROLE_IMAP_HOST.\n"
        )
        print("ERROR: missing IMAP credentials in environment")
        sys.exit(2)
    return host, user, pw


# Messages per header FETCH (shared with inbox_scan.py, which imports it). Both
# mailbox tools need the headers of every message in their window (the
# Message-ID dedup key is only knowable after fetching), but one
# FETCH per message is one network round trip per message: a routine 400-message
# 14-day window cost ~170s on Gmail, which — plus body fetches and login —
# overran serve.py's 300s subprocess timeout and surfaced as "Inbox scan timed
# out after 300s". Batched, the same window is a few round trips (~4s).
HEADER_BATCH_SIZE = 100

# Leading sequence number of an untagged FETCH response line: b'22546 (BODY[...'
_FETCH_SEQ_RE = re.compile(rb"^\s*(\d+)\s+\(")


def _fetch_header_batch(M: imaplib.IMAP4, seq_nums: list[bytes]) -> dict[bytes, bytes]:
    """Peek the match-relevant headers of many messages in one FETCH round trip.

    Returns ``{sequence_number: raw_header_bytes}``. Messages the server omits
    are simply absent — the caller skips them, exactly as it skipped a per-message
    fetch that came back non-OK. ``BODY.PEEK`` keeps the \\Seen guarantee."""
    if not seq_nums:
        return {}
    typ, resp = M.fetch(
        b",".join(seq_nums), "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT MESSAGE-ID DATE)])")
    if typ != "OK" or not resp:
        return {}
    out: dict[bytes, bytes] = {}
    for item in resp:
        # Each message is a (prefix, literal) tuple; the b')' terminators between
        # them are plain bytes and carry no payload.
        if not isinstance(item, tuple) or len(item) < 2 or not item[1]:
            continue
        m = _FETCH_SEQ_RE.match(item[0] or b"")
        if m:
            out[m.group(1)] = item[1]
    return out


def _since_date(window_days: int) -> str:
    """IMAP SINCE token (DD-Mon-YYYY) for `window_days` ago, UTC."""
    dt = datetime.now(timezone.utc) - timedelta(days=window_days)
    return dt.strftime("%d-%b-%Y")


def fetch_via_imap(dry_run: bool = False, window_days: int | None = None) -> int:
    """Fetch LinkedIn alerts received in the last ``window_days`` days that we
    haven't harvested yet. Returns count of new staged jobs.

    Read state is irrelevant in both directions: the search is SINCE + FROM (no
    UNSEEN), so an alert you already opened is still picked up, and the mailbox
    is read with PEEK fetches, so nothing is marked read.
    ``seen_message_ids`` is the only cross-run dedup.

    Once state is saved, harvested alerts move to LINKEDIN_ARCHIVE_FOLDER. That
    folder is searched too, so `--reset` can still re-stage archived alerts."""
    if window_days is None:
        window_days = FETCH_WINDOW_DAYS
    host, user, pw = get_creds()
    senders = load_allowlist()
    seen    = load_seen_ids()
    staged  = load_staged()

    # Avoid re-staging the same job (URL or job-id) sitting in staged already
    staged_ids  = {s.get("linkedin_job_id") for s in staged if s.get("linkedin_job_id")}
    staged_urls = {s.get("apply_url")       for s in staged if s.get("apply_url")}

    print(f"Connecting to {host} as {user}...")
    try:
        M = imaplib.IMAP4_SSL(host, timeout=IMAP_TIMEOUT_SECONDS)
    except (TimeoutError, OSError) as e:
        print(f"ERROR: could not connect to {host}: {e}")
        sys.exit(2)
    try:
        M.login(user, pw)
    except imaplib.IMAP4.error as e:
        print(f"ERROR: IMAP login failed: {e}")
        sys.exit(2)

    since = _since_date(window_days)

    new_jobs        = []
    new_message_ids = set()
    # Message-ID -> received date for every alert in the window, harvested or
    # not. The header peek already asks for DATE, so this is free, and it lets
    # rows staged before alert_received_at existed pick up their date below.
    dates_by_mid: dict[str, str] = {}

    for folder, sender in [(f, s) for f in ("INBOX", LINKEDIN_ARCHIVE_FOLDER)
                           for s in senders]:
        if not select_folder(M, folder):
            if folder == "INBOX":
                print("ERROR: could not open INBOX")
                sys.exit(2)
            continue  # archive folder not created yet
        typ, data = M.search(None, "SINCE", since, "FROM", quote(sender))
        if typ != "OK":
            print(f"  [warn] search failed for {sender}: {typ}")
            continue
        uids = data[0].split() if data and data[0] else []

        # Message-IDs are only knowable from headers; peek them in batches so a
        # window of already-harvested alerts costs a few round trips, and only
        # unharvested messages download a body.
        pending = []
        for start in range(0, len(uids), HEADER_BATCH_SIZE):
            batch   = uids[start:start + HEADER_BATCH_SIZE]
            headers = _fetch_header_batch(M, batch)
            for uid in batch:
                raw_hdr = headers.get(uid)
                if not raw_hdr:
                    continue
                hdr = email.message_from_bytes(raw_hdr)
                mid = (hdr.get("Message-ID") or "").strip()
                received = _alert_received_at(hdr.get("Date"))
                if mid and received:
                    dates_by_mid[mid] = received
                if mid and mid in seen:
                    continue
                pending.append(uid)
        print(f"  {folder} / {sender}: {len(uids)} message(s) since {since}, "
              f"{len(pending)} not yet harvested")

        for uid in pending:
            typ, msg_data = M.fetch(uid, "(BODY.PEEK[])")
            if typ != "OK" or not msg_data or not msg_data[0]:
                continue
            raw = msg_data[0][1]
            msg = email.message_from_bytes(raw)
            mid = (msg.get("Message-ID") or "").strip()
            html = _extract_html(msg)
            if not html:
                print(f"  [warn] no HTML body in message {uid.decode()}")
                continue

            subject       = _decode_subject(msg.get("Subject"))
            received      = _alert_received_at(msg.get("Date"))
            jobs_in_email = parse_linkedin_alert(html)
            kept = 0
            for j in jobs_in_email:
                if j["linkedin_job_id"] in staged_ids:
                    continue
                if j["apply_url"] in staged_urls:
                    continue
                j.update({
                    "staging_id":         uuid.uuid4().hex[:12],
                    "source_message_id":  mid,
                    "source_subject":     subject,
                    "alert_received_at":  received,
                    "fetched_at":         datetime.now(timezone.utc).isoformat(timespec="seconds"),
                })
                new_jobs.append(j)
                staged_ids.add(j["linkedin_job_id"])
                staged_urls.add(j["apply_url"])
                kept += 1

            print(f"    msg {uid.decode()}: parsed {len(jobs_in_email)}, kept {kept}")
            # Record the message once it parsed into jobs, even if every one was
            # already staged — otherwise it's re-downloaded on every fetch while
            # it stays in the window. A message that parsed to NOTHING stays
            # unrecorded so a parser fix picks it up on the next fetch.
            if mid and jobs_in_email:
                new_message_ids.add(mid)
                seen.add(mid)

    n_backfilled = _backfill_alert_dates(staged, dates_by_mid)
    if n_backfilled:
        print(f"  Backfilled alert date on {n_backfilled} staged row(s)")

    if not dry_run:
        if new_jobs or n_backfilled:
            staged.extend(new_jobs)
            save_staged(staged)
        if new_message_ids:
            add_seen_ids(new_message_ids)
        # Only after the jobs are safely on disk. A failure here is a warning:
        # the fetch itself succeeded, and the next one retries the move.
        try:
            print(f"ARCHIVED: {archive_alerts(M, senders, seen)}")
        except (OSError, imaplib.IMAP4.error) as e:
            print(f"ARCHIVE WARNING: {e}")

    try:
        M.logout()
    except Exception:
        pass

    print(f"FETCHED: {len(new_jobs)}")
    return len(new_jobs)


def _backfill_alert_dates(rows: list[dict], dates_by_mid: dict[str, str]) -> int:
    """Set ``alert_received_at`` on staged rows that lack it, from their
    ``source_message_id``. Only alerts still inside the fetch window can be
    resolved; older rows keep no value and the UI falls back to ``fetched_at``.
    Mutates ``rows`` in place; returns how many were filled."""
    n = 0
    for r in rows:
        if r.get("alert_received_at"):
            continue
        got = dates_by_mid.get((r.get("source_message_id") or "").strip())
        if got:
            r["alert_received_at"] = got
            n += 1
    return n


def reset_seen_state() -> tuple[int, int]:
    """
    Clear local dedup state and the staged-jobs list, so the next fetch
    re-stages every alert still inside FETCH_WINDOW_DAYS. Local-only: the fetch
    ignores the server \\Seen flag, so there is nothing to undo on the server.

    Returns (n_local_cleared, n_staged_cleared).
    """
    n_local  = len(load_seen_ids())
    n_staged = len(load_staged())
    if EMAIL_STATE.exists():
        EMAIL_STATE.unlink()
    if STAGED_PATH.exists():
        STAGED_PATH.unlink()
    return n_local, n_staged


def rehydrate_staged() -> tuple[int, int]:
    """
    Migrate an existing staged file: normalize /comm/jobs/view/ → /jobs/view/
    on each apply_url. Useful after a parser upgrade — avoids reset + IMAP
    re-fetch. Does NOT auto-fetch JDs (per-row UI button does that on demand).

    Returns (n_normalized, n_total).
    """
    rows = load_staged()
    n_total = len(rows)
    if not rows:
        return 0, 0

    n_normalized = 0
    for r in rows:
        old = r.get("apply_url", "")
        new = _normalize_linkedin_url(old)
        if new != old:
            r["apply_url"] = new
            n_normalized += 1

    save_staged(rows)
    return n_normalized, n_total


def fetch_from_sample(path: Path, dry_run: bool = False) -> int:
    """Parse a local .eml as if it had been fetched. For testing without IMAP."""
    raw = path.read_bytes()
    msg = email.message_from_bytes(raw)
    mid = (msg.get("Message-ID") or "").strip()
    seen = load_seen_ids()
    if mid and mid in seen:
        print(f"Sample already in seen_message_ids; skipping. (mid={mid})")
        print("FETCHED: 0")
        return 0

    html = _extract_html(msg)
    if not html:
        print("ERROR: sample has no HTML body")
        sys.exit(2)

    subject  = _decode_subject(msg.get("Subject"))
    received = _alert_received_at(msg.get("Date"))
    parsed   = parse_linkedin_alert(html)

    staged      = load_staged()
    staged_ids  = {s.get("linkedin_job_id") for s in staged if s.get("linkedin_job_id")}
    staged_urls = {s.get("apply_url")       for s in staged if s.get("apply_url")}

    new_jobs = []
    for j in parsed:
        if j["linkedin_job_id"] in staged_ids:
            continue
        if j["apply_url"] in staged_urls:
            continue
        j.update({
            "staging_id":         uuid.uuid4().hex[:12],
            "source_message_id":  mid,
            "source_subject":     subject,
            "alert_received_at":  received,
            "fetched_at":         datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })
        new_jobs.append(j)
        staged_ids.add(j["linkedin_job_id"])
        staged_urls.add(j["apply_url"])

    print(f"  sample: parsed {len(parsed)}, kept {len(new_jobs)}")

    if new_jobs and not dry_run:
        staged.extend(new_jobs)
        save_staged(staged)
        if mid:
            add_seen_ids({mid})

    print(f"FETCHED: {len(new_jobs)}")
    return len(new_jobs)


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch LinkedIn job-alert emails via IMAP.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Parse only; do not persist staged/state files.")
    parser.add_argument("--sample", metavar="EML_PATH",
                        help="Parse a local .eml file instead of connecting to IMAP.")
    parser.add_argument("--reset", action="store_true",
                        help="Clear local dedup state and the staged list so the next fetch "
                             "re-stages every alert in the look-back window.")
    parser.add_argument("--window-days", type=int, default=FETCH_WINDOW_DAYS,
                        help=f"Look-back window in days (default {FETCH_WINDOW_DAYS}).")
    parser.add_argument("--rehydrate", action="store_true",
                        help="Normalize URLs in existing staged rows (strip /comm/ from "
                             "LinkedIn URLs). Useful after a parser upgrade — avoids "
                             "reset + IMAP re-fetch. Does not auto-fetch JDs.")
    args = parser.parse_args()

    # A socket stall partway through the IMAP fetch trips IMAP_TIMEOUT_SECONDS
    # (or the server drops us). Report it on the machine-readable ERROR line
    # serve.py surfaces instead of dying with a traceback.
    def _imap_guard(fn, label):
        try:
            return fn()
        except (TimeoutError, OSError, imaplib.IMAP4.abort) as e:
            print(f"ERROR: IMAP connection failed during {label}: {e}")
            sys.exit(2)

    if args.reset:
        n_local, n_staged = reset_seen_state()
        print(f"Cleared {n_local} local Message-ID(s); cleared {n_staged} staged row(s).")
        print(f"RESET: local={n_local} staged={n_staged}")
        return

    if args.rehydrate:
        nn, nt = rehydrate_staged()
        print(f"Rehydrated {nt} staged row(s): normalized {nn} URL(s).")
        print(f"REHYDRATE: normalized={nn} total={nt}")
        return

    if args.sample:
        fetch_from_sample(Path(args.sample), dry_run=args.dry_run)
    else:
        _imap_guard(lambda: fetch_via_imap(dry_run=args.dry_run,
                                           window_days=args.window_days), "fetch")


if __name__ == "__main__":
    main()
