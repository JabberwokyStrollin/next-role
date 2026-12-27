"""
inbox_scan.py — Scan the mailbox for rejection letters and interview requests.

Connects via IMAP, looks at INBOX messages received within the last
config.INBOX_SCAN_WINDOW_DAYS days (default 14), matches each to an *open*
application in data/application_tracker.json (by company name in the sender /
subject, or by the sender's domain label), and deterministically classifies it
as a rejection or an interview request via config.classify_inbox_email. Matches
are written to data/inbox_matches.json for the /today "Status updates" UI to
surface for one-click review — nothing mutates application status here.

Read-flag safety. Like linkedin_fetch.py, this scanner NEVER marks messages
\\Seen: every fetch uses BODY.PEEK, and it issues no STORE. It keeps its own
processed-Message-ID list in data/inbox_scan_state.json — every message whose
body it examined, matched or not — so reading mail in your own client neither
hides matches from us nor is changed by us, and a re-scan does no repeat work.

Identified replies are moved out of the inbox (mail_archive.py): rejections
right away, anything you may need to act on once its match has been handled.

"Application limit reached" emails aren't staged: they set a timer that hides the
company from the apply queue for the period the email states
(config.record_company_hold), then move to the response archive.

Credentials via the same env vars as linkedin_fetch.py:
    NEXTROLE_IMAP_HOST          (e.g. imap.gmail.com)
    NEXTROLE_IMAP_USER          (full email address)
    NEXTROLE_IMAP_APP_PASSWORD  (Gmail/provider app password — NOT login password)

Usage:
    python scripts/inbox_scan.py
    python scripts/inbox_scan.py --dry-run          # parse only, no state/matches write
    python scripts/inbox_scan.py --window-days 30    # override the look-back window
    python scripts/inbox_scan.py --recheck           # re-classify the window (keeps matches)
    python scripts/inbox_scan.py --sample FILE       # classify a local .eml (no IMAP)
    python scripts/inbox_scan.py --reset             # clear matches + processed state

Output (last line of stdout, machine-readable):
    SCANNED: <n_new_matches>   on success
    ERROR: <message>           on failure
"""

import argparse
import email
import imaplib
import json
import re
import sys
import uuid
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

from bs4 import BeautifulSoup

from config import (
    APPLICATION_TRACKER_PATH,
    INBOX_SCAN_WINDOW_DAYS,
    classify_inbox_email,
    detect_application_limit,
    is_ats_sender,
    load_json,
    looks_like_recruiting_mail,
    now_utc,
    record_company_hold,
    save_json,
)
# Reuse the IMAP credential loader, socket timeout and batched header peek so
# the two mailbox tools never diverge. They're defined in linkedin_fetch, next to
# get_creds, and re-exported here — so inbox_scan.IMAP_TIMEOUT_SECONDS etc. still
# resolve.
from linkedin_fetch import (
    HEADER_BATCH_SIZE,
    IMAP_TIMEOUT_SECONDS,
    _fetch_header_batch,
    _since_date,
    get_creds,
)
from update_status import append_log
from mail_archive import RESPONSE_ARCHIVE_FOLDER, archive_responses, select_folder

ROOT          = Path(__file__).parent.parent
DATA_DIR      = ROOT / "data"
INBOX_MATCHES = DATA_DIR / "inbox_matches.json"
INBOX_STATE   = DATA_DIR / "inbox_scan_state.json"

# Applications in these statuses are done — a rejection/interview email can no
# longer change them, so they're excluded from matching. Every other status
# (applied / recruiter_screen / interview / ghosted) is "open": a real reply to
# a ghosted application resurrects it, so ghosted stays in scope.
TERMINAL_STATUSES = frozenset({"rejected", "offer", "withdrawn"})

# Company-name tokens too generic to match on (dropped from the match phrase).
_GENERIC_CO_TOKENS = {
    "inc", "llc", "ltd", "limited", "corp", "co", "company", "technologies",
    "technology", "labs", "software", "systems", "solutions", "group",
    "holdings", "the", "and",
}


# ── State / matches I/O ───────────────────────────────────────────────────────

def load_matches() -> list[dict]:
    return load_json(INBOX_MATCHES)


def save_matches(rows: list[dict]) -> None:
    save_json(INBOX_MATCHES, rows)


def _load_state_ids(field: str) -> set[str]:
    if not INBOX_STATE.exists():
        return set()
    try:
        data = json.loads(INBOX_STATE.read_text(encoding="utf-8"))
        return set(data.get(field, []))
    except Exception:
        return set()


def _save_state(processed: set[str], pending_archive: set[str]) -> None:
    INBOX_STATE.write_text(
        json.dumps({"processed_message_ids": sorted(processed),
                    "pending_archive_ids": sorted(pending_archive)}, indent=2),
        encoding="utf-8",
    )


def load_processed_ids() -> set[str]:
    return _load_state_ids("processed_message_ids")


def load_pending_archive_ids() -> set[str]:
    """Identified replies not yet moved to RESPONSE_ARCHIVE_FOLDER."""
    return _load_state_ids("pending_archive_ids")


def save_pending_archive_ids(ids: set[str]) -> None:
    _save_state(load_processed_ids(), ids)


def add_processed_ids(new_ids: set[str]) -> None:
    if not new_ids:
        return
    _save_state(load_processed_ids() | new_ids, load_pending_archive_ids())


def load_open_applications() -> list[dict]:
    """Applications still able to receive a rejection/interview reply."""
    apps = load_json(APPLICATION_TRACKER_PATH)
    return [a for a in apps if a.get("status") not in TERMINAL_STATUSES]


# ── Header / body parsing ─────────────────────────────────────────────────────

def _decode_header(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        return str(make_header(decode_header(raw)))
    except Exception:
        return raw


def _extract_text(msg: email.message.Message) -> str:
    """Return the message body as plain text — prefer text/plain, else strip HTML."""
    plain, html = "", ""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype not in ("text/plain", "text/html"):
                continue
            if part.get("Content-Disposition", "").lower().startswith("attachment"):
                continue
            payload = part.get_payload(decode=True) or b""
            charset = part.get_content_charset() or "utf-8"
            text = payload.decode(charset, errors="replace")
            if ctype == "text/plain" and not plain:
                plain = text
            elif ctype == "text/html" and not html:
                html = text
    else:
        payload = msg.get_payload(decode=True) or b""
        charset = msg.get_content_charset() or "utf-8"
        text = payload.decode(charset, errors="replace")
        if msg.get_content_type() == "text/html":
            html = text
        else:
            plain = text

    if plain.strip():
        body = plain
    elif html.strip():
        body = BeautifulSoup(html, "html.parser").get_text(separator="\n")
    else:
        body = ""
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    return "\n".join(lines)


def _received_date(msg: email.message.Message) -> str:
    raw = msg.get("Date")
    if not raw:
        return ""
    try:
        return parsedate_to_datetime(raw).date().isoformat()
    except Exception:
        return ""


# ── Company matching ──────────────────────────────────────────────────────────

def _company_core_tokens(name: str) -> list[str]:
    toks = re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).split()
    return [t for t in toks if t and t not in _GENERIC_CO_TOKENS]


def _company_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def _token_runs(tokens: list[str]) -> set[str]:
    """Every contiguous run of core tokens, concatenated — "Sun Life Financial"
    → {sun, sunlife, sunlifefinancial, life, lifefinancial, financial}.

    This is what a domain label is allowed to equal. A plain substring test
    ("is the label anywhere in the name?") matched ``@mail3.guide.co`` to
    **Guidepoint** — "guide" is a substring of "guidepoint" — and so attributed
    a MongoDB recruiter screen to the wrong employer. Runs keep the legitimate
    cases (``sunlife.com`` → Sun Life Financial, ``disney.com`` → The Walt
    Disney Company) while requiring the label to end on a word boundary."""
    runs: set[str] = set()
    for i in range(len(tokens)):
        acc = ""
        for tok in tokens[i:]:
            acc += tok
            runs.add(acc)
    return runs


def _sender_domain_label(from_header: str) -> str:
    """Registrable-ish label of the sender domain (second-to-last dotted part)."""
    m = re.search(r"@([a-z0-9.\-]+)", (from_header or "").lower())
    if not m:
        return ""
    parts = [p for p in m.group(1).split(".") if p]
    if len(parts) >= 2:
        return parts[-2]
    return parts[0] if parts else ""


def _from_display_name(from_header: str) -> str:
    """The display-name portion of a From header ("Yahoo Recruiting" from
    ``Yahoo Recruiting <no-reply@…>``), or the whole header when unstructured."""
    hdr = (from_header or "").strip()
    return hdr.split("<", 1)[0] if "<" in hdr else hdr


def company_matches(company_name: str, from_header: str, subject: str) -> bool:
    """True if the message plausibly comes FROM ``company_name``.

    The message must be *from* the employer — it is not enough for the name to
    appear somewhere in the text. Matching on the subject line meant a Quora
    Digest headed "Are Google interviews harder than the interviews of Amazon
    and Microsoft?" was matched to a Microsoft application and surfaced as
    needing a reply. Three accepted routes, all sender-anchored:

      1. the sender's own domain is the company (``no-reply@samsara.com``,
         ``…@email.careers.microsoft.com``, ``…@recruiting.yahooinc.com``);
      2. an ATS relay is speaking for them, and the company is named in the
         From/Subject — Greenhouse mails as ``no-reply@us.greenhouse-mail.io``
         and identifies the employer only in the text, and MongoDB's recruiter
         mails through Guide as ``notifications@mail3.guide.co``;
      3. the company is named in the From DISPLAY NAME, which covers a recruiter
         mailing from a personal or agency address.

    A name in the subject alone is deliberately NOT a route."""
    core = _company_core_tokens(company_name)
    core_slug = "".join(core)
    if len(core_slug) < 3:
        return False

    # 1. sender's own domain — the label must be a whole run of the company's
    #    name tokens, never just a substring of one (see `_token_runs`), or a
    #    superstring of the whole name (`yahooinc` for Yahoo).
    dom_label = _sender_domain_label(from_header)
    if len(dom_label) >= 4 and (dom_label in _token_runs(core) or core_slug in dom_label):
        return True

    def _named_in(text: str) -> bool:
        hay = " " + re.sub(r"[^a-z0-9]+", " ", (text or "").lower()) + " "
        return bool(core and f" {' '.join(core)} " in hay)

    # 2. an ATS relay naming the employer
    if is_ats_sender(from_header) and _named_in(f"{from_header} {subject}"):
        return True

    # 3. a human/agency whose display name is the company
    return _named_in(_from_display_name(from_header))


def _title_tokens(title: str) -> set[str]:
    return {t for t in re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).split() if len(t) > 3}


def applied_by(app: dict, received: str) -> bool:
    """True if the application already existed when the message was sent — a
    message can't be about an application made after it.

    Without this, an old rejection for a long-closed role matched a brand-new
    application at the same company: every earlier Reddit application had aged
    to ``rejected``, so the one applied to that morning was the sole open
    candidate, and a Reddit rejection from weeks before — never marked processed,
    because no Reddit application had been open to match it — was staged against
    it and applied. Same-day mail still matches (confirmations arrive within
    minutes). An unknown date on either side never excludes."""
    applied = app.get("date_applied") or ""
    return not (applied and received) or applied <= received


def match_application(open_apps: list[dict], from_header: str, subject: str,
                      body: str, received: str = "") -> dict | None:
    """Pick the open application this message relates to, or None. When several
    open applications share the matched company, prefer the one whose title
    tokens appear in the subject/body, and break a tie on the most recently
    applied. The tie-break matters for a follow-up in a thread: only the FIRST
    message names the role ("your application to our Atlas Search Systems
    role"), so a later "Re:" has zero title overlap against three open MongoDB
    applications — file order then picked one at random. The newest application
    is the likeliest subject of fresh recruiter contact.

    A sender that looks like the employer is still not enough on its own —
    the message must also read as being about a job application. Microsoft
    Rewards mails from ``microsoftrewards.com``, whose domain label contains
    "microsoft", so a prize-draw promo cleared the sender test and was matched
    to a Microsoft application.

    Applications made after ``received`` are never candidates (`applied_by`)."""
    if not looks_like_recruiting_mail(subject, body):
        return None
    candidates = [a for a in open_apps
                  if applied_by(a, received)
                  and company_matches(a.get("company_name", ""), from_header, subject)]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    text = f"{subject}\n{body}".lower()
    text_norm = set(re.sub(r"[^a-z0-9]+", " ", text).split())
    return max(candidates,
               key=lambda a: (len(_title_tokens(a.get("title", "")) & text_norm),
                              a.get("date_applied") or ""))


def _message_key(mid: str, from_header: str, subject: str, received: str) -> str:
    """Stable dedup key — the Message-ID when present, else a content digest."""
    mid = (mid or "").strip()
    if mid:
        return mid
    return "nomid:" + _company_slug(f"{received}{from_header}{subject}")[:48]


def build_match(app: dict, from_header: str, subject: str, received: str,
                email_status: str, email_reason: str | None, evidence: str,
                mid: str) -> dict:
    """Assemble one staged-match record. Stores the raw *email signal*
    (``email_status`` / ``email_reason`` from ``classify_inbox_email``); the
    concrete status the operator applies is derived from this signal AND the
    application's live status at surface time (``config.suggest_status_transition``
    via ``serve.py``), never frozen here — so a status change between scan and
    review is reflected."""
    return {
        "match_id":         uuid.uuid4().hex[:12],
        "message_id":       mid,
        "application_id":   app.get("application_id"),
        "job_id":           app.get("job_id"),
        "company_name":     app.get("company_name"),
        "title":            app.get("title"),
        "app_status":       app.get("status"),
        "from_addr":        from_header[:200],
        # Display name, so a needs_reply row can read "David Mullen — Genesys"
        # instead of an address. Falls back to the address when there's no
        # display name.
        "from_name":        (parseaddr(from_header)[0]
                             or parseaddr(from_header)[1] or from_header)[:120],
        "subject":          subject[:200],
        "received":         received,
        "email_status":     email_status,
        "email_reason":     email_reason,
        "evidence":         evidence[:200],
        "detected_at":      now_utc(),
    }


# ── Archiving ─────────────────────────────────────────────────────────────────

def archivable_ids(pending: set[str], matches: list[dict],
                   open_apps: list[dict]) -> set[str]:
    """The pending replies that may leave the inbox now.

    A rejection needs nothing from you, so it goes immediately. Any other signal
    (interview, offer, needs_reply) is held while its match is still awaiting
    review on /today, i.e. staged against an open application — a recruiter's
    question must not vanish from the inbox before you've answered it."""
    open_ids = {a.get("application_id") for a in open_apps}
    held = {m.get("message_id") for m in matches
            if m.get("email_status", m.get("suggested_status")) != "rejected"
            and m.get("application_id") in open_ids}
    return pending - held


# ── Application-limit emails ──────────────────────────────────────────────────

def apply_application_limit(app: dict, subject: str, body: str, received: str,
                            key: str, dry_run: bool = False) -> bool | None:
    """Handle an "application limit reached" email from ``app``'s company.

    Returns None if it isn't one, True if its timer is set (the email can be
    archived), False if it states no usable period — then nothing is set and the
    email stays in the inbox. Prints ``LIMIT:`` / ``LIMIT WARNING:`` lines that
    serve.py shows on /today."""
    found = detect_application_limit(subject, body)
    if found is None:
        return None
    days, evidence = found
    name = app.get("company_name") or "?"
    if not days or not received or not app.get("company_id"):
        print(f"LIMIT WARNING: {name} says you've reached its application limit, but "
              "no time period could be read. No timer set; the email is in your inbox.")
        return False
    if dry_run:
        print(f"    limit: {name} — {days} days from {received}")
        return True
    hold, changed = record_company_hold(
        app["company_id"], name, received, days, evidence, key)
    if changed:
        append_log({
            "event_type":  "company_hold_set",
            "entity_type": "company",
            "entity_id":   app["company_id"],
            "detail":      f"{name}: employer application limit until {hold['until']} "
                           f"({days} days from {received}).",
        })
        print(f"LIMIT: {name} hidden until {hold['until']}")
    return True


# ── IMAP scan ─────────────────────────────────────────────────────────────────

def _window_batches(M: imaplib.IMAP4, since: str, n_open: int):
    """Yield batches of message numbers received since ``since``, from INBOX and
    then the response archive (so `--reset` / `--recheck` still reach replies
    already moved there). Each batch must be consumed before the next is
    requested: the numbers are only valid while their folder is selected."""
    for folder in ("INBOX", RESPONSE_ARCHIVE_FOLDER):
        if not select_folder(M, folder):
            if folder == "INBOX":
                print("ERROR: could not open INBOX")
                sys.exit(2)
            continue  # archive folder not created yet
        typ, data = M.search(None, "SINCE", since)
        if typ != "OK":
            print(f"ERROR: IMAP search failed ({typ})")
            M.logout()
            sys.exit(2)
        uids = data[0].split() if data and data[0] else []
        print(f"  {folder}: {len(uids)} message(s) since {since}; matching against "
              f"{n_open} open application(s)")
        for start in range(0, len(uids), HEADER_BATCH_SIZE):
            yield uids[start:start + HEADER_BATCH_SIZE]


def scan_via_imap(window_days: int, dry_run: bool = False,
                  recheck: bool = False) -> int:
    """Scan INBOX for rejection/interview replies to open applications.
    Returns the count of new matches staged.

    ``recheck`` ignores the processed-Message-ID list for this run, so every
    message in the window is classified again under the current rules. That is
    the obligation that comes with changing the classifier: a message the old
    rules swallowed is marked processed and would otherwise never be looked at
    again — the fix would only ever apply to mail that hasn't arrived yet.
    Already-staged matches are still skipped, so nothing duplicates."""
    open_apps = load_open_applications()
    all_apps  = load_json(APPLICATION_TRACKER_PATH)
    if not open_apps:
        print("No open applications to match against.")
        print("SCANNED: 0")
        return 0

    processed     = set() if recheck else load_processed_ids()
    matches       = load_matches()
    matched_ids   = {m.get("message_id") for m in matches if m.get("message_id")}
    seen_keys     = processed | matched_ids

    host, user, pw = get_creds()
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

    new_matches: list[dict] = []
    new_processed: set[str] = set()
    limit_keys: set[str] = set()     # limit emails whose timer is set

    # Headers in batches — BODY.PEEK never sets \Seen. Bodies stay per-message:
    # batching them saves little (they're transfer-bound, ~0.35s either way);
    # what keeps them cheap is not re-examining them on the next scan.
    for batch in _window_batches(M, _since_date(window_days), len(open_apps)):
        headers = _fetch_header_batch(M, batch)

        for uid in batch:
            raw_hdr = headers.get(uid)
            if not raw_hdr:
                continue
            hmsg     = email.message_from_bytes(raw_hdr)
            from_hdr = _decode_header(hmsg.get("From"))
            subject  = _decode_header(hmsg.get("Subject"))
            mid      = (hmsg.get("Message-ID") or "").strip()
            received = _received_date(hmsg)
            key      = _message_key(mid, from_hdr, subject, received)

            if key in seen_keys:
                continue

            # Cheap company match on headers before pulling the full body.
            # A limit email is about the company, so closed applications count.
            pool = all_apps if detect_application_limit(subject, "") else open_apps
            header_candidates = [
                a for a in pool
                if applied_by(a, received)
                and company_matches(a.get("company_name", ""), from_hdr, subject)
            ]
            if not header_candidates:
                continue

            typ, body_data = M.fetch(uid, "(BODY.PEEK[])")
            if typ != "OK" or not body_data or not body_data[0]:
                continue
            fmsg = email.message_from_bytes(body_data[0][1])
            body = _extract_text(fmsg)

            # The body is downloaded and classified — record the message as
            # processed whatever the verdict. Message content is immutable, so a
            # no-signal message can never become a match later, and re-examining
            # it means re-downloading the body on every future scan (the bulk of
            # the scan's wall-clock: company names appear in job-alert subjects,
            # so ~40% of a window reaches this point). `--reset` re-examines
            # everything if the classifier changes.
            new_processed.add(key)
            seen_keys.add(key)

            app = match_application(header_candidates, from_hdr, subject, body, received)
            if not app:
                continue

            limit = apply_application_limit(app, subject, body, received, key, dry_run)
            if limit is not None:
                if limit:
                    limit_keys.add(key)
                continue

            status, reason, evidence = classify_inbox_email(subject, body, from_hdr)
            if not status:
                continue  # matched a company but no rejection/interview signal

            new_matches.append(
                build_match(app, from_hdr, subject, received, status, reason, evidence, key))
            print(f"    match: {app.get('company_name')} — {status}"
                  f"{('/' + reason) if reason else ''} · {subject[:60]}")

    if not dry_run:
        if new_matches:
            matches.extend(new_matches)
            save_matches(matches)
        # Written even with zero matches — that's what keeps the next scan cheap.
        add_processed_ids(new_processed)
        pending = load_pending_archive_ids() | {m["message_id"] for m in new_matches} | limit_keys
        save_pending_archive_ids(pending)
        # Only after matches are safely on disk. A failure here is a warning:
        # the ids stay pending, so the next scan retries the move.
        ready = archivable_ids(pending, matches, open_apps)
        try:
            print(f"ARCHIVED: {archive_responses(M, ready)}")
            save_pending_archive_ids(pending - ready)
        except (OSError, imaplib.IMAP4.error) as e:
            print(f"ARCHIVE WARNING: {e}")

    try:
        M.logout()
    except Exception:
        pass

    print(f"SCANNED: {len(new_matches)}")
    return len(new_matches)


def scan_from_sample(path: Path, dry_run: bool = False) -> int:
    """Classify a local .eml against open applications. For testing without IMAP."""
    raw  = path.read_bytes()
    msg  = email.message_from_bytes(raw)
    from_hdr = _decode_header(msg.get("From"))
    subject  = _decode_header(msg.get("Subject"))
    mid      = (msg.get("Message-ID") or "").strip()
    received = _received_date(msg)
    body     = _extract_text(msg)

    open_apps = load_open_applications()
    app = match_application(open_apps, from_hdr, subject, body, received)
    status, reason, evidence = classify_inbox_email(subject, body, from_hdr)

    print(f"  from:    {from_hdr[:80]}")
    print(f"  subject: {subject[:80]}")
    print(f"  matched: {app.get('company_name') if app else '(no open application)'}")
    print(f"  class:   {status or '(none)'}"
          f"{('/' + reason) if reason else ''}")
    if evidence:
        print(f"  evidence: {evidence}")

    if not (app and status):
        print("SCANNED: 0")
        return 0

    key = _message_key(mid, from_hdr, subject, received)
    if not dry_run:
        matches = load_matches()
        if key not in {m.get("message_id") for m in matches}:
            matches.append(
                build_match(app, from_hdr, subject, received, status, reason, evidence, key))
            save_matches(matches)
            add_processed_ids({key})

    print("SCANNED: 1")
    return 1


def reset_state() -> tuple[int, int]:
    """Clear staged matches and the processed-Message-ID list. Returns
    (n_matches_cleared, n_processed_cleared)."""
    n_matches   = len(load_matches())
    n_processed = len(load_processed_ids())
    if INBOX_MATCHES.exists():
        INBOX_MATCHES.unlink()
    if INBOX_STATE.exists():
        INBOX_STATE.unlink()
    return n_matches, n_processed


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Scan the mailbox for rejection/interview replies to open applications.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Classify only; do not write matches/state files.")
    parser.add_argument("--window-days", type=int, default=INBOX_SCAN_WINDOW_DAYS,
                        help=f"Look-back window in days (default {INBOX_SCAN_WINDOW_DAYS}).")
    parser.add_argument("--sample", metavar="EML_PATH",
                        help="Classify a local .eml file instead of connecting to IMAP.")
    parser.add_argument("--reset", action="store_true",
                        help="Clear staged matches and processed-Message-ID state.")
    parser.add_argument("--recheck", action="store_true",
                        help="Re-classify every message in the window, ignoring the "
                             "processed-Message-ID list (keeps staged matches). Run "
                             "this after changing the classification rules.")
    args = parser.parse_args()

    if args.reset:
        n_m, n_p = reset_state()
        print(f"Cleared {n_m} staged match(es); cleared {n_p} processed id(s).")
        print(f"RESET: matches={n_m} processed={n_p}")
        return

    if args.sample:
        scan_from_sample(Path(args.sample), dry_run=args.dry_run)
    else:
        try:
            scan_via_imap(args.window_days, dry_run=args.dry_run,
                          recheck=args.recheck)
        except (TimeoutError, OSError, imaplib.IMAP4.abort) as e:
            # A stall partway through the scan trips IMAP_TIMEOUT_SECONDS (or the
            # server drops us). Report it on the machine-readable ERROR line
            # serve.py surfaces instead of dying with a traceback. This run's
            # progress is dropped — matches and processed ids are only written
            # once the scan completes — so the next scan simply redoes it.
            print(f"ERROR: IMAP connection failed mid-scan: {e}")
            sys.exit(2)


if __name__ == "__main__":
    main()
