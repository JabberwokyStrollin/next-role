"""
mail_archive.py — Move mail next-role has finished with out of the inbox.

Two destination folders (Gmail shows them as nested labels), created on demand:

    LINKEDIN_ARCHIVE_FOLDER   job alerts whose jobs were harvested
    RESPONSE_ARCHIVE_FOLDER   employer replies inbox_scan.py identified

A library: linkedin_fetch.py and inbox_scan.py call it at the end of a run, AFTER
their own state is saved, so a failed move never loses a job or a match. Whatever
wasn't moved is retried on the next run.

Only the server's atomic MOVE is used — never COPY + delete, which on Gmail can
trash mail depending on account settings. Moving doesn't change read state.
"""

import email
import imaplib
import re

LINKEDIN_ARCHIVE_FOLDER = "next-role/LinkedIn Archive"
RESPONSE_ARCHIVE_FOLDER = "next-role/Response Archive"

# Messages per header FETCH / MOVE command.
ARCHIVE_BATCH_SIZE = 100

_UID_RE = re.compile(rb"\bUID (\d+)")


def quote(value: str) -> str:
    """IMAP quoted string (imaplib doesn't quote names containing spaces)."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def select_folder(M: imaplib.IMAP4, folder: str, readonly: bool = True) -> bool:
    """Select a folder; False if it doesn't exist (e.g. nothing archived yet)."""
    typ, _ = M.select(quote(folder), readonly=readonly)
    return typ == "OK"


def _ensure_folder(M: imaplib.IMAP4, folder: str) -> None:
    if M.status(quote(folder), "(MESSAGES)")[0] == "OK":
        return
    typ, data = M.create(quote(folder))
    if typ != "OK":
        raise imaplib.IMAP4.error(f"could not create folder {folder!r}: {data}")
    M.subscribe(quote(folder))


def _move_uids(M: imaplib.IMAP4, uids: list[bytes], folder: str) -> int:
    """Move UIDs from INBOX to ``folder``. Raises if the server refuses."""
    if not uids:
        return 0
    if "MOVE" not in M.capability()[1][0].decode().upper().split():
        raise imaplib.IMAP4.error("mail server has no MOVE support")
    _ensure_folder(M, folder)
    if not select_folder(M, "INBOX", readonly=False):
        raise imaplib.IMAP4.error("could not open INBOX for writing")
    for start in range(0, len(uids), ARCHIVE_BATCH_SIZE):
        batch = uids[start:start + ARCHIVE_BATCH_SIZE]
        typ, data = M.uid("MOVE", b",".join(batch).decode(), quote(folder))
        if typ != "OK":
            raise imaplib.IMAP4.error(f"move to {folder!r} failed: {data}")
    return len(uids)


def _search_uids(M: imaplib.IMAP4, *criteria: str) -> list[bytes]:
    typ, data = M.uid("SEARCH", *criteria)
    if typ != "OK":
        raise imaplib.IMAP4.error(f"search failed: {data}")
    return data[0].split() if data and data[0] else []


def archive_alerts(M: imaplib.IMAP4, senders: list[str], harvested: set[str]) -> int:
    """Move every INBOX alert from ``senders`` whose Message-ID is in
    ``harvested``. Not limited to the fetch window, so it also clears the
    backlog. Alerts that were never harvested stay put. Returns count moved."""
    if not select_folder(M, "INBOX"):
        raise imaplib.IMAP4.error("could not open INBOX")
    found: list[bytes] = []
    for sender in senders:
        uids = _search_uids(M, "FROM", quote(sender))
        for start in range(0, len(uids), ARCHIVE_BATCH_SIZE):
            batch = b",".join(uids[start:start + ARCHIVE_BATCH_SIZE]).decode()
            typ, resp = M.uid(
                "FETCH", batch, "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            if typ != "OK":
                raise imaplib.IMAP4.error(f"header fetch failed: {resp}")
            for item in resp:
                if not isinstance(item, tuple):
                    continue
                uid = _UID_RE.search(item[0])
                mid = (email.message_from_bytes(item[1]).get("Message-ID") or "").strip()
                if uid and mid in harvested:
                    found.append(uid.group(1))
    return _move_uids(M, list(dict.fromkeys(found)), LINKEDIN_ARCHIVE_FOLDER)


def archive_responses(M: imaplib.IMAP4, message_ids: set[str]) -> int:
    """Move the INBOX messages with these Message-IDs to the response folder.
    IDs no longer in INBOX (you already filed or deleted them) are ignored.
    Returns count moved."""
    if not message_ids:
        return 0
    if not select_folder(M, "INBOX"):
        raise imaplib.IMAP4.error("could not open INBOX")
    found: list[bytes] = []
    for mid in sorted(message_ids):
        found += _search_uids(M, "HEADER", "Message-ID", quote(mid))
    return _move_uids(M, list(dict.fromkeys(found)), RESPONSE_ARCHIVE_FOLDER)
